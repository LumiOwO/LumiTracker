from .base import TaskBase

from ..enums import EAnnType, ECtrlType, EGameEvent, ERegionType
from ..config import override
from ..feature import CropBox, ExtractFeature_Control
from ..image_io import SaveImage
from ..stream_filter import StreamFilter, DEFAULT_PROFILE

import cv2
from ..text_cv import MatchControlBanner

import numpy as np
import logging
import os

class GameStartTask(TaskBase):
    def __init__(self, frame_manager=None, ctx=None):
        super().__init__(frame_manager, ctx=ctx)
        self.event_type = EGameEvent.GameStart
        self.crop_box   = None  # init when resize
        self.Reset()

        # update every frame
        self.detected = False

    @override
    def Reset(self):
        self.InvalidateDirtyCache()
        self.filter = StreamFilter(ctx=self.ctx, null_val=False, **DEFAULT_PROFILE)

    @override
    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        box    = self.ctx.regions[ratio_type][ERegionType.GameStart]
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])

        self.crop_box = CropBox(left, top, left + width, top + height)

    @override
    def Tick(self):
        if self.CanSkip("main", self.crop_box):
            self.SkipIdleTick()
            return
        start, distance = self.DetectStart()
        dists = [distance]
        self.ObserveRegion("main", self.crop_box, not start)
        # self.ctx.LogDebug(start=start, dists=dists[0])
        start = self.filter.Filter(start, dists[0])

        self.detected = start

        if start:
            self.fm.game_started = True

            self.ctx.EmitEvent(self.event_type,
                info=f"Game Started, last dist in window = {dists[0]}",
                )
            if self.ctx.cfg.DEBUG_SAVE:
                box = self.crop_box
                SaveImage(self.frame_buffer[box.top:box.bottom, box.left:box.right],
                          os.path.join(self.ctx.cfg.debug_dir, "save", f"{self.event_type.name}.png"))

            if self.filter.PrevSignalHasLeft():
                self.Reset()

    def SkipIdleTick(self):
        self.detected = self.filter.Filter(False)

    def DetectStart(self):
        buffer = self.frame_buffer[
            self.crop_box.top  : self.crop_box.bottom,
            self.crop_box.left : self.crop_box.right
        ]

        if "ctrls_strips" in getattr(self.db, "templates", {}):
            identity, distance = MatchControlBanner(buffer, cv2.cvtColor(buffer, cv2.COLOR_BGR2GRAY), self.db.templates, [0])
            start, dists = identity == 0, [distance]
        else:
            feature = ExtractFeature_Control(buffer, ctx=self.ctx)
            ctrl_ids, dists = self.db.SearchByFeature(feature, EAnnType.CTRLS)
            start = (dists[0] <= self.ctx.cfg.strict_threshold) and (ctrl_ids[0] == ECtrlType.GAME_START.value)
        return bool(start), float(dists[0])
