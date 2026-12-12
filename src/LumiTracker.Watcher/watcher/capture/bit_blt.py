import ctypes
import threading

import numpy as np

from watcher.config import override, LogWarning
from watcher.engine.mailbox import FrameSlot
from . import win32_gdi
from .base import PullCaptureBase
from .win32_gdi import BitmapInfo, BitmapInfoHeader


class BitBlt(PullCaptureBase):
    SUCCESS = PullCaptureBase.OK
    FAILED = PullCaptureBase.FAILED
    MINIMIZED = PullCaptureBase.SKIP

    def __init__(self, ctx=None):
        super().__init__(ctx=ctx, timer_lease=False)
        self.hdc = None
        self.memdc = None
        self.width = 0
        self.height = 0
        self._owner = None
        self._default_bmp = None
        self._local_slot = None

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
        self.hdc = win32_gdi.GetWindowDC(hwnd)
        self.memdc = win32_gdi.CreateCompatibleDC(self.hdc)

    @override
    def AllocateSlot(self, shape, dtype):
        if len(shape) != 3 or shape[2] != 4 or np.dtype(dtype) != np.dtype(np.uint8):
            raise ValueError("BitBlt requires 32-bit BGRA pixels")
        height, width = shape[:2]
        info = BitmapInfo()
        info.bmiHeader.biSize = ctypes.sizeof(BitmapInfoHeader)
        info.bmiHeader.biWidth = width
        info.bmiHeader.biHeight = -height
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = win32_gdi.BI_RGB
        bits = ctypes.c_void_p()
        bitmap = win32_gdi.CreateDIBSection(self.hdc, ctypes.byref(info), win32_gdi.DIB_RGB_COLORS,
                                          ctypes.byref(bits), None, 0)
        try:
            if not bits.value:
                raise OSError("CreateDIBSection returned no pixel buffer")
            pixels = (ctypes.c_uint8 * (width * height * 4)).from_address(bits.value)
            frame = np.ctypeslib.as_array(pixels).reshape((height, width, 4))
            return FrameSlot(frame, bitmap)
        except Exception:
            win32_gdi.DeleteObject(bitmap)
            raise

    @override
    def ReleaseSlot(self, slot):
        win32_gdi.DeleteObject(slot.resource)

    @override
    def OnClosed(self):
        if self._local_slot is not None:
            self.ReleaseSlot(self._local_slot)
            self._local_slot = None
        try:
            if self.memdc is not None:
                win32_gdi.DeleteDC(self.memdc)
                self.memdc = None
        except win32_gdi.Win32Error:
            self.LogWarning(info="Error deleting capture memory DC")
        finally:
            if self.hdc is not None:
                try:
                    win32_gdi.ReleaseDC(self.hwnd, self.hdc)
                    self.hdc = None
                except win32_gdi.Win32Error:
                    self.LogWarning(info="Error releasing window DC")

    @override
    def CaptureOneFrame(self):
        frame_buffer, status = self.CaptureWindow()
        if status == self.SUCCESS and self._mailbox is None:
            self.OnFrameArrived(frame_buffer)
        return status

    @override
    def OnResize(self, width, height):
        self.width, self.height = width, height
        super().OnResize(width, height)

    def CaptureWindow(self):
        try:
            (left, top, right, bottom), offset = self.GetClientRect()
            width, height = right - left, bottom - top
            if width == 0 or height == 0:
                return None, BitBlt.MINIMIZED
            if (width, height) != (self.width, self.height):
                self.OnResize(width, height)
            shape = (height, width, 4)
            if self._mailbox is not None:
                slot = self._mailbox.AcquireWriteSlot(shape)
                if slot is None:
                    return None, BitBlt.FAILED
            else:
                if self._local_slot is None or self._local_slot.frame.shape != shape:
                    slot = self.AllocateSlot(shape, np.uint8)
                    if self._local_slot is not None:
                        self.ReleaseSlot(self._local_slot)
                    self._local_slot = slot
                slot = self._local_slot

            old_bitmap = win32_gdi.SelectObject(self.memdc, slot.resource)
            if self._default_bmp is None:
                self._default_bmp = old_bitmap
            try:
                win32_gdi.BitBlt(self.memdc, 0, 0, width, height, self.hdc,
                                offset[0], offset[1], win32_gdi.SRCCOPY)
            finally:
                win32_gdi.SelectObject(self.memdc, self._default_bmp)
            if self._mailbox is not None:
                self._mailbox.CommitWriteSlot(slot)
            return slot.frame, BitBlt.SUCCESS
        except win32_gdi.Win32Error:
            return None, BitBlt.FAILED
