from .base import TaskBase
from ..stream_filter import StreamFilter, CARD_PLAYED_PROFILE

from ..enums import EAnnType, EGameEvent, ERegionType, ETurn
from ..config import override
from ..feature import ActionCardHandler, CropBox, CardName
from ..image_io import SaveImage

import numpy as np
import logging
import os

class CardPlayedTask(TaskBase):
    def __init__(self, frame_manager=None, is_op=False, ctx=None):
        super().__init__(frame_manager, ctx=ctx)
        self.event_type   = EGameEvent.OpPlayed if is_op else EGameEvent.MyPlayed
        self.expected_turn = ETurn.Op if is_op else ETurn.My
        self.card_handler = ActionCardHandler(self.event_type, ctx=self.ctx)
        self.Reset()
    
    @override
    def Reset(self):
        self.InvalidateDirtyCache()
        self.filter = StreamFilter(ctx=self.ctx, null_val=-1, **CARD_PLAYED_PROFILE)
        self.card_id_signal = -1
        self.pending_card = -1
        self.pending_t = None
        self._candidate_turn_epochs = {}
        self._last_tick_time = None
        self._detection_mode = None

    @override
    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        region_type = ERegionType.OpPlayed if self.event_type == EGameEvent.OpPlayed else ERegionType.MyPlayed
        box = self.ctx.regions[ratio_type][region_type]
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])
        self.card_handler.OnResize(CropBox(left, top, left + width, top + height))

    def DetectCard(self):
        self._updated_this_tick = False
        self._detection_mode = self._DetectionMode()
        if self._detection_mode is None:
            self.card_handler.region_buffer = None
            return -1, 100
        dependencies = (self.fm.turn, self._detection_mode, self._TrailingCandidate())
        box = self.card_handler.crop_box
        if self.CanSkip("main", box, dependencies=dependencies):
            return -1, 100
        card_id, dist, dists = self.card_handler.Update(self.frame_buffer, self.db)
        self.ObserveRegion("main", box, card_id < 0, dependencies=dependencies)
        self._updated_this_tick = True
        if self.ctx.cfg.DEBUG and False:
            # if (self.event_type == EGameEvent.MyPlayed) and True: #(card_id != -1):
                # SaveImage(self.card_handler.region_buffer, os.path.join(self.ctx.cfg.debug_dir, "save", f"{self.event_type.name}{self.fm.frame_count}.png"))
            if (True) and (card_id != -1):
                self.ctx.LogDebug(info=f'{dists=}, {self.event_type.name}: {CardName(card_id, self.db)}')
        # Fresh owned evidence retains trailing eligibility across raw-turn jitter.
        if self._detection_mode == "leading" and card_id >= 0 and card_id == self._TrailingCandidate():
            self._detection_mode = "trailing"
        if self._detection_mode == "trailing" and card_id != self._TrailingCandidate():
            return -1, 100
        return card_id, dist

    def _DetectionMode(self):
        if self.fm.turn == self.expected_turn:
            return "normal"
        registry = getattr(self.fm, "task_registry", None)
        raw_turn = getattr(getattr(registry, "Round", None), "raw_turn", ETurn.Null)
        if raw_turn == self.expected_turn:
            return "leading"
        if self._TrailingCandidate() >= 0:
            return "trailing"
        return None

    def _TrailingCandidate(self):
        elapsed = self.ctx.clock.PerfCounter() - getattr(self.fm, "turn_changed_at", -float("inf"))
        dominant = self.filter.DominantCandidate()
        if (0 <= elapsed <= 0.45 and dominant >= 0
                and self._candidate_turn_epochs.get(dominant) == getattr(self.fm, "turn_epoch", 0) - 1):
            return dominant
        return -1

    def DirtyRegions(self):
        return [("main", self.card_handler.crop_box)]

    @override
    def Tick(self):
        now = self.ctx.clock.PerfCounter()
        if self._last_tick_time is not None and now < self._last_tick_time:
            self.Reset()
        self._last_tick_time = now
        emitted = []
        if self.pending_card >= 0:
            if now - self.pending_t > 0.65:
                self.pending_card = -1
                self.pending_t = None
            elif self.fm.turn == self.expected_turn:
                emitted.append(self.pending_card)
                self.filter.HoldConfirmed(self.pending_card)
                self.pending_card = -1
                self.pending_t = None
        card_id, dist = self.DetectCard()
        raw_card = card_id
        trailing_card = self._TrailingCandidate()
        card_id = self.filter.Filter(card_id, dist=dist, quality=getattr(self.card_handler, "quality", None))
        if self._detection_mode == "normal" and raw_card >= 0:
            self._candidate_turn_epochs[raw_card] = getattr(self.fm, "turn_epoch", 0)
        self._candidate_turn_epochs = {candidate: epoch for candidate, epoch in self._candidate_turn_epochs.items()
                                       if candidate in self.filter._records}

        if card_id >= 0:
            if self._detection_mode == "leading" and card_id != trailing_card:
                self.pending_card = card_id
                self.pending_t = now
            elif (self._detection_mode == "normal"
                    or (self._detection_mode == "trailing" and card_id == trailing_card)):
                emitted.append(card_id)
        self.card_id_signal = emitted[-1] if emitted else -1
        for card_id in emitted:
            self.ctx.EmitEvent(self.event_type,
                card_id=card_id,
                name=CardName(card_id, self.db),
                )

        if self.ctx.cfg.DEBUG_SAVE and self._updated_this_tick:
            image = self.card_handler.region_buffer
            SaveImage(image, os.path.join(self.ctx.cfg.debug_dir, "save", f"{self.event_type.name}{self.fm.frame_count}.png"))
