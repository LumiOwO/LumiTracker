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
        self._history_stability = {}
        self.history_capture_armed = False
        self.filter = StreamFilter(ctx=self.ctx, null_val=False, **DEFAULT_PROFILE)

    @override
    def OnResize(self, client_width, client_height, ratio_type):
        self._calibration = {}
        self._history_stability = {}
        self.history_capture_armed = False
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
        detected, dist = self.DetectHistory()
        if self.filter.Filter(detected, dist):
            self.history_capture_armed = True
        pending = self.history_capture_armed or self.filter.HasPendingCandidate()
        pre_game = (getattr(self.fm, "state", None) is not None
                    and self.fm.state.GetState() == EGameState.GameNotStarted)
        allowed = not pre_game or self.fm.round >= 1 or self.fm.turn != ETurn.Null
        if pending and allowed:
            self.CaptureStableDecks(self._history_stability, 0.05, 2, commit=self.history_capture_armed)
        if self.fm.my_card_back.size and self.fm.op_card_back.size:
            self.history_capture_armed = False

    def DetectHistory(self):
        if self.CanSkip("main", self.history_box):
            return False, 100.0
        box = self.history_box
        crop = self.frame_buffer[box.top:box.bottom, box.left:box.right]
        feature = ExtractFeature_Control_Single(crop, ctx=self.ctx)
        dist = FeatureDistance(feature, self.history_feature)
        detected = dist <= self.ctx.cfg.strict_threshold
        self.ObserveRegion("main", box, not detected)
        return bool(detected), float(dist)

    def _CalibrateDecks(self):
        if self.fm.round < 1 and getattr(self.fm, "turn", ETurn.Null) == ETurn.Null:
            self._calibration.clear()
            return
        self.CaptureStableDecks(self._calibration, 0.25, 3)

    def CaptureStableDecks(self, tracker, min_seconds, min_frames, commit=True):
        if getattr(getattr(self.fm, "board_guard", None), "is_dimmed", False):
            tracker.clear()
            return
        now = self.ctx.clock.PerfCounter()
        for side in ("my", "op"):
            if getattr(self.fm, side + "_card_back").size:
                continue
            box = getattr(self, side + "_card_back_box")
            crop = self.frame_buffer[box.top:box.bottom, box.left:box.right]
            patch = cv2.cvtColor(crop[::2, ::2], cv2.COLOR_BGR2GRAY).astype(np.int16)
            if patch.std() < 15.0:
                tracker.pop(side, None)
                continue
            candidate = tracker.get(side)
            if (candidate is None or now < candidate[1] or patch.shape != candidate[0].shape
                    or np.abs(patch - candidate[0]).mean() >= 4.0):
                tracker[side] = (patch, now, 1)
                continue
            reference, started, frames = candidate
            # Path B anchors the whole window; History compares consecutive samples.
            tracker[side] = (reference if tracker is self._calibration else patch, started, frames + 1)
            if commit and now - started >= min_seconds - 1e-9 and frames + 1 >= min_frames:
                setattr(self.fm, side + "_card_back", cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY))
                setattr(self.fm, side + "_card_back_bgr", crop[:, :, :3].copy())

    def DirtyRegions(self):
        return [("main", getattr(self, "history_box", None))]
