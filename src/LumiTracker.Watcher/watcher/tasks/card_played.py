from .base import TaskBase
from ..stream_filter import StreamFilter

from ..enums import EAnnType, EGameEvent, ERegionType, ETurn
from ..config import override
from ..feature import ActionCardHandler, CropBox, CardName
from ..image_io import SaveImage
from ..stream_filter import StreamFilter

import numpy as np
import logging
import os

class CardPlayedTask(TaskBase):
    def __init__(self, frame_manager=None, is_op=False, ctx=None):
        super().__init__(frame_manager, ctx=ctx)
        self.event_type   = EGameEvent.OpPlayed if is_op else EGameEvent.MyPlayed
        self.card_handler = ActionCardHandler(self.event_type, ctx=self.ctx)
        self.Reset()
    
    @override
    def Reset(self):
        self.filter = StreamFilter(ctx=self.ctx, null_val=-1)

    @override
    def OnResize(self, client_width, client_height, ratio_type):
        region_type = ERegionType.OpPlayed if self.event_type == EGameEvent.OpPlayed else ERegionType.MyPlayed
        box = self.ctx.regions[ratio_type][region_type]
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])
        self.card_handler.OnResize(CropBox(left, top, left + width, top + height))

    def DetectCard(self):
        self._updated_this_tick = False
        if (self.event_type == EGameEvent.OpPlayed) and (self.fm.turn != ETurn.Op):
            self.card_handler.region_buffer = None
            return -1, 100
        if (self.event_type == EGameEvent.MyPlayed) and (self.fm.turn != ETurn.My):
            self.card_handler.region_buffer = None
            return -1, 100

        card_id, dist, dists = self.card_handler.Update(self.frame_buffer, self.db)
        self._updated_this_tick = True
        if self.ctx.cfg.DEBUG and False:
            # if (self.event_type == EGameEvent.MyPlayed) and True: #(card_id != -1):
                # SaveImage(self.card_handler.region_buffer, os.path.join(self.ctx.cfg.debug_dir, "save", f"{self.event_type.name}{self.fm.frame_count}.png"))
            if (True) and (card_id != -1):
                self.ctx.LogDebug(info=f'{dists=}, {self.event_type.name}: {CardName(card_id, self.db)}')
        return card_id, dist

    @override
    def Tick(self):
        card_id, dist = self.DetectCard()
        card_id = self.filter.Filter(card_id, dist=dist)
        self.card_id_signal = card_id

        if card_id >= 0:
            self.ctx.EmitEvent(self.event_type,
                card_id=card_id,
                name=CardName(card_id, self.db),
                )

        if self.ctx.cfg.DEBUG_SAVE and self._updated_this_tick:
            image = self.card_handler.region_buffer
            SaveImage(image, os.path.join(self.ctx.cfg.debug_dir, "save", f"{self.event_type.name}{self.fm.frame_count}.png"))
