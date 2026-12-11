from .card_flow import CenterCropTask

from ..enums import EGameEvent
from ..config import override
from ..feature import CardName, Counter
from ..stream_filter import StreamFilter, FAST_PROFILE

class CardSelectTask(CenterCropTask):
    def __init__(self, frame_manager=None, n_cards=1, prev_cards=None, is_starting_hand=False, ctx=None):
        super().__init__(frame_manager, ctx=ctx)
        self.n_cards     = n_cards
        self.prev_counts = None
        self.cards       = []
        self.filters     = []
        self.is_starting_hand = is_starting_hand
        
        prev_cards = [] if prev_cards is None else prev_cards
        self._Reset(n_cards, prev_cards)

    def _Reset(self, n_cards, prev_cards):
        super().Reset()
        self._last_tick_time = None
        self.n_cards     = n_cards
        self.prev_counts = Counter(prev_cards)
        self.cards   = [-1 for _ in range(self.n_cards)]
        self.filters = [StreamFilter(ctx=self.ctx, null_val=-1, **FAST_PROFILE) for _ in range(self.n_cards)]

    @override
    def Reset(self):
        self.InvalidateDirtyCache()
        self._Reset(self.n_cards, [])

    @override
    def Tick(self):
        now = self.ctx.clock.PerfCounter()
        if self._last_tick_time is not None and now < self._last_tick_time:
            super().Reset()
            for flt in self.filters:
                flt.Reset()
        self._last_tick_time = now
        bboxes, costs = self.DetectCenterCards()
        valid = (len(bboxes) == self.n_cards)
        if valid:
            handlers, results = self._RecognizeCenterSlots(bboxes, costs, now)
        else:
            self._ClearSlotReuseCache()
            self._last_l1_cache = None

        for i in range(self.n_cards):
            if valid:
                card_id, dist, dists = results[i]
                quality = handlers[i].quality
            else:
                card_id = -1
                dist = 0
                quality = None

            card_id = self.filters[i].Filter(card_id, dist=dist, quality=quality)

            # record last detected card_id
            if card_id >= 0:
                self.cards[i] = card_id
        
        if self.ctx.cfg.DEBUG and valid and False:
            self.ctx.LogDebug(
                cards=self.cards,
                names=[CardName(card, self.db) for card in self.cards])
    
    def Flush(self, need_reset=True):
        cur_counts = Counter(self.cards)
        if -1 in cur_counts and not self.is_starting_hand:
            del cur_counts[-1]
            self.ctx.LogError(
                info="[CardSelect] Some cards are not detected!", 
                detected=self.cards)

        diff   = cur_counts - self.prev_counts
        drawn  = []
        create = []
        # self.ctx.LogDebug(diff=f"{diff}")
        for card_id, count in diff.items():
            if count > 0:
                drawn  += [card_id] * count
            elif count < 0 and not (self.prev_counts and -1 in self.cards):
                create += [card_id] * (-count)

        if self.is_starting_hand:
            drawn = list(self.cards)
        if drawn:
            self.ctx.EmitEvent(EGameEvent.MyDrawn,
                cards=drawn,
                names=[CardName(card, self.db) for card in drawn])
            if self.is_starting_hand:
                self.fm.starting_hand = drawn
        if create:
            self.ctx.EmitEvent(EGameEvent.MyCreateDeck,
                cards=create,
                from_hand=True,
                names=[CardName(card, self.db) for card in create])

        if need_reset:
            self.Reset()
