from .base import TaskBase

from ..enums import EAnnType, ECtrlType, EGameEvent, ERegionType, ETurn
from ..config import cfg, override
from ..feature import CropBox, ExtractFeature_Control_Grayed
from ..image_io import SaveImage
from ..stream_filter import StreamFilter, DEFAULT_PROFILE
from ..text_cv import MatchControlBanner, GAME_OVER_IDS

import numpy as np
import logging
import os
import cv2
import enum

class EGameResult(enum.Enum):
    Null = 0
    Win  = enum.auto()
    Lose = enum.auto()

class GameOverTask(TaskBase):
    def __init__(self, frame_manager=None, ctx=None):
        super().__init__(frame_manager, ctx=ctx)
        self.event_type = EGameEvent.GameOver
        self.crop_box   = None  # init when resize
        self.Reset()

    @override
    def Reset(self):
        self.InvalidateDirtyCache()
        self.filter = StreamFilter(ctx=self.ctx, null_val=EGameResult.Null, **DEFAULT_PROFILE)
    
    @override
    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        box    = self.ctx.regions[ratio_type][ERegionType.GameOver]
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])

        self.crop_box = CropBox(left, top, left + width, top + height)

    @override
    def Tick(self):
        if self.CanSkip("main", self.crop_box):
            res, dist = EGameResult.Null, 100
        else:
            res, dist = self.DetectGameResult()
            self.ObserveRegion("main", self.crop_box, res == EGameResult.Null)
        res = self.filter.Filter(res, dist)

        if res != EGameResult.Null:
            self.fm.game_started = False

            game_end_time = self.ctx.clock.Now()
            duration = (game_end_time - self.fm.game_start_time).total_seconds()
            starts_first = (self.fm.first_turn == ETurn.My) if self.fm.first_turn != ETurn.Null else None
            self.ctx.EmitEvent(self.event_type,
                info=f"Game Over, last dist in window = {dist}",
                # Same fields as DuelRecord, so it can be directly deserialize
                win=(res == EGameResult.Win),
                duration=duration,
                rounds=self.fm.round,
                endtime=game_end_time.strftime("%Y/%m/%d %H:%M:%S"),
                op=self.fm.op_characters,
                starting_hand=self.fm.starting_hand,
                starts_first=starts_first,
                )

    def DetectGameResult(self):
        buffer = self.frame_buffer[
            self.crop_box.top  : self.crop_box.bottom, 
            self.crop_box.left : self.crop_box.right
        ]
        # self.buffer = buffer

        gray = cv2.cvtColor(buffer, cv2.COLOR_BGRA2GRAY)
        bounds = self.MainContentBounds(gray, ctx=self.ctx)
        if bounds is None:
            return EGameResult.Null, 100
        start, end = bounds
        if "ctrls_strips" in getattr(self.db, "templates", {}):
            identity, distance = MatchControlBanner(buffer[start:end], gray[start:end], self.db.templates, GAME_OVER_IDS, check_chroma=True)
            result = EGameResult.Win if ECtrlType.IsGameWin(identity) else EGameResult.Lose if ECtrlType.IsGameLose(identity) else EGameResult.Null
            return result, distance
        feature = ExtractFeature_Control_Grayed(gray[start:end, :], ctx=self.ctx)
        ctrl_ids, dists = self.db.SearchByFeature(feature, EAnnType.CTRLS)
        ctrl_id, dist = ctrl_ids[0], dists[0]
        if dist > self.ctx.cfg.strict_threshold:
            res = EGameResult.Null
        elif ECtrlType.IsGameWin(ctrl_id):
            res = EGameResult.Win
        elif ECtrlType.IsGameLose(ctrl_id):
            res = EGameResult.Lose
        else:
            res = EGameResult.Null

        # self.ctx.LogDebug(res=f"{res}", dists=dists[:3])

        if self.ctx.cfg.DEBUG_SAVE:
            SaveImage(buffer[start:end, :], os.path.join(self.ctx.cfg.debug_dir, "save", f"{self.event_type.name}.png"))
        return res, dist

    @staticmethod
    def CropMainContent(buffer, ctx=None):
        gray = cv2.cvtColor(buffer, cv2.COLOR_BGRA2GRAY)
        bounds = GameOverTask.MainContentBounds(gray, ctx=ctx)
        if bounds is None:
            return None, False
        start, end = bounds
        return buffer[start:end, :], True

    @staticmethod
    def MainContentBounds(gray, ctx=None):
        # Apply thresholding to create a binary image
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

        # Identify rows that contain any number of 255s
        foreground_rows = np.any(binary == 255, axis=1).astype(np.uint8)

        # Find boundaries of consecutive ranges
        pivot = np.array([0], dtype=np.uint8)
        foreground_rows = np.concatenate((pivot, foreground_rows, pivot))
        diff = np.diff(foreground_rows)
        start_indices = np.where(diff == 1)[0]
        end_indices   = np.where(diff == 255)[0]
        if start_indices.size == 0:
            return None
        
        # Get the maximum length range
        lengths = end_indices - start_indices
        max_index = np.argmax(lengths)
        start = start_indices[max_index] # no need to +1 since we insert a 0 at the beginning
        end   = end_indices[max_index]
        if end - start <= (ctx.cfg if ctx is not None else cfg).hash_size:
            return None

        return start, end
