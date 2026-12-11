"""Bounded table luminance sampling for modal occlusion."""

import cv2
import numpy as np

from watcher.cv.regions import AuxiliaryRegion
from .base import VisualSensor


class BoardGuard(VisualSensor):
    def __init__(self, ctx):
        super().__init__(ctx)
        self._coordinates = None
        self.Reset()

    @property
    def is_calibrated(self):
        return self.normal_board_ema is not None

    def Reset(self, scope="all"):
        self.normal_board_ema = None
        self.board_v = 0.0
        self.is_dimmed = False
        self._last_t = None
        self._dim_t = None
        self._warned = False

    def Sense(self, frame, t, directive, obs):
        self.Tick(frame, directive.need_tuning_chevron and self.is_dimmed)
        obs.board_calibrated = bool(self.is_calibrated)
        obs.board_dimmed = bool(self.is_dimmed)
        obs.board_v = float(self.board_v)

    def OnResize(self, width, height, ratio_type):
        self.Reset()
        box = AuxiliaryRegion(ratio_type, "BoardLuminance", width, height)
        ys = np.linspace(box.top, box.bottom - 1, 8, dtype=np.intp)
        xs = np.linspace(box.left, box.right - 1, 8, dtype=np.intp)
        self._coordinates = (ys[:, None], xs[None, :])

    def Tick(self, frame, is_tuning=False):
        now = self.ctx.clock.PerfCounter()
        if self._last_t is not None and now < self._last_t:
            self.Reset()
        self._last_t = now
        if self._coordinates is None:
            return
        ys, xs = self._coordinates
        b, g, r, _ = cv2.mean(frame[ys, xs, :3])
        self.board_v = (b + g + r) / 3.0
        if not self.is_calibrated:
            if self.board_v >= 85.0:
                self.normal_board_ema = self.board_v
            return
        self.is_dimmed = self.board_v < 0.72 * self.normal_board_ema
        if not self.is_dimmed:
            self.normal_board_ema = max(85.0, 0.95 * self.normal_board_ema + 0.05 * self.board_v)
            self._dim_t, self._warned = None, False
        elif self._dim_t is None:
            self._dim_t = now
        elif now - self._dim_t > 5.0 and not self._warned and not is_tuning:
            self.ctx.LogWarning(info="modal_occlusion_long")
            self._warned = True
