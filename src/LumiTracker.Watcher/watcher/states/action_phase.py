from .base import GameState, EGameState
from ..config import override
from ..enums import EActionCard, ERegionType

class GameStateActionPhase(GameState):
    def __init__(self, frame_manager):
        super().__init__(frame_manager)

    @override
    def GetState(self):
        return EGameState.ActionPhase

    @override
    def CollectTasks(self):
        tasks = [
            self.task_registry.GameStart,
            self.task_registry.GameOver,
            self.task_registry.Round,
            self.task_registry.MyPlayed,
            self.task_registry.OpPlayed,
            self.task_registry.CardFlow,
            self.task_registry.ElementalTuning,
            self.task_registry.AllCharacters,
            ]
        if (self.fm.my_card_back.size == 0 or self.fm.op_card_back.size == 0):
            tasks.append(self.task_registry.CardBack)
        return tasks

    @override
    def Next(self):
        if not self.fm.game_started:
            state = EGameState.GameNotStarted
        elif self.task_registry.MyPlayed.card_id_signal == EActionCard.NatureAndWisdom.value:
            state = EGameState.NatureAndWisdom
        else:
            state = self.GetState()
        return state

    @override
    def OnEnter(self, from_state):
        self.task_registry.AllCharacters.SetRegionType(ERegionType.CharInGame)

    @override
    def OnExit(self, to_state):
        self.task_registry.ElementalTuning.Reset()
