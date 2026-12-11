"""History and stable deck-back capture, without game-state ownership."""

import cv2
import numpy as np
from .base import VisualSensor
from watcher.enums import ECtrlType, ERegionType
from watcher.cv.feature import CropBox, ExtractFeature_Control_Single, HashToFeature, FeatureDistance


class CardBackSensor(VisualSensor):
    idle_key = "history"

    def __init__(self, ctx):
        super().__init__(ctx)
        idx = ECtrlType.HISTORY.value - ECtrlType.CTRL_SINGLE_FIRST.value
        self.history_feature = HashToFeature(self.db["ctrls"][idx])

        self.Reset()

    def Reset(self, scope="all"):
        super().Reset(scope)
        self._calibration = {}
        self._history_stability = {}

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

    def CaptureStableDecks(self, tracker, min_seconds, min_frames, commit=True):
        if self.board_guard.is_dimmed:
            tracker.clear()
            return
        now = self.ctx.clock.PerfCounter()
        for side in ("my", "op"):
            if getattr(self.card_backs, side + "_card_back").size:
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
                setattr(self.card_backs, side + "_card_back", cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY))
                setattr(self.card_backs, side + "_card_back_bgr", crop[:, :, :3].copy())

    def DirtyRegions(self, directive):
        return (("main", self.history_box),) if directive.need_card_back else ()

    def Sense(self, frame, t, directive, obs):
        self.Begin(frame, directive)
        if directive.need_card_back:
            obs.history_detected, obs.history_dist = self.DetectHistory()
            if directive.card_back_allow_calibrate:
                self.CaptureStableDecks(self._calibration, 0.25, 3)
            if directive.history_sampling or obs.history_detected:
                if not directive.card_back_pre_game or directive.card_back_allow_calibrate:
                    self.CaptureStableDecks(self._history_stability, 0.05, 2,
                                            commit=directive.history_capture_armed)
        obs.my_card_back_ready = bool(self.card_backs.my_card_back.size)
        obs.op_card_back_ready = bool(self.card_backs.op_card_back.size)
