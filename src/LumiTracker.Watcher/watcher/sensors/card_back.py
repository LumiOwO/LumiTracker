"""History and stable deck-back capture, without game-state ownership."""

import cv2
import numpy as np
from .base import VisualSensor
from watcher.enums import ERegionType
from watcher.cv.feature import CropBox
from watcher.cv.text import MatchIconTemplate

HISTORY_THRESHOLD = 0.70


class CardBackSensor(VisualSensor):
    idle_key = "history"

    @property
    def is_busy(self):
        return bool(self._calibration or self._history_stability)

    def __init__(self, ctx):
        super().__init__(ctx)
        self.Reset()

    def Reset(self, scope="all"):
        super().Reset(scope)
        self._calibration = {}
        self._history_stability = {}

    def OnResize(self, client_width, client_height, ratio_type):
        self._calibration = {}
        self._history_stability = {}
        self.InvalidateDirtyCache()
        self.flip_box = self.ResolveRegion(ERegionType.FlowAnchor, client_width, client_height, ratio_type)
        self.history_box = self.ResolveRegion(ERegionType.History, client_width, client_height, ratio_type)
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
        crop = self.Crop(box)
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        score = MatchIconTemplate(gray, self.db.templates["history_icon"], search=False)
        detected = score >= HISTORY_THRESHOLD
        dist = max(0.0, 100 * (1 - score))
        self.ObserveRegion("main", box, not detected)
        return bool(detected), float(dist)

    def CaptureStableDecks(self, tracker, min_seconds, min_frames, commit=True):
        if self.board_guard.is_dimmed:
            tracker.clear()
            return
        now = self.ctx.clock.PerfCounter()
        captured = False
        for side in ("my", "op"):
            if getattr(self.card_backs, side + "_card_back").size:
                continue
            box = getattr(self, side + "_card_back_box")
            crop = self.Crop(box)
            small = cv2.resize(crop, (24, 36), interpolation=cv2.INTER_NEAREST)
            patch = cv2.cvtColor(small, cv2.COLOR_BGRA2GRAY if small.shape[2] == 4 else cv2.COLOR_BGR2GRAY).astype(np.int16)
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
                captured = True
        if captured and self.card_backs.my_card_back.size and self.card_backs.op_card_back.size:
            self.card_backs.PrepareFlipTemplates(self.flip_box)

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
