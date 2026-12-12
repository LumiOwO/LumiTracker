import ctypes
import time
import threading
from abc import ABC, abstractmethod

import numpy as np

from watcher.config import cfg, LogDebug, LogInfo
from watcher.engine.mailbox import FrameSlot
from watcher.engine.pacer import winmm
from . import win32_gdi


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
        self._next_frame = 0.0

    def AllocateSlot(self, shape, dtype):
        return FrameSlot(np.empty(shape, dtype=dtype))

    def ReleaseSlot(self, slot):
        pass

    def BindPipeline(self, mailbox, pacer):
        self._mailbox = mailbox
        self._pacer = pacer

    def Pace(self):
        if self._pacer is not None:
            self._pacer.Pace(self._stop)
            return
        now = time.perf_counter()
        if self._next_frame == 0.0:
            self._next_frame = now + self.frame_interval
            return
        jitter_limit = min(0.005, self.frame_interval * 0.25)
        if now < self._next_frame:
            self._stop.wait(self._next_frame - now)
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

    def ResetPacer(self, anchor_now=False):
        if self._pacer is not None:
            self._pacer.Reset(anchor_now)
        else:
            self._next_frame = time.perf_counter() + self.frame_interval if anchor_now else 0.0

    def _PublishFrameCopy(self, frame_buffer, timestamp=None):
        if self._stop.is_set():
            return False
        if self._mailbox is not None:
            return self._mailbox.PublishFrame(frame_buffer, timestamp=timestamp)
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
            if self._mailbox is None:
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
        window_left, window_top, window_right, window_bot = win32_gdi.GetWindowRect(self.hwnd)

        # Get client rect
        client_rect = win32_gdi.GetClientRect(self.hwnd)
        client_left, client_top, client_right, client_bot = client_rect

        # Compute client rect offset
        client_left, client_top = win32_gdi.ClientToScreen(self.hwnd, (client_left, client_top))
        offset = (client_left - window_left, client_top - window_top)

        return client_rect, offset

    def GetMonitorScale(self):
        MDT_EFFECTIVE_DPI = 0

        hMonitor = win32_gdi.MonitorFromWindow(self.hwnd, win32_gdi.MONITOR_DEFAULTTONEAREST)
        monitorInfo = win32_gdi.GetMonitorInfo(hMonitor)
        physicalHeight = monitorInfo['Monitor'][3] - monitorInfo['Monitor'][1]

        dpiX = ctypes.c_uint()
        dpiY = ctypes.c_uint()
        ctypes.windll.shcore.GetDpiForMonitor(
            ctypes.c_void_p(hMonitor),
            MDT_EFFECTIVE_DPI,
            ctypes.byref(dpiX),
            ctypes.byref(dpiY)
        )
        logicalHeight = float(physicalHeight) * 96 / dpiY.value

        # Calculate scale factor
        scale = float(physicalHeight) / logicalHeight
        return scale


class PullCaptureBase(CaptureBase):
    OK = 0
    FAILED = 1
    SKIP = 2
    EOF = 3

    def MainLoop(self):
        self.ResetPacer(anchor_now=True)
        while not self._stop.is_set():
            self.BeforeFrameArrived()
            status = self.CaptureOneFrame()
            if status in (self.FAILED, self.EOF):
                break
            if status not in (self.OK, self.SKIP):
                raise NotImplementedError()
            self.Pace()

    @abstractmethod
    def CaptureOneFrame(self):
        raise NotImplementedError()


class PushCaptureBase(CaptureBase):
    def _DeliverFrameCopy(self, frame_buffer, timestamp=None):
        published = self._PublishFrameCopy(frame_buffer, timestamp=timestamp)
        self.Pace()
        return published

    def _DeliverRejectedFrame(self):
        self.Pace()
