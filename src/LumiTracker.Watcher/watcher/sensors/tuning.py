"""Preview and dice rings with lazy visual resolution."""

from collections import deque
import cv2
import numpy as np
from .base import VisualSensor
from watcher.cv.regions import AuxiliaryRegion
from watcher.cv.text import MatchTuningChevron, ReadDiceCount


def _border_bands(lab):
    border = np.concatenate((lab[:, :2, :], lab[:, -2:, :]), axis=1)
    return border.reshape(8, 12, 4, 3).mean(axis=(1, 2))


def _compare_dice(pre_lab, post_lab):
    if pre_lab is None or post_lab is None:
        return None, None
    if (pre_lab.shape == (96, 16, 3) and post_lab.shape == (96, 16, 3)
            and np.std(pre_lab[:, :, 0]) >= 12.0 and np.std(post_lab[:, :, 0]) >= 12.0):
        # Reject global sidebar overlay/glow mismatch while allowing localized 1-2 die flashes.
        band_delta = _border_bands(post_lab) - _border_bands(pre_lab)
        if float(np.linalg.norm(np.median(band_delta, axis=0))) >= 15.0:
            return 0.0, 0.0
    if pre_lab.shape == (96, 16, 3) and post_lab.shape == (96, 16, 3):
        sm_pre = cv2.blur(pre_lab[:, 3:13, :], (7, 9))
        sm_post = cv2.blur(post_lab[:, 3:13, :], (7, 9))
        delta = np.linalg.norm(sm_post - sm_pre, axis=2)
        return float(np.mean(delta > 24.0)), float(delta.mean())
    delta = np.linalg.norm(post_lab - pre_lab, axis=2)
    return float(np.mean(delta > 18.0)), float(delta.mean())


class TuningDiceSensor(VisualSensor):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.Reset()

    def Reset(self, scope="all"):
        self.tuning_ring = deque(maxlen=60)
        self.observer_ring = deque(maxlen=36)
        self.frozen_previews = []
        self._clean_dice_ring = deque(maxlen=30)
        self._normal_border_lab = None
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

    def _IsSidebarGlow(self, lab):
        if lab.shape != (96, 16, 3) or np.std(lab[:, :, 0]) < 12.0 or self._normal_border_lab is None:
            return False
        delta = _border_bands(lab) - self._normal_border_lab
        return float(np.median(delta[:, 0])) >= 12.0 and float(np.median(delta[:, 2])) >= 2.0

    def _UpdateBorderBaseline(self, lab):
        if lab.shape != (96, 16, 3) or np.std(lab[:, :, 0]) < 12.0:
            return
        median_border = np.median(_border_bands(lab), axis=0)
        if self._normal_border_lab is None:
            self._normal_border_lab = median_border.copy()
        elif not self._IsSidebarGlow(lab):
            self._normal_border_lab = 0.95 * self._normal_border_lab + 0.05 * median_border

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
        self._glow_start_t = None

    def InvalidatePreviewBefore(self, t):
        self._preview_valid_after = t
        self._last_sample_t = max(self._last_sample_t, t)

    def EvaluatePendingDice(self, after_t):
        if self.pre_dice_lab is None:
            return None
        post = next((s for s in reversed(self.tuning_ring) if s[0] >= after_t + 0.08 and s[2] is not None), None)
        if post is None:
            return None
        frac, mean = _compare_dice(self.pre_dice_lab, post[2])
        return (
            frac,
            mean,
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
            anchor_t = (self._glow_start_t
                        if (not directive.need_observer_dice_ring and self._glow_start_t is not None
                            and self._glow_start_t < ref_t)
                        else ref_t)
            cutoff_t = anchor_t - 0.15
            target_t = anchor_t - (0.25 if anchor_t < ref_t else directive.freeze_dice_baseline_before_s)
            candidates = [sample for sample in ring
                          if sample[2] is not None and self._preview_valid_after < sample[0] <= cutoff_t]
            if not candidates and not directive.need_observer_dice_ring:
                candidates = [(ct, None, clab, cbadge) for ct, clab, cbadge in self._clean_dice_ring
                              if self._preview_valid_after < ct <= cutoff_t]
            selected = min(candidates, key=lambda sample: abs(sample[0] - target_t)) if candidates else None
            self.pre_dice_lab = selected[2] if selected is not None else None
            self.pre_dice_count = ReadDiceCount(selected[3], self.ctx.db.templates) if selected is not None else -1
            self.frozen_previews = list(self.tuning_ring)
            self._glow_start_t = None
        if directive.eval_dice_change_token is not None:
            lab = self._DiceLab()
            obs.post_dice_count = ReadDiceCount(self._Badge(), self.ctx.db.templates)
            obs.pre_dice_count = self.pre_dice_count
            obs.has_pre_dice = self.pre_dice_lab is not None
            obs.dice_visible = bool(obs.post_dice_count >= 0 or np.std(lab[:, :, 0]) >= 12.0)
            if self.pre_dice_lab is not None:
                obs.dice_delta_frac, obs.dice_delta_mean = _compare_dice(self.pre_dice_lab, lab)
        if directive.need_tuning_chevron and obs.board_dimmed:
            gray = cv2.cvtColor(self.Crop(self.chev_search), cv2.COLOR_BGR2GRAY)
            obs.tuning_chevron_score = MatchTuningChevron(gray, self.chevron, self.chev_box.width, self.chev_box.height)
            obs.tuning_chevron_threshold = self.chevron_threshold
        interval = 0.10 if directive.need_observer_dice_ring else 0.033
        if ((directive.need_tuning_ring or directive.need_observer_dice_ring) and not obs.board_dimmed
                and obs.board_calibrated and obs.t - self._last_sample_t >= interval - 1e-9):
            lab = self._DiceLab()
            preview = None if directive.need_observer_dice_ring else cv2.resize(self.Crop(self.preview_box), (96, 144),
                                                                 interpolation=cv2.INTER_LINEAR)[:, :, :3]
            ring = self.observer_ring if directive.need_observer_dice_ring else self.tuning_ring
            if not directive.need_observer_dice_ring and self._IsSidebarGlow(lab):
                if self._glow_start_t is None:
                    self._glow_start_t = obs.t
                ring.append((obs.t, preview, None, None))
            else:
                badge = self._Badge()
                if not directive.need_observer_dice_ring:
                    self._glow_start_t = None
                    self._UpdateBorderBaseline(lab)
                    self._clean_dice_ring.append((obs.t, lab, badge))
                ring.append((obs.t, preview, lab, badge))
            self._last_sample_t = obs.t

    def ResolveTuningPreview(self, valid_after, enter_t, lookback_s=1.80):
        return self._ResolvePreview(enter_t, self.frozen_previews, valid_after, lookback_s)
