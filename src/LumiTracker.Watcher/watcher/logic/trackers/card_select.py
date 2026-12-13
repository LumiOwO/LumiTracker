"""Shared temporal selection and hand differences."""

from collections import Counter
from watcher.enums import EGameEvent
from watcher.logic.stream_filter import StreamFilter, FAST_PROFILE


class CardSelectHelper:
    STARTING_ABSENT_CLEAR_TIME = 0.25

    def __init__(self, engine, count=1, starting=False):
        self.engine = engine
        self.starting = starting
        self.Reset(count)

    def Reset(self, count=None, previous=()):
        self.n_cards = self.n_cards if count is None else count
        self.prev_counts = Counter(previous)
        self.cards = [-1] * self.n_cards
        self.filters = [StreamFilter(-1, ctx=self.engine, **FAST_PROFILE) for _ in self.cards]
        self._absent_since = [None] * self.n_cards

    def ClearTimers(self):
        self._absent_since = [None] * self.n_cards

    def Observe(self, obs):
        valid = obs.center_count == self.n_cards and len(obs.center_slots) == self.n_cards
        now = obs.t
        for i, flt in enumerate(self.filters):
            if valid and obs.center_slots[i][0] == -2:
                continue
            raw_card = obs.center_slots[i][0] if valid else -1
            card = flt.Filter(*(obs.center_slots[i] if valid else (-1, 0, None)))
            if card >= 0:
                self.cards[i] = card
                self._absent_since[i] = None
            elif self.starting and valid:
                if raw_card >= 0:
                    self._absent_since[i] = None
                elif self.cards[i] >= 0:
                    if self._absent_since[i] is None:
                        self._absent_since[i] = now
                    elif now - self._absent_since[i] >= self.STARTING_ABSENT_CLEAR_TIME:
                        self.cards[i] = -1
                        self._absent_since[i] = None
            else:
                self._absent_since[i] = None

    def Flush(self, need_reset=True):
        current = Counter(self.cards)
        if not self.starting:
            current.pop(-1, None)
        drawn, create = [], []
        for card in dict.fromkeys([*current, *self.prev_counts]):
            count = current[card] - self.prev_counts[card]
            if count > 0:
                drawn.extend([card] * count)
            elif count < 0 and not (self.prev_counts and -1 in self.cards):
                create.extend([card] * -count)
        if self.starting:
            drawn = list(self.cards)
        if drawn:
            self.engine.EmitEvent(EGameEvent.MyDrawn, cards=drawn)
            if self.starting:
                self.engine.starting_hand = drawn
        if create:
            self.engine.EmitEvent(EGameEvent.MyCreateDeck, cards=create, from_hand=True)
        if need_reset:
            self.Reset()
