from abc import ABC, abstractmethod
from types import SimpleNamespace

from ..context import RuntimeContext
from ..engine.dirty_gate import DirtyGate

class TaskBase(ABC):
    def __init__(self, frame_manager=None, ctx=None):
        if ctx is None:
            ctx = getattr(frame_manager, "ctx", None)
        if ctx is None:
            ctx = RuntimeContext(db=getattr(frame_manager, "db", None))
        self.ctx = ctx
        self.fm = frame_manager if frame_manager is not None else SimpleNamespace(db=ctx.db, ctx=ctx)
        self.db = ctx.db
        self.frame_buffer = None
        self.dirty_gate = getattr(frame_manager, "dirty_gate", None) or DirtyGate(ctx.clock)

    def InvalidateDirtyCache(self):
        self.dirty_gate.Invalidate(self)

    def DirtyRegions(self):
        box = getattr(self, "crop_box", None)
        return [("main", box)] if box is not None else []

    def FiltersAreIdle(self):
        if hasattr(self, "sensor_idle"):
            return self.sensor_idle
        filters = getattr(self, "filters", None)
        if filters is None:
            stream = getattr(self, "filter", None)
            filters = [] if stream is None else [stream]
        return all(stream.IsIdle() for stream in filters)

    def CanSkip(self, name, box, idle=None, dependencies=None):
        if not self.ctx.cfg.dirty_roi_gating or self.frame_buffer is None:
            return False
        if idle is None:
            idle = self.FiltersAreIdle()
        return self.dirty_gate.CanSkip(self, name, box, self.frame_buffer, idle, dependencies)

    def ObserveRegion(self, name, box, negative, dependencies=None):
        self.dirty_gate.Observe(self, name, box, self.frame_buffer, negative, dependencies)

    def CanThrottle(self, interval):
        return self.dirty_gate.CanSkip(self, "main", self.crop_box, self.frame_buffer,
                                       self.FiltersAreIdle(), max_age=interval)

    def SkipIdleTick(self):
        self.filter.Filter(self.filter.NULL_VAL)

    def SetFrameBuffer(self, frame_buffer):
        self.frame_buffer = frame_buffer
        if self.ctx.observer is not None:
            self.ctx.observer.OnTaskFrame(self, frame_buffer)

    def PreTick(self):
        pass

    def PostTick(self):
        pass

    @abstractmethod
    def Tick(self):
        raise NotImplementedError()

    @abstractmethod
    def OnResize(self, client_width, client_height, ratio_type):
        raise NotImplementedError()
    
    @abstractmethod
    def Reset(self):
        raise NotImplementedError()
