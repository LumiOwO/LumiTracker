"""Python and Windows thread names with scoped native restoration."""

import ctypes
import sys
import threading
import time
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
_active_names = threading.local()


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
    stack = getattr(_active_names, "stack", None)
    if stack and stack[-1] == name:
        yield
        return
    if stack is None:
        stack = _active_names.stack = []
    saved = SetCurrentThreadName(name, require_native_restore=True)
    stack.append(name)
    try:
        yield
    finally:
        stack.pop()
        RestoreCurrentThreadName(saved)


class BackendThreadSlot:
    def __init__(self, name, daemon=True):
        self.name = name
        self.daemon = daemon
        self._cond = threading.Condition(threading.Lock())
        self._thread = None
        self._os_started = False
        self._mounted = False
        self._finished = False
        self._cancelled = False
        self._stop_called = False
        self._loop_succeeded = False
        self._task = None
        self.error = None

    @property
    def thread(self):
        return self._thread

    @property
    def os_started(self):
        return self._os_started and self._thread is not None and self._thread.ident is not None

    @property
    def mounted(self):
        return self._mounted

    @property
    def finished(self):
        return self._finished

    @property
    def loop_succeeded(self):
        return self._loop_succeeded

    @property
    def is_task_alive(self):
        return self._mounted and not self._finished and self._thread is not None and self._thread.is_alive()

    def Spawn(self):
        with self._cond:
            if self._os_started:
                return
            self._thread = threading.Thread(target=self._Run, name=self.name, daemon=self.daemon)
            try:
                self._thread.start()
            except Exception:
                self._thread = None
                raise
            self._os_started = True

    def Mount(self, loop, on_stop=None, on_error=None, on_exit=None):
        if not self.os_started:
            self.Spawn()
        with self._cond:
            if self._mounted or self._cancelled:
                raise RuntimeError("Backend thread slot is already mounted or cancelled")
            self._task = (loop, on_stop, on_error, on_exit)
            self._mounted = True
            self._cond.notify_all()

    def _RecordAndNotifyError(self, exc, on_error):
        if self.error is None:
            self.error = exc
        if on_error is not None:
            try:
                on_error(exc)
            except Exception:
                pass

    def _Run(self):
        try:
            SetCurrentThreadName(self.name)
            with self._cond:
                self._cond.wait_for(lambda: self._task is not None or self._cancelled)
                task = self._task
            if task is None:
                return
            loop, _, on_error, on_exit = task
            try:
                loop()
                self._loop_succeeded = True
            except Exception as exc:
                self._RecordAndNotifyError(exc, on_error)
            finally:
                if on_exit is not None:
                    try:
                        on_exit()
                    except Exception as exc:
                        self._RecordAndNotifyError(exc, on_error)
        finally:
            self._finished = True

    def RequestStop(self):
        on_stop = None
        with self._cond:
            self._cancelled = True
            if self._task is not None and not self._stop_called:
                self._stop_called = True
                on_stop = self._task[1]
            self._cond.notify_all()
        if on_stop is not None:
            on_stop()

    def Join(self, timeout=0.0):
        thread = self._thread
        if thread is None or thread is threading.current_thread() or not self.os_started:
            return True
        thread.join(None if timeout is None else max(0.0, timeout))
        return not thread.is_alive()

    def StopAndJoin(self, timeout=0.0):
        self.RequestStop()
        return self.Join(timeout)


class BackendThreadHost:
    MAIN_ROLE = "logic"
    DEFAULT_ROLES = ("message-out", "message-in", "capture")

    def __init__(self, roles=DEFAULT_ROLES):
        self._slots = {name: BackendThreadSlot(name) for name in roles}

    def BindMainThread(self, name=None):
        return ScopedThreadName(self.MAIN_ROLE if name is None else name)

    def SpawnAll(self):
        try:
            for slot in self._slots.values():
                slot.Spawn()
        except Exception:
            idle_slots = [slot for slot in self._slots.values() if slot.os_started and not slot.mounted]
            for slot in idle_slots:
                slot.RequestStop()
            for slot in idle_slots:
                slot.Join(None)
            raise

    def Get(self, name):
        return self._slots[name]

    def Mount(self, name, loop, on_stop=None, on_error=None, on_exit=None):
        slot = self.Get(name)
        slot.Mount(loop, on_stop=on_stop, on_error=on_error, on_exit=on_exit)
        return slot

    def ShutdownUnmounted(self, timeout=0.2):
        deadline = time.monotonic() + max(0.0, timeout)
        idle_slots = [slot for slot in self._slots.values() if slot.os_started and not slot.mounted]
        for slot in idle_slots:
            slot.RequestStop()
        for slot in idle_slots:
            slot.Join(max(0.0, deadline - time.monotonic()))

    @staticmethod
    def RunInline(name, loop, on_error=None, on_exit=None):
        error = None

        def notify(exc):
            nonlocal error
            if error is None:
                error = exc
            if on_error is not None:
                try:
                    on_error(exc)
                except Exception:
                    pass

        with ScopedThreadName(name):
            try:
                loop()
            except Exception as exc:
                notify(exc)
            finally:
                if on_exit is not None:
                    try:
                        on_exit()
                    except Exception as exc:
                        notify(exc)
            if error is not None:
                raise error
