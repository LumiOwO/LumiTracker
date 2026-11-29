import time
import threading
import logging

import win32gui
import win32ui
import win32con

import numpy as np

from ..config import cfg, override, LogWarning
from .base import CaptureBase
from ..pacer import FramePacer
from ..clock import FrameTimings


class BitBlt(CaptureBase):
    SUCCESS   = 0
    FAILED    = 1
    MINIMIZED = 2

    def __init__(self, ctx=None):
        super().__init__(ctx=ctx, timer_lease=False)

        self.hdc     = None
        self.memdc   = None
        self.bitmap  = None
        self.width   = 0
        self.height  = 0
        self._owner = None
        self.timings = FrameTimings(ctx, "BitBlt")

    def Close(self):
        if self._owner is not None and self._owner is not threading.current_thread() and self._owner.is_alive():
            self.RequestStop()
            return
        super().Close()

    def LogWarning(self, **kwargs):
        (self.ctx.LogWarning if self.ctx is not None else LogWarning)(**kwargs)

    @override
    def OnStart(self, hwnd):
        self._owner = threading.current_thread()
        # Get window device context
        self.hdc   = win32gui.GetWindowDC(hwnd)
        self.memdc = win32gui.CreateCompatibleDC(self.hdc)

    @override
    def OnClosed(self):
        # Clean up
        self.DestroyBitmap()
        
        try:
            if self.memdc is not None:
                win32gui.DeleteDC(self.memdc)
        except win32ui.error as e:
            self.LogWarning(info=f"Error deleting memdc, maybe the reason is the closed hwnd")
    
        try:
            if self.hdc is not None:
                win32gui.ReleaseDC(self.hwnd, self.hdc)
        except win32ui.error as e:
            self.LogWarning(info=f"Error releasing hdc, maybe the reason is the closed hwnd")

    @override
    def MainLoop(self):
        with FramePacer(1.0 / self.frame_interval) as pacer:
            while not self._stop.is_set():
                start_time = time.perf_counter()
                self.BeforeFrameArrived()
                frame_buffer, status = self.CaptureWindow()
                captured = time.perf_counter()
                self.timings.Add("capture", captured - start_time)
                if status == BitBlt.SUCCESS:
                    self.OnFrameArrived(frame_buffer)
                    self.timings.Add("handoff", time.perf_counter() - captured)
                elif status == BitBlt.FAILED:
                    break
                elif status != BitBlt.MINIMIZED:
                    raise NotImplementedError()
                before_wait = time.perf_counter()
                elapsed = before_wait - start_time
                self.timings.Add("pacing_requested", max(0, self.frame_interval - elapsed))
                pacer.WaitRemaining(elapsed, self._stop)
                self.timings.Add("pacing_actual", time.perf_counter() - before_wait)
                self.timings.Report(size=[self.width, self.height])
    
    @override
    def OnResize(self, width, height):
        client_width, client_height = width, height
        self.DestroyBitmap()
        self.CreateBitmap(client_width, client_height)
        super().OnResize(client_width, client_height)
    
    def CreateBitmap(self, width, height):
        hbitmap = win32gui.CreateCompatibleBitmap(self.hdc, width, height)
        self.bitmap = win32ui.CreateBitmapFromHandle(hbitmap)
        oldbmp = win32gui.SelectObject(self.memdc, hbitmap)

        self.width  = width
        self.height = height

    def DestroyBitmap(self):
        if self.bitmap is None:
            return
        win32gui.DeleteObject(self.bitmap.GetHandle())
        self.bitmap = None

    def CaptureWindow(self):
        try:
            (client_left, client_top, client_right, client_bot), offset = self.GetClientRect()
            client_width  = client_right - client_left
            client_height = client_bot   - client_top
            if client_width == 0 or client_height == 0:
                return (None, BitBlt.MINIMIZED)

            if client_width != self.width or client_height != self.height:
                self.OnResize(client_width, client_height)

            # BitBlt to capture the window frame
            win32gui.BitBlt(self.memdc, 0, 0, client_width, client_height, self.hdc, offset[0], offset[1], win32con.SRCCOPY)

            # Get the bitmap data
            bitmap_bits = self.bitmap.GetBitmapBits(True)
            frame_buffer = np.frombuffer(bitmap_bits, dtype=np.uint8)
            frame_buffer = frame_buffer.reshape((client_height, client_width, 4))

            return (frame_buffer, BitBlt.SUCCESS)
        except win32gui.error:
            return (None, BitBlt.FAILED)
