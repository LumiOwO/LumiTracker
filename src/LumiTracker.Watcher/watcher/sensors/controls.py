"""Visual control, round, turn, and replay detectors."""

import enum
import os
import cv2
import numpy as np

from .base import VisualSensor
from watcher.config import cfg
from watcher.enums import EAnnType, ECtrlType, EGameEvent, EGamePhase, ERegionType, ETurn
from watcher.cv.feature import (CropBox, ExtractFeature_Control, ExtractFeature_Control_Grayed,
    ExtractFeature_Control_Single, ExtractFeature_Digit_Binalized, HashToFeature, FeatureDistance)
from watcher.cv.image_io import SaveImage
from watcher.cv.regions import AuxiliaryRegion
from watcher.cv.text import (MatchControlBanner, MatchDigit, MatchTurn, MatchReplayControlBar,
    GAME_OVER_IDS, PHASE_ACTION_IDS, ROUND_IDS)


class EGameResult(enum.Enum):
    Null = 0
    Win = 1
    Lose = 2


class GameStartSensor(VisualSensor):
    idle_key = "game_start"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.event_type = EGameEvent.GameStart
        self.crop_box   = None  # init when resize
        self.Reset()

        # update every frame
        self.detected = False

    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        box    = self.ctx.regions[ratio_type][ERegionType.GameStart]
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])

        self.crop_box = CropBox(left, top, left + width, top + height)

    def DetectStart(self):
        buffer = self.frame_buffer[
            self.crop_box.top  : self.crop_box.bottom,
            self.crop_box.left : self.crop_box.right
        ]

        if "ctrls_strips" in getattr(self.db, "templates", {}):
            identity, distance = MatchControlBanner(buffer, cv2.cvtColor(buffer, cv2.COLOR_BGR2GRAY), self.db.templates, [0])
            start, dists = identity == 0, [distance]
        else:
            feature = ExtractFeature_Control(buffer, ctx=self.ctx)
            ctrl_ids, dists = self.db.SearchByFeature(feature, EAnnType.CTRLS)
            start = (dists[0] <= self.ctx.cfg.strict_threshold) and (ctrl_ids[0] == ECtrlType.GAME_START.value)
        return bool(start), float(dists[0])

    def DirtyRegions(self, directive):
        return (("main", self.crop_box),) if directive.need_game_start else ()

    def Sense(self, frame, t, directive, obs):
        self.Begin(frame, directive)
        if not directive.need_game_start:
            return
        if not self.Due("poll", t, (0.20 if directive.state_name == "ActionPhase" else 0.10), 0.0, directive.idle_flags.get(self.idle_key, True)):
            return
        if not self.CanSkip("main", self.crop_box):
            result, obs.game_start_dist = self.DetectStart()
            obs.game_start = result
            self.ObserveRegion("main", self.crop_box, not result)


class GameOverSensor(VisualSensor):
    idle_key = "game_over"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.event_type = EGameEvent.GameOver
        self.crop_box   = None  # init when resize
        self.Reset()

    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        box    = self.ctx.regions[ratio_type][ERegionType.GameOver]
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])

        self.crop_box = CropBox(left, top, left + width, top + height)

    def DetectGameResult(self):
        buffer = self.frame_buffer[
            self.crop_box.top  : self.crop_box.bottom,
            self.crop_box.left : self.crop_box.right
        ]
        # self.buffer = buffer

        gray = cv2.cvtColor(buffer, cv2.COLOR_BGRA2GRAY)
        bounds, binary = self.MainContentBounds(gray, ctx=self.ctx, return_binary=True)
        if bounds is None:
            return EGameResult.Null, 100
        start, end = bounds
        if "ctrls_strips" in getattr(self.db, "templates", {}):
            identity, distance = MatchControlBanner(
                buffer[start:end], gray[start:end], self.db.templates, GAME_OVER_IDS, check_chroma=True,
                precomputed_binary=binary if start == 0 and end == gray.shape[0] else None)
            result = EGameResult.Win if ECtrlType.IsGameWin(identity) else EGameResult.Lose if ECtrlType.IsGameLose(identity) else EGameResult.Null
            return result, distance
        feature = ExtractFeature_Control_Grayed(gray[start:end, :], ctx=self.ctx)
        ctrl_ids, dists = self.db.SearchByFeature(feature, EAnnType.CTRLS)
        ctrl_id, dist = ctrl_ids[0], dists[0]
        if dist > self.ctx.cfg.strict_threshold:
            res = EGameResult.Null
        elif ECtrlType.IsGameWin(ctrl_id):
            res = EGameResult.Win
        elif ECtrlType.IsGameLose(ctrl_id):
            res = EGameResult.Lose
        else:
            res = EGameResult.Null

        # self.ctx.LogDebug(res=f"{res}", dists=dists[:3])

        if self.ctx.cfg.DEBUG_SAVE:
            SaveImage(buffer[start:end, :], os.path.join(self.ctx.cfg.debug_dir, "save", f"{self.event_type.name}.png"))
        return res, dist

    @staticmethod
    def CropMainContent(buffer, ctx=None):
        gray = cv2.cvtColor(buffer, cv2.COLOR_BGRA2GRAY)
        bounds = GameOverSensor.MainContentBounds(gray, ctx=ctx)
        if bounds is None:
            return None, False
        start, end = bounds
        return buffer[start:end, :], True

    @staticmethod
    def MainContentBounds(gray, ctx=None, return_binary=False):
        # Apply thresholding to create a binary image
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

        foreground_rows = cv2.reduce(binary, 1, cv2.REDUCE_MAX).ravel() != 0
        edges = np.empty(len(foreground_rows) + 1, dtype=bool)
        edges[0], edges[-1] = foreground_rows[0], foreground_rows[-1]
        edges[1:-1] = foreground_rows[1:] != foreground_rows[:-1]
        boundaries = np.flatnonzero(edges)
        start_indices, end_indices = boundaries[::2], boundaries[1::2]
        if start_indices.size == 0:
            return (None, binary) if return_binary else None

        # Get the maximum length range
        lengths = end_indices - start_indices
        max_index = np.argmax(lengths)
        start = start_indices[max_index] # no need to +1 since we insert a 0 at the beginning
        end   = end_indices[max_index]
        if end - start <= (ctx.cfg if ctx is not None else cfg).hash_size:
            return (None, binary) if return_binary else None

        bounds = (start, end)
        return (bounds, binary) if return_binary else bounds

    def DirtyRegions(self, directive):
        return (("main", self.crop_box),) if directive.need_game_over else ()

    def Sense(self, frame, t, directive, obs):
        self.Begin(frame, directive)
        if not directive.need_game_over:
            return
        if not self.Due("poll", t, 0.15, 0.033, directive.idle_flags.get(self.idle_key, True)):
            return
        if not self.CanSkip("main", self.crop_box):
            result, obs.game_over_dist = self.DetectGameResult()
            obs.game_over = result.name
            self.ObserveRegion("main", self.crop_box, result.name == "Null")


class GamePhaseSensor(VisualSensor):
    idle_key = "game_phase"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.crop_box  = None  # init when resize
        self.Reset()

    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        box    = self.ctx.regions[ratio_type][ERegionType.Phase]
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])

        self.crop_box = CropBox(left, top, left + width, top + height)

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

    def DirtyRegions(self, directive):
        return (("main", self.crop_box),) if directive.need_game_phase else ()

    def Sense(self, frame, t, directive, obs):
        self.Begin(frame, directive)
        if not directive.need_game_phase:
            return
        if not self.CanSkip("main", self.crop_box):
            result, obs.game_phase_dist = self.DetectGamePhase()
            obs.game_phase = result.name
            self.ObserveRegion("main", self.crop_box, result.name == "Null")


class RoundTurnSensor(VisualSensor):
    idle_key = "round"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.event_type = EGameEvent.Round
        self.crop_box   = None  # init when resize

        idx = ECtrlType.MY_TURN.value - ECtrlType.CTRL_SINGLE_FIRST.value
        self.my_turn_feature = HashToFeature(self.db["ctrls"][idx])
        idx = ECtrlType.OP_TURN.value - ECtrlType.CTRL_SINGLE_FIRST.value
        self.op_turn_feature = HashToFeature(self.db["ctrls"][idx])

        self.Reset()

    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        box    = self.ctx.regions[ratio_type][ERegionType.Round]
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])

        self.crop_box = CropBox(left, top, left + width, top + height)

        box    = self.ctx.regions[ratio_type][ERegionType.Turn]
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])

        self._turn_cache = None
        self.turn_crop_box = CropBox(left, top, left + width, top + height)

    def DetectCurrentRound(self, buffer):
        # Convert to grayscale
        gray = cv2.cvtColor(buffer, cv2.COLOR_BGRA2GRAY)
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

        bboxes = self.GetContentBBoxes(binary)
        hash_size = self.ctx.cfg.hash_size

        # detect round count, from right to left
        cur_round = 0
        base = 1
        index = len(bboxes) - 1
        while index >= 0:
            bbox = bboxes[index]

            # digit should crop from binary image
            content = binary[bbox.top:bbox.bottom, bbox.left:bbox.right]
            if "digits_glyphs" in getattr(self.db, "templates", {}):
                digit, _ = MatchDigit(content, self.db.templates)
            else:
                feature = ExtractFeature_Digit_Binalized(content, ctx=self.ctx)
                results, dists = self.db.SearchByFeature(feature, EAnnType.DIGITS)
                # 0 ~ 9 is for round's digit, which is solid
                digit = results[0]
                if digit < 0 or digit > 9 or dists[0] > self.ctx.cfg.strict_threshold:
                    digit = -1

            # accumulate
            if digit >= 0:
                # self.ctx.LogDebug(digit=digit, dists=dists[:3])
                cur_round += digit * base
                base *= 10
                index -= 1
            else:
                break

        if cur_round == 0:
            return -1

        # merge remain bboxes, detect round text
        if index < 0:
            return -1
        remain_bbox = bboxes[index]
        index -= 1
        while index >= 0:
            remain_bbox.Merge(bboxes[index])
            index -= 1

        if remain_bbox.width < hash_size or remain_bbox.height < hash_size:
            return -1

        content = buffer[remain_bbox.top:remain_bbox.bottom, remain_bbox.left:remain_bbox.right]
        if "ctrls_strips" in getattr(self.db, "templates", {}):
            identity, _ = MatchControlBanner(content, gray[remain_bbox.top:remain_bbox.bottom, remain_bbox.left:remain_bbox.right], self.db.templates, ROUND_IDS)
            found = identity >= 0
        else:
            feature = ExtractFeature_Control_Grayed(
                gray[remain_bbox.top:remain_bbox.bottom, remain_bbox.left:remain_bbox.right], ctx=self.ctx)
            ctrl_ids, dists = self.db.SearchByFeature(feature, EAnnType.CTRLS)
            # Keep digit matching strict; allow unambiguous small text rasterization.
            ambiguous = dists[0] > self.ctx.cfg.strict_threshold and dists[1] - dists[0] <= 5
            found = (dists[0] <= self.ctx.cfg.threshold) and not ambiguous and ECtrlType.IsRound(ctrl_ids[0])

        # self.ctx.LogDebug(found=found, dists=dists[:3], cur_round=cur_round)

        if self.ctx.cfg.DEBUG_SAVE:
            SaveImage(content, os.path.join(self.ctx.cfg.debug_dir, "save", f"{self.event_type.name}.png"))

        return cur_round if found else -1

    def GetContentBBoxes(self, binary):
        contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        bboxes = []
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            bboxes.append(CropBox(x, y, x + w, y + h))

        if not bboxes:
            return []

        bboxes.sort(key=lambda box: box.right)

        # Merge the bboxes that overlap along the x-axis
        merged_bboxes = []
        current_bbox = bboxes[0]
        for i in range(1, len(bboxes)):
            bbox = bboxes[i]
            if current_bbox.right >= bbox.left:
                current_bbox.Merge(bbox)
            else:
                merged_bboxes.append(current_bbox)
                current_bbox = bbox
        merged_bboxes.append(current_bbox)

        return merged_bboxes

    def DetectTurn(self):
        buffer = self.frame_buffer[
            self.turn_crop_box.top  : self.turn_crop_box.bottom,
            self.turn_crop_box.left : self.turn_crop_box.right
        ]
        if "turn_lab" in getattr(self.db, "templates", {}):
            cur16_bgr = cv2.resize(buffer, (16, 16), interpolation=cv2.INTER_AREA)[:, :, :3]
            now = self.ctx.clock.PerfCounter()
            cached = self._turn_cache
            idle = self._directive is None or self._directive.idle_flags.get("turn", True)
            if (idle and cached is not None and 0 <= now - cached[0] < 0.10
                    and np.array_equal(cur16_bgr, cached[1])):
                return cached[2]
            detected, dist = MatchTurn(cur16_bgr, self.db.templates)
            self._turn_cache = (now, cur16_bgr, (detected, float(dist)))
        else:
            feature = ExtractFeature_Control_Single(buffer, ctx=self.ctx)
            # self.buffer = buffer  # debug

            detected = ETurn.Null
            dist = 100
            if True:
                dist = FeatureDistance(feature, self.my_turn_feature)
                if dist <= self.ctx.cfg.strict_threshold:
                    detected = ETurn.My

            if detected == ETurn.Null:
                dist = FeatureDistance(feature, self.op_turn_feature)
                if dist <= self.ctx.cfg.strict_threshold:
                    detected = ETurn.Op

        return detected, float(dist)

    def Reset(self, scope="all"):
        super().Reset(scope)
        self._turn_cache = None

    def DirtyRegions(self, directive):
        return (("main", self.crop_box),) if directive.need_round else ()

    def Sense(self, frame, t, directive, obs):
        self.Begin(frame, directive)
        if directive.need_turn:
            turn, obs.turn_dist = self.DetectTurn()
            obs.turn_raw = turn.name
        if (directive.need_round and self.Due("round", t, 0.10, 0.011, directive.idle_flags.get("round", True))
                and not self.CanSkip("main", self.crop_box, max_age=0.40)):
            box = self.crop_box
            obs.round_num = int(self.DetectCurrentRound(frame[box.top:box.bottom, box.left:box.right]))
            self.ObserveRegion("main", box, obs.round_num < 0)

class ReplayBarSensor(VisualSensor):
    idle_key = "observer"

    def OnResize(self, width, height, ratio_type):
        self.Reset()
        self.replay_box = AuxiliaryRegion(ratio_type, "ReplayControlBar", width, height)

    def Sense(self, frame, t, directive, obs):
        if directive.need_observer_bar and self.Due("observer", t, 0.50, 0.05):
            box = self.replay_box
            obs.observer_bar_detected = MatchReplayControlBar(frame[box.top:box.bottom, box.left:box.right])[0]
