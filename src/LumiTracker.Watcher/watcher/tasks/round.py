from .base import TaskBase

from ..enums import EAnnType, ECtrlType, EGameEvent, ERegionType, ETurn
from ..config import override
from ..feature import CropBox, ExtractFeature_Control_Grayed, ExtractFeature_Digit_Binalized
from ..feature import ExtractFeature_Control_Single, HashToFeature, FeatureDistance
from ..image_io import SaveImage
from ..stream_filter import StreamFilter, TURN_PROFILE, ROUND_PROFILE
from ..states.base import EGameState
from ..text_cv import MatchTurn, MatchDigit, MatchControlBanner, ROUND_IDS

import numpy as np
import logging
import os
import cv2

class RoundTask(TaskBase):
    def __init__(self, frame_manager=None, ctx=None):
        super().__init__(frame_manager, ctx=ctx)
        self.event_type = EGameEvent.Round
        self.crop_box   = None  # init when resize

        idx = ECtrlType.MY_TURN.value - ECtrlType.CTRL_SINGLE_FIRST.value
        self.my_turn_feature = HashToFeature(self.db["ctrls"][idx])
        idx = ECtrlType.OP_TURN.value - ECtrlType.CTRL_SINGLE_FIRST.value
        self.op_turn_feature = HashToFeature(self.db["ctrls"][idx])

        self.Reset()

    @override
    def Reset(self):
        self.InvalidateDirtyCache()
        self.filter = StreamFilter(ctx=self.ctx, null_val=-1, **ROUND_PROFILE)
        self.turn_filter = StreamFilter(ctx=self.ctx, null_val=ETurn.Null, **TURN_PROFILE)
        self.raw_turn = ETurn.Null

    @override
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

        self.turn_crop_box = CropBox(left, top, left + width, top + height)

    @override
    def Tick(self):
        self.TickTurn()
        self.TickRound()

    def TickTurn(self):
        detected, dist = self.DetectTurn()
        self.raw_turn = detected
        detected = self.turn_filter.Filter(detected, dist)
        if detected != ETurn.Null:
            self.ctx.LogDebug(turn=f"{detected}", dist=dist)
            self.fm.SetTurn(detected)

    def TickRound(self):
        if (self.CanSkip("main", self.crop_box, idle=self.filter.IsIdle())
                or (getattr(self.fm, "state", None) is not None
                    and self.fm.state.GetState().name == "ActionPhase"
                    and self.dirty_gate.CanSkip(self, "main", self.crop_box, self.frame_buffer,
                                               self.filter.IsIdle(), max_age=0.05))):
            self.filter.Filter(-1)
            return
        buffer = self.frame_buffer[
            self.crop_box.top  : self.crop_box.bottom,
            self.crop_box.left : self.crop_box.right
        ]

        cur_round = self.DetectCurrentRound(buffer)
        self.ObserveRegion("main", self.crop_box, cur_round == -1)
        # before = cur_round
        cur_round = self.filter.Filter(cur_round, dist=0)
        # after = cur_round
        # self.ctx.LogDebug(before=before, after=after)

        if (cur_round != -1) and (self.fm.round != cur_round):
            self.fm.round = cur_round
            if getattr(self.fm, "state", None) is not None and self.fm.state.GetState() == EGameState.GameNotStarted:
                return
            self.ctx.EmitEvent(self.event_type,
                info=f"Found Round Text",
                round=self.fm.round,
                )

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
            detected, dist = MatchTurn(buffer, self.db.templates)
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
