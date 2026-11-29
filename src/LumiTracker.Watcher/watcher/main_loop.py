"""Capture ownership and frame-driven recognition on separate threads."""

import threading
import time

from .mailbox import FrameMailbox
from .clock import FrameTimings


class CapturePipeline:
    def __init__(self, source, session):
        self.source, self.session = source, session
        self.mailbox = FrameMailbox()
        session.mailbox = self.mailbox
        self.stop_event = session.stop_event
        self.timings = FrameTimings(getattr(session.frame_manager, "ctx", None), "recognition")
        session.capture_pending = True
        if self.stop_event.is_set():
            self.mailbox.Close()
        if hasattr(source, "_stop"):
            source._stop = self.stop_event
        self.thread = None
        self.error = None
        self._closed = False

    def _RunCapture(self, hwnd):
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
        while True:
            packet = self.mailbox.Pop()
            if packet is None:
                return
            started = time.perf_counter()
            self.timings.Add("delivery_wait", started - packet.published_at)
            try:
                accepted = self.session.OnPacketArrived(packet)
                self.timings.Count("accepted" if accepted else "skipped")
                if accepted:
                    self.timings.Add("recognition", time.perf_counter() - started)
            finally:
                # The native callback may return only after all pixel reads finish.
                self.mailbox.Complete(packet)
            self.timings.Report(size=[packet.width, packet.height])

    def Run(self, hwnd=0):
        self.thread = threading.Thread(target=self._RunCapture, args=(hwnd,), name="backend-capture", daemon=True)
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
        # A timed-out worker retains ownership of its native handles.
        with self.session.lock:
            self.session.capture_pending = False
            self.session._CompleteStop()
