import windows_capture
from windows_capture import Frame, InternalCaptureControl

import time
from ..config import override, LogDebug
from .base import CaptureBase

class WindowsCapture(CaptureBase):
    # windows-capture 1.2.0 only binds hwnd in start(), not start_free_threaded().
    external_stop_supported = False

    def __init__(self, can_hide_border, ctx=None):
        super().__init__(ctx=ctx, timer_lease=False)

        self.capture         = None
        self.draw_border     = False if can_hide_border else None

        self.border_size     = (0, 0)
        self.window_size     = (0, 0) # border included
        self.client_size     = (0, 0)

        self._last_wgc_frame = None
        self._callback_error = None

    @override
    def OnStart(self, hwnd):
        # Every Error From on_closed and on_frame_arrived Will End Up Here
        self.capture = windows_capture.WindowsCapture(
            cursor_capture=False,
            draw_border=self.draw_border,
            hwnd=hwnd,
        )
        self.capture.event(self.on_frame_arrived)
        self.capture.event(self.on_closed)

    @override
    def OnClosed(self):
        (self.ctx.LogDebug if self.ctx is not None else LogDebug)(info="Window Capture Session Closed")

    @override
    def MainLoop(self):
        try:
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
    def on_frame_arrived(self, frame: Frame, capture_control: InternalCaptureControl):
        rejected_crop = False
        published = False
        started = time.perf_counter()
        try:
            if self._stop.is_set():
                return
            if frame is self._last_wgc_frame:
                return
            self._last_wgc_frame = frame
            if (frame.width, frame.height) != self.window_size:
                self.OnResize(frame.width, frame.height)
            left, top = self.border_size
            right = left + self.client_size[0]
            bottom = top + self.client_size[1]
            if left < 0 or top < 0 or right > frame.width or bottom > frame.height or right <= left or bottom <= top:
                # Reset cached size so the next frame refreshes GetClientRect() after transient resize/restore.
                self.window_size = (0, 0)
                rejected_crop = True
                return
            cropped = frame.crop(left, top, right, bottom)
            # The native buffer is borrowed until this callback returns.
            self.OnFrameArrived(cropped.frame_buffer)
            published = True
        except Exception as exc:
            if self._callback_error is None:
                self._callback_error = exc
            self.RequestStop()
        finally:
            if rejected_crop or published:
                remaining = max(0, self.frame_interval - (time.perf_counter() - started))
                self._stop.wait(remaining)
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
