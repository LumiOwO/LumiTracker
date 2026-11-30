"""Capture ownership and frame-driven recognition on separate threads."""

import threading
import time

from .mailbox import FrameMailbox
from .clock import FrameTimings
from .config import cfg
from .pacer import FramePacer


class CapturePipeline:
    MAINTENANCE_INTERVAL = 0.1

    def __init__(self, source, session):
        self.source, self.session = source, session
        self.mailbox = FrameMailbox()
        session.mailbox = self.mailbox
        self.stop_event = session.stop_event
        ctx = getattr(session.frame_manager, "ctx", None)
        self.frame_limit = (ctx.cfg if ctx is not None else cfg).frame_limit
        self.timings = FrameTimings(ctx, "recognition")
        self._last_admission = time.perf_counter()
        self._last_size = [0, 0]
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
        next_frame = time.perf_counter()
        next_maintenance = next_frame + self.MAINTENANCE_INTERVAL
        with FramePacer(self.frame_limit) as pacer:
            while not self.stop_event.is_set():
                now = time.perf_counter()
                if now >= next_maintenance:
                    self.Maintain(now)
                    next_maintenance = now + self.MAINTENANCE_INTERVAL
                if now < next_frame:
                    deadline = min(next_frame, next_maintenance)
                    self.timings.Add("pacing_requested", max(0, deadline - now))
                    pacer.WaitUntil(deadline, self.stop_event)
                    self.timings.Add("pacing_actual", time.perf_counter() - now)
                    continue
                try:
                    packet = self.mailbox.Pop(timeout=max(0, next_maintenance - now))
                except TimeoutError:
                    continue
                if packet is None:
                    return
                started = time.perf_counter()
                self._last_admission = started
                self._last_size = [packet.width, packet.height]
                self.timings.Add("delivery_wait", started - packet.published_at)
                try:
                    accepted = self.session.OnPacketArrived(packet)
                    self.timings.Count("accepted" if accepted else "skipped")
                    if accepted:
                        self.timings.Add("recognition", time.perf_counter() - started)
                finally:
                    # Complete only after the last pixel read; pending frames remain cancellable.
                    self.mailbox.Complete(packet)
                # Pace skipped/paused deliveries too; never run catch-up ticks after slow CV.
                next_frame = started + pacer.frame_interval

    def Maintain(self, now):
        # Diagnostics are independent of frame arrivals; detector ticks and LogFps are not.
        self.timings.Report(size=self._last_size,
                            since_last_admission_ms=round(max(0, now - self._last_admission) * 1000, 3))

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
