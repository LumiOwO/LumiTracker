"""Video-backed realtime capture and lossless virtual-time playback."""

import math
import os
import time
from fractions import Fraction

import cv2

from .base import PushCaptureBase


def OpenVideoCapture(path):
    # Prefer OpenCV's built-in MJPEG reader for AVI files so MSMF studio-range YUV scaling does not shift pixels.
    if str(path).lower().endswith(".avi") and hasattr(cv2, "CAP_OPENCV_MJPEG"):
        capture = cv2.VideoCapture(path, cv2.CAP_OPENCV_MJPEG)
        if capture.isOpened():
            return capture
        capture.release()
    return cv2.VideoCapture(path)


class VideoFileCapture(PushCaptureBase):
    external_stop_supported = True

    def __init__(self, video, ctx=None):
        super().__init__(ctx=ctx, timer_lease=False)
        self.video = video
        self.playback = video.get("playback", "realtime")
        self._capture = None
        self._preloaded = []
        self._decode_index = 0
        self._verified_count = 0
        self._last_index = -1
        self._last_frame = None
        self._resolution = video.get("resolution")
        self._resize_index = 0
        self._stall_index = 0
        self._size = None
        self._end_t = None

    def OnStart(self, hwnd):
        self._capture = OpenVideoCapture(self.video["path"])
        if not self._capture.isOpened():
            raise ValueError("Cannot open video file")
        native_fps = self._capture.get(cv2.CAP_PROP_FPS)
        self._native_fps = native_fps if math.isfinite(native_fps) and native_fps > 0 else 30.0
        self._effective_fps = self.video.get("source_fps") or self._native_fps
        ratio = Fraction(self._native_fps / self._effective_fps).limit_denominator(1_000_000)
        self._pull_ratio_num = ratio.numerator
        self._pull_ratio_den = ratio.denominator
        frame_count = self._capture.get(cv2.CAP_PROP_FRAME_COUNT)
        self._frame_count = int(frame_count) if math.isfinite(frame_count) and frame_count > 0 else 0
        for _ in range(self.video.get("preload_frames", 0)):
            if self._stop.is_set():
                break
            frame = self._ReadFrame(self._decode_index)
            if frame is None:
                self._frame_count = len(self._preloaded)
                break
            self._preloaded.append(frame)

    def OnClosed(self):
        if self._capture is not None:
            self._capture.release()
            self._capture = None
        self._preloaded.clear()
        self._last_index = -1
        self._last_frame = None

    def _ReopenAt(self, index):
        if not os.path.isfile(self.video["path"]):
            return False
        # Windows MSMF cannot read/grab after seeking past EOF; reopen the file once.
        reopened = OpenVideoCapture(self.video["path"])
        if not reopened.isOpened():
            reopened.release()
            return False
        self._capture.release()
        self._capture = reopened
        if index > 0:
            self._capture.set(cv2.CAP_PROP_POS_FRAMES, index)
        return True

    def _ReadFrame(self, index):
        if index < len(self._preloaded):
            return self._preloaded[index]
        if index == self._last_index and self._last_frame is not None:
            return self._last_frame
        sought = False
        if index != self._decode_index:
            # Avoid expensive H.264 keyframe seeks on small forward hops.
            if self._decode_index < index <= self._decode_index + 8:
                while self._decode_index < index:
                    if not self._capture.grab():
                        return None
                    self._decode_index += 1
                    self._verified_count = max(self._verified_count, self._decode_index)
            else:
                self._capture.set(cv2.CAP_PROP_POS_FRAMES, index)
                self._decode_index = index
                sought = True
        ok, frame = self._capture.read()
        if not ok and sought and self._ReopenAt(index):
            ok, frame = self._capture.read()
        if not ok:
            return None
        self._decode_index += 1
        self._verified_count = max(self._verified_count, self._decode_index)
        bgra = cv2.cvtColor(frame, cv2.COLOR_BGR2BGRA)
        self._last_index = index
        self._last_frame = bgra
        return bgra

    def _DiscoverFrameCount(self, end_t):
        if self._decode_index > self._verified_count:
            # A failed arbitrary seek cannot establish the clip's exact length.
            self._capture.set(cv2.CAP_PROP_POS_FRAMES, self._verified_count)
            self._decode_index = self._verified_count
            first_grab = True
            while True:
                if not self._WaitInterruptible(0.0, end_t):
                    return None
                if not self._capture.grab():
                    if first_grab and self._ReopenAt(self._verified_count) and self._capture.grab():
                        first_grab = False
                        self._decode_index += 1
                        self._verified_count = self._decode_index
                        continue
                    break
                first_grab = False
                self._decode_index += 1
                self._verified_count = self._decode_index
        if not self._WaitInterruptible(0.0, end_t):
            return None
        self._frame_count = self._decode_index
        return self._frame_count

    def _PrepareFrame(self, frame, elapsed_s):
        resizes = self.video.get("resize_at", [])
        while self._resize_index < len(resizes) and resizes[self._resize_index]["at_s"] <= elapsed_s:
            self._resolution = resizes[self._resize_index]["resolution"]
            self._resize_index += 1
        height, width = frame.shape[:2]
        if self._resolution is not None and tuple(self._resolution) != (width, height):
            frame = cv2.resize(frame, self._resolution, interpolation=cv2.INTER_LINEAR)
        if self._mailbox is None:
            size = (frame.shape[1], frame.shape[0])
            if self._size != size:
                self.OnResize(*size)
                self._size = size
        return frame

    def _WaitInterruptible(self, seconds, end_t):
        remaining = max(0.0, seconds)
        if end_t is not None:
            remaining = min(remaining, max(0.0, end_t - time.perf_counter()))
        if remaining > 0.0:
            if self._stop.wait(remaining):
                return False
        elif self._stop.is_set():
            return False
        return end_t is None or time.perf_counter() < end_t

    def Pace(self):
        next_frame = getattr(self._pacer, "_next_frame", self._next_frame)
        if self._end_t is not None and next_frame > self._end_t:
            self._WaitInterruptible(self._end_t - time.perf_counter(), self._end_t)
            return
        super().Pace()

    def MainLoop(self):
        if self.playback == "fast_forward":
            self._FastForwardLoop()
        else:
            self._RealtimeLoop()

    def _FastForwardLoop(self):
        local_index = 0
        loop_offset_s = 0.0
        duration_s = self.video.get("duration_s")
        while not self._stop.is_set():
            pts_s = loop_offset_s + local_index / self._effective_fps
            if duration_s is not None and pts_s >= duration_s:
                return
            frame = self._ReadFrame(local_index)
            if frame is None:
                if not self.video.get("loop", False) or local_index == 0:
                    return
                loop_offset_s += local_index / self._effective_fps
                local_index = 0
                continue
            frame = self._PrepareFrame(frame, pts_s)
            if self._PublishFrameCopy(frame, timestamp=pts_s) is False:
                return
            local_index += 1

    def _RealtimeLoop(self):
        pull = self.video.get("delivery_mode", "pull") == "pull"
        self.ResetPacer(anchor_now=pull)
        run_start_t = time.perf_counter()
        duration_s = self.video.get("duration_s")
        end_t = None if duration_s is None else run_start_t + duration_s
        self._end_t = end_t
        source_period = 1.0 / self._effective_fps
        next_source_tick = run_start_t + source_period
        gap_s = self.video.get("callback_gap_ms", 0.0) / 1000.0
        stalls = self.video.get("stall_at", [])
        while self._WaitInterruptible(0.0, end_t):
            elapsed_s = time.perf_counter() - run_start_t
            while self._stall_index < len(stalls) and stalls[self._stall_index]["at_s"] <= elapsed_s:
                stall = stalls[self._stall_index]
                self._stall_index += 1
                if not self._WaitInterruptible(stall["duration_s"], end_t):
                    return
                elapsed_s = time.perf_counter() - run_start_t
            if pull:
                tick = math.floor(elapsed_s * self._effective_fps)
                cumulative_index = (tick * self._pull_ratio_num) // self._pull_ratio_den
            else:
                cumulative_index = int(elapsed_s * self._native_fps)
            index = cumulative_index
            if self._frame_count and index >= self._frame_count:
                if not self.video.get("loop", False):
                    return
                index %= self._frame_count
            frame = self._ReadFrame(index)
            if frame is None:
                if not self.video.get("loop", False):
                    return
                actual = self._DiscoverFrameCount(end_t)
                if not actual or not self._WaitInterruptible(0.0, end_t):
                    return
                frame = self._ReadFrame(cumulative_index % actual)
                if frame is None:
                    return
            if not self._WaitInterruptible(0.0, end_t):
                return
            frame = self._PrepareFrame(frame, elapsed_s)
            if pull:
                if self._PublishFrameCopy(frame) is False:
                    return
                self.Pace()
            else:
                if self._DeliverFrameCopy(frame) is False:
                    return
                prev_exit = time.perf_counter()
                next_delivery = max(next_source_tick, prev_exit + gap_s)
                if not self._WaitInterruptible(next_delivery - prev_exit, end_t):
                    return
                now = time.perf_counter()
                if now >= next_source_tick:
                    next_source_tick += (math.floor((now - next_source_tick) / source_period) + 1) * source_period
