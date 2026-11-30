import ctypes
from ctypes import wintypes
import time
import threading

import win32gui
import win32con
import numpy as np

from ..config import override, LogWarning
from ..mailbox import FrameSlot
from .base import CaptureBase


class BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BitmapInfo(ctypes.Structure):
    _fields_ = [("bmiHeader", BitmapInfoHeader), ("bmiColors", wintypes.DWORD * 1)]


gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.POINTER(BitmapInfo), wintypes.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP


class BitBlt(CaptureBase):
    SUCCESS = 0
    FAILED = 1
    MINIMIZED = 2

    def __init__(self, ctx=None):
        super().__init__(ctx=ctx, timer_lease=False)
        self.hdc = None
        self.memdc = None
        self.width = 0
        self.height = 0
        self._owner = None
        self._default_bmp = None
        self._local_slot = None
        self._mailbox = None
        self._pacer = None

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
        self.hdc = win32gui.GetWindowDC(hwnd)
        self.memdc = win32gui.CreateCompatibleDC(self.hdc)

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
        info.bmiHeader.biCompression = win32con.BI_RGB
        bits = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(self.hdc, ctypes.byref(info), win32con.DIB_RGB_COLORS,
                                       ctypes.byref(bits), None, 0)
        if not bitmap:
            raise ctypes.WinError()
        try:
            if not bits.value:
                raise OSError("CreateDIBSection returned no pixel buffer")
            pixels = (ctypes.c_uint8 * (width * height * 4)).from_address(bits.value)
            frame = np.ctypeslib.as_array(pixels).reshape((height, width, 4))
            return FrameSlot(frame, bitmap)
        except Exception:
            win32gui.DeleteObject(bitmap)
            raise

    def ReleaseSlot(self, slot):
        win32gui.DeleteObject(slot.resource)

    @override
    def OnClosed(self):
        if self._mailbox is not None:
            remaining = 0.4 if self.shutdown_deadline is None else max(0, self.shutdown_deadline - time.monotonic())
            self._mailbox.CloseAndReleaseOwnedSlots(timeout=remaining)
        elif self._local_slot is not None:
            self.ReleaseSlot(self._local_slot)
            self._local_slot = None
        try:
            if self.memdc is not None:
                win32gui.DeleteDC(self.memdc)
                self.memdc = None
        except win32gui.error:
            self.LogWarning(info="Error deleting capture memory DC")
        finally:
            if self.hdc is not None:
                try:
                    win32gui.ReleaseDC(self.hwnd, self.hdc)
                    self.hdc = None
                except win32gui.error:
                    self.LogWarning(info="Error releasing window DC")

    @override
    def MainLoop(self):
        while not self._stop.is_set():
            started = time.perf_counter()
            self.BeforeFrameArrived()
            frame_buffer, status = self.CaptureWindow()
            if status == BitBlt.SUCCESS:
                if self._mailbox is None:
                    self.OnFrameArrived(frame_buffer)
            elif status == BitBlt.FAILED:
                break
            elif status != BitBlt.MINIMIZED:
                raise NotImplementedError()
            next_frame = started + self.frame_interval
            if self._pacer is not None:
                self._pacer.WaitUntil(next_frame, self._stop)
            else:
                self._stop.wait(max(0, next_frame - time.perf_counter()))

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

            old_bitmap = win32gui.SelectObject(self.memdc, slot.resource)
            if self._default_bmp is None:
                self._default_bmp = old_bitmap
            try:
                win32gui.BitBlt(self.memdc, 0, 0, width, height, self.hdc,
                               offset[0], offset[1], win32con.SRCCOPY)
            finally:
                win32gui.SelectObject(self.memdc, self._default_bmp)
            if self._mailbox is not None:
                self._mailbox.CommitWriteSlot(slot)
            return slot.frame, BitBlt.SUCCESS
        except win32gui.error:
            return None, BitBlt.FAILED
