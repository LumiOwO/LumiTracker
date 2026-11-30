import win32gui
import win32api
import ctypes
import time
import threading
from abc import ABC, abstractmethod

import numpy as np

from ..config import cfg, LogDebug, LogInfo
from ..mailbox import FrameSlot
from ..pacer import winmm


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
        self._mailbox = None
        self._pacer = None

    def AllocateSlot(self, shape, dtype):
        return FrameSlot(np.empty(shape, dtype=dtype))

    def ReleaseSlot(self, slot):
        pass

    def BindPipeline(self, mailbox, pacer):
        self._mailbox = mailbox
        self._pacer = pacer

    def PaceFrame(self, started):
        next_frame = started + self.frame_interval
        if self._pacer is not None:
            self._pacer.WaitUntil(next_frame, self._stop)
            return
        remaining = next_frame - time.perf_counter()
        if remaining > 0:
            self._stop.wait(remaining)

    def _PublishFrameCopy(self, frame_buffer):
        if self._stop.is_set():
            return False
        if self._mailbox is not None:
            return self._mailbox.PublishFrame(frame_buffer)
        return self.OnFrameArrived(frame_buffer)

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
            if self._mailbox is not None:
                remaining = (0.4 if self.shutdown_deadline is None else
                             max(0.0, self.shutdown_deadline - time.monotonic()))
                self._mailbox.CloseAndReleaseOwnedSlots(timeout=remaining)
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
        return scale
