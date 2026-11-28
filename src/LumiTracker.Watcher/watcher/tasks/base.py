from abc import ABC, abstractmethod
from types import SimpleNamespace

from ..context import RuntimeContext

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
