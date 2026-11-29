"""Balanced Windows timer leases and interruptible frame pacing."""

import ctypes
import threading

kernel32 = ctypes.WinDLL('kernel32')
kernel32.Sleep.argtypes = [ctypes.c_ulong]
kernel32.Sleep.restype = None

winmm = ctypes.WinDLL('winmm')
winmm.timeBeginPeriod.argtypes = [ctypes.c_uint]
winmm.timeBeginPeriod.restype = ctypes.c_uint
winmm.timeEndPeriod.argtypes = [ctypes.c_uint]
winmm.timeEndPeriod.restype = ctypes.c_uint


class FramePacer:
    def __init__(self, frame_limit):
        self.frame_interval = 1.0 / frame_limit
        self._lock = threading.Lock()
        self._active = False
        self._active = winmm.timeBeginPeriod(1) == 0

    def WaitRemaining(self, elapsed_time, stop_event=None):
        remaining = self.frame_interval - elapsed_time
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
