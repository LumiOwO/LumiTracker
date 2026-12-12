"""Global character confirmation."""

from watcher.enums import EGameEvent
from watcher.logic.base import LogicTracker
from watcher.logic.stream_filter import StreamFilter, DEFAULT_PROFILE, CHAR_IN_GAME_FALLBACK_PROFILE


class CharactersTracker(LogicTracker):
    name = "Characters"

    def __init__(self, machine):
        self.machine = machine
        self.Reset()

    def Reset(self, scope="match", directive=None):
        if scope == "match":
            self.characters = [-1] * 6
            self.char_filters = [StreamFilter(-1, ctx=self.machine, **DEFAULT_PROFILE) for _ in range(6)]
            self.fallback_filters = [StreamFilter(-1, ctx=self.machine, **CHAR_IN_GAME_FALLBACK_PROFILE) for _ in range(6)]
            self.my_characters_emitted = self.op_characters_emitted = False
        elif scope == "rollback":
            for flt in (*self.char_filters, *self.fallback_filters):
                flt.Reset()

    def Step(self, ctx):
        obs = ctx.obs
        for samples, filters in ((obs.char_vs, self.char_filters), (obs.char_ingame, self.fallback_filters)):
            for slot, card, dist, quality in samples:
                if self.characters[slot] >= 0:
                    continue
                signal = filters[slot].Filter(card, dist, quality)
                if signal >= 0:
                    self.characters[slot] = signal
        my_ready = all(card >= 0 for card in self.characters[:3])
        op_ready = all(card >= 0 for card in self.characters[3:])
        if op_ready:
            self.machine.op_characters = list(self.characters[3:])
        if my_ready and not self.my_characters_emitted:
            self.my_characters_emitted = True
            self.machine.EmitEvent(EGameEvent.MyCharacters, cards=list(self.characters[:3]))
        if my_ready and op_ready and not self.op_characters_emitted:
            self.op_characters_emitted = True
            self.machine.EmitEvent(EGameEvent.OpCharacters, cards=list(self.characters))

    def FillDirective(self, machine, directive):
        directive.char_mode = ("ingame" if machine.state_name == "ActionPhase" else "vs"
                               if machine.state_name == "StartingHand" and not machine.game_start_filter.PrevSignalHasLeft()
                               else "none")
        directive.unknown_char_slots = tuple(i for i, card in enumerate(self.characters) if card < 0)
