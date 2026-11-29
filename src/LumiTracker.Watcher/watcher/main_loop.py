"""Live producer ownership and permit-aware recognition consumption."""

import threading
import time

from .pacer import FramePacer
from .mailbox import FrameMailbox


class CapturePipeline:
    def __init__(self, source, session, ctx, mailbox=None):
        self.source, self.session, self.ctx = source, session, ctx
        self.mailbox = FrameMailbox() if mailbox is None else mailbox
        self.stop_event = session.stop_event
        session.mailbox = self.mailbox
        session.capture_pending = True
        if hasattr(source, "_stop"):
            source._stop = self.stop_event
        self.thread = None
        self.error = None
        self._closed = False

    def _Produce(self, hwnd):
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
            self.session.Stop("source_closed")

    def MainLoop(self):
        with FramePacer(self.ctx.cfg.frame_limit) as pacer:
            while not self.stop_event.is_set():
                allowed, min_generation = self.session.WaitConsumePermit(self.stop_event)
                if not allowed:
                    break
                packet = self.mailbox.Pop(min_generation, self.stop_event)
                if packet is None:
                    break
                tick_start = self.ctx.clock.PerfCounter()
                if self.session.OnPacketArrived(packet):
                    pacer.WaitRemaining(self.ctx.clock.PerfCounter() - tick_start, self.stop_event)

    def Run(self, hwnd=0):
        self.thread = threading.Thread(target=self._Produce, args=(hwnd,), name="backend-capture", daemon=True)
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
        self.session.Stop("closed")
        if self.thread is None or self.thread.ident is None:
            try:
                self.source.Close()
            except Exception as exc:
                self.error = exc
                self.session.ReportFatal(exc, "capture_error")
        else:
            remaining = max(0, self.session.shutdown_deadline - time.monotonic())
            self.thread.join(min(0.4, remaining))
            if self.thread.is_alive():
                self.error = TimeoutError("Capture producer shutdown timed out")
                self.session.ReportFatal(self.error, "capture_error")
        # A timed-out producer retains ownership of its native handles.
        with self.session.lock:
            self.session.capture_pending = False
            self.session._CompleteStop()
