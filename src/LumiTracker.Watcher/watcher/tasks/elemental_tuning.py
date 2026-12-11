"""Confirm live tuning from the settled dice change, resolving previews lazily."""

from collections import deque

import cv2
import numpy as np

from .base import TaskBase
from ..enums import EGameEvent, ETurn
from ..feature import CardName
from ..regions import AuxiliaryRegion
from ..text_cv import MatchTuningChevron, MakeSyntheticChevron


class ElementalTuningTask(TaskBase):
    def __init__(self, frame_manager=None, ctx=None):
        super().__init__(frame_manager, ctx=ctx)
        self.Reset()

    def Reset(self):
        self.samples = deque(maxlen=36)
        self.in_tuning = False
        self.pending_confirm = None
        self.pre_dice_lab = None
        self.frozen_previews = []
        self.enter_t = None
        self._last_tick_t = None
        self._last_sample_t = float("-inf")
        self._preview_valid_after = float("-inf")
        self._entry_valid_after = float("-inf")
        self._pending_valid_after = float("-inf")
        self._play_invalidated_dim = False

    def OnResize(self, client_width, client_height, ratio_type):
        self.Reset()
        self.preview_box, self.dice_box, self.chev_box, self.chev_search = [
            AuxiliaryRegion(ratio_type, name, client_width, client_height)
            for name in ("PreviewCard", "RightDice", "TuningChevron", "TuningChevronSearch")]
        self.chevron = getattr(self.db, "templates", {}).get("tuning_chevron")
        synthetic = getattr(self.db, "data", {}).get("tuning_chevron_synthetic", self.chevron is None)
        if self.chevron is None:
            self.chevron = MakeSyntheticChevron()
        self.chevron_threshold = 0.58 if synthetic else 0.62

    def _Crop(self, box):
        return self.frame_buffer[box.top:box.bottom, box.left:box.right]

    def _DiceLab(self):
        return cv2.cvtColor(cv2.resize(self._Crop(self.dice_box), (16, 96),
                                      interpolation=cv2.INTER_LINEAR), cv2.COLOR_BGR2LAB).astype(np.float32)

    def Tick(self):
        now = self.ctx.clock.PerfCounter()
        if self._last_tick_t is not None and now < self._last_tick_t:
            self.Reset()
        self._last_tick_t = now
        guard = self.fm.board_guard
        played = self.fm.task_registry.MyPlayed.card_id_signal >= 0
        if not guard.is_dimmed:
            self._play_invalidated_dim = False
        if played:
            # Let the play animation settle without discarding duplicate-card previews.
            self._last_sample_t = now
            self._preview_valid_after = now
            self.in_tuning = False
            self.pending_confirm = None
            self._entry_valid_after = float("-inf")
            self._pending_valid_after = float("-inf")
            if guard.is_dimmed:
                self._play_invalidated_dim = True
        if not guard.is_calibrated or self.fm.turn != ETurn.My:
            self.in_tuning = False
            self.pending_confirm = None
            self._entry_valid_after = float("-inf")
            self._pending_valid_after = float("-inf")
            self.samples.clear()
            return
        if guard.is_dimmed:
            self.pending_confirm = None
            self._pending_valid_after = float("-inf")
            if self._play_invalidated_dim:
                self.in_tuning = False
                self._entry_valid_after = float("-inf")
                return
            gray = cv2.cvtColor(self._Crop(self.chev_search), cv2.COLOR_BGR2GRAY)
            score = MatchTuningChevron(gray, self.chevron, self.chev_box.width, self.chev_box.height)
            if score >= self.chevron_threshold and not self.in_tuning:
                self.in_tuning, self.enter_t = True, now
                self._entry_valid_after = self._preview_valid_after
                candidates = [sample for sample in self.samples if self._preview_valid_after < sample[0] <= now - 0.15]
                self.pre_dice_lab = min(candidates, key=lambda sample: abs(sample[0] - (now - 0.40)))[2] if candidates else None
                self.frozen_previews = list(self.samples)
            return
        if self.in_tuning:
            self.in_tuning = False
            self.pending_confirm = (now, self.enter_t, self.pre_dice_lab, self.frozen_previews)
            self._pending_valid_after = self._entry_valid_after
            self._entry_valid_after = float("-inf")
        if self.pending_confirm is not None:
            exit_t, enter_t, pre_dice_lab, previews = self.pending_confirm
            if pre_dice_lab is None or now < exit_t or played:
                self.pending_confirm = None
                self._pending_valid_after = float("-inf")
                self._entry_valid_after = float("-inf")
            elif now >= exit_t + 0.25:
                valid_after = self._pending_valid_after
                self.pending_confirm = None
                self._pending_valid_after = float("-inf")
                delta = np.linalg.norm(self._DiceLab() - pre_dice_lab, axis=2)
                if float(np.mean(delta > 18.0)) >= 0.04 and float(delta.mean()) >= 3.5:
                    card_id = self._ResolvePreview(enter_t, previews, valid_after)
                    self._preview_valid_after = now
                    self.ctx.EmitEvent(EGameEvent.MyDiscard, cards=[card_id],
                                       names=[CardName(card_id, self.db)], reason="tuned")
        if now - self._last_sample_t >= 0.05 - 1e-9:
            self.samples.append((now, cv2.resize(self._Crop(self.preview_box), (96, 144),
                                                interpolation=cv2.INTER_LINEAR)[:, :, :3], self._DiceLab()))
            self._last_sample_t = now

    def _ResolvePreview(self, enter_t, previews, valid_after=float("-inf"), lookback_s=1.80):
        for sample in reversed(previews):
            timestamp, crop = sample[:2]
            if timestamp <= valid_after or not enter_t - lookback_s <= timestamp <= enter_t:
                continue
            result = self.db.RecognizeCards([crop], ["action"])[0]
            if result.card_id >= 0 and result.details.get("l2", 0.0) >= 0.74:
                return result.card_id
        return -1
