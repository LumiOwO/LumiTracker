"""Single-frame rendezvous; the producer retains ownership until completion."""

import threading
import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class FramePacket:
    frame: Any
    width: int
    height: int
    generation: int
    published_at: float


class FrameMailbox:
    def __init__(self):
        self._condition = threading.Condition()
        self._packet = None
        self._taken = False
        self._generation = 0
        self._closed = False

    def PublishFrame(self, frame, width=None, height=None):
        if getattr(frame, "ndim", 0) < 2:
            raise ValueError("Frame must have two dimensions")
        actual_height, actual_width = frame.shape[:2]
        width = actual_width if width is None else width
        height = actual_height if height is None else height
        if (width, height) != (actual_width, actual_height):
            raise ValueError("Frame geometry does not match pixels")
        with self._condition:
            if self._closed:
                return False
            if self._packet is not None:
                raise RuntimeError("Only one capture callback may publish at a time")
            self._generation += 1
            packet = FramePacket(frame, width, height, self._generation, time.perf_counter())
            self._packet = packet
            self._taken = False
            self._condition.notify_all()
            # Stop may cancel a pending frame, but never invalidate an active reader.
            self._condition.wait_for(lambda: self._packet is not packet)
            return not self._closed

    def Pop(self, timeout=None):
        """Return None only on close; an expired wait raises TimeoutError."""
        with self._condition:
            ready = self._condition.wait_for(
                lambda: self._closed or (self._packet is not None and not self._taken), timeout)
            if self._closed:
                return None
            if not ready:
                raise TimeoutError("No frame arrived before the mailbox deadline")
            self._taken = True
            return self._packet

    def Complete(self, packet):
        with self._condition:
            if self._packet is not packet or not self._taken:
                raise RuntimeError("Frame completion does not match the active reader")
            self._packet = None
            self._taken = False
            self._condition.notify_all()

    def Close(self):
        with self._condition:
            self._closed = True
            if not self._taken:
                self._packet = None
            self._condition.notify_all()

    @property
    def generation(self):
        with self._condition:
            return self._generation

    @property
    def closed(self):
        with self._condition:
            return self._closed
