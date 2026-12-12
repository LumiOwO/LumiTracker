"""Uniform lifecycle and visual-only sampling helpers."""

import math
from typing import Protocol

from watcher.cv.feature import CropBox


class SensorBase(Protocol):
    def OnResize(self, width, height, ratio_type): ...

    def Reset(self, scope: str = "all"): ...

    def DirtyRegions(self, directive) -> tuple[tuple[str, CropBox], ...]: ...

    def Sense(self, frame, t, directive, obs): ...


class VisualSensor(SensorBase):
    """Shared implementation of the visual sensor lifecycle protocol."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.db = ctx.db
        self.frame_buffer = None
        self.dirty_gate = None
        self._timers = {}
        self._directive = None

    def OnResize(self, width, height, ratio_type):
        self.Reset()

    def Reset(self, scope: str = "all"):
        self._timers.clear()
        self.InvalidateDirtyCache()

    def DirtyRegions(self, directive) -> tuple[tuple[str, CropBox], ...]:
        return ()

    def Sense(self, frame, t, directive, obs):
        raise NotImplementedError()

    def ResolveRegion(self, region_type, client_width, client_height, ratio_type) -> CropBox:
        x, y, w, h = self.ctx.regions[ratio_type][region_type]
        left, top = round(client_width * x), round(client_height * y)
        return CropBox(left, top, left + round(client_width * w), top + round(client_height * h))

    def Crop(self, box):
        return self.frame_buffer[box.top:box.bottom, box.left:box.right]

    def Due(self, name, t, interval, phase=0.0, idle=True):
        tick = math.floor((t - phase + 1e-9) / interval)
        previous = self._timers.get(name)
        if previous is None or tick != previous or not idle:
            self._timers[name] = tick
            return True
        return False

    def InvalidateDirtyCache(self):
        if self.dirty_gate is not None:
            self.dirty_gate.Invalidate(self)

    def CanSkip(self, name, box, idle=None, dependencies=None, min_local_points=1, max_age=None):
        if not self.ctx.cfg.dirty_roi_gating or self.frame_buffer is None or self.dirty_gate is None:
            return False
        if idle is None:
            idle = self._directive is None or self._directive.idle_flags.get(self.idle_key, True)
        return self.dirty_gate.CanSkip(self, name, box, self.frame_buffer, idle, dependencies,
                                       min_local_points=min_local_points, max_age=max_age)

    def ObserveRegion(self, name, box, negative, dependencies=None):
        if self.dirty_gate is not None:
            self.dirty_gate.Observe(self, name, box, self.frame_buffer, negative, dependencies)

    def SetFrameBuffer(self, frame):
        self.frame_buffer = frame
        if self.ctx.observer is not None:
            self.ctx.observer.OnTaskFrame(self, frame)

    def Begin(self, frame, directive):
        self._directive = directive
        self.SetFrameBuffer(frame)
