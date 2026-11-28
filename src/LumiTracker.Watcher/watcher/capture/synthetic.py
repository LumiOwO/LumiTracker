"""Synchronous finite replay or manually fed live frames for integration tests."""

import threading

from .base import CaptureBase


class SyntheticFrameSource(CaptureBase):
    def __init__(self, frames=None, ctx=None):
        super().__init__(ctx=ctx)
        self.frames = None if frames is None else iter(frames)
        self._condition = threading.Condition()
        self._paused = False
        self._steps = 0
        self._size = None
        self._push_lock = threading.Lock()
        self.started = threading.Event()

    def OnStart(self, hwnd):
        self.started.set()

    def OnClosed(self):
        if self.frames is not None and hasattr(self.frames, "close"):
            self.frames.close()

    def Pause(self):
        with self._condition:
            self._paused = True
            self._steps = 0

    def Resume(self):
        with self._condition:
            self._paused = False
            self._steps = 0
            self._condition.notify_all()

    def Step(self, count=1):
        if type(count) is not int or count <= 0:
            raise ValueError("Step count must be a positive integer")
        with self._condition:
            if not self._paused:
                raise ValueError("Step requires a paused source")
            self._steps += count
            self._condition.notify_all()

    def RequestStop(self):
        super().RequestStop()
        with self._condition:
            self._condition.notify_all()

    def Push(self, frame):
        with self._push_lock:
            if self._stop.is_set():
                return False
            height, width = frame.shape[:2]
            if self._size != (width, height):
                self.OnResize(width, height)
                self._size = (width, height)
            return self.OnFrameArrived(frame)

    def MainLoop(self):
        if self.frames is None:
            self._stop.wait()
            return
        pending = None
        while not self._stop.is_set():
            with self._condition:
                self._condition.wait_for(lambda: self._stop.is_set() or not self._paused or self._steps > 0)
                if self._stop.is_set():
                    return
                if self._paused:
                    self._steps -= 1
            if pending is None:
                try:
                    pending = next(self.frames)
                except StopIteration:
                    return
            # A concurrent pause retains the frame for the next replay permit.
            if self.Push(pending) is not False:
                pending = None
