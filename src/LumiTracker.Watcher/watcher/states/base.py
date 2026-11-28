import enum
from abc import ABC, abstractmethod


class EGameState(enum.Enum):
    GameNotStarted  = 0
    StartingHand    = enum.auto()
    ActionPhase     = enum.auto()
    NatureAndWisdom = enum.auto()

class GameState(ABC):
    def __init__(self, frame_manager):
        self.fm = frame_manager
        self.ctx = frame_manager.ctx
        self.task_registry = frame_manager.task_registry
    
    @abstractmethod
    def GetState(self):
        raise NotImplementedError()
    
    @abstractmethod
    def CollectTasks(self):
        raise NotImplementedError()
    
    @abstractmethod
    def Next(self):
        raise NotImplementedError()
    
    def OnEnter(self, from_state):
        pass

    def OnExit(self, to_state):
        pass
