"""Compose capture, recognition, command handling and outbound delivery."""

import math
import sys
import time
import uuid

from watcher.engine.clock import RealClock, VirtualClock
from watcher.protocol.schema import InitConfig, ProtocolError
from watcher.protocol.mailer import ProtocolWriter
from watcher.engine.threading_utils import BackendThreadSlot, BackendThreadHost


def _low_1pct_fps(dts, avg_fps):
    if not dts or avg_fps <= 0:
        return 0.0
    count = max(1, math.ceil(len(dts) * 0.01))
    worst_mean = sum(sorted(dts, reverse=True)[:count]) / count
    return round(min(avg_fps, 1.0 / worst_mean), 2) if worst_mean > 0 else 0.0


class CapturePipeline:
    def __init__(self, source, session, capture_worker=None):
        self.pacer = None
        self.mailbox = None
        try:
            from watcher.capture.base import CaptureBase
            from watcher.capture.synthetic import SyntheticFrameSource
            from watcher.engine.mailbox import FrameMailbox
            from watcher.config import cfg, LogInfo, LogWarning
            from watcher.engine.pacer import FramePacer, NoOpPacer

            self.source, self.session = source, session
            fm = session.frame_manager
            ctx = getattr(fm, "ctx", None)
            config = ctx.cfg if ctx is not None else cfg
            self._log_info = ctx.LogInfo if ctx is not None else LogInfo
            self._log_warning = ctx.LogWarning if ctx is not None else LogWarning
            self.frame_limit = config.frame_limit
            fast_forward = getattr(source, "playback", None) == "fast_forward"
            self.pacer = (NoOpPacer() if fast_forward or isinstance(source, SyntheticFrameSource)
                          else FramePacer(self.frame_limit))
            self._is_virtual_clock = ctx is not None and isinstance(ctx.clock, VirtualClock)
            self._ops_perf_counter = (time.perf_counter if self._is_virtual_clock else
                                      (ctx.clock.PerfCounter if ctx is not None else time.perf_counter))
            lossless = fast_forward or session.mode == "replay"
            if isinstance(source, CaptureBase):
                self.mailbox = FrameMailbox(source.AllocateSlot, source.ReleaseSlot, lossless=lossless,
                                             record_intervals=True, perf_counter=self._ops_perf_counter)
                source.BindPipeline(self.mailbox, self.pacer)
            else:
                self.mailbox = FrameMailbox(lossless=lossless, record_intervals=True, perf_counter=self._ops_perf_counter)
                source._pacer = self.pacer
            session.mailbox = self.mailbox
            self.stop_event = session.stop_event
            self.ctx = ctx
            self._live_fps = hasattr(fm, "SetLiveFpsHooks") and hasattr(fm, "EmitFpsIfDue")
            self._fps_interval = fm.fps_interval if self._live_fps else config.LOG_INTERVAL / 10
            self._log_interval = config.LOG_INTERVAL
            self._last_arrival_time = self._ops_perf_counter()
            self._seen_state_version = session.state_version
            self._stall_warned = False
            self._timing_epoch_version = session.state_version
            self._ResetFpsWindow(self._ops_perf_counter())
            if self._live_fps:
                fm.SetLiveFpsHooks(self.mailbox.ConsumeLiveMetrics, self._OnLiveFpsWindow,
                                   wall_perf_counter=self._ops_perf_counter)
            session.capture_pending = True
            if self.stop_event.is_set():
                self.mailbox.Close()
            if hasattr(source, "_stop"):
                source._stop = self.stop_event
            self._capture_worker = capture_worker if capture_worker is not None else BackendThreadSlot("capture")
            self._active_slot = None
            self._hwnd = 0
            self.error = None
            self._closed = False
        except Exception:
            try:
                if self.mailbox is not None:
                    self.mailbox.CloseAndReleaseOwnedSlots(timeout=0.0)
            finally:
                if self.pacer is not None:
                    self.pacer.Close()
            raise

    @property
    def thread(self):
        return self._capture_worker.thread

    @property
    def capture_task_alive(self):
        return self._capture_worker.is_task_alive

    def MainLoop(self):
        BackendThreadHost.RunInline(BackendThreadHost.MAIN_ROLE, self.RunLogicLoop,
                                    on_error=self._OnLogicError, on_exit=self._OnLogicExit)

    def RunLogicLoop(self):
        fm = self.session.frame_manager
        while not self.stop_event.is_set():
            wait_timeout = self._fps_interval
            if self._live_fps and not self._is_virtual_clock and self.session.state == "running":
                wait_timeout = max(0.001, min(self._fps_interval,
                    self._fps_interval - (self._ops_perf_counter() - fm.prev_log_time)))
            self._active_slot = self.mailbox.CompleteAndPop(self._active_slot, timeout=wait_timeout)
            if self._active_slot is None:
                if self.mailbox.ended or self.stop_event.is_set():
                    return
                if not self.session.RunIfRunning(self._OnIdle):
                    self._ResetStall(self._ops_perf_counter())
                continue
            while not self.session.OnPacketArrived(self._active_slot, on_completed=self._OnPacketCompletedLocked,
                                                   on_admitted=self._OnAdmitted):
                self._ResetStall(self._ops_perf_counter())
                if self.session.mode != "replay" or self.stop_event.is_set() or self.mailbox.closed:
                    break
                self.session.WaitReplayRunnable()

    def _ResetStall(self, now):
        self._last_arrival_time = now
        self._stall_warned = False
        self._seen_state_version = self.session.state_version

    def _OnPacketCompletedLocked(self, is_running):
        now = self._ops_perf_counter()
        if self.session.state_version != self._timing_epoch_version:
            self._OnAdmitted(self.session.state_version)
            self._ResetStall(now)
        elif is_running:
            self._OnPacketArrived(now)
        else:
            self._ResetStall(now)

    def _OnPacketArrived(self, now):
        if self._seen_state_version != self.session.state_version:
            self._ResetStall(now)
        if self._live_fps:
            self.session.frame_manager.EmitFpsIfDue()
        if self._stall_warned:
            self._log_info(
                info="Capture stream resumed", idle_seconds=now - self._last_arrival_time)
        self._ResetStall(now)

    def _OnIdle(self):
        self._OnAdmitted(self.session.state_version)
        now = self._ops_perf_counter()
        if self._seen_state_version != self.session.state_version:
            self._ResetStall(now)
        if self._live_fps and not self._is_virtual_clock:
            self.session.frame_manager.EmitFpsIfDue()
        idle_seconds = now - self._last_arrival_time
        if not self._stall_warned and idle_seconds >= max(5.0, self._fps_interval):
            self._log_warning(
                info="Capture stream idle: no frames received", idle_seconds=idle_seconds)
            self._stall_warned = True

    def _ResetFpsWindow(self, now):
        self._wall_window_start = now
        self._sum_elapsed = 0.0
        self._sum_processed = self._sum_published = self._sum_dropped = 0
        self._publish_dts, self._logic_dts, self._logic_compute_ms = [], [], []

    def _OnAdmitted(self, state_version):
        if state_version == self._timing_epoch_version:
            return
        self.mailbox.ResetPublishTiming()
        if self._live_fps:
            self.session.frame_manager.ResetLiveWallTiming()
        self._ResetFpsWindow(self._ops_perf_counter())
        self._timing_epoch_version = state_version

    def _OnLiveFpsWindow(self, elapsed, processed_frames, published, dropped,
                         publish_dts, logic_dts, logic_compute_ms):
        self._sum_elapsed += elapsed
        self._sum_processed += processed_frames
        self._sum_published += published
        self._sum_dropped += dropped
        self._publish_dts.extend(publish_dts)
        self._logic_dts.extend(logic_dts)
        self._logic_compute_ms.extend(logic_compute_ms)
        now = self._ops_perf_counter()
        wall_elapsed = now - self._wall_window_start
        if wall_elapsed < self._log_interval:
            return
        capture_fps = round(self._sum_published / wall_elapsed, 2)
        logic_fps = round(self._sum_processed / wall_elapsed, 2)
        values = sorted(self._logic_compute_ms)
        pos = (len(values) - 1) * 0.99
        p99 = (values[math.floor(pos)] + (values[math.ceil(pos)] - values[math.floor(pos)])
               * (pos - math.floor(pos))) if values else 0.0
        self._log_info(info="PipelineFps", capture_fps=capture_fps,
                       capture_low_1pct_fps=_low_1pct_fps(self._publish_dts, capture_fps),
                       logic_fps=logic_fps, logic_low_1pct_fps=_low_1pct_fps(self._logic_dts, logic_fps),
                       logic_p99_ms=round(p99, 2), logic_max_ms=round(values[-1], 2) if values else 0.0,
                       dropped=self._sum_dropped)
        self._ResetFpsWindow(now)

    def _RunCaptureLoop(self):
        self.source.Start(self._hwnd, self.mailbox.PublishFrame, lambda width, height: None)

    def _OnCaptureError(self, exc):
        if self.error is None:
            self.error = exc
        self.session.ReportFatal(exc, "capture_error")

    def _OnCaptureExit(self):
        try:
            if self._capture_worker.loop_succeeded and not self.stop_event.is_set() and self.mailbox._lossless:
                self.mailbox.Finish()
        finally:
            try:
                self.source.Close()
            finally:
                try:
                    remaining = (0.4 if self.session.shutdown_deadline is None else
                                 max(0.0, self.session.shutdown_deadline - time.monotonic()))
                    self.mailbox.CloseAndReleaseOwnedSlots(timeout=remaining)
                finally:
                    self.session.Stop("source_closed")

    def _OnLogicError(self, exc):
        self.session.ReportFatal(exc, "frame_error")

    def _OnLogicExit(self):
        if self._active_slot is not None:
            self.mailbox.Complete(self._active_slot)
            self._active_slot = None

    def Run(self, hwnd=0):
        self._hwnd = hwnd
        try:
            try:
                self._capture_worker.Mount(self._RunCaptureLoop, on_stop=self.source.RequestStop,
                                           on_error=self._OnCaptureError, on_exit=self._OnCaptureExit)
            except Exception as exc:
                self._OnCaptureError(exc)
                raise
            self.MainLoop()
        finally:
            self.Close()
        if self.error is not None:
            raise self.error

    def Close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self._CloseCapture()
        finally:
            try:
                self.pacer.Close()
            finally:
                # A timed-out worker retains ownership of its native handles.
                with self.session.lock:
                    self.session.capture_pending = False
                    self.session._CompleteStop()

    def _CloseCapture(self):
        self.session.Stop("source_closed" if self.mailbox.eof else "closed")
        if not self._capture_worker.mounted:
            try:
                self.source.Close()
            except Exception as exc:
                self._OnCaptureError(exc)
            finally:
                self.mailbox.CloseAndReleaseOwnedSlots(timeout=0.0)
        else:
            remaining = max(0, self.session.shutdown_deadline - time.monotonic())
            self._capture_worker.Join(max(0, remaining - 0.3))
            if self._capture_worker.is_task_alive:
                can_abandon = (
                    not getattr(self.source, "external_stop_supported", True)
                    and self.session.stop_reason in {"command", "closed"}
                    and not self.session.frame_active
                )
                if not can_abandon:
                    self._OnCaptureError(TimeoutError("Capture worker shutdown timed out"))


class BackendRuntime:
    def __init__(self):
        self.capture = None
        self.session = None
        self.pipeline = None
        self.shutdown_deadline = None
        self._fatal_reported = False

    @property
    def fatal_reported(self):
        return self._fatal_reported or (self.session is not None and self.session._fatal_reported)

    @property
    def last_frame(self):
        return 0 if self.session is None else self.session.last_frame

    def Remaining(self):
        return max(0, self.shutdown_deadline - time.monotonic())

    def Run(self, params, capture=None, writer=None):
        host = BackendThreadHost()
        with host.BindMainThread():
            ctx = None
            reset_log_listener = None
            drained = True
            owns_writer = writer is None
            self.capture = capture
            try:
                from watcher.config import LoadConfig, SetLogListener, ResetLogListener
                from watcher.engine.context import RuntimeContext
                from watcher.engine.frame_manager import FrameManager
                from watcher.protocol.session import SessionController
                from watcher.capture.synthetic import SyntheticFrameSource

                host.SpawnAll()
                if owns_writer:
                    writer = ProtocolWriter(params.session_id, async_writer=True, auto_start=False,
                                            defer_diagnostics_until_ready=True, worker=host.Get("message-out"))
                    writer.Start()
                reset_log_listener = ResetLogListener
                SetLogListener(writer.Receive, suppress_logging=True)
                virtual = params.video is not None and params.video.get("playback") == "fast_forward"
                ctx = RuntimeContext(cfg=LoadConfig(user_config_path=params.user_config_path,
                                     overrides={"LOG_INTERVAL": params.log_interval}), event_sink=writer,
                                     clock=VirtualClock() if virtual else RealClock())
                if params.capture_type not in {"Synthetic", "VideoFile"}:
                    try:
                        import ctypes
                        ctypes.windll.shcore.SetProcessDpiAwareness(2)
                    except Exception as exc:
                        ctx.LogError(info="Error setting DPI awareness: " + str(exc))
                ctx.db.Load()
                manager = FrameManager(params.client_type, params.log_dir, bool(params.test_on_resize), ctx=ctx)
                if capture is None:
                    if params.capture_type == "BitBlt":
                        from watcher.capture.bit_blt import BitBlt
                        capture = BitBlt(ctx=ctx)
                    elif params.capture_type == "WindowsCapture":
                        from watcher.capture.windows_capture import WindowsCapture
                        capture = WindowsCapture(params.can_hide_border, ctx=ctx)
                    elif params.capture_type == "VideoFile":
                        from watcher.capture.video_file import VideoFileCapture
                        capture = VideoFileCapture(params.video, ctx=ctx)
                    else:
                        capture = SyntheticFrameSource(ctx=ctx, timer_lease=False)
                self.capture = capture
                self.session = SessionController(manager, writer, params.session_mode, capture)
                self.pipeline = CapturePipeline(capture, self.session, capture_worker=host.Get("capture"))
                self.session.Start(params.port, server_worker=host.Get("message-in"))
                ctx.LogDebug(info="LiveCaptureStart", source=type(capture).__name__,
                             frame_limit=ctx.cfg.frame_limit, session_mode=params.session_mode)
                self.pipeline.Run(params.hwnd)
            except Exception as exc:
                if writer is None or (owns_writer and writer.async_writer and not writer._worker.mounted):
                    stream = None if writer is None else writer.stream
                    if writer is not None:
                        writer.Close(timeout=0.0)
                    writer = ProtocolWriter(params.session_id, stream=stream, async_writer=False)
                if self.session is not None:
                    self.session.ReportFatal(exc, "capture_error")
                elif not self._fatal_reported:
                    self._fatal_reported = True
                    error = exc if isinstance(exc, ProtocolError) else ProtocolError("INTERNAL_ERROR", str(exc))
                    try:
                        writer.Write("lifecycle", {"event": "error", "fatal": True, "last_frame": 0}, error=error.ToDict())
                    except ProtocolError:
                        pass
                raise
            finally:
                self.shutdown_deadline = (self.session.shutdown_deadline if self.session is not None else None)
                if self.shutdown_deadline is None:
                    self.shutdown_deadline = time.monotonic() + 1.2
                try:
                    if self.pipeline is not None:
                        self.pipeline.Close()
                    elif self.capture is not None:
                        self.capture.Close()
                finally:
                    try:
                        if self.session is not None:
                            self.session.Close()
                    finally:
                        try:
                            host.ShutdownUnmounted(timeout=min(0.2, self.Remaining()))
                        finally:
                            try:
                                # A timed-out capture task retains its database until process termination.
                                if ctx is not None and not (self.pipeline is not None and self.pipeline.capture_task_alive):
                                    ctx.db.Close()
                            finally:
                                try:
                                    if reset_log_listener is not None:
                                        reset_log_listener()
                                finally:
                                    if owns_writer and writer is not None:
                                        drained = writer.Close(timeout=self.Remaining())
            return drained and not self.fatal_reported


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    runtime = BackendRuntime()
    params = None
    try:
        if len(argv) != 1:
            raise ValueError("Expected the init.json path")
        params = InitConfig.Load(argv[0])
        return 0 if runtime.Run(params) else 1
    except Exception as exc:
        if not runtime.fatal_reported:
            error = exc if isinstance(exc, ProtocolError) else ProtocolError("INTERNAL_ERROR", str(exc))
            writer = ProtocolWriter(params.session_id if params is not None else str(uuid.uuid4()), async_writer=False)
            try:
                writer.Write("lifecycle", {"event": "error", "fatal": True, "last_frame": runtime.last_frame},
                             error=error.ToDict())
            except ProtocolError:
                pass
            finally:
                writer.Close()
        return 1


if __name__ == "__main__":
    sys.exit(main())
