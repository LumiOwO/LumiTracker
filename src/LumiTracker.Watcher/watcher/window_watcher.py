"""Compose the runtime engine, command session and synchronous frame source."""

import ctypes
import sys
import uuid

from .protocol.schema import InitConfig, ProtocolError
from .protocol.transport import ProtocolWriter


class WindowWatcher:
    def __init__(self):
        self.capture = None
        self.session = None

    def Run(self, params, capture=None, writer=None):
        from .config import LoadConfig, SetLogListener, ResetLogListener
        from .context import RuntimeContext
        from .frame_manager import FrameManager
        from .protocol.session import SessionController

        writer = ProtocolWriter(params.session_id) if writer is None else writer
        ctx = RuntimeContext(cfg=LoadConfig(user_config_path=params.user_config_path), event_sink=writer)
        SetLogListener(writer.Receive, suppress_logging=True)
        try:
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
                    from .capture.synthetic import SyntheticFrameSource
                    capture = SyntheticFrameSource(ctx=ctx)
            self.capture = capture
            self.session = SessionController(manager, writer, params.session_mode, capture)
            self.session.Start(params.port)
            capture.Start(params.hwnd, self.session.OnFrameArrived, self.session.Resize)
        finally:
            try:
                if self.capture is not None:
                    self.capture.Close()
            finally:
                try:
                    if self.session is not None:
                        self.session.Close()
                finally:
                    ctx.db.Close()
                    ResetLogListener()

    def Start(self, hwnd, capture, port, client_type, log_dir, test_on_resize):
        params = InitConfig(hwnd, client_type, type(capture).__name__, port=port,
                            log_dir=log_dir, test_on_resize=int(test_on_resize))
        return self.Run(params, capture=capture)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    writer = None
    try:
        if len(argv) != 1:
            raise ValueError("Expected the init.json path")
        params = InitConfig.Load(argv[0])
        writer = ProtocolWriter(params.session_id)
        WindowWatcher().Run(params, writer=writer)
        return 0
    except Exception as exc:
        writer = ProtocolWriter(str(uuid.uuid4())) if writer is None else writer
        error = exc if isinstance(exc, ProtocolError) else ProtocolError("INTERNAL_ERROR", str(exc))
        writer.Write("lifecycle", {"event": "error", "fatal": True, "last_frame": 0}, error=error.ToDict())
        return 1


if __name__ == "__main__":
    sys.exit(main())
