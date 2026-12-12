"""Reusable triple-buffer exchange with producer-owned resource cleanup."""

import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

import numpy as np

from watcher.config import LogWarning

_UINT8 = np.dtype(np.uint8)


@dataclass(frozen=True)
class FramePacket:
    frame: Any
    width: int
    height: int
    generation: int
    timestamp: Optional[float] = None


class FrameSlot:
    __slots__ = ("frame", "width", "height", "generation", "timestamp", "resource", "_retired")

    def __init__(self, frame, resource=None):
        self.frame = frame
        self.height, self.width = frame.shape[:2]
        self.generation = 0
        self.timestamp = None
        self.resource = resource
        self._retired = False


def allocate_slot(shape, dtype):
    return FrameSlot(np.empty(shape, dtype=dtype))


def release_slot(slot):
    pass


class FrameMailbox:
    def __init__(self, slot_allocator=allocate_slot, slot_releaser=release_slot, lossless=False,
                 record_intervals=False, perf_counter=time.perf_counter):
        self._cond = threading.Condition(threading.Lock())
        self._slot_allocator = slot_allocator
        self._slot_releaser = slot_releaser
        self._write_slot = None
        self._ready_slot = None
        self._read_slot = None
        self._spare_read_slot = None
        self._retired_to_free = []
        self._spec = None
        self._has_new_frame = False
        self._in_flight = False
        self._generation = 0
        self._published_count = 0
        self._dropped_count = 0
        self._closed = False
        self._lossless = bool(lossless)
        self._eof = False
        self._record_intervals = record_intervals
        self._perf_counter = perf_counter
        self._last_publish_t = None
        self._publish_dts = []

    def _ReleaseSlots(self, slots):
        for slot in slots:
            if slot is not None:
                try:
                    self._slot_releaser(slot)
                except Exception as exc:
                    LogWarning(info="Error releasing frame slot", error=str(exc))

    def _AllocateTriplet(self, shape, dtype):
        created = []
        try:
            for _ in range(3):
                created.append(self._slot_allocator(shape, dtype))
        except Exception:
            self._ReleaseSlots(created)
            raise
        return created

    def AcquireWriteSlot(self, shape, dtype=_UINT8):
        # Steady-state fast path: producer exclusively owns _write_slot and _spec.
        if not self._closed and not self._eof and not self._retired_to_free and self._spec == (shape, dtype):
            return self._write_slot
        return self._AcquireSlowPath(tuple(shape), np.dtype(dtype))

    def _AcquireSlowPath(self, shape, dtype):
        if len(shape) < 2 or shape[0] <= 0 or shape[1] <= 0:
            raise ValueError("Frame must have positive width and height")
        with self._cond:
            retired = None
            if self._retired_to_free:
                retired = self._retired_to_free
                self._retired_to_free = []
            if retired is None:
                if self._closed or self._eof:
                    return None
                if self._spec == (shape, dtype):
                    return self._write_slot
        if retired is not None:
            self._ReleaseSlots(retired)
            with self._cond:
                if self._closed or self._eof:
                    return None
                if self._spec == (shape, dtype):
                    return self._write_slot

        slots = self._AllocateTriplet(shape, dtype)
        with self._cond:
            while self._lossless and self._has_new_frame and not (self._closed or self._eof):
                self._cond.wait()
            if self._closed or self._eof:
                release = slots
                result = None
            else:
                release = [self._write_slot, self._ready_slot, self._spare_read_slot]
                if self._has_new_frame:
                    self._dropped_count += 1
                if self._in_flight:
                    self._read_slot._retired = True
                    self._spare_read_slot = slots[2]
                else:
                    release.append(self._read_slot)
                    self._read_slot = slots[2]
                    self._spare_read_slot = None
                self._write_slot, self._ready_slot = slots[:2]
                self._spec = (shape, dtype)
                self._has_new_frame = False
                result = self._write_slot
        self._ReleaseSlots(release)
        return result

    def CommitWriteSlot(self, slot, timestamp=None):
        with self._cond:
            while self._lossless and self._has_new_frame and not (self._closed or self._eof):
                self._cond.wait()
            if self._closed or self._eof:
                return False
            if slot is not self._write_slot:
                raise RuntimeError("Write slot does not match active producer slot")
            self._generation += 1
            slot.generation = self._generation
            slot.timestamp = timestamp
            self._published_count += 1
            if self._record_intervals:
                now = self._perf_counter()
                if self._last_publish_t is not None:
                    self._publish_dts.append(now - self._last_publish_t)
                self._last_publish_t = now
            if self._has_new_frame:
                self._dropped_count += 1
            self._write_slot, self._ready_slot = self._ready_slot, self._write_slot
            self._has_new_frame = True
            self._cond.notify()
            return True

    def PublishFrame(self, frame, width=None, height=None, timestamp=None):
        if getattr(frame, "ndim", 0) < 2:
            raise ValueError("Frame must have two dimensions")
        actual_height, actual_width = frame.shape[:2]
        width = actual_width if width is None else width
        height = actual_height if height is None else height
        if (width, height) != (actual_width, actual_height):
            raise ValueError("Frame geometry does not match pixels")
        slot = self.AcquireWriteSlot(frame.shape, frame.dtype)
        if slot is None:
            return False
        np.copyto(slot.frame, frame)
        return self.CommitWriteSlot(slot, timestamp=timestamp)

    def _CompleteLocked(self, slot):
        if not self._in_flight or slot is not self._read_slot:
            raise RuntimeError("Frame completion does not match active reader")
        self._in_flight = False
        if self._closed:
            # Queue completed readers for the owner waiting in teardown.
            self._retired_to_free.append(slot)
            if self._spare_read_slot is not None:
                self._retired_to_free.append(self._spare_read_slot)
            self._read_slot = self._spare_read_slot = None
        elif slot._retired:
            self._retired_to_free.append(slot)
            self._read_slot = self._spare_read_slot
            self._spare_read_slot = None
        if self._closed or (self._eof and not self._has_new_frame):
            self._cond.notify_all()

    def CompleteAndPop(self, previous_slot=None, timeout=None):
        with self._cond:
            if previous_slot is not None:
                self._CompleteLocked(previous_slot)
            if not (self._closed or self._has_new_frame or self._eof):
                if timeout is None:
                    while not (self._closed or self._has_new_frame or self._eof):
                        self._cond.wait()
                elif timeout > 0:
                    deadline = time.monotonic() + timeout
                    while not (self._closed or self._has_new_frame or self._eof):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self._cond.wait(remaining)
            if self._closed or not self._has_new_frame:
                return None
            if self._in_flight:
                raise RuntimeError("Concurrent Pop while frame is in flight")
            self._read_slot, self._ready_slot = self._ready_slot, self._read_slot
            self._has_new_frame = False
            self._in_flight = True
            if self._lossless:
                self._cond.notify_all()
            return self._read_slot

    def Pop(self, timeout=None):
        return self.CompleteAndPop(None, timeout=timeout)

    def Complete(self, slot):
        with self._cond:
            self._CompleteLocked(slot)

    def Finish(self, timeout=None):
        with self._cond:
            self._eof = True
            self._cond.notify_all()
            self._cond.wait_for(lambda: self._closed or (not self._has_new_frame and not self._in_flight),
                                timeout=None if timeout is None else max(0.0, timeout))
            if self._closed:
                return "aborted"
            if not self._has_new_frame and not self._in_flight:
                return "drained"
            return "timed_out"

    def Close(self):
        with self._cond:
            self._closed = True
            self._publish_dts.clear()
            self._has_new_frame = False
            self._cond.notify_all()

    def CloseAndReleaseOwnedSlots(self, timeout=0.0):
        self.Close()
        with self._cond:
            self._cond.wait_for(lambda: not self._in_flight, max(0.0, timeout))
            release = self._retired_to_free
            self._retired_to_free = []
            release.extend((self._write_slot, self._ready_slot, self._spare_read_slot))
            self._write_slot = self._ready_slot = self._spare_read_slot = None
            if not self._in_flight:
                release.append(self._read_slot)
                self._read_slot = None
            self._spec = None
        self._ReleaseSlots(release)

    def ConsumeMetrics(self):
        with self._cond:
            metrics = (self._published_count, self._dropped_count)
            self._published_count = self._dropped_count = 0
            self._publish_dts.clear()
            return metrics

    def ConsumeLiveMetrics(self):
        with self._cond:
            metrics = (self._published_count, self._dropped_count, self._publish_dts)
            self._published_count = self._dropped_count = 0
            self._publish_dts = []
            return metrics

    def SetIntervalRecording(self, enabled):
        with self._cond:
            self._record_intervals = enabled
            self._last_publish_t = None
            self._publish_dts.clear()

    def ResetPublishTiming(self):
        with self._cond:
            self._last_publish_t = None
            self._publish_dts.clear()
            self._published_count = self._dropped_count = 0

    @property
    def generation(self):
        with self._cond:
            return self._generation

    @property
    def closed(self):
        with self._cond:
            return self._closed

    @property
    def eof(self):
        return self._eof

    @property
    def ended(self):
        return self._closed or (self._eof and not self._has_new_frame)
