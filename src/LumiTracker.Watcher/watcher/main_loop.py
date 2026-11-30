"""Capture ownership and frame-driven recognition on separate threads."""

import threading
import time

from .capture.base import CaptureBase
from .mailbox import FrameMailbox
from .config import cfg, LogInfo, LogWarning
from .pacer import FramePacer
from .threading_utils import SetCurrentThreadName, ScopedThreadName


class CapturePipeline:
    def __init__(self, source, session):
        self.source, self.session = source, session
        fm = session.frame_manager
        ctx = getattr(fm, "ctx", None)
        config = ctx.cfg if ctx is not None else cfg
        self.frame_limit = config.frame_limit
        self.pacer = FramePacer(self.frame_limit)
        if isinstance(source, CaptureBase):
            self.mailbox = FrameMailbox(source.AllocateSlot, source.ReleaseSlot)
            source.BindPipeline(self.mailbox, self.pacer)
        else:
            self.mailbox = FrameMailbox()
            source._pacer = self.pacer
        session.mailbox = self.mailbox
        self.stop_event = session.stop_event
        self.ctx = ctx
        self._perf_counter = ctx.clock.PerfCounter if ctx is not None else time.perf_counter
        self._live_fps = hasattr(fm, "SetLiveFpsHooks") and hasattr(fm, "EmitFpsIfDue")
        self._fps_interval = fm.fps_interval if self._live_fps else config.LOG_INTERVAL / 10
        self._log_interval = config.LOG_INTERVAL
        self._last_arrival_time = self._perf_counter()
        self._seen_state_version = session.state_version
        self._stall_warned = False
        self._sum_elapsed = 0.0
        self._sum_processed = self._sum_published = self._sum_dropped = 0
        if self._live_fps:
            fm.SetLiveFpsHooks(self.mailbox.ConsumeMetrics, self._OnLiveFpsWindow)
        session.capture_pending = True
        if self.stop_event.is_set():
            self.mailbox.Close()
        if hasattr(source, "_stop"):
            source._stop = self.stop_event
        self.thread = None
        self.error = None
        self._closed = False

    def _RunCapture(self, hwnd):
        SetCurrentThreadName("capture")
        try:
            self.source.Start(hwnd, self.mailbox.PublishFrame, lambda width, height: None)
        except Exception as exc:
            self.error = exc
            self.session.ReportFatal(exc, "capture_error")
        finally:
            try:
                self.source.Close()
            except Exception as exc:
                self.error = exc
                self.session.ReportFatal(exc, "capture_error")
            remaining = (0.4 if self.session.shutdown_deadline is None else
                         max(0, self.session.shutdown_deadline - time.monotonic()))
            self.mailbox.CloseAndReleaseOwnedSlots(timeout=remaining)
            self.session.Stop("source_closed")

    def MainLoop(self):
        fm = self.session.frame_manager
        active_slot = None
        try:
            while not self.stop_event.is_set():
                wait_timeout = self._fps_interval
                if self._live_fps and self.session.state == "running":
                    wait_timeout = max(0.001, min(self._fps_interval,
                        self._fps_interval - (self._perf_counter() - fm.prev_log_time)))
                active_slot = self.mailbox.CompleteAndPop(active_slot, timeout=wait_timeout)
                if active_slot is None:
                    if self.mailbox.closed or self.stop_event.is_set():
                        return
                    if not self.session.RunIfRunning(self._OnIdle):
                        self._ResetStall(self._perf_counter())
                    continue
                processed = self.session.OnPacketArrived(active_slot, on_completed=self._OnPacketCompletedLocked)
                if not processed:
                    self._ResetStall(self._perf_counter())
        finally:
            if active_slot is not None:
                self.mailbox.Complete(active_slot)

    def _ResetStall(self, now):
        self._last_arrival_time = now
        self._stall_warned = False
        self._seen_state_version = self.session.state_version

    def _OnPacketCompletedLocked(self, is_running):
        now = self._perf_counter()
        if is_running:
            self._OnPacketArrived(now)
        else:
            self._ResetStall(now)

    def _OnPacketArrived(self, now):
        if self._seen_state_version != self.session.state_version:
            self._ResetStall(now)
        if self._live_fps:
            self.session.frame_manager.EmitFpsIfDue()
        if self._stall_warned:
            (self.ctx.LogInfo if self.ctx is not None else LogInfo)(
                info="Capture stream resumed", idle_seconds=now - self._last_arrival_time)
        self._ResetStall(now)

    def _OnIdle(self):
        now = self._perf_counter()
        if self._seen_state_version != self.session.state_version:
            self._ResetStall(now)
        if self._live_fps:
            self.session.frame_manager.EmitFpsIfDue()
        idle_seconds = now - self._last_arrival_time
        if not self._stall_warned and idle_seconds >= max(5.0, self._fps_interval):
            (self.ctx.LogWarning if self.ctx is not None else LogWarning)(
                info="Capture stream idle: no frames received", idle_seconds=idle_seconds)
            self._stall_warned = True

    def _OnLiveFpsWindow(self, elapsed, processed_frames, published, dropped):
        self._sum_elapsed += elapsed
        self._sum_processed += processed_frames
        self._sum_published += published
        self._sum_dropped += dropped
        if self._sum_elapsed >= self._log_interval:
            (self.ctx.LogInfo if self.ctx is not None else LogInfo)(
                info="PipelineFps", logic_fps=round(self._sum_processed / self._sum_elapsed, 2),
                capture_fps=round(self._sum_published / self._sum_elapsed, 2), dropped=self._sum_dropped)
            self._sum_elapsed = 0.0
            self._sum_processed = self._sum_published = self._sum_dropped = 0

    def Run(self, hwnd=0):
        self.thread = threading.Thread(target=self._RunCapture, args=(hwnd,), name="capture", daemon=True)
        with ScopedThreadName("logic"):
            try:
                self.thread.start()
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
            self.pacer.Close()
            # A timed-out worker retains ownership of its native handles.
            with self.session.lock:
                self.session.capture_pending = False
                self.session._CompleteStop()

    def _CloseCapture(self):
        self.session.Stop("closed")
        if self.thread is None or self.thread.ident is None:
            try:
                self.source.Close()
            except Exception as exc:
                self.error = exc
                self.session.ReportFatal(exc, "capture_error")
        else:
            remaining = max(0, self.session.shutdown_deadline - time.monotonic())
            self.thread.join(max(0, remaining - 0.3))
            if self.thread.is_alive():
                can_abandon = (
                    not getattr(self.source, "external_stop_supported", True)
                    and self.session.stop_reason in {"command", "closed"}
                    and not self.session.frame_active
                )
                if not can_abandon:
                    self.error = TimeoutError("Capture worker shutdown timed out")
                    self.session.ReportFatal(self.error, "capture_error")
