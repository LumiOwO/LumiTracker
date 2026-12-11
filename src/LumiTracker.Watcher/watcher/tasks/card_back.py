from .base import TaskBase

from ..enums import EGameEvent, ERegionType, ECtrlType, ETurn
from ..config import override
from ..feature import CropBox, ExtractFeature_Control_Single, HashToFeature, FeatureDistance, ImageHash
from ..image_io import SaveImage
from ..stream_filter import StreamFilter, DEFAULT_PROFILE
from ..states.base import EGameState

import numpy as np
import os
import cv2

class CardBackTask(TaskBase):
    def __init__(self, frame_manager=None, ctx=None):
        super().__init__(frame_manager, ctx=ctx)
        idx = ECtrlType.HISTORY.value - ECtrlType.CTRL_SINGLE_FIRST.value
        self.history_feature = HashToFeature(self.db["ctrls"][idx])

        self.Reset()

    @override
    def Reset(self):
        self.InvalidateDirtyCache()
        self._calibration = {}
        self.filter = StreamFilter(ctx=self.ctx, null_val=False, **DEFAULT_PROFILE)

    @override
    def OnResize(self, client_width, client_height, ratio_type):
        self._calibration = {}
        self.InvalidateDirtyCache()
        box    = self.ctx.regions[ratio_type][ERegionType.History]
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])
        self.history_box = CropBox(left, top, left + width, top + height)

        box    = self.ctx.regions[ratio_type][ERegionType.CardBack]
        box_left, box_top, box_width, box_height = box
        left   = round(client_width  * box_left)
        width  = round(client_width  * box_width)
        height = round(client_height * box_height)
        # my card back
        top    = round(client_height * box_top)
        self.my_card_back_box = CropBox(left, top, left + width, top + height)
        # op card back is at the mirror position
        box_top = 1.0 - (box_top + box_height)
        top    = round(client_height * box_top)
        self.op_card_back_box = CropBox(left, top, left + width, top + height)

    @override
    def Tick(self):
        self._CalibrateDecks()
        if self.CanSkip("main", self.history_box):
            self.filter.Filter(False)
            return
        buffer = self.frame_buffer[
            self.history_box.top  : self.history_box.bottom, 
            self.history_box.left : self.history_box.right
        ]

        feature = ExtractFeature_Control_Single(buffer, ctx=self.ctx)
        dist = FeatureDistance(feature, self.history_feature)
        detected = (dist <= self.ctx.cfg.strict_threshold)
        self.ObserveRegion("main", self.history_box, not detected)
        # self.ctx.LogDebug(turn=f"{detected}", dist=dist)
        detected = self.filter.Filter(detected, dist)

        if detected:
            my_card_back = self.frame_buffer[
                self.my_card_back_box.top  : self.my_card_back_box.bottom, 
                self.my_card_back_box.left : self.my_card_back_box.right
            ]
            op_card_back = self.frame_buffer[
                self.op_card_back_box.top  : self.op_card_back_box.bottom, 
                self.op_card_back_box.left : self.op_card_back_box.right
            ]

            my_patch = cv2.cvtColor(my_card_back, cv2.COLOR_BGRA2GRAY)
            op_patch = cv2.cvtColor(op_card_back, cv2.COLOR_BGRA2GRAY)
            pre_game = (getattr(self.fm, "state", None) is not None
                        and self.fm.state.GetState() == EGameState.GameNotStarted)
            if pre_game and (self.fm.board_guard.is_dimmed
                             or (self.fm.round < 1 and self.fm.turn == ETurn.Null)
                             or my_patch.std() < 15.0):
                return
            self.fm.my_card_back = my_patch
            self.fm.my_card_back_bgr = my_card_back[:, :, :3].copy()
            if not pre_game or op_patch.std() >= 15.0:
                self.fm.op_card_back = op_patch
                self.fm.op_card_back_bgr = op_card_back[:, :, :3].copy()

            self.ctx.LogDebug(
                info=f"History button detected and card backs have been stored.",
                feature=f"{ImageHash(feature)}", 
                last_dist=dist,
                )

            if self.ctx.cfg.DEBUG_SAVE:
                SaveImage(my_card_back, os.path.join(self.ctx.cfg.debug_dir, "save", f"my_card_back.png"), remove_alpha=True)
                SaveImage(op_card_back, os.path.join(self.ctx.cfg.debug_dir, "save", f"op_card_back.png"), remove_alpha=True)

    def _CalibrateDecks(self):
        if (getattr(getattr(self.fm, "board_guard", None), "is_dimmed", False)
                or (self.fm.round < 1 and getattr(self.fm, "turn", ETurn.Null) == ETurn.Null)):
            self._calibration.clear()
            return
        now = self.ctx.clock.PerfCounter()
        for side in ("my", "op"):
            if getattr(self.fm, side + "_card_back").size:
                continue
            box = getattr(self, side + "_card_back_box")
            crop = self.frame_buffer[box.top:box.bottom, box.left:box.right]
            patch = cv2.cvtColor(crop[::2, ::2], cv2.COLOR_BGR2GRAY).astype(np.int16)
            if patch.std() < 15.0:
                self._calibration.pop(side, None)
                continue
            candidate = self._calibration.get(side)
            if (candidate is None or now < candidate[1] or patch.shape != candidate[0].shape
                    or np.abs(patch - candidate[0]).mean() >= 4.0):
                self._calibration[side] = (patch, now, 1)
                continue
            reference, started, frames = candidate
            self._calibration[side] = (reference, started, frames + 1)
            if now - started >= 0.25 and frames + 1 >= 3:
                setattr(self.fm, side + "_card_back", cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY))
                setattr(self.fm, side + "_card_back_bgr", crop[:, :, :3].copy())
                self.ctx.LogDebug(info="card_back_self_calibrated", side=side)

    def DirtyRegions(self):
        return [("main", getattr(self, "history_box", None))]
