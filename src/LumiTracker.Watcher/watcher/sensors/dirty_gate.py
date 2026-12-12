"""Packed sampling for negative, temporally idle recognition regions."""

import numpy as np


class DirtyGate:
    def __init__(self, clock, threshold=2.5, refresh_time=0.25, local_threshold=8.0):
        self.clock = clock
        self.threshold = threshold
        self.refresh_time = refresh_time
        self.local_threshold = local_threshold
        self.records = {}
        self._plan_cache = {}
        self.samples = {}
        self.frame = None
        self._packed_keys = None
        self._regions_key = None
        self._key_to_span = {}
        self._snapshots_dirty = True
        self._mads = {}
        self._local_counts = {}

    def Invalidate(self, owner=None):
        self._packed_keys = None
        self._snapshots_dirty = True
        if owner is None:
            self._plan_cache.clear()
            self.records.clear()
            self.samples.clear()
            self._mads.clear()
            self._local_counts.clear()
        else:
            for key in list(self.records):
                if key[0] is owner:
                    del self.records[key]
                    self.samples.pop(key, None)
                    self._mads.pop(key, None)
                    self._local_counts.pop(key, None)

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

    def Prepare(self, frame, active_regions):
        self.frame = frame
        if self._packed_keys is None or not self._SameRegions(frame, active_regions):
            self._BuildPlan(frame, active_regions)
            self._regions_key = ([(owner, name, box.left, box.top, box.right, box.bottom)
                                  for owner, name, box in active_regions if box is not None], frame.shape)
        if not self._packed_keys:
            return
        if self._snapshots_dirty:
            self._snapshots = np.concatenate([self.records[key]["snapshot"] for key in self._packed_keys])
            self._snapshots_dirty = False
        if frame.flags["C_CONTIGUOUS"]:
            packed = frame.reshape(-1)[self._flat_channels].reshape(-1, 3).astype(np.int16)
        else:
            packed = frame[self._ys, self._xs, :3].astype(np.int16)
        d = np.abs(packed - self._snapshots)
        difference = d[:, 0] + d[:, 1] + d[:, 2]
        totals = np.add.reduceat(difference, self._offsets)
        mads = totals / self._denominators
        local_counts = np.add.reduceat((difference >= self.local_threshold * 3.0).view(np.uint8), self._offsets)
        for key, span, mad, local_count in zip(self._packed_keys, self._spans, mads, local_counts):
            self.samples[key] = packed[span]
            self._mads[key] = float(mad)
            self._local_counts[key] = int(local_count)

    def _SameRegions(self, frame, active_regions):
        if self._regions_key is None or self._regions_key[1] != frame.shape:
            return False
        previous = self._regions_key[0]
        index = 0
        for owner, name, box in active_regions:
            if box is None:
                continue
            if index >= len(previous):
                return False
            old = previous[index]
            if (owner is not old[0] or name != old[1] or box.left != old[2] or box.top != old[3]
                    or box.right != old[4] or box.bottom != old[5]):
                return False
            index += 1
        return index == len(previous)

    def _BuildPlan(self, frame, active_regions):
        self.samples = {}
        self._mads = {}
        self._local_counts = {}
        keys, ys, xs, lengths = [], [], [], []
        for owner, name, box in active_regions:
            if box is None:
                continue
            key = (owner, name)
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
        cache_key = (frame.shape, tuple((key, self.records[key]["geometry"]) for key in keys))
        cached = self._plan_cache.get(cache_key)
        if cached is not None:
            (self._packed_keys, self._ys, self._xs, self._flat_channels, self._offsets,
             self._denominators, self._spans, self._key_to_span) = cached
            self._snapshots_dirty = True
            return
        self._packed_keys = tuple(keys)
        self._key_to_span = {}
        if keys:
            self._ys, self._xs = np.concatenate(ys), np.concatenate(xs)
            flat_idx = (self._ys * frame.shape[1] + self._xs) * frame.shape[2]
            self._flat_channels = (flat_idx[:, None] + np.arange(3)).ravel()
            self._offsets = np.cumsum([0] + lengths[:-1])
            self._denominators = np.asarray(lengths) * 3
            self._spans = [slice(offset, offset + length) for offset, length in zip(self._offsets, lengths)]
            self._key_to_span = dict(zip(keys, self._spans))
            self._snapshots_dirty = True
            if len(self._plan_cache) >= 64:
                self._plan_cache.pop(next(iter(self._plan_cache)))
            self._plan_cache[cache_key] = (self._packed_keys, self._ys, self._xs, self._flat_channels,
                                           self._offsets, self._denominators, self._spans, self._key_to_span)

    def _Sample(self, owner, name, box, frame):
        key = (owner, name)
        record = self.records.get(key)
        geometry = (box.left, box.top, box.right, box.bottom, frame.shape[:2])
        if record is None or record["geometry"] != geometry:
            self._packed_keys = None
            self.samples.pop(key, None)
            self._mads.pop(key, None)
            self._local_counts.pop(key, None)
            y, x = self._Coordinates(box, frame.shape)
            record = dict(geometry=geometry, ys=y, xs=x, negative=False,
                          snapshot=None, evaluated=None, dependencies=None)
            self.records[key] = record
        sample = self.samples.get(key) if self.frame is frame else None
        if sample is None:
            sample = frame[record["ys"], record["xs"], :3].astype(np.int16)
        return record, sample

    def CanSkip(self, owner, name, box, frame, idle, dependencies=None, max_age=None, min_local_points=1):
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
        local_count = self._local_counts.get((owner, name)) if self.frame is frame else None
        if mad is None:
            difference = np.abs(sample - record["snapshot"])
            mad = np.mean(difference)
            local_count = int(np.count_nonzero(np.mean(difference, axis=1) >= self.local_threshold))
        # A localized digit onset must not disappear inside a wide ROI average.
        return mad < self.threshold and local_count < min_local_points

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
        key = (owner, name)
        if negative and self._packed_keys is not None and key in self._key_to_span and not self._snapshots_dirty:
            self._snapshots[self._key_to_span[key]] = sample
        elif negative or key in self._key_to_span:
            self._snapshots_dirty = True
