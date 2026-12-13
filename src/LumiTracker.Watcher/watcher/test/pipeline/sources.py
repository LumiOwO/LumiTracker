"""Read-only media decoding with deterministic source-time sampling."""

import math
import time
import json
import shutil
import subprocess
from pathlib import Path
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from .config import require


def video_stream_frames(path):
    executable = shutil.which("ffprobe")
    if executable is None or not Path(path).is_file():
        return None
    try:
        result = subprocess.run([executable, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=nb_frames", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return int(json.loads(result.stdout)["streams"][0]["nb_frames"]) if result.returncode == 0 else None
    except (OSError, ValueError, KeyError, IndexError, subprocess.TimeoutExpired):
        return None


def load_image(path):
    import cv2
    import numpy as np
    image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    require(image is not None and image.size > 0, "Cannot decode image: " + str(path))
    return image


def prefetch_images(paths):
    """Overlap independent PNG reads with serial feature extraction, bounded to eight images."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        pending = deque()
        for path in paths:
            pending.append(pool.submit(load_image, path))
            if len(pending) >= 8:
                yield pending.popleft()
        yield from pending


def bgra(image):
    import cv2
    import numpy as np
    require(image is not None and image.size > 0 and image.dtype == np.uint8, "Expected nonempty uint8 image")
    if image.ndim == 2:
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGRA)
    require(image.ndim == 3 and image.shape[2] in (3, 4), "Unsupported channel layout")
    return cv2.cvtColor(image, cv2.COLOR_BGR2BGRA) if image.shape[2] == 3 else image


def resize_frame(image, size):
    if size is None or image.shape[:2] == (size[1], size[0]):
        return image
    import cv2
    down = size[0] * size[1] < image.shape[0] * image.shape[1]
    return cv2.resize(image, tuple(size), interpolation=cv2.INTER_AREA if down else cv2.INTER_LINEAR)


def crop_frame(image, roi):
    if roi is None:
        return image, (0, 0)
    left, top, right, bottom = roi
    require(0 <= left < right <= image.shape[1] and 0 <= top < bottom <= image.shape[0], "ROI outside pixels")
    return image[top:bottom, left:right], (left, top)


class Sampler:
    def __init__(self, max_hz, start=0):
        require(math.isfinite(max_hz) and max_hz > 0 and math.isfinite(start) and start >= 0, "Invalid sampler")
        self.max_hz, self.start, self.next_time = max_hz, start, start

    def Select(self, timestamp):
        if timestamp + 1e-9 < self.next_time:
            return False
        self.next_time = self.start + (math.floor((timestamp - self.start) * self.max_hz + 1e-9) + 1) / self.max_hz
        return True


class VideoSource:
    def __init__(self, plan):
        import cv2
        self.plan, self.replay = plan, plan["case"]["replay"]
        self.capture = cv2.VideoCapture(plan["source_path"])
        self.decode_times, self.last_decode = [], 0
        try:
            require(self.capture.isOpened(), "Cannot decode video: " + plan["source_path"])
            fps, count = self.capture.get(cv2.CAP_PROP_FPS), self.capture.get(cv2.CAP_PROP_FRAME_COUNT)
            self.fps = self.replay.get("fps", fps)
            if self.replay["timestamp_mode"] == "cfr":
                require(math.isfinite(self.fps) and self.fps > 0, "CFR requires a valid FPS")
                if "fps" in self.replay and math.isfinite(fps) and fps > 0:
                    require(abs(fps - self.fps) <= max(.01, fps * .001), "Declared FPS disagrees with decoder")
            self.nominal_count = round(count) if math.isfinite(count) and count > 0 else None
            self.info = {"nominal_fps": fps if math.isfinite(fps) else None, "nominal_frames": self.nominal_count,
                         "timestamp_mode": self.replay["timestamp_mode"], "fps": self.fps if math.isfinite(self.fps) else None,
                         "max_hz": self.replay["max_hz"], "decoded": 0, "selected": 0, "skipped": 0,
                         "duplicate_timestamps": 0, "processing_start": self.replay["start"],
                         "last_processed_time": None, "natural_initial_state": "GameNotStarted"}
        except Exception:
            self.capture.release()
            raise

    def Frames(self):
        previous, stopped_at_end = None, False
        sampler = Sampler(self.replay["max_hz"], self.replay["start"])
        stamps = self.plan.get("timestamps")
        end = self.replay.get("end")
        try:
            while True:
                begin = time.perf_counter()
                ok, frame = self.capture.read()
                self.last_decode = time.perf_counter() - begin
                self.decode_times.append(self.last_decode)
                if not ok:
                    break
                index = self.info["decoded"]
                require(stamps is None or index < len(stamps), "Sidecar shorter than decoded video")
                timestamp = stamps[index] if stamps is not None else index / self.fps
                self.info["decoded"] += 1
                self.info["duplicate_timestamps"] += int(timestamp == previous)
                previous = timestamp
                if end is not None and timestamp > end:
                    stopped_at_end = True
                    break
                if sampler.Select(timestamp):
                    self.info["selected"] += 1
                    self.info["last_processed_time"] = timestamp
                    yield index, timestamp, frame
                else:
                    self.info["skipped"] += 1
            require(self.info["selected"] > 0, "Processing interval selected zero frames")
            if not stopped_at_end:
                require(stamps is None or len(stamps) == self.info["decoded"], "Sidecar longer than decoded video")
                if self.nominal_count is not None and self.info["decoded"] != self.nominal_count:
                    # OpenCV can estimate frame count from the longer audio track.
                    stream_frames = video_stream_frames(self.plan["source_path"])
                    require(stream_frames == self.info["decoded"], "Decoder stopped before declared EOF")
                    self.info["verified_stream_frames"] = stream_frames
            self.info.update(last_source_time=previous, eof_validated=not stopped_at_end,
                             whole_file_processed=not stopped_at_end and self.replay["start"] == 0)
        finally:
            self.capture.release()
