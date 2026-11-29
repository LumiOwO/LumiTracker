import win32gui
import win32api
import ctypes
from abc import ABC, abstractmethod

from ..config import cfg, LogDebug, LogInfo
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


class IFrameSource(ABC):
    @abstractmethod
    def Start(self, hwnd=0, on_frame=None, on_resize=None):
        raise NotImplementedError()

    @abstractmethod
    def RequestStop(self):
        raise NotImplementedError()

    @abstractmethod
    def Close(self):
        raise NotImplementedError()


class CaptureBase(IFrameSource):
    def __init__(self, ctx=None, timer_lease=True):
        self.ctx = ctx
        self.hwnd = 0
        self.frame_interval = 1.0 / (ctx.cfg if ctx is not None else cfg).frame_limit
        self.on_frame = None
        self.on_resize = None
        self._stop = threading.Event()
        self._close_lock = threading.Lock()
        self._closed = False
        self._timer_period_active = False
        if timer_lease:
            self._timer_period_active = winmm.timeBeginPeriod(1) == 0
        self.shutdown_deadline = None

    def Start(self, hwnd=0, on_frame=None, on_resize=None):
        if self._closed:
            raise RuntimeError("Frame source is closed")
        self.hwnd = hwnd
        self.on_frame = on_frame
        self.on_resize = on_resize
        try:
            if not self._stop.is_set():
                self.OnStart(hwnd)
                self.MainLoop()
        finally:
            self.Close()

    def RequestStop(self):
        self._stop.set()

    def Close(self):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        try:
            self.RequestStop()
            self.OnClosed()
        finally:
            self._EndTimerPeriod()

    def _EndTimerPeriod(self):
        with self._close_lock:
            if self._timer_period_active:
                self._timer_period_active = False
                winmm.timeEndPeriod(1)

    def __del__(self):
        if hasattr(self, "_close_lock"):
            try:
                self._EndTimerPeriod()
            except Exception:
                pass

    @abstractmethod
    def OnStart(self, hwnd):
        raise NotImplementedError()

    @abstractmethod
    def OnClosed(self):
        raise NotImplementedError()

    @abstractmethod
    def MainLoop(self):
        raise NotImplementedError()

    def OnResize(self, width, height):
        if self.on_resize is not None:
            self.on_resize(width, height)

    def BeforeFrameArrived(self):
        pass

    def OnFrameArrived(self, frame_buffer):
        if not self._stop.is_set() and self.on_frame is not None:
            return self.on_frame(frame_buffer)
        return False

    def WaitForFrameRateLimit(self, elapsed_time):
        # use Windows native api to get accurate sleep interval
        # should call winmm.timeBeginPeriod() to set timer resolution
        dt = self.frame_interval - elapsed_time
        if dt > 0:
            kernel32.Sleep(int(dt * 1000))

    def GetClientRect(self):
        # Get window rect
        window_left, window_top, window_right, window_bot = win32gui.GetWindowRect(self.hwnd)

        # Get client rect
        client_rect = win32gui.GetClientRect(self.hwnd)
        client_left, client_top, client_right, client_bot = client_rect

        # Compute client rect offset
        client_left, client_top = win32gui.ClientToScreen(self.hwnd, (client_left, client_top))
        offset = (client_left - window_left, client_top - window_top)

        return client_rect, offset

    def GetMonitorScale(self):
        MONITOR_DEFAULTTONEAREST = 0x00000002
        MDT_EFFECTIVE_DPI = 0

        hMonitor = win32api.MonitorFromWindow(self.hwnd, MONITOR_DEFAULTTONEAREST)
        monitorInfo = win32api.GetMonitorInfo(hMonitor)
        physicalHeight = monitorInfo['Monitor'][3] - monitorInfo['Monitor'][1]

        dpiX = ctypes.c_uint()
        dpiY = ctypes.c_uint()
        ctypes.windll.shcore.GetDpiForMonitor(
            hMonitor.handle,
            MDT_EFFECTIVE_DPI,
            ctypes.byref(dpiX),
            ctypes.byref(dpiY)
        )
        logicalHeight = float(physicalHeight) * 96 / dpiY.value

        # Calculate scale factor
        scale = float(physicalHeight) / logicalHeight
        # LogDebug(f"{physicalHeight=}, {logicalHeight=}, {scale=}, {hMonitor.handle=}")
        return scale
