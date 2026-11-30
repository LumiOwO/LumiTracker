"""Python and Windows thread names with scoped native restoration."""

import ctypes
import sys
import threading
from contextlib import contextmanager


def _native_api():
    if sys.platform != "win32":
        return None
    try:
        api = ctypes.WinDLL("kernel32")
        api.GetCurrentThread.restype = ctypes.c_void_p
        api.GetThreadDescription.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
        api.GetThreadDescription.restype = ctypes.c_long
        api.SetThreadDescription.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        api.SetThreadDescription.restype = ctypes.c_long
        api.LocalFree.argtypes = [ctypes.c_void_p]
        api.LocalFree.restype = ctypes.c_void_p
        return api
    except (AttributeError, OSError):
        return None


_kernel32 = _native_api()


def SetCurrentThreadName(name, require_native_restore=False):
    current = threading.current_thread()
    previous = current.name
    current.name = name
    native = None
    if _kernel32 is not None:
        try:
            handle = _kernel32.GetCurrentThread()
            if require_native_restore:
                description = ctypes.c_wchar_p()
                try:
                    if _kernel32.GetThreadDescription(handle, ctypes.byref(description)) < 0:
                        return previous, None
                    native = description.value or ""
                finally:
                    if ctypes.cast(description, ctypes.c_void_p).value is not None:
                        _kernel32.LocalFree(description)
            _kernel32.SetThreadDescription(handle, name)
        except (AttributeError, OSError):
            pass
    return previous, native


def RestoreCurrentThreadName(saved):
    previous, native = saved
    threading.current_thread().name = previous
    if native is not None and _kernel32 is not None:
        try:
            _kernel32.SetThreadDescription(_kernel32.GetCurrentThread(), native)
        except (AttributeError, OSError):
            pass


@contextmanager
def ScopedThreadName(name):
    saved = SetCurrentThreadName(name, require_native_restore=True)
    try:
        yield
    finally:
        RestoreCurrentThreadName(saved)
