from collections import deque
from dataclasses import dataclass
import math

import time
from types import SimpleNamespace

default_clock = SimpleNamespace(PerfCounter=time.perf_counter)
from watcher.config import cfg


DEFAULT_PROFILE = {
    "window_time": 0.80, "confirm_time": 0.24, "max_dt": 0.10,
    "strict_weight": 1.35, "min_frames": 2, "leave_time": 0.25,
    "allow_preempt_distinct": False,
}
CHAR_VS_PROFILE = {**DEFAULT_PROFILE, "max_dt": 0.25}
CARD_PLAYED_PROFILE = {**DEFAULT_PROFILE, "window_time": 0.60, "confirm_time": 0.10,
                       "leave_time": 0.15, "allow_preempt_distinct": True}
CARD_FLOW_PROFILE = {**DEFAULT_PROFILE, "window_time": 0.60, "confirm_time": 0.075, "leave_time": 0.12}
PHASE_PROFILE = {**DEFAULT_PROFILE, "window_time": 0.50, "confirm_time": 0.12, "leave_time": 0.20}
TURN_PROFILE = {**DEFAULT_PROFILE, "window_time": 0.50, "confirm_time": 0.12, "leave_time": 0.15}
ROUND_PROFILE = {**DEFAULT_PROFILE, "confirm_time": 0.22, "leave_time": 0.60}
FAST_PROFILE = {**DEFAULT_PROFILE, "window_time": 0.40, "confirm_time": 0.10, "leave_time": 0.15}
CHAR_IN_GAME_FALLBACK_PROFILE = {
    **DEFAULT_PROFILE, "window_time": 1.60, "confirm_time": 0.50,
    "max_dt": 0.45, "min_frames": 3, "strict_weight": 1.25, "leave_time": 0.40,
}


@dataclass
class _Record:
    weighted_time: float = 0.0
    hit_frames: int = 0


class StreamFilter:
    def __init__(self, null_val, window_size=None, valid_count=None, cooldown=None,
                 window_min_count=None, ctx=None, *, window_time=None, confirm_time=None,
                 max_dt=0.10, strict_weight=1.25, min_frames=None, leave_time=None,
                 allow_preempt_distinct=False, nominal_dt=1.0 / 50.0):
        self.ctx = ctx
        self.clock = ctx.clock if ctx is not None else default_clock
        self.cfg = ctx.cfg if ctx is not None else cfg
        self.NULL_VAL = null_val
        self.nominal_dt = nominal_dt
        # Legacy frame-count options retain their nominal 50 Hz interpretation.
        self.window_time = self._ResolveTime(window_time, window_size, DEFAULT_PROFILE["window_time"])
        self.confirm_time = self._ResolveTime(confirm_time, valid_count, DEFAULT_PROFILE["confirm_time"])
        self.leave_time = self._ResolveTime(leave_time, cooldown, DEFAULT_PROFILE["leave_time"])
        self.min_frames = min_frames if min_frames is not None else (
            max(2, window_min_count) if window_min_count is not None else DEFAULT_PROFILE["min_frames"])
        self.max_dt = max_dt
        self.strict_weight = strict_weight
        self.allow_preempt_distinct = allow_preempt_distinct
        for name in ("window_time", "confirm_time", "max_dt", "strict_weight", "nominal_dt"):
            if not math.isfinite(getattr(self, name)) or getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive and finite")
        if not math.isfinite(self.leave_time) or self.leave_time < 0:
            raise ValueError("leave_time must be nonnegative and finite")
        if not isinstance(self.min_frames, int) or self.min_frames < 2:
            raise ValueError("min_frames must be an integer of at least two")
        self._window = deque()
        self._records = {}
        self.Reset()

    def _ResolveTime(self, seconds, frames, default):
        if seconds is not None:
            return seconds
        return frames * self.nominal_dt if frames is not None else default

    def _ClearWindow(self):
        self._window.clear()
        self._records.clear()

    def Reset(self):
        self._ClearWindow()
        self._prev_t = None
        self.value = self.NULL_VAL
        self._in_cooldown = False
        self._leave_elapsed = 0.0

    def _Accumulate(self, now, dt, value, dist, quality):
        weight = quality if quality is not None else (
            self.strict_weight if dist <= self.cfg.strict_threshold else 1.0)
        self._window.append((now, dt, value, weight))
        if value != self.NULL_VAL:
            record = self._records.setdefault(value, _Record())
            record.weighted_time += dt * weight
            record.hit_frames += 1
        cutoff = now - self.window_time
        while self._window and self._window[0][0] < cutoff:
            _, old_dt, old_value, old_weight = self._window.popleft()
            if old_value == self.NULL_VAL:
                continue
            record = self._records[old_value]
            record.weighted_time -= old_dt * old_weight
            record.hit_frames -= 1
            if record.hit_frames == 0:
                del self._records[old_value]

    def _TrySignal(self):
        if not self._records:
            return self.NULL_VAL
        best_val = max(self._records, key=lambda value: self._records[value].weighted_time)
        record = self._records[best_val]
        total_weight = sum(candidate.weighted_time for candidate in self._records.values())
        if (record.weighted_time + 1e-12 < self.confirm_time
                or record.hit_frames < self.min_frames
                or record.weighted_time <= 0.5 * total_weight + 1e-12):
            return self.NULL_VAL
        self.value = best_val
        self._in_cooldown = True
        self._leave_elapsed = 0.0
        self._ClearWindow()
        return best_val

    def Filter(self, value, dist=0, quality=None):
        now = self.clock.PerfCounter()
        if self._prev_t is not None and now < self._prev_t:
            self.Reset()
        dt = min(self.nominal_dt if self._prev_t is None else now - self._prev_t, self.max_dt)
        self._prev_t = now

        if self._in_cooldown:
            if value == self.value:
                self._leave_elapsed = 0.0
                self._ClearWindow()
                return self.NULL_VAL
            self._leave_elapsed += dt
            if self.allow_preempt_distinct:
                self._Accumulate(now, dt, value, dist, quality)
                signal = self._TrySignal()
                if signal != self.NULL_VAL:
                    return signal
            if self._leave_elapsed + 1e-12 >= self.leave_time:
                self._in_cooldown = False
                self.value = self.NULL_VAL
                self._leave_elapsed = 0.0
                if not self.allow_preempt_distinct:
                    self._ClearWindow()
            # A replacement sample was already accumulated above.
            return self.NULL_VAL

        self._Accumulate(now, dt, value, dist, quality)
        return self._TrySignal()

    def PrevSignalHasLeft(self):
        return not self._in_cooldown

    def HoldConfirmed(self, value):
        if value == self.NULL_VAL:
            raise ValueError("A confirmed signal cannot be the null value")
        # Restore emitted-identity suppression without creating candidate votes.
        self.value = value
        self._in_cooldown = True
        self._leave_elapsed = 0.0

    def IsIdle(self):
        return not self._in_cooldown and not self._records

    def HasPendingCandidate(self):
        return bool(self._records)

    def DominantCandidate(self):
        return max(self._records, key=lambda value: self._records[value].weighted_time,
                   default=self.NULL_VAL)
