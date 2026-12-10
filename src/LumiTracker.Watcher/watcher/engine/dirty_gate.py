"""Packed sampling for negative, temporally idle recognition regions."""

import numpy as np


class DirtyGate:
    def __init__(self, clock, threshold=2.5, refresh_time=0.25, local_threshold=8.0):
        self.clock = clock
        self.threshold = threshold
        self.refresh_time = refresh_time
        self.local_threshold = local_threshold
        self.records = {}
        self.samples = {}
        self.frame = None
        self._packed_keys = None
        self._tasks_key = None
        self._snapshots_dirty = True
        self._mads = {}
        self._peaks = {}

    def Invalidate(self, owner=None):
        self._packed_keys = None
        self._snapshots_dirty = True
        if owner is None:
            self.records.clear()
            self.samples.clear()
            self._mads.clear()
            self._peaks.clear()
        else:
            for key in list(self.records):
                if key[0] is owner:
                    del self.records[key]
                    self.samples.pop(key, None)
                    self._mads.pop(key, None)
                    self._peaks.pop(key, None)

    def _Coordinates(self, box, shape):
        height, width = shape[:2]
        left, top = max(0, box.left), max(0, box.top)
        right, bottom = min(width, box.right), min(height, box.bottom)
        if right <= left or bottom <= top:
            return np.empty(0, dtype=np.intp), np.empty(0, dtype=np.intp)
        nx, ny = (32, 4) if (right - left) > 4 * (bottom - top) else (8, 8)
        xs = np.linspace(left, right - 1, nx).astype(np.intp)
        ys = np.linspace(top, bottom - 1, ny).astype(np.intp)
        return np.repeat(ys, nx), np.tile(xs, ny)

    def Prepare(self, frame, tasks):
        self.frame = frame
        tasks_key = (tuple(tasks), frame.shape[:2])
        if self._packed_keys is None or self._tasks_key != tasks_key:
            self._BuildPlan(frame, tasks)
            self._tasks_key = tasks_key
        if not self._packed_keys:
            return
        if self._snapshots_dirty:
            self._snapshots = np.concatenate([self.records[key]["snapshot"] for key in self._packed_keys])
            self._snapshots_dirty = False
        packed = frame[self._ys, self._xs, :3].astype(np.int16)
        difference = np.abs(packed - self._snapshots).sum(axis=1)
        totals = np.add.reduceat(difference, self._offsets)
        mads = totals / self._denominators
        peaks = np.maximum.reduceat(difference, self._offsets) / 3.0
        for key, span, mad, peak in zip(self._packed_keys, self._spans, mads, peaks):
            self.samples[key] = packed[span]
            self._mads[key] = mad
            self._peaks[key] = peak

    def _BuildPlan(self, frame, tasks):
        self.samples = {}
        self._mads = {}
        self._peaks = {}
        keys, ys, xs, lengths = [], [], [], []
        for task in tasks:
            for name, box in task.DirtyRegions():
                if box is None:
                    continue
                key = (task, name)
                geometry = (box.left, box.top, box.right, box.bottom, frame.shape[:2])
                record = self.records.get(key)
                if record is None or record["geometry"] != geometry:
                    self._packed_keys = None
                    y, x = self._Coordinates(box, frame.shape)
                    record = dict(geometry=geometry, ys=y, xs=x, negative=False,
                                  snapshot=None, evaluated=None, dependencies=None)
                    self.records[key] = record
                if not record["negative"] or len(record["ys"]) == 0:
                    continue
                keys.append(key)
                ys.append(record["ys"])
                xs.append(record["xs"])
                lengths.append(len(record["ys"]))
        self._packed_keys = tuple(keys)
        if keys:
            self._ys, self._xs = np.concatenate(ys), np.concatenate(xs)
            self._offsets = np.cumsum([0] + lengths[:-1])
            self._denominators = np.asarray(lengths) * 3
            self._spans = [slice(offset, offset + length) for offset, length in zip(self._offsets, lengths)]
            self._snapshots_dirty = True

    def _Sample(self, owner, name, box, frame):
        key = (owner, name)
        record = self.records.get(key)
        geometry = (box.left, box.top, box.right, box.bottom, frame.shape[:2])
        if record is None or record["geometry"] != geometry:
            self._packed_keys = None
            self.samples.pop(key, None)
            self._mads.pop(key, None)
            self._peaks.pop(key, None)
            y, x = self._Coordinates(box, frame.shape)
            record = dict(geometry=geometry, ys=y, xs=x, negative=False,
                          snapshot=None, evaluated=None, dependencies=None)
            self.records[key] = record
        sample = self.samples.get(key) if self.frame is frame else None
        if sample is None:
            sample = frame[record["ys"], record["xs"], :3].astype(np.int16)
        return record, sample

    def CanSkip(self, owner, name, box, frame, idle, dependencies=None, max_age=None):
        if not idle or box is None:
            return False
        record, sample = self._Sample(owner, name, box, frame)
        now = self.clock.PerfCounter()
        if (not record["negative"] or record["snapshot"] is None
                or record["dependencies"] != dependencies or sample.size == 0):
            return False
        age = now - record["evaluated"]
        limit = self.refresh_time if max_age is None else max_age
        if not 0 <= age < limit:
            return False
        mad = self._mads.get((owner, name)) if self.frame is frame else None
        peak = self._peaks.get((owner, name)) if self.frame is frame else None
        if mad is None:
            difference = np.abs(sample - record["snapshot"])
            mad = np.mean(difference)
            peak = np.max(np.mean(difference, axis=1))
        # A localized digit onset must not disappear inside a wide ROI average.
        return mad < self.threshold and peak < self.local_threshold

    def Observe(self, owner, name, box, frame, negative, dependencies=None):
        if box is None or frame is None:
            return
        record, sample = self._Sample(owner, name, box, frame)
        if record["negative"] != negative:
            self._packed_keys = None
        record["negative"] = negative
        record["snapshot"] = sample.copy() if negative else None
        record["evaluated"] = self.clock.PerfCounter()
        record["dependencies"] = dependencies
        self._snapshots_dirty = True
