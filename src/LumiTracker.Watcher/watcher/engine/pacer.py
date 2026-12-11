"""Balanced Windows timer leases and interruptible frame pacing."""

import ctypes
import threading
import time
from abc import ABC, abstractmethod

kernel32 = ctypes.WinDLL('kernel32')
kernel32.Sleep.argtypes = [ctypes.c_ulong]
kernel32.Sleep.restype = None

winmm = ctypes.WinDLL('winmm')
winmm.timeBeginPeriod.argtypes = [ctypes.c_uint]
winmm.timeBeginPeriod.restype = ctypes.c_uint
winmm.timeEndPeriod.argtypes = [ctypes.c_uint]
winmm.timeEndPeriod.restype = ctypes.c_uint


class IPacer(ABC):
    frame_interval: float

    @abstractmethod
    def Pace(self, stop_event=None):
        raise NotImplementedError()

    @abstractmethod
    def Reset(self, anchor_now=False):
        raise NotImplementedError()

    @abstractmethod
    def Close(self):
        raise NotImplementedError()


class FramePacer(IPacer):
    def __init__(self, frame_limit):
        self.frame_interval = 1.0 / frame_limit
        self._next_frame = 0.0
        self._lock = threading.Lock()
        self._active = False
        self._active = winmm.timeBeginPeriod(1) == 0

    def Reset(self, anchor_now=False):
        self._next_frame = time.perf_counter() + self.frame_interval if anchor_now else 0.0

    def Pace(self, stop_event=None):
        now = time.perf_counter()
        if self._next_frame == 0.0:
            self._next_frame = now + self.frame_interval
            return
        jitter_limit = min(0.005, self.frame_interval * 0.25)
        if now < self._next_frame:
            self.WaitUntil(self._next_frame, stop_event)
            after = time.perf_counter()
            if after - self._next_frame > jitter_limit:
                self._next_frame = after + self.frame_interval
            else:
                self._next_frame += self.frame_interval
            return
        if now - self._next_frame > jitter_limit:
            self._next_frame = now + self.frame_interval
        else:
            self._next_frame += self.frame_interval

    def WaitUntil(self, deadline, stop_event=None):
        remaining = deadline - time.perf_counter()
        if remaining > 0:
            if stop_event is None:
                kernel32.Sleep(int(remaining * 1000))
            else:
                stop_event.wait(remaining)

    def Close(self):
        with self._lock:
            if self._active:
                self._active = False
                winmm.timeEndPeriod(1)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.Close()

    def __del__(self):
        if hasattr(self, "_lock"):
            try:
                self.Close()
            except Exception:
                pass


class NoOpPacer(IPacer):
    frame_interval = 0.0

    def Pace(self, stop_event=None):
        pass

    def WaitUntil(self, deadline, stop_event=None):
        pass

    def Reset(self, anchor_now=False):
        pass

    def Close(self):
        pass
