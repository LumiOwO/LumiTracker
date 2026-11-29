import time
from datetime import datetime

_perf_counter = time.perf_counter
_now = datetime.now


def PerfCounter():
    return _perf_counter()


def Now():
    return _now()


def SetClock(perf_counter=None, now=None):
    global _perf_counter, _now
    _perf_counter = time.perf_counter if perf_counter is None else perf_counter
    _now = datetime.now if now is None else now


def ResetClock():
    SetClock()


class FrameTimings:
    """Debug summaries use real elapsed time, independent of SetClock()."""

    def __init__(self, ctx, component):
        self.ctx = ctx
        self.component = component
        self.enabled = ctx is not None and ctx.cfg.DEBUG
        self.started = time.perf_counter()
        self.samples = {}
        self.counts = {}

    def Add(self, name, seconds):
        if not self.enabled:
            return
        count, total, maximum = self.samples.get(name, (0, 0.0, 0.0))
        self.samples[name] = (count + 1, total + seconds, max(maximum, seconds))

    def Count(self, name):
        if self.enabled:
            self.counts[name] = self.counts.get(name, 0) + 1

    def Report(self, **details):
        if not self.enabled:
            return
        now = time.perf_counter()
        if now - self.started < self.ctx.cfg.LOG_INTERVAL:
            return
        stages = {name: {"count": count, "mean": round(total * 1000 / count, 3),
                         "max": round(maximum * 1000, 3)}
                  for name, (count, total, maximum) in self.samples.items()}
        self.ctx.LogDebug(info="LiveCaptureTiming", component=self.component,
                          interval_seconds=round(now - self.started, 3), stages_ms=stages,
                          counts=self.counts, **details)
        self.started = now
        self.samples = {}
        self.counts = {}
