"""Pointer-safe Win32 calls used by the capture adapters."""

import ctypes
from ctypes import wintypes


BI_RGB = 0
DIB_RGB_COLORS = 0
SRCCOPY = 0x00CC0020
MONITOR_DEFAULTTONEAREST = 0x00000002
HGDI_ERROR = ctypes.c_void_p(-1).value


class Win32Error(OSError):
    pass


class MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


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


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowRect.restype = wintypes.BOOL
_user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetClientRect.restype = wintypes.BOOL
_user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_user32.ClientToScreen.restype = wintypes.BOOL
_user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.MonitorFromWindow.restype = wintypes.HMONITOR
_user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]
_user32.GetMonitorInfoW.restype = wintypes.BOOL
_user32.GetWindowDC.argtypes = [wintypes.HWND]
_user32.GetWindowDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_user32.ReleaseDC.restype = ctypes.c_int
_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(BitmapInfo), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
_gdi32.CreateDIBSection.restype = wintypes.HBITMAP
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.BitBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
]
_gdi32.BitBlt.restype = wintypes.BOOL
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteObject.restype = wintypes.BOOL
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.DeleteDC.restype = wintypes.BOOL


def _raise_error(name):
    code = ctypes.get_last_error()
    message = ctypes.FormatError(code).strip() if code else "Native call failed without an error code"
    raise Win32Error(code, name + ": " + message, None, code)


def _checked_call(function, *args):
    # Several GDI cleanup APIs do not set last-error on failure.
    ctypes.set_last_error(0)
    result = function(*args)
    if not result:
        _raise_error(getattr(function, "__name__", "Win32 API"))
    return result


def _rect_tuple(rect):
    return rect.left, rect.top, rect.right, rect.bottom


def GetWindowRect(hwnd):
    rect = wintypes.RECT()
    _checked_call(_user32.GetWindowRect, hwnd, ctypes.byref(rect))
    return _rect_tuple(rect)


def GetClientRect(hwnd):
    rect = wintypes.RECT()
    _checked_call(_user32.GetClientRect, hwnd, ctypes.byref(rect))
    return _rect_tuple(rect)


def ClientToScreen(hwnd, point):
    position = wintypes.POINT(*point)
    _checked_call(_user32.ClientToScreen, hwnd, ctypes.byref(position))
    return position.x, position.y


def MonitorFromWindow(hwnd, flags=MONITOR_DEFAULTTONEAREST):
    return _checked_call(_user32.MonitorFromWindow, hwnd, flags)


def GetMonitorInfo(monitor):
    info = MonitorInfo()
    info.cbSize = ctypes.sizeof(info)
    _checked_call(_user32.GetMonitorInfoW, monitor, ctypes.byref(info))
    return {"Monitor": _rect_tuple(info.rcMonitor), "Work": _rect_tuple(info.rcWork), "Flags": info.dwFlags}


def GetWindowDC(hwnd):
    return _checked_call(_user32.GetWindowDC, hwnd)


def ReleaseDC(hwnd, hdc):
    return _checked_call(_user32.ReleaseDC, hwnd, hdc)


def CreateCompatibleDC(hdc):
    return _checked_call(_gdi32.CreateCompatibleDC, hdc)


def CreateDIBSection(hdc, info, usage, bits, section, offset):
    return _checked_call(_gdi32.CreateDIBSection, hdc, info, usage, bits, section, offset)


def SelectObject(hdc, obj):
    result = _checked_call(_gdi32.SelectObject, hdc, obj)
    if result == HGDI_ERROR:
        _raise_error("SelectObject")
    return result


def BitBlt(hdc, x, y, width, height, source, source_x, source_y, operation):
    return _checked_call(_gdi32.BitBlt, hdc, x, y, width, height, source, source_x, source_y, operation)


def DeleteObject(obj):
    return _checked_call(_gdi32.DeleteObject, obj)


def DeleteDC(hdc):
    return _checked_call(_gdi32.DeleteDC, hdc)
