from .base import GameState, EGameState
from ..config import override
from ..enums import ERegionType, ETurn
import numpy as np

class GameStateStartingHand(GameState):
    def __init__(self, frame_manager):
        super().__init__(frame_manager)

    @override
    def GetState(self):
        return EGameState.StartingHand

    @override
    def CollectTasks(self):
        tasks = [
            self.task_registry.GameStart,
            self.task_registry.GameOver,
            self.task_registry.StartingHand,
            self.task_registry.Round,
            self.task_registry.CardBack,
            ]
        if not self.task_registry.GameStart.filter.PrevSignalHasLeft():
            tasks.append(self.task_registry.AllCharacters)
        return tasks

    @override
    def Next(self):
        if not self.fm.game_started:
            state = EGameState.GameNotStarted
        elif (self.fm.round > 0) or (self.fm.my_card_back.size > 0
                                   and (self.fm.op_card_back.size > 0 or self.fm.turn != ETurn.Null)):
            state = EGameState.ActionPhase
        else:
            state = self.GetState()
        return state

    @override
    def OnEnter(self, from_state):
        self.task_registry.Reset()
        self.task_registry.AllCharacters.SetRegionType(ERegionType.CharVS)
        self.fm.StartNewGame()

    @override
    def OnExit(self, to_state):
        if to_state == EGameState.ActionPhase:
            if self.fm.round > 1 and all(card == -1 for card in self.task_registry.StartingHand.cards):
                self.task_registry.StartingHand.Reset()
            else:
                self.task_registry.StartingHand.Flush()
