"""Preview and dice rings with lazy visual resolution."""

from collections import deque
import cv2
import numpy as np
from .base import VisualSensor
from watcher.cv.regions import AuxiliaryRegion
from watcher.cv.text import MatchTuningChevron, ReadDiceCount


class TuningDiceSensor(VisualSensor):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.Reset()

    def Reset(self, scope="all"):
        self.tuning_ring = deque(maxlen=60)
        self.observer_ring = deque(maxlen=36)
        self.frozen_previews = []
        self.ClearDiceBaseline()
        self._preview_valid_after = self._last_sample_t = float("-inf")

    def OnResize(self, client_width, client_height, ratio_type):
        self.Reset()
        self.badge_box = AuxiliaryRegion(ratio_type, "DiceCount", client_width, client_height)
        self.preview_box, self.dice_box, self.chev_box, self.chev_search = [
            AuxiliaryRegion(ratio_type, name, client_width, client_height)
            for name in ("PreviewCard", "RightDice", "TuningChevron", "TuningChevronSearch")]
        self.chevron = self.db.templates["tuning_chevron"]
        self.chevron_threshold = 0.62

    def _DiceLab(self):
        return cv2.cvtColor(cv2.resize(self.Crop(self.dice_box), (16, 96),
                                      interpolation=cv2.INTER_LINEAR), cv2.COLOR_BGR2LAB).astype(np.float32)

    def _ResolvePreview(self, enter_t, previews, valid_after=float("-inf"), lookback_s=1.80):
        for sample in reversed(previews):
            timestamp, crop = sample[:2]
            if timestamp <= valid_after or not enter_t - lookback_s <= timestamp <= enter_t:
                continue
            result = self.db.RecognizeCards([crop], ["action"])[0]
            if result.card_id >= 0 and result.details.get("l2", 0.0) >= 0.74:
                return result.card_id
        return -1

    def ClearDiceBaseline(self):
        self.pre_dice_lab = None
        self.pre_dice_count = -1

    def InvalidatePreviewBefore(self, t):
        self._preview_valid_after = t
        self._last_sample_t = max(self._last_sample_t, t)

    def EvaluatePendingDice(self, after_t):
        if self.pre_dice_lab is None:
            return None
        post = next((s for s in reversed(self.tuning_ring) if s[0] >= after_t + 0.08), None)
        if post is None:
            return None
        delta = np.linalg.norm(post[2] - self.pre_dice_lab, axis=2)
        return (
            float(np.mean(delta > 18.0)),
            float(delta.mean()),
            self.pre_dice_count,
            ReadDiceCount(post[3], self.ctx.db.templates),
        )

    def _Badge(self):
        return cv2.cvtColor(self.Crop(self.badge_box), cv2.COLOR_BGR2GRAY)

    def Sense(self, frame, t, directive, obs):
        self.Begin(frame, directive)
        if directive.freeze_dice_baseline_before_s is not None:
            ring = self.observer_ring if directive.need_observer_dice_ring else self.tuning_ring
            ref_t = directive.freeze_dice_entry_t if directive.freeze_dice_entry_t is not None else obs.t
            candidates = [sample for sample in ring if self._preview_valid_after < sample[0] <= ref_t - 0.15]
            selected = min(candidates, key=lambda sample: abs(sample[0] - (ref_t - directive.freeze_dice_baseline_before_s))) if candidates else None
            self.pre_dice_lab = selected[2] if selected is not None else None
            self.pre_dice_count = ReadDiceCount(selected[3], self.ctx.db.templates) if selected is not None else -1
            self.frozen_previews = list(self.tuning_ring)
        if directive.eval_dice_change_token is not None:
            lab = self._DiceLab()
            obs.post_dice_count = ReadDiceCount(self._Badge(), self.ctx.db.templates)
            obs.pre_dice_count = self.pre_dice_count
            obs.has_pre_dice = self.pre_dice_lab is not None
            obs.dice_visible = bool(obs.post_dice_count >= 0 or np.std(lab[:, :, 0]) >= 12.0)
            if self.pre_dice_lab is not None:
                delta = np.linalg.norm(lab - self.pre_dice_lab, axis=2)
                obs.dice_delta_frac = float(np.mean(delta > 18.0))
                obs.dice_delta_mean = float(delta.mean())
        if directive.need_tuning_chevron and obs.board_dimmed:
            gray = cv2.cvtColor(self.Crop(self.chev_search), cv2.COLOR_BGR2GRAY)
            obs.tuning_chevron_score = MatchTuningChevron(gray, self.chevron, self.chev_box.width, self.chev_box.height)
            obs.tuning_chevron_threshold = self.chevron_threshold
        interval = 0.10 if directive.need_observer_dice_ring else 0.033
        if ((directive.need_tuning_ring or directive.need_observer_dice_ring) and not obs.board_dimmed
                and obs.board_calibrated and obs.t - self._last_sample_t >= interval - 1e-9):
            preview = None if directive.need_observer_dice_ring else cv2.resize(self.Crop(self.preview_box), (96, 144),
                                                                 interpolation=cv2.INTER_LINEAR)[:, :, :3]
            ring = self.observer_ring if directive.need_observer_dice_ring else self.tuning_ring
            ring.append((obs.t, preview, self._DiceLab(), self._Badge()))
            self._last_sample_t = obs.t

    def ResolveTuningPreview(self, valid_after, enter_t, lookback_s=1.80):
        return self._ResolvePreview(enter_t, self.frozen_previews, valid_after, lookback_s)
