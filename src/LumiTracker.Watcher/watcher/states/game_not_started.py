from .base import GameState, EGameState
from ..config import override
from ..enums import EGameEvent, ETurn

import numpy as np

class GameStateGameNotStarted(GameState):
    def __init__(self, frame_manager):
        super().__init__(frame_manager)
        self._ignore_mid_match_until = float("-inf")
        self._last_recovery_poll_t = float("-inf")
        self._last_t = None

    def _ClearRecoveryEvidence(self):
        self.fm.round = 0
        self.fm.turn = ETurn.Null
        self.fm.first_turn = ETurn.Null
        self.fm.match_state.mid_match_join = False
        self.fm.my_card_back = np.zeros((0,))
        self.fm.op_card_back = np.zeros((0,))
        self.fm.my_card_back_bgr = np.zeros((0,))
        self.fm.op_card_back_bgr = np.zeros((0,))
        self.task_registry.Round.Reset()
        self.task_registry.CardBack.Reset()

    def _CheckClock(self):
        now = self.ctx.clock.PerfCounter()
        if self._last_t is not None and now < self._last_t:
            self._ignore_mid_match_until = float("-inf")
            self._last_recovery_poll_t = float("-inf")
            self._ClearRecoveryEvidence()
        self._last_t = now
        return now

    @override
    def GetState(self):
        return EGameState.GameNotStarted

    @override
    def CollectTasks(self):
        now = self._CheckClock()
        tasks = [self.task_registry.GameStart]
        if now < self._ignore_mid_match_until:
            return tasks
        round_task, card_back = self.task_registry.Round, self.task_registry.CardBack
        if (now - self._last_recovery_poll_t >= 0.10 - 1e-9
                or round_task.filter.HasPendingCandidate()
                or round_task.turn_filter.HasPendingCandidate()
                or card_back.filter.HasPendingCandidate()
                or bool(card_back._calibration)):
            tasks.extend((round_task, card_back))
            self._last_recovery_poll_t = now
        return tasks

    @override
    def Next(self):
        now = self._CheckClock()
        if self.fm.game_started:
            state = EGameState.StartingHand
        elif (now >= self._ignore_mid_match_until
              and (self.fm.round >= 1 or (self.fm.turn != ETurn.Null and self.fm.my_card_back.size > 0))):
            state = EGameState.ActionPhase
        else:
            state = self.GetState()
        return state

    @override
    def OnEnter(self, from_state):
        now = self._CheckClock()
        if from_state != EGameState.GameNotStarted:
            self._ClearRecoveryEvidence()
            self.fm.board_guard.Reset()
            self._ignore_mid_match_until = now + 2.0
            self._last_recovery_poll_t = float("-inf")

    @override
    def OnExit(self, to_state):
        if to_state == EGameState.ActionPhase and not self.fm.game_started:
            fields = ("round", "turn", "my_card_back", "op_card_back", "my_card_back_bgr", "op_card_back_bgr")
            snapshot = [getattr(self.fm, name) for name in fields]
            self.task_registry.Reset()
            self.fm.StartNewGame()
            self.fm.game_started = True
            self.fm.match_state.mid_match_join = True
            for name, value in zip(fields, snapshot):
                setattr(self.fm, name, value)
            self.ctx.EmitEvent(EGameEvent.GameStart, info="Mid-match join detected", mid_match=True)
            if self.fm.round > 0:
                self.ctx.EmitEvent(EGameEvent.Round, info="Found Round Text", round=self.fm.round)
