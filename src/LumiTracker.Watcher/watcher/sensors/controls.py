"""Visual control, round, turn, and replay detectors."""

import enum
import os
import cv2
import numpy as np

from .base import VisualSensor
from watcher.enums import EGameEvent, EGamePhase, ERegionType
from watcher.cv.feature import CropBox
from watcher.cv.image_io import SaveImage
from watcher.cv.regions import AuxiliaryRegion
from watcher.cv.text import (
    ControlGroupForId, GroupControlIds, MatchControlBanner, MatchDigit, MatchReplayControlBar, MatchTurn, foreground
)

MIN_CONTENT_PX = 10


class EGameResult(enum.Enum):
    Null = 0
    Win = 1
    Lose = 2


class BannerControlSensor(VisualSensor):
    poll_interval = None
    poll_phase = 0.0

    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        self.crop_box = self.ResolveRegion(self.region, client_width, client_height, ratio_type)

    def MatchBanner(self, buffer, gray=None, binary=None):
        groups = self.db.data["cv_meta"]["control_groups"]
        ids, colors, threshold = GroupControlIds(self.db, *self.groups)
        identity, distance = MatchControlBanner(buffer, gray, self.db.templates, ids,
                                                control_groups=groups, chroma_by_id=colors,
                                                threshold=threshold, check_chroma=bool(colors),
                                                precomputed_binary=binary)
        return ControlGroupForId(groups, identity), distance

    def _PollInterval(self, directive):
        return self.poll_interval

    def DirtyRegions(self, directive):
        return (("main", self.crop_box),) if getattr(directive, self.need_attr) else ()

    def Sense(self, frame, t, directive, obs):
        self.Begin(frame, directive)
        if not getattr(directive, self.need_attr):
            return
        interval = self._PollInterval(directive)
        if interval is not None and not self.Due(
                "poll", t, interval, self.poll_phase, directive.idle_flags.get(self.idle_key, True)):
            return
        if not self.CanSkip("main", self.crop_box):
            is_negative = self._ApplyDetection(obs)
            self.ObserveRegion("main", self.crop_box, is_negative)


class GameStartSensor(BannerControlSensor):
    # Matchmaking accept popup shows a small (~38%) "VS" inside the same box; true VS fills ~95%+.
    MIN_FILL_RATIO = 0.70
    idle_key = "game_start"
    need_attr = "need_game_start"
    region = ERegionType.GameStart
    groups = ("game_start",)
    event_type = EGameEvent.GameStart

    def _PollInterval(self, directive):
        return 0.20 if directive.state_name == "ActionPhase" else 0.10

    def DetectStart(self):
        buffer = self.Crop(self.crop_box)
        if buffer.size == 0:
            return False, 100.0
        gray = buffer if buffer.ndim == 2 else cv2.cvtColor(
            buffer, cv2.COLOR_BGRA2GRAY if buffer.shape[2] == 4 else cv2.COLOR_BGR2GRAY)
        binary, (_, _, w, h) = foreground(gray)
        crop_h, crop_w = gray.shape
        if w < crop_w * self.MIN_FILL_RATIO or h < crop_h * self.MIN_FILL_RATIO:
            return False, 100.0
        group, distance = self.MatchBanner(buffer, gray=gray, binary=binary)
        return group == "game_start", distance

    def _ApplyDetection(self, obs):
        result, obs.game_start_dist = self.DetectStart()
        obs.game_start = result
        return not result


class GameOverSensor(BannerControlSensor):
    idle_key = "game_over"
    need_attr = "need_game_over"
    poll_interval = 0.15
    poll_phase = 0.033
    region = ERegionType.GameOver
    groups = ("game_over_win", "game_over_lose")
    event_type = EGameEvent.GameOver

    def DetectGameResult(self):
        buffer = self.Crop(self.crop_box)
        gray = cv2.cvtColor(buffer, cv2.COLOR_BGRA2GRAY)
        bounds, binary = self.MainContentBounds(gray, return_binary=True)
        if bounds is None:
            return EGameResult.Null, 100
        start, end = bounds
        if self.ctx.cfg.DEBUG_SAVE:
            SaveImage(buffer[start:end], os.path.join(self.ctx.cfg.debug_dir, "save", self.event_type.name + ".png"))
        group, distance = self.MatchBanner(buffer[start:end], gray[start:end],
                                           binary if start == 0 and end == len(gray) else None)
        if group == "game_over_win":
            return EGameResult.Win, distance
        if group == "game_over_lose":
            return EGameResult.Lose, distance
        return EGameResult.Null, distance

    @staticmethod
    def MainContentBounds(gray, return_binary=False):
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
        if end - start <= MIN_CONTENT_PX:
            return (None, binary) if return_binary else None

        bounds = (start, end)
        return (bounds, binary) if return_binary else bounds

    def _ApplyDetection(self, obs):
        result, obs.game_over_dist = self.DetectGameResult()
        obs.game_over = result.name
        return result.name == "Null"


class GamePhaseSensor(BannerControlSensor):
    idle_key = "game_phase"
    need_attr = "need_game_phase"
    region = ERegionType.Phase
    groups = ("phase_action",)

    def DetectGamePhase(self):
        group, distance = self.MatchBanner(self.Crop(self.crop_box))
        return (EGamePhase.Action if group == "phase_action" else EGamePhase.Null), distance

    def _ApplyDetection(self, obs):
        result, obs.game_phase_dist = self.DetectGamePhase()
        obs.game_phase = result.name
        return result.name == "Null"


class RoundTurnSensor(VisualSensor):
    idle_key = "round"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.event_type = EGameEvent.Round
        self.crop_box   = None  # init when resize
        self.Reset()

    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        self.crop_box = self.ResolveRegion(ERegionType.Round, client_width, client_height, ratio_type)
        self.turn_crop_box = self.ResolveRegion(ERegionType.Turn, client_width, client_height, ratio_type)
        self._turn_cache = None

    def DetectCurrentRound(self, buffer):
        # Convert to grayscale
        gray = cv2.cvtColor(buffer, cv2.COLOR_BGRA2GRAY)
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

        bboxes = self.GetContentBBoxes(binary)

        # detect round count, from right to left
        cur_round = 0
        base = 1
        index = len(bboxes) - 1
        while index >= 0:
            bbox = bboxes[index]

            # digit should crop from binary image
            content = binary[bbox.top:bbox.bottom, bbox.left:bbox.right]
            digit, _ = MatchDigit(content, self.db.templates)

            # accumulate
            if digit >= 0:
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

        if remain_bbox.width < MIN_CONTENT_PX or remain_bbox.height < MIN_CONTENT_PX:
            return -1

        content = buffer[remain_bbox.top:remain_bbox.bottom, remain_bbox.left:remain_bbox.right]
        ids, _, threshold = GroupControlIds(self.db, "round")
        gray_content = gray[remain_bbox.top:remain_bbox.bottom, remain_bbox.left:remain_bbox.right]
        identity, _ = MatchControlBanner(content, gray_content, self.db.templates, ids, threshold=threshold)
        found = identity >= 0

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
        buffer = self.Crop(self.turn_crop_box)
        cur16_bgr = cv2.resize(buffer, (16, 16), interpolation=cv2.INTER_AREA)[:, :, :3]
        now = self.ctx.clock.PerfCounter()
        cached = self._turn_cache
        idle = self._directive is None or self._directive.idle_flags.get("turn", True)
        if (idle and cached is not None and 0 <= now - cached[0] < 0.10
                and np.array_equal(cur16_bgr, cached[1])):
            return cached[2]
        detected, dist = MatchTurn(cur16_bgr, self.db.templates)
        self._turn_cache = (now, cur16_bgr, (detected, float(dist)))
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
            obs.round_num = int(self.DetectCurrentRound(self.Crop(box)))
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
