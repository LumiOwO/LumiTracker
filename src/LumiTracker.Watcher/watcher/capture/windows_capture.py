import ctypes
import threading

import numpy as np
import windows_capture
from windows_capture import InternalCaptureControl

from watcher.config import override, LogDebug
from watcher.engine.mailbox import FrameSlot
from .base import PushCaptureBase


class _StagingHandle:
    __slots__ = ("slot", "ptr", "row_pitch")

    def __init__(self, slot, ptr, row_pitch):
        self.slot = slot
        self.ptr = ptr
        self.row_pitch = row_pitch


class WindowsCapture(PushCaptureBase):
    external_stop_supported = True

    def __init__(self, can_hide_border, ctx=None):
        super().__init__(ctx=ctx, timer_lease=False)

        self.capture         = None
        self.draw_border     = False if can_hide_border else None

        self.border_size     = (0, 0)
        self.window_size     = (0, 0) # border included
        self.client_size     = (0, 0)

        self._callback_error = None
        self._owner = None
        self._active_native_frame = None
        self._local_slot = None

    def Close(self):
        if self._owner is not None and self._owner is not threading.current_thread() and self._owner.is_alive():
            self.RequestStop()
            return
        super().Close()

    @staticmethod
    def _WrapStagingView(ptr, width, height, row_pitch):
        if not ptr or width <= 0 or height <= 0 or row_pitch < width * 4:
            raise ValueError("Invalid WGC staging buffer")
        pixels = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint8))
        if row_pitch == width * 4:
            frame = np.ctypeslib.as_array(pixels, shape=(height, width, 4))
        else:
            frame = np.ctypeslib.as_array(pixels, shape=(height, row_pitch))[:, :width * 4]
            frame = frame.reshape(height, width, 4)
        frame.setflags(write=False)
        return frame

    @override
    def AllocateSlot(self, shape, dtype):
        if self._active_native_frame is None:
            return super().AllocateSlot(shape, dtype)
        if len(shape) != 3 or shape[2] != 4 or np.dtype(dtype) != np.dtype(np.uint8):
            raise ValueError("WindowsCapture requires 32-bit BGRA pixels")
        height, width = shape[:2]
        native_slot = self._active_native_frame.create_staging_slot(width, height)
        try:
            ptr, row_pitch = native_slot.ptr, native_slot.row_pitch
            frame = self._WrapStagingView(ptr, width, height, row_pitch)
            return FrameSlot(frame, _StagingHandle(native_slot, ptr, row_pitch))
        except Exception:
            native_slot.release()
            raise

    @override
    def ReleaseSlot(self, slot):
        if slot.resource is not None:
            slot.resource.slot.release()

    @override
    def OnStart(self, hwnd):
        self._owner = threading.current_thread()
        # Every Error From on_closed and on_frame_arrived Will End Up Here
        self.capture = windows_capture.WindowsCapture(
            cursor_capture=False,
            draw_border=self.draw_border,
            hwnd=hwnd,
            direct_slot=True,
        )
        self.capture.event(self.on_frame_arrived)
        self.capture.event(self.on_closed)

    @override
    def OnClosed(self):
        try:
            if self._local_slot is not None:
                self.ReleaseSlot(self._local_slot)
        finally:
            self._local_slot = None
            self._active_native_frame = None
            self.capture = None
        (self.ctx.LogDebug if self.ctx is not None else LogDebug)(info="Window Capture Session Closed")

    @override
    def RequestStop(self):
        super().RequestStop()
        capture = self.capture
        if capture is not None:
            try:
                capture.stop()
            except Exception:
                pass

    @override
    def MainLoop(self):
        try:
            if not self._stop.is_set():
                self.capture.start()
            if self._callback_error is not None:
                raise self._callback_error
        finally:
            self.RequestStop()

    @override
    def OnResize(self, width, height):
        self.window_size = (width, height)

        # !!! Must consider DPI scale !!!
        # https://blog.csdn.net/frostime/article/details/104798061
        # Now DpiAwareness enabled, so no need to scale
        # scale = self.GetMonitorScale()

        (client_left, client_top, client_right, client_bottom), (offset_x, offset_y) = self.GetClientRect()
        self.client_size = (client_right - client_left, client_bottom - client_top)
        left_border = (self.window_size[0] - self.client_size[0]) // 2
        self.border_size = (left_border, offset_y)

        # LogDebug(window_size=self.window_size, client_size=self.client_size, border_size=self.border_size)

        super().OnResize(self.client_size[0], self.client_size[1])

    # Called Every Time A New Frame Is Available
    def on_frame_arrived(self, frame, capture_control: InternalCaptureControl):
        try:
            if self._stop.is_set():
                return
            if (frame.width, frame.height) != self.window_size:
                self.OnResize(frame.width, frame.height)
            left, top = self.border_size
            right = left + self.client_size[0]
            bottom = top + self.client_size[1]
            if left < 0 or top < 0 or right > frame.width or bottom > frame.height or right <= left or bottom <= top:
                # Reset cached size so the next frame refreshes GetClientRect() after transient resize/restore.
                self.window_size = (0, 0)
                frame.close()
                self._DeliverRejectedFrame()
                return
            self._active_native_frame = frame
            try:
                shape = (self.client_size[1], self.client_size[0], 4)
                if self._mailbox is not None:
                    slot = self._mailbox.AcquireWriteSlot(shape)
                else:
                    if self._local_slot is None or self._local_slot.frame.shape != shape:
                        slot = self.AllocateSlot(shape, np.uint8)
                        if self._local_slot is not None:
                            self.ReleaseSlot(self._local_slot)
                        self._local_slot = slot
                    slot = self._local_slot
                if slot is None:
                    return
                handle = slot.resource
                ptr, row_pitch = frame.copy_to_slot(handle.slot, left, top, right, bottom)
            finally:
                self._active_native_frame = None
                # Return the WGC pool buffer before mailbox publication and pacing sleep.
                frame.close()
            if ptr != handle.ptr or row_pitch != handle.row_pitch:
                slot.frame = self._WrapStagingView(ptr, slot.width, slot.height, row_pitch)
                handle.ptr, handle.row_pitch = ptr, row_pitch
            if self._mailbox is not None:
                self._mailbox.CommitWriteSlot(slot)
            else:
                self.OnFrameArrived(slot.frame)
            self.Pace()
        except Exception as exc:
            if self._callback_error is None:
                self._callback_error = exc
            self.RequestStop()
        finally:
            if self._stop.is_set():
                try:
                    capture_control.stop()
                except Exception as exc:
                    if self._callback_error is None:
                        self._callback_error = exc

    # Called When The Capture Item Closes Usually When The Window Closes, Capture
    # Session Will End After This Function Ends
    def on_closed(self):
        self.RequestStop()
