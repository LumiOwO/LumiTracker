"""Compose capture, recognition, command handling and outbound delivery."""

import ctypes
import sys
import time
import uuid

from .protocol.schema import InitConfig, ProtocolError
from .protocol.mailer import ProtocolWriter


class WindowWatcher:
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
        from .config import LoadConfig, SetLogListener, ResetLogListener
        from .context import RuntimeContext
        from .engine.frame_manager import FrameManager
        from .protocol.session import SessionController
        from .main_loop import CapturePipeline
        from .capture.synthetic import SyntheticFrameSource

        owns_writer = writer is None
        writer = ProtocolWriter(params.session_id, async_writer=True,
                                defer_diagnostics_until_ready=True) if owns_writer else writer
        ctx = None
        drained = True
        SetLogListener(writer.Receive, suppress_logging=True)
        try:
            ctx = RuntimeContext(cfg=LoadConfig(user_config_path=params.user_config_path,
                                 overrides={"LOG_INTERVAL": params.log_interval}), event_sink=writer)
            if params.capture_type != "Synthetic":
                try:
                    ctypes.windll.shcore.SetProcessDpiAwareness(2)
                except Exception as exc:
                    ctx.LogError(info="Error setting DPI awareness: " + str(exc))
            ctx.db.Load()
            manager = FrameManager(params.client_type, params.log_dir, bool(params.test_on_resize), ctx=ctx)
            if capture is None:
                if params.capture_type == "BitBlt":
                    from .capture.bit_blt import BitBlt
                    capture = BitBlt(ctx=ctx)
                elif params.capture_type == "WindowsCapture":
                    from .capture.windows_capture import WindowsCapture
                    capture = WindowsCapture(params.can_hide_border, ctx=ctx)
                else:
                    capture = SyntheticFrameSource(ctx=ctx)
            self.capture = capture
            self.session = SessionController(manager, writer, params.session_mode, capture)
            if not isinstance(capture, SyntheticFrameSource) and params.session_mode != "replay":
                self.pipeline = CapturePipeline(capture, self.session)
            self.session.Start(params.port)
            ctx.LogDebug(info="LiveCaptureStart", source=type(capture).__name__,
                         frame_limit=ctx.cfg.frame_limit, session_mode=params.session_mode)
            if self.pipeline is None:
                capture.Start(params.hwnd, self.session.OnFrameArrived, self.session.Resize)
                self.session.Stop("source_closed")
            else:
                self.pipeline.Run(params.hwnd)
        except Exception as exc:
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
                        worker_alive = (self.pipeline is not None and self.pipeline.thread is not None
                                        and self.pipeline.thread.is_alive())
                        # A timed-out worker retains its database until process termination.
                        if ctx is not None and not worker_alive:
                            ctx.db.Close()
                    finally:
                        ResetLogListener()
                        if owns_writer:
                            drained = writer.Close(timeout=self.Remaining())
        return drained and not self.fatal_reported

    def Start(self, hwnd, capture, port, client_type, log_dir, test_on_resize):
        params = InitConfig(hwnd, client_type, type(capture).__name__, port=port,
                            log_dir=log_dir, test_on_resize=int(test_on_resize))
        return self.Run(params, capture=capture)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    writer = None
    watcher = WindowWatcher()
    result = 0
    try:
        if len(argv) != 1:
            raise ValueError("Expected the init.json path")
        params = InitConfig.Load(argv[0])
        writer = ProtocolWriter(params.session_id, async_writer=True, defer_diagnostics_until_ready=True)
        if not watcher.Run(params, writer=writer):
            result = 1
    except Exception as exc:
        result = 1
        writer = ProtocolWriter(str(uuid.uuid4()), async_writer=True) if writer is None else writer
        if not watcher.fatal_reported:
            error = exc if isinstance(exc, ProtocolError) else ProtocolError("INTERNAL_ERROR", str(exc))
            try:
                writer.Write("lifecycle", {"event": "error", "fatal": True, "last_frame": watcher.last_frame},
                             error=error.ToDict())
            except ProtocolError:
                pass
    finally:
        if writer is not None:
            timeout = 1.2 if watcher.shutdown_deadline is None else watcher.Remaining()
            if not writer.Close(timeout=timeout):
                result = 1
    return result


if __name__ == "__main__":
    sys.exit(main())
