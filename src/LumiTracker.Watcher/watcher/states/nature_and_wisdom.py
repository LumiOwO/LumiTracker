from .base import GameState, EGameState
from ..config import override
from ..enums import EGamePhase, ETurn
from ..feature import CardName

import enum

class GameStateNatureAndWisdom(GameState):
    class EStage(enum.Enum):
        Draw   = 0
        Count  = enum.auto()
        Select = enum.auto()


    def __init__(self, frame_manager):
        super().__init__(frame_manager)
        self.stage      = self.EStage.Draw
        self.drawn_card = -1
        self.drawn_time = None
        self.num_select = 0

        self.Reset()

    @override
    def GetState(self):
        return EGameState.NatureAndWisdom

    @override
    def CollectTasks(self):
        # stage transition
        if self.stage == self.EStage.Draw:
            self.HandleDrawStage()
        elif self.stage == self.EStage.Count:
            self.HandleCountStage()
        elif self.stage == self.EStage.Select:
            self.HandleSelectStage()
        else:
            raise NotImplementedError()

        tasks = [
            self.task_registry.GameStart,
            self.task_registry.GameOver,
            self.task_registry.GamePhase,
            self.task_registry.Round,
            ]
        if self.stage == self.EStage.Draw:
            tasks.append(self.task_registry.NatureAndWisdom_Draw)
        elif self.stage == self.EStage.Count:
            tasks.append(self.task_registry.NatureAndWisdom_Count)
        elif self.stage == self.EStage.Select:
            tasks.append(self.task_registry.NatureAndWisdom_Select)
        else:
            raise NotImplementedError()

        return tasks

    @override
    def Next(self):
        now = self.ctx.clock.PerfCounter()
        if self._last_t is not None and now < self._last_t:
            self._last_progress_t = now
            self._turn_since = None
        self._last_t = now
        if not self.fm.game_started:
            return EGameState.GameNotStarted
        if (self.task_registry.GamePhase.phase_signal == EGamePhase.Action
                or self.fm.round > self._enter_round):
            return EGameState.ActionPhase
        if self.stage == self.EStage.Select and self.task_registry.Round.raw_turn != ETurn.Null:
            if self._turn_since is None:
                self._turn_since = now
            elif now - self._turn_since >= 0.25:
                return EGameState.ActionPhase
        else:
            self._turn_since = None
        if now - self._last_progress_t >= 25.0:
            self._forced_exit = True
            self.ctx.LogWarning(info="nature_and_wisdom_watchdog")
            return EGameState.ActionPhase
        return self.GetState()

    @override
    def OnEnter(self, from_state):
        self.Reset()
        self.ctx.LogDebug(info=f"[NatureAndWisdom] Stage: {self.EStage.Draw.name}")
    
    @override
    def OnExit(self, to_state):
        if to_state == EGameState.ActionPhase:
            if self._forced_exit:
                self.task_registry.NatureAndWisdom_Select.Reset()
            else:
                self.task_registry.NatureAndWisdom_Select.Flush()

    def Reset(self):
        self._enter_round = self.fm.round
        self._last_progress_t = self.ctx.clock.PerfCounter()
        self._last_t = self._last_progress_t
        self._turn_since = None
        self._count_since = None
        self._count_cards = None
        self._select_cards = None
        self._forced_exit = False
        self.stage       = self.EStage.Draw
        self.drawn_card  = -1
        self.drawn_end_t = None
        self.num_select  = 0
        self.task_registry.NatureAndWisdom_Draw.Reset()

    def HandleDrawStage(self):
        task = self.task_registry.NatureAndWisdom_Draw
        if self.drawn_card == -1:
            card_id = task.cards[0]
            if card_id != -1:
                task.Flush(need_reset=False)
                self.drawn_card = card_id
                self.drawn_end_t = self.ctx.clock.PerfCounter()
            return

        # wait until previous signal has left
        if not task.filters[0].PrevSignalHasLeft():
            self.drawn_end_t = self.ctx.clock.PerfCounter()
            return
        # wait for the drawn card to leave the center region
        WAIT_TIME = 0.15
        if self.ctx.clock.PerfCounter() - self.drawn_end_t < WAIT_TIME:
            return

        # To next stage
        self._last_progress_t = self.ctx.clock.PerfCounter()
        self.stage = self.EStage.Count
        self.task_registry.NatureAndWisdom_Count.Reset()
        self.ctx.LogDebug(
            info=f"[NatureAndWisdom] Stage: {self.EStage.Draw.name} ---> {self.EStage.Count.name}",
            drawn=CardName(self.drawn_card, self.fm.db)
            )

    def HandleCountStage(self):
        task = self.task_registry.NatureAndWisdom_Count
        num_cards = task.signaled_num_cards
        if num_cards <= 0:
            self._count_cards, self._count_since = None, None
            return

        cards, valid = task.GetRecordedCards(num_cards)
        if not valid:
            self._count_cards, self._count_since = None, None
            return
        now = self.ctx.clock.PerfCounter()
        if cards != self._count_cards:
            self._count_cards, self._count_since = list(cards), now
        if self.drawn_card not in cards:
            if now - self._count_since < 0.25:
                return
            self.ctx.LogWarning(info="nature_and_wisdom_draw_mismatch", drawn=self.drawn_card)
        self._last_progress_t = now

        # To next stage
        self.num_select = num_cards
        self.stage = self.EStage.Select
        self.task_registry.NatureAndWisdom_Select._Reset(num_cards, cards)
        task.Reset()
        self.ctx.LogDebug(
            info=f"[NatureAndWisdom] Stage: {self.EStage.Count.name} ---> {self.EStage.Select.name}",
            num_cards=num_cards, 
            initial=[CardName(card, self.fm.db) for card in cards]
            )

    def HandleSelectStage(self):
        cards = self.task_registry.NatureAndWisdom_Select.cards
        if cards != self._select_cards:
            self._select_cards = list(cards)
            self._last_progress_t = self.ctx.clock.PerfCounter()
