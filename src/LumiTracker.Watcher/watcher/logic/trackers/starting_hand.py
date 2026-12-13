"""Starting hand collection and transition flush."""

from watcher.logic.base import LogicTracker
from .card_select import CardSelectHelper


class StartingHandTracker(LogicTracker):
    name = "StartingHand"
    active_states = ("StartingHand",)

    def __init__(self, machine):
        self.select = CardSelectHelper(machine, 5, starting=True)

    def Reset(self, scope="match", directive=None):
        if scope == "match":
            self.select.Reset()
        elif scope == "rollback":
            for flt in self.select.filters:
                flt.Reset()
            self.select.ClearTimers()

    def Step(self, ctx):
        self.select.Observe(ctx.obs)

    def OnStateChange(self, old_state, new_state, directive):
        if old_state == "StartingHand" and new_state == "ActionPhase":
            if any(card >= 0 for card in self.select.cards):
                self.select.Flush()
            else:
                self.select.Reset()

    def FillDirective(self, machine, directive):
        directive.need_center = True
        directive.center_respect_board_guard = False
        directive.idle_flags["center"] = all(flt.IsIdle() for flt in self.select.filters)
