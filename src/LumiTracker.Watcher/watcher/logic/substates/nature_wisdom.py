"""Nature and Wisdom selection substate."""

from watcher.enums import EActionCard, ETurn
from watcher.logic.base import SubstateBase
from watcher.logic.stream_filter import StreamFilter, PHASE_PROFILE
from watcher.logic.trackers.card_select import CardSelectHelper
from watcher.logic.trackers.card_flow import CardFlowLogic


class NatureWisdomSubstate(SubstateBase):
    name = "NatureAndWisdom"
    paused_trackers = ("Played", "CardFlow", "Tuning")

    def __init__(self, machine):
        self.machine = machine
        self.nature_draw = CardSelectHelper(machine)
        self.nature_select = CardSelectHelper(machine)
        self.nature_count = CardFlowLogic(machine, need_dump=False, respect_board_guard=False)
        self.phase_filter = StreamFilter("Null", ctx=machine, **PHASE_PROFILE)
        self.OnEnter(None)

    def ShouldEnter(self, ctx):
        return ctx.signals.get("my_played", -1) == EActionCard.NatureAndWisdom.value

    def Reset(self, scope="match", directive=None):
        if scope == "match":
            self.OnEnter(None)
        if scope in ("match", "rollback"):
            self.phase_filter.Reset()
            for select in (self.nature_draw, self.nature_select):
                for flt in select.filters:
                    flt.Reset()
        if scope in ("match", "resize", "rollback"):
            self.nature_count.Reset()

    def OnExit(self, machine, directive, forced=False):
        if forced:
            self.nature_select.Reset()
        else:
            self.nature_select.Flush()

    def OnEnter(self, ctx):
        self.stage = "Draw"
        self.drawn_card = -1
        self.drawn_end_t = None
        self._enter_round = self.machine.round
        self._last_progress_t = self.machine.clock.t
        self._turn_since = self._count_since = self._count_cards = None
        self.forced_exit = False
        self.nature_draw.Reset()
        self.nature_count.Reset()
        self.nature_select.Reset()

    def Step(self, ctx):
        obs, raw_turn, directive = ctx.obs, ctx.raw_turn, ctx.directive
        now = obs.t
        if self.stage == "Draw":
            self.nature_draw.Observe(obs)
        elif self.stage == "Count":
            self.nature_count.Observe(obs)
        else:
            self.nature_select.Observe(obs)
        phase = self.phase_filter.Filter(obs.game_phase, obs.game_phase_dist)
        if phase == "Action" or self.machine.round > self._enter_round:
            return True
        if self.stage == "Select":
            if obs.center_count > 0:
                self._last_progress_t = now
            if raw_turn != ETurn.Null:
                if self._turn_since is None:
                    self._turn_since = now
                elif now - self._turn_since >= 0.25:
                    return True
            else:
                self._turn_since = None
        timeout = 10.0 if self.stage == "Select" else 15.0
        if now - self._last_progress_t >= timeout:
            self.forced_exit = True
            return True
        if self.stage == "Draw":
            if self.drawn_card < 0:
                if self.nature_draw.cards[0] >= 0:
                    self.drawn_card = self.nature_draw.cards[0]
                    self.nature_draw.Flush(need_reset=False)
                    self.drawn_end_t = now
            elif not self.nature_draw.filters[0].PrevSignalHasLeft():
                self.drawn_end_t = now
            elif now - self.drawn_end_t >= 0.15:
                self.stage = "Count"
                self._last_progress_t = now
                self.nature_count.Reset()
        elif self.stage == "Count":
            count = self.nature_count.signaled_num_cards
            cards, valid = self.nature_count.GetRecordedCards(count)
            if not count or not valid:
                self._count_cards = self._count_since = None
            else:
                if cards != self._count_cards:
                    self._count_cards, self._count_since = list(cards), now
                if self.drawn_card in cards or now - self._count_since >= 0.25:
                    self.stage = "Select"
                    self._last_progress_t = now
                    self.nature_select.Reset(count, cards)
                    self.nature_count.Reset()

    def FillDirective(self, machine, directive):
        directive.need_game_phase = directive.need_center = True
        directive.center_respect_board_guard = False
        directive.idle_flags["game_phase"] = self.phase_filter.IsIdle()
        select = self.nature_draw if self.stage == "Draw" else self.nature_select
        directive.idle_flags["center"] = (self.nature_count.filter.IsIdle() if self.stage == "Count"
                                           else all(flt.IsIdle() for flt in select.filters))
