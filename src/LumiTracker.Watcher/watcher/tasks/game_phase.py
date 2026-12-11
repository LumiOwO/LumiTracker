from .base import TaskBase

from ..enums import EAnnType, ECtrlType, EGamePhase, ERegionType
from ..config import override
from ..feature import CropBox, ExtractFeature_Control_Grayed
from ..image_io import SaveImage
from ..stream_filter import PHASE_PROFILE, StreamFilter
from ..text_cv import MatchControlBanner, PHASE_ACTION_IDS

import numpy as np
import cv2
import os

class GamePhaseTask(TaskBase):
    def __init__(self, frame_manager=None, ctx=None):
        super().__init__(frame_manager, ctx=ctx)
        self.crop_box  = None  # init when resize
        self.Reset()

    @override
    def Reset(self):
        self.InvalidateDirtyCache()
        self.filter = StreamFilter(ctx=self.ctx, null_val=EGamePhase.Null, **PHASE_PROFILE)

    @override
    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        box    = self.ctx.regions[ratio_type][ERegionType.Phase]
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])

        self.crop_box = CropBox(left, top, left + width, top + height)

    @override
    def Tick(self):
        if self.CanSkip("main", self.crop_box):
            res, dist = EGamePhase.Null, 100
        else:
            res, dist = self.DetectGamePhase()
            self.ObserveRegion("main", self.crop_box, res == EGamePhase.Null)
        res = self.filter.Filter(res, dist)

        self.phase_signal = res

        # self.ctx.LogDebug(
        #     info=f"Game Phase detected: {res}",
        #     )

    def DetectGamePhase(self):
        buffer = self.frame_buffer[
            self.crop_box.top  : self.crop_box.bottom, 
            self.crop_box.left : self.crop_box.right
        ]
        # self.buffer = buffer

        gray = cv2.cvtColor(buffer, cv2.COLOR_BGRA2GRAY)

        if "ctrls_strips" in getattr(self.db, "templates", {}):
            identity, distance = MatchControlBanner(buffer, gray, self.db.templates, PHASE_ACTION_IDS)
            return (EGamePhase.Action if identity >= 0 else EGamePhase.Null), distance

        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

        # get (y, x) of white pixel
        white_y, white_x = np.where(binary == 255)
        if white_y.size == 0 or white_x.size == 0:
            return EGamePhase.Null, 100
        left    = np.min(white_x)
        right   = np.max(white_x) + 1
        top     = np.min(white_y)
        bottom  = np.max(white_y) + 1
        if (right - left <= self.ctx.cfg.hash_size) or (bottom - top <= self.ctx.cfg.hash_size):
            return EGamePhase.Null, 100
        content = gray[top:bottom, left:right]

        feature = ExtractFeature_Control_Grayed(content, ctx=self.ctx)
        ctrl_ids, dists = self.db.SearchByFeature(feature, EAnnType.CTRLS)
        ctrl_id, dist = ctrl_ids[0], dists[0]
        # Small text rasterization needs the normal gate and an unambiguous match.
        ambiguous = dist > self.ctx.cfg.strict_threshold and dists[1] - dist <= 5
        if dist > self.ctx.cfg.threshold or ambiguous:
            res = EGamePhase.Null
        elif ECtrlType.IsPhaseAction(ctrl_id):
            res = EGamePhase.Action
        else:
            res = EGamePhase.Null

        # self.ctx.LogDebug(res=f"{res}", dists=dists[:3])

        if self.ctx.cfg.DEBUG_SAVE:
            SaveImage(buffer[top:bottom, left:right], os.path.join(self.ctx.cfg.debug_dir, "save", f"{res.name}.png"))
        return res, dist
