"""Atomic latest-frame delivery for live capture."""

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


class FrameMailbox:
    def __init__(self):
        self._condition = threading.Condition()
        self._slot = None
        self._generation = 0
        self._dropped_frames = 0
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
            self._generation += 1
            if self._slot is not None:
                self._dropped_frames += 1
            self._slot = FramePacket(frame, width, height, self._generation)
            self._condition.notify_all()
            return True

    def Pop(self, min_generation=0, stop_event=None, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            while not self._closed and not (stop_event is not None and stop_event.is_set()):
                if self._slot is not None:
                    packet, self._slot = self._slot, None
                    if packet.generation > min_generation:
                        return packet
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return None
                # Pipeline cancellation also calls Wake; polling supports standalone Events.
                if stop_event is not None:
                    remaining = 0.05 if remaining is None else min(0.05, remaining)
                self._condition.wait(remaining)
            return None

    def Close(self):
        with self._condition:
            self._closed = True
            self._slot = None
            self._condition.notify_all()

    def Wake(self):
        with self._condition:
            self._condition.notify_all()

    @property
    def generation(self):
        with self._condition:
            return self._generation

    @property
    def dropped_frames(self):
        with self._condition:
            return self._dropped_frames

    @property
    def closed(self):
        with self._condition:
            return self._closed
