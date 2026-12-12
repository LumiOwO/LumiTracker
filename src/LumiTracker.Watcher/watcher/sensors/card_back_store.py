"""Single owner of captured backs and their derived visual templates."""

import cv2
import numpy as np
from watcher.enums import ERegionType


class CardBackStore:
    def __init__(self):
        self.Clear()

    def Clear(self):
        self.my_card_back = np.zeros((0,))
        self.op_card_back = np.zeros((0,))
        self.my_card_back_bgr = np.zeros((0,))
        self.op_card_back_bgr = np.zeros((0,))
        self.Invalidate()

    def Invalidate(self):
        self.my_card_back_scaled = np.zeros((0,))
        self.op_card_back_scaled = np.zeros((0,))
        self._scaled_card_back_ids = [None, None]
        self._flip_ids = None
        self._flip_cache = {}
        self._flip_patch_size = None
        self.backs_distinguishable = False

    def Resize(self, width, height, ratio_type, regions):
        box = regions[ratio_type][ERegionType.CardBack]
        size = (round(width * box[2]), round(height * box[3]))
        for name in ("my_card_back", "op_card_back", "my_card_back_bgr", "op_card_back_bgr"):
            image = getattr(self, name)
            if image.size:
                setattr(self, name, cv2.resize(image, size, interpolation=cv2.INTER_LANCZOS4))
        self.Invalidate()

    def PrepareFlipTemplates(self, box):
        my_gray, op_gray = self.my_card_back, self.op_card_back
        my_bgr, op_bgr = self.my_card_back_bgr, self.op_card_back_bgr
        key = (id(my_gray), id(op_gray), id(my_bgr), id(op_bgr),
               my_bgr.size > 0, op_bgr.size > 0, box.width, box.height)
        if key == self._flip_ids:
            return
        self._flip_ids, self._flip_cache = key, {}
        pw = min(32, max(1, box.width // 2))
        ph = max(1, round(box.height * (pw / max(1, box.width))))
        self._flip_patch_size = (pw, ph)
        for side, gray, bgr in (("my", my_gray, my_bgr), ("op", op_gray, op_bgr)):
            is_bgr = bgr.size > 0
            back = bgr if is_bgr else gray
            if back.size:
                templates = []
                for k in (0, 1, 3):
                    rotated = np.ascontiguousarray(np.rot90(back, k))
                    for scale in (1.0, 0.70, 0.65, 0.60):
                        size = (max(1, round(pw * scale)), max(1, round(ph * scale)))
                        templates.append(cv2.resize(rotated, size, interpolation=cv2.INTER_AREA))
                self._flip_cache[side] = (is_bgr, templates)
        self.backs_distinguishable = False
        backs = (my_bgr, op_bgr) if my_bgr.size and op_bgr.size else (my_gray, op_gray)
        if all(back.size for back in backs):
            left, right = [cv2.resize(back, (32, 32), interpolation=cv2.INTER_AREA) for back in backs]
            self.backs_distinguishable = float(cv2.matchTemplate(left, right, cv2.TM_CCOEFF_NORMED)[0, 0]) < 0.85
