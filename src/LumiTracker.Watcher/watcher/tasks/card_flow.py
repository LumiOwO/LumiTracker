from .base import TaskBase

from ..enums import EGameEvent, ERegionType, EAnnType, ETurn
from ..config import override
from ..feature import CropBox, ActionCardHandler, CardName
from ..feature import ExtractFeature_Digit_Binalized
from ..text_cv import MatchDigit
from ..stream_filter import CARD_FLOW_PROFILE, StreamFilter
from ..cv_recognition import (
    L1_SIZE, action_center_mask, extract_l1_labs_batch, safe_mask,
    vector_from_lab, vectors_from_labs_batch,
)

from collections import deque, defaultdict
import cv2
import numpy as np

class CenterCropTask(TaskBase):
    LAYOUT_SPAN_H = 4.90
    L1_STRONG = 0.66
    L1_FLOOR = 0.52
    L1_MEAN_MIN = 0.74

    def __init__(self, frame_manager=None, ctx=None):
        super().__init__(frame_manager, ctx=ctx)
        self.center_crop   = None
        self.flow_anchor   = None
        self.KERNEL        = None
        self.center_art_crop = None
        self._last_l1_cache = None
        self._active_layout_cache = None
        self._l1_sims_stale = False
        self._ClearSlotReuseCache()
        self._handler_pool = [ActionCardHandler(ctx=self.ctx) for _ in range(10)]

    def Reset(self):
        self.InvalidateDirtyCache()
        self._last_l1_cache = None
        self._active_layout_cache = None
        self._l1_sims_stale = False
        self._ClearSlotReuseCache()

    def _ClearSlotReuseCache(self):
        self._slot_l2_cache = {}
        self._slot_count = 0
        self._slot_last_time = None

    def _Handlers(self, bboxes):
        while len(self._handler_pool) < len(bboxes):
            self._handler_pool.append(ActionCardHandler(ctx=self.ctx))
        handlers = self._handler_pool[:len(bboxes)]
        for handler, bbox in zip(handlers, bboxes):
            handler.OnResize(bbox)
        return handlers

    def _RecognizeCenterSlots(self, bboxes, costs, now):
        num_bboxes = len(bboxes)
        if self._slot_last_time is not None and now < self._slot_last_time:
            self._ClearSlotReuseCache()
        self._slot_last_time = now
        handlers = self._Handlers(bboxes)
        precomputed_l1 = self._ConsumePrecomputedL1(self.frame_buffer, bboxes)
        recognizer = getattr(self.db, "recognizer", None)
        can_cache = self.ctx.cfg.stable_slot_l2_reuse and precomputed_l1 is not None and recognizer is not None
        if num_bboxes != self._slot_count or not can_cache:
            self._slot_l2_cache.clear()
        self._slot_count = num_bboxes
        results = [None] * num_bboxes
        fresh = []
        for i, (bbox, handler) in enumerate(zip(bboxes, handlers)):
            cached = self._slot_l2_cache.get(i) if can_cache else None
            cur_l1 = None if precomputed_l1 is None or precomputed_l1[i] is None else precomputed_l1[i][0]
            if cached is not None:
                key, last_l1, timestamp, result, quality = cached
                card_id, _, details = result
                if (key == self._BoxKey(bbox) and card_id >= 0
                        and card_id not in recognizer.member_clusters
                        and cur_l1 is not None and cur_l1.shape == last_l1.shape
                        and float(np.dot(cur_l1, last_l1)) >= 0.996
                        and self._ReusableDetails(details)
                        and 0.0 <= now - timestamp < 0.15):
                    handler._ExtractRegion(self.frame_buffer)
                    handler.quality, handler.details = quality, details
                    results[i] = result
                    if self.ctx.observer is not None:
                        self.ctx.observer.OnCardUpdated(handler, self.frame_buffer, result)
                    continue
            fresh.append(i)
        if fresh:
            if self._l1_sims_stale and precomputed_l1 is not None and recognizer is not None:
                # Stable cosine does not guarantee unchanged Top-5 ordering on fresh L2 paths.
                for size, matrix in ((864, self._center_l1),
                                     (1044, self.db.templates["action_l1"][:len(self._center_l1)])):
                    slots = [i for i in fresh if precomputed_l1[i] is not None
                             and precomputed_l1[i][0].size == size]
                    if slots:
                        rows = np.asarray([precomputed_l1[i][0] for i in slots]) @ matrix.T
                        for i, row in zip(slots, rows):
                            precomputed_l1[i] = (precomputed_l1[i][0], row)
            fresh_results = ActionCardHandler.UpdateBatch(
                [handlers[i] for i in fresh], self.frame_buffer, self.db,
                observed_costs=[costs[i] for i in fresh],
                precomputed_l1=None if precomputed_l1 is None else [precomputed_l1[i] for i in fresh])
            for i, result in zip(fresh, fresh_results):
                results[i] = result
                self._slot_l2_cache.pop(i, None)
                if (can_cache and precomputed_l1[i] is not None and result[0] >= 0
                        and result[0] not in recognizer.member_clusters and self._ReusableDetails(result[2])):
                    self._slot_l2_cache[i] = (self._BoxKey(bboxes[i]), precomputed_l1[i][0].copy(),
                                               now, result, handlers[i].quality)
        return handlers, results

    @staticmethod
    def _ReusableDetails(details):
        if not isinstance(details, dict):
            return False
        values = [details.get("l2"), details.get("margin")]
        if any(isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.number))
               or not np.isfinite(value) for value in values):
            return False
        return values[0] >= 0.85 and values[1] >= 0.10

    @staticmethod
    def _BoxKey(box):
        return box.left, box.top, box.right, box.bottom

    def _ConsumePrecomputedL1(self, frame_buffer, bboxes):
        cached, self._last_l1_cache = self._last_l1_cache, None
        if cached is None:
            return None
        frame, keys, vectors, sims = cached
        if frame is not frame_buffer or keys != tuple(self._BoxKey(box) for box in bboxes):
            return None
        return list(zip(vectors, sims))

    @override
    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        self._ClearSlotReuseCache()
        self._active_layout_cache = None
        self._l1_sims_stale = False
        box    = self.ctx.regions[ratio_type][ERegionType.Center]        # left, top, width, height
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])
        self.center_crop = CropBox(left, top, left + width, top + height)

        box    = self.ctx.regions[ratio_type][ERegionType.FlowAnchor]
        left   = round(client_width  * box[0])
        top    = round(client_height * box[1])
        width  = round(client_width  * box[2])
        height = round(client_height * box[3])
        self.flow_anchor = CropBox(left, top, left + width, top + height)

        self._last_l1_cache = None
        recognizer = getattr(self.db, "recognizer", None)
        self._center_l1 = getattr(recognizer, "action_center_l1", None)
        if self._center_l1 is None and getattr(self.db, "templates", None):
            count = len(self.db["actions"])
            self._center_l1 = np.asarray([
                vector_from_lab(cv2.resize(lab, L1_SIZE, interpolation=cv2.INTER_AREA), action_center_mask())
                for lab in self.db.templates["action_l2"][:count]
            ], dtype=np.float32)
        self.center_art_crop = CropBox(self.center_crop.left, top, self.center_crop.right, top + height)
        self._layout_boxes = {}
        bounds = CropBox(0, 0, client_width, client_height)
        for count in range(1, 11):
            pitch = self.LAYOUT_SPAN_H * height / (count + 1)
            boxes = []
            for slot in range(count):
                cx = client_width / 2.0 + (slot - (count - 1) / 2.0) * pitch
                x = round(cx - width / 2.0)
                box = CropBox(x, top, x + width, top + height)
                if box.Inside(bounds):
                    boxes.append(box)
            self._layout_boxes[count] = boxes
        self._sentinel_boxes = [self._layout_boxes[1][0]] if self._layout_boxes[1] else []
        self._sentinel_counts = [1] if self._sentinel_boxes else []
        for count in (2, 4, 6, 8, 10):
            if len(self._layout_boxes[count]) == count:
                self._sentinel_boxes.append(self._layout_boxes[count][count // 2])
                self._sentinel_counts.append(count)

        size = (5, 3) if client_height < 800 else (7, 5)
        self.KERNEL = np.ones(size, np.uint8)

    def DetectCenterCards(self):
        self._last_l1_cache = None
        self._l1_sims_stale = False
        if not self.ctx.cfg.stable_slot_l2_reuse:
            self._active_layout_cache = None
            self._ClearSlotReuseCache()
        if self.ctx.cfg.DEBUG:
            self.bboxes = []
            self.center_buffer = self.frame_buffer[
                self.center_crop.top:self.center_crop.bottom, self.center_crop.left:self.center_crop.right]
            self.gray = None
            self.thresh = None
        if self.CanSkip("center", self.center_art_crop):
            self._active_layout_cache = None
            return [], []
        result = self._DetectCenterCards()
        self.ObserveRegion("center", self.center_art_crop, not result[0])
        if self.ctx.cfg.DEBUG:
            self.bboxes = result[0]
        if result[0] and self.ctx.observer is not None:
            self.ctx.observer.OnCenterCards(self, result)
        return result

    def DirtyRegions(self):
        return [("center", self.center_art_crop)]

    def _DetectCenterCards(self):
        now = self.ctx.clock.PerfCounter()
        if self.ctx.cfg.stable_slot_l2_reuse and self._active_layout_cache is not None:
            result = self._TryActiveLayout(now)
            if result is not None:
                return result
        self._active_layout_cache = None
        recognizer = getattr(self.db, "recognizer", None)
        if self._center_l1 is None or not len(self._center_l1):
            return [], []
        matrix = self._center_l1
        cache = {}

        def evaluate(boxes):
            pending = {self._BoxKey(box): box for box in boxes if self._BoxKey(box) not in cache}
            if not pending:
                return
            labs = extract_l1_labs_batch([
                self.frame_buffer[box.top:box.bottom, box.left:box.right] for box in pending.values()])
            vectors = vectors_from_labs_batch(labs, action_center_mask())
            sims = vectors @ matrix.T
            for key, lab, vector, row in zip(pending, labs, vectors, sims):
                cache[key] = (lab, vector, row, float(np.max(row)))

        def scores(boxes):
            return np.asarray([cache[self._BoxKey(box)][3] for box in boxes])

        def confirm(boxes):
            if recognizer is None:
                return len(boxes)
            entries = [cache[self._BoxKey(box)] for box in boxes]
            images = [self.frame_buffer[box.top:box.bottom, box.left:box.right] for box in boxes]
            results = self.db.RecognizeCards(images, ["action"] * len(boxes),
                                             precomputed_l1=[(entry[1], entry[2]) for entry in entries])
            return sum(result.card_id >= 0 for result in results)

        evaluate(self._sentinel_boxes)
        admitted = []
        for count, box in zip(self._sentinel_counts, self._sentinel_boxes):
            score = cache[self._BoxKey(box)][3]
            candidates = (1, 3, 5, 7, 9) if count == 1 else (count,)
            admitted.extend(n for n in candidates
                            if score >= (self.L1_STRONG if n <= 4 else self.L1_FLOOR)
                            and len(self._layout_boxes[n]) == n)
        if not admitted:
            return [], []
        for edge in (0, -1):
            evaluate([self._layout_boxes[n][edge] for n in admitted if n >= 3])
            surviving = []
            for n in admitted:
                if n < 3:
                    surviving.append(n)
                    continue
                layout = self._layout_boxes[n]
                indices = (n // 2, 0) if edge == 0 else (n // 2, 0, n - 1)
                values = scores([layout[i] for i in indices])
                if (values[-1] >= (self.L1_STRONG if n <= 4 else self.L1_FLOOR)
                        and np.count_nonzero(values < self.L1_STRONG) <= (n >= 5)):
                    surviving.append(n)
            admitted = surviving
        evaluate([box for n in admitted for box in self._layout_boxes[n]])
        valid = []
        for count in admitted:
            values = scores(self._layout_boxes[count])
            mean = float(np.mean(values))
            strong = int(np.count_nonzero(values >= self.L1_STRONG))
            if (mean >= self.L1_MEAN_MIN and np.min(values) >= self.L1_FLOOR
                    and strong >= count - (count >= 5)):
                valid.append((float(np.maximum(0.0, values - 0.64).sum()), count, mean))
        if not valid:
            return [], []
        _, count, mean = max(valid)
        boxes = self._layout_boxes[count]
        if mean < 0.84 and recognizer is not None and not confirm([boxes[int(np.argmax(scores(boxes)))]]):
            return [], []
        if count <= 4:
            keys = {self._BoxKey(box) for box in boxes}
            supersets = [(larger, self._layout_boxes[larger]) for larger in range(count + 1, 11)
                         if (larger + 1) % (count + 1) == 0 and len(self._layout_boxes[larger]) == larger]

            def strikes(layout):
                return sum(cache[self._BoxKey(box)][3] < self.L1_STRONG for box in layout
                           if self._BoxKey(box) in cache)

            probes = []
            for larger, layout in supersets:
                sentinel = layout[larger // 2]
                if (strikes(layout) < 2 and self._BoxKey(sentinel) in cache
                        and cache[self._BoxKey(sentinel)][3] < self.L1_STRONG):
                    probe = next((box for box in layout if self._BoxKey(box) not in cache), None)
                    if probe is not None:
                        probes.append(probe)
            evaluate(probes)
            for larger, extra_layout in supersets:
                # Two weak slots make the M - 1 strong-slot requirement unreachable.
                if strikes(extra_layout) >= 2:
                    continue
                evaluate(extra_layout)
                values = scores(extra_layout)
                if np.count_nonzero(values >= self.L1_STRONG) < larger - 1:
                    continue
                extras = [box for box, value in zip(extra_layout, values)
                          if value >= self.L1_STRONG and self._BoxKey(box) not in keys]
                if confirm(extras) + count >= larger - 1:
                    return [], []

        entries = [cache[self._BoxKey(box)] for box in boxes]
        vectors = [entry[1] for entry in entries]
        similarities = [entry[2] for entry in entries]
        full_slots = list(range(count)) if count <= 8 else [count - 1]
        full_vectors = vectors_from_labs_batch([entries[i][0] for i in full_slots], safe_mask("action", L1_SIZE))
        full_sims = full_vectors @ self.db.templates["action_l1"][:len(matrix)].T
        for i, vector, row in zip(full_slots, full_vectors, full_sims):
            vectors[i], similarities[i] = vector, row
        self._last_l1_cache = (self.frame_buffer, tuple(self._BoxKey(box) for box in boxes),
                               vectors, similarities)
        costs = [self._ReadCost(box) for box in boxes]
        if self.ctx.cfg.stable_slot_l2_reuse:
            self._active_layout_cache = (self.frame_buffer.shape[:2], count, boxes, costs,
                                         np.asarray([entry[1] for entry in entries]), similarities,
                                         self._SampleCenterArt(), now)
        return boxes, costs

    def _SampleCenterArt(self):
        ys, xs = self.dirty_gate._Coordinates(self.center_art_crop, self.frame_buffer.shape)
        return self.frame_buffer[ys, xs, :3].astype(np.int16)

    def _TryActiveLayout(self, now):
        shape, count, boxes, costs, previous, similarities, snapshot, timestamp = self._active_layout_cache
        if shape != self.frame_buffer.shape[:2] or not 0.0 <= now - timestamp < 0.15:
            return None
        if count <= 4:
            difference = np.abs(self._SampleCenterArt() - snapshot)
            if (not difference.size or np.mean(difference) >= self.dirty_gate.threshold
                    or np.max(np.mean(difference, axis=1)) >= self.dirty_gate.local_threshold):
                return None
        labs = extract_l1_labs_batch([
            self.frame_buffer[box.top:box.bottom, box.left:box.right] for box in boxes])
        current = vectors_from_labs_batch(labs, action_center_mask())
        if current.shape != previous.shape or not all(
                float(np.dot(cur, prev)) >= 0.996 for cur, prev in zip(current, previous)):
            return None
        vectors = list(current)
        full_slots = list(range(count)) if count <= 8 else [count - 1]
        full_vectors = vectors_from_labs_batch([labs[i] for i in full_slots], safe_mask("action", L1_SIZE))
        for i, vector in zip(full_slots, full_vectors):
            vectors[i] = vector
        self._last_l1_cache = (self.frame_buffer, tuple(self._BoxKey(box) for box in boxes),
                               vectors, similarities)
        self._l1_sims_stale = True
        return boxes, costs

    def _ReadCost(self, card_box):
        cx_orb = card_box.left + self.flow_anchor.left
        half_w = max(12, round(0.14 * self.flow_anchor.width))
        crop_left = max(0, cx_orb - half_w)
        crop_right = min(self.frame_buffer.shape[1], cx_orb + half_w)
        center_buffer = self.frame_buffer[
            self.center_crop.top:self.center_crop.bottom, crop_left:crop_right]
        if not center_buffer.size:
            return -1
        gray = cv2.cvtColor(center_buffer, cv2.COLOR_BGR2GRAY)

        _, thresh = cv2.threshold(gray, 75, 255, cv2.THRESH_BINARY_INV)

        thresh = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE, self.KERNEL, iterations=1)

        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        FILTER_H = self.center_crop.height * 0.5
        FILTER_W = FILTER_H * 2.0
        filtered_bboxes = []
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if h < FILTER_H or w >= FILTER_W or w <= 1:
                continue
            filtered_bboxes.append(CropBox(x, y, x + w, y + h))
        if not filtered_bboxes:
            return -1
        
        if len(filtered_bboxes) > 1:
            filtered_bboxes.sort(key=lambda box: box.left)
        
        def CanMerge(a, b):
            if a.right < b.left or a.bottom < b.top or a.top > b.bottom:
                return False
            merged_width = max(a.right, b.right) - min(a.left, b.left)
            if merged_width >= FILTER_W:
                return False
            return True

        merged_bboxes = []
        current_bbox = filtered_bboxes[0]
        for bbox in filtered_bboxes[1:]:
            if CanMerge(current_bbox, bbox):
                current_bbox.Merge(bbox)
            else:
                merged_bboxes.append(current_bbox)
                current_bbox = bbox
        merged_bboxes.append(current_bbox)

        detected = []
        for bbox in merged_bboxes:
            content = gray[bbox.top:bbox.bottom, bbox.left:bbox.right]
            hist = np.zeros((256,), dtype=np.float32)
            cv2.calcHist([content], [0], None, [256], [0, 256], hist=hist)
            hist_sum = hist.sum()
            if hist_sum == 0:
                continue
            hist /= hist_sum
            cdf = hist.cumsum()
            thres = min(np.searchsorted(cdf, 0.20), 255)

            _, binary = cv2.threshold(content, thres, 255, cv2.THRESH_BINARY_INV)

            white_y, white_x = np.where(binary == 255)
            if white_y.size == 0 or white_x.size == 0:
                continue
            left    = np.min(white_x)
            right   = np.max(white_x) + 1
            top     = np.min(white_y)
            bottom  = np.max(white_y) + 1
            if bottom - top < FILTER_H or right - left >= FILTER_W:
                continue
            binary  = binary[top:bottom, left:right]

            if "digits_glyphs" in getattr(self.db, "templates", {}):
                # Cost outlines vary horizontally with the card's perspective animation.
                matches = [MatchDigit(cv2.resize(binary,
                    (max(2, round(binary.shape[1] * scale)), binary.shape[0]), interpolation=cv2.INTER_AREA),
                    self.db.templates, is_cost=True) for scale in (0.85, 0.90, 0.95, 1.0)]
                digit, _ = min(matches, key=lambda match: match[1] if match[0] >= 0 else float("inf"))
                if digit < 0:
                    for quantile in (0.15, 0.25):
                        _, alternate = cv2.threshold(content, min(np.searchsorted(cdf, quantile), 255),
                                                     255, cv2.THRESH_BINARY_INV)
                        x, y, w, h = cv2.boundingRect(alternate)
                        if h < FILTER_H or w >= FILTER_W:
                            continue
                        glyph = alternate[y:y+h, x:x+w]
                        matches.extend(MatchDigit(cv2.resize(glyph,
                            (max(2, round(w * scale)), h), interpolation=cv2.INTER_AREA),
                            self.db.templates, is_cost=True) for scale in (0.85, 0.90, 0.95, 1.0))
                    digit, _ = min(matches, key=lambda match: match[1] if match[0] >= 0 else float("inf"))
            else:
                feature = ExtractFeature_Digit_Binalized(binary, ctx=self.ctx)
                results, dists = self.db.SearchByFeature(feature, EAnnType.DIGITS)
                digit = results[0]
                if digit < 10 or digit > 19 or dists[0] > self.ctx.cfg.strict_threshold:
                    digit = -1
                else:
                    digit -= 10

            if 0 <= digit <= 6:
                digit_x = crop_left + bbox.left + (left + right) / 2.0
                detected.append((abs(digit_x - cx_orb), digit))

        return min(detected)[1] if detected else -1

class DeckBurst:
    def __init__(self, timestamp, x):
        self.t_start = self.t_end = timestamp
        self.x_first = self.x_last = x
        self.vx = 0
        self.direction = "unknown"
        self.consumed = False

    def Update(self, timestamp, x):
        self.t_end, self.x_last = timestamp, x
        self.vx = self.x_last - self.x_first
        self.direction = "exit" if self.vx >= 3 else "enter" if self.vx <= -3 else "unknown"


class CardFlowTask(CenterCropTask):
    WAIT_TIME        = 1.2  # seconds
    QUEUE_TIME_RANGE = 8.0  # seconds

    class SignalInfo:
        def __init__(self, num_cards, t_begin, t_end, cards, valid):
            self.num_cards = num_cards
            self.t_begin   = t_begin
            self.t_onset   = t_begin
            self.t_end     = t_end
            self.cards     = cards
            self.valid     = valid
            self.t_disappear = None
            self.observed_turn = ETurn.Null
            self.slot_boxes = []
            self.slot_thumbs = []
            self.max_my_flip = self.max_op_flip = self.max_down_glide = 0.0
            self.probe_frames = 0
            self.occluded = False
            self.last_probe_t = None

    def __init__(self, frame_manager=None, need_deck=True, need_dump=True, ctx=None, respect_board_guard=True):
        super().__init__(frame_manager, ctx=ctx)
        self.my_deck_crop  = None
        self.op_deck_crop  = None
        self.deck_dst_size = None
        self.need_deck     = need_deck
        self.need_dump     = need_dump
        self.respect_board_guard = respect_board_guard
        self.Reset()
    
    @override
    def Reset(self):
        super().Reset()
        self.filter        = StreamFilter(ctx=self.ctx, null_val=0, **CARD_FLOW_PROFILE)
        self.card_recorder = {}
        self._last_detection_time = None
        self._dim_since = None
        self._active_info = None
        self._best_slots = {}
        self._backs_distinguishable = False
        self._flip_cache = {}
        self._flip_ids = None
        self._flip_patch_size = None
        self._last_recognized_num_cards = 0
        
        self.signaled_num_cards = 0
        self.signaled_timestamp = 0
        self.signal_queue  = deque()
        self.my_deck_queue = deque()
        self.op_deck_queue = deque()
        self._deck_absent_since = [None, None]

        self.my_card_back_scaled = np.zeros((0,))
        self.op_card_back_scaled = np.zeros((0,))
        self._scaled_card_back_ids = [None, None]
        self.invalid_card_back_notified = False

    @override
    def OnResize(self, client_width, client_height, ratio_type):
        self.Reset()
        super().OnResize(client_width, client_height, ratio_type)

        box    = self.ctx.regions[ratio_type][ERegionType.Deck]
        box_left, box_top, box_width, box_height = box
        left   = round(client_width  * box_left)
        width  = round(client_width  * box_width)
        height = round(client_height * box_height)
        # my deck
        top    = round(client_height * box_top)
        self.my_deck_crop = CropBox(left, top, left + width, top + height)
        # op deck is at the mirror position
        box_top = 1.0 - (box_top + box_height)
        top    = round(client_height * box_top)
        self.op_deck_crop = CropBox(left, top, left + width, top + height)

        # Dst deck size when resize deck buffer
        dst_height = 100
        aspect_ratio = width / height
        dst_width = int(dst_height * aspect_ratio)
        self.deck_dst_size = (dst_width, dst_height)

        self.scale = dst_height / height
        self.ctx.LogDebug(DeckScale=self.scale)
        self.my_card_back_scaled = np.zeros((0,))
        self.op_card_back_scaled = np.zeros((0,))
        self.invalid_card_back_notified = False

    @override
    def Tick(self):
        self._DetectCards()

        if self.need_deck:
            self._DetectDeck(is_op=False)
            self._DetectDeck(is_op=True)

        if self.need_dump:
            for info in self.signal_queue:
                self._ProbeDeparture(info)
            while len(self.signal_queue) > 0:
                dumped = self._DumpDetected(self.signal_queue[0])
                if dumped:
                    self.signal_queue.popleft()
                else:
                    break

    def _DetectCards(self):
        now = self.ctx.clock.PerfCounter()
        if self._last_detection_time is not None and now < self._last_detection_time:
            self.Reset()
        self._last_detection_time = now
        if self.respect_board_guard and getattr(getattr(self.fm, "board_guard", None), "is_dimmed", False):
            if self._active_info is not None:
                self._active_info.occluded = True
            if self._dim_since is None:
                self._dim_since = now
            elif now - self._dim_since > 0.35 and self.signaled_num_cards == 0:
                self.card_recorder.clear()
                self._best_slots.clear()
                self.filter.Reset()
            return
        self._dim_since = None
        if self.signaled_num_cards == 0:
            self._PruneRecordedCards(now)

        # center
        bboxes, costs = self.DetectCenterCards()
        num_bboxes = len(bboxes)
        # self.ctx.LogDebug(num_bboxes=num_bboxes)

        if self.ctx.cfg.DEBUG:
            detected = []
            debug_bboxes = []
        recorder = self.card_recorder.get(num_bboxes, [])
        if num_bboxes and not recorder:
            recorder = [deque() for _ in range(num_bboxes)]
            self.card_recorder[num_bboxes] = recorder

        invalid_count = 0
        valid_dists = []
        handlers, results = self._RecognizeCenterSlots(bboxes, costs, now)
        for i, (bbox, result) in enumerate(zip(bboxes, results)):
            card_id, dist, dists = result

            if card_id >= 0:
                threshold = self.ctx.cfg.threshold
                weight = max(1.0, (threshold - dist) / threshold * 3.0)
                recorder[i].append((now, card_id, weight, dist))
                valid_dists.append(dist)
            else:
                invalid_count += 1

            if self.ctx.cfg.DEBUG:
                debug_bboxes.append(bbox)
                detected.append((card_id, dists))

        num_cards = num_bboxes if invalid_count != num_bboxes else 0
        if num_cards > 0:
            self._last_recognized_num_cards = num_cards
        elif self._CanConfirmCountFromGeometry(num_bboxes, now):
            num_cards = num_bboxes

        if self.ctx.cfg.DEBUG:
            self.bboxes = debug_bboxes
            # if detected:
            #     self.ctx.LogDebug(center=[(CardName(card_id, self.db), dists) for card_id, dists in detected])

        if bboxes and valid_dists:
            mean_dist = float(np.mean(valid_dists))
            best = self._best_slots.get(num_bboxes)
            if best is None or mean_dist < best[0]:
                self._best_slots[num_bboxes] = (mean_dist, list(bboxes), [cv2.resize(cv2.cvtColor(
                    self.frame_buffer[b.top:b.bottom, b.left:b.right], cv2.COLOR_BGR2GRAY),
                    (24, 36), interpolation=cv2.INTER_AREA) for b in bboxes])
        if self._active_info is not None and num_bboxes == self.signaled_num_cards:
            info = self._active_info
            info.occluded = False
            if info.t_disappear is not None:
                info.t_disappear = None
                info.max_my_flip = info.max_op_flip = info.max_down_glide = 0.0
                info.probe_frames = 0
                info.last_probe_t = None
            best = self._best_slots.get(num_cards)
            if best is not None:
                info.slot_boxes, info.slot_thumbs = best[1:]
        if self._active_info is not None and num_bboxes == 0:
            if self._active_info.t_disappear is None:
                self._active_info.t_disappear = now
            self._ProbeDeparture(self._active_info)

        # Stream filtering retains independent departure evidence.
        frame_dist = float(np.median(valid_dists)) if valid_dists else self.ctx.cfg.threshold
        num_cards = self.filter.Filter(num_cards, dist=frame_dist)
        # self.ctx.LogDebug(num_cards=num_cards)
        if num_cards > 0:
            self.signaled_num_cards = num_cards
            self.signaled_timestamp = self.ctx.clock.PerfCounter()
            cards, valid = self.GetRecordedCards(num_cards)
            self._active_info = self.SignalInfo(num_cards, now, now, cards, valid)
            self._active_info.t_onset = min((vote[0] for votes in self.card_recorder[num_cards]
                                            for vote in votes), default=now)
            self._active_info.observed_turn = getattr(self.fm, "turn", ETurn.Null)
            best = self._best_slots.get(num_cards)
            if best is not None:
                self._active_info.slot_boxes, self._active_info.slot_thumbs = best[1:]
            self.ctx.LogDebug(info="[CardFlow]", t_start=self.signaled_timestamp)

        if (self.signaled_num_cards != 0) and self.filter.PrevSignalHasLeft():
            num_cards = self.signaled_num_cards
            cards, valid = self.GetRecordedCards(num_cards)
            info = self._active_info
            info.cards, info.valid, info.t_end = cards, valid, now
            if info.t_disappear is None:
                info.t_disappear = now
            self._active_info = None
            self._best_slots.clear()
            self.signal_queue.append(info)
            self.card_recorder = {}
            self.signaled_num_cards = 0
            self._last_recognized_num_cards = 0
            self.ctx.LogDebug(info="[CardFlow]", t_end=info.t_end)

    def _CanConfirmCountFromGeometry(self, num_cards, now):
        if (num_cards == 0 or self.signaled_num_cards != 0
                or num_cards != self._last_recognized_num_cards
                or not self.filter.HasPendingCandidate()):
            return False
        cards, valid = self.GetRecordedCards(num_cards)
        if not valid:
            return False
        for card, votes in zip(cards, self.card_recorder[num_cards]):
            real_votes = [vote for vote in votes if vote[1] == card]
            if (len(real_votes) < self.filter.min_frames
                    or now - real_votes[-1][0] > self.filter.max_dt + 1e-12):
                return False
        # Fresh geometry can finish count confirmation during a brief card flip.
        return True

    def _PruneRecordedCards(self, now):
        cutoff = now - self.filter.window_time
        for num_cards, recorder in list(self.card_recorder.items()):
            for votes in recorder:
                while votes and votes[0][0] < cutoff:
                    votes.popleft()
            if not any(recorder):
                del self.card_recorder[num_cards]
                self._best_slots.pop(num_cards, None)

    def _IsCardBackValid(self, is_op):
        card_back = self.fm.op_card_back if is_op else self.fm.my_card_back
        card_back_scaled = self.op_card_back_scaled if is_op else self.my_card_back_scaled
        side = 1 if is_op else 0
        if card_back_scaled.size > 0 and self._scaled_card_back_ids[side] == id(card_back):
            return True

        if card_back.size == 0:
            if self.fm.round > 1 and not self.invalid_card_back_notified:
                self.ctx.LogError(info="[CardFlow] _DetectDeck() called, but card_back is empty!", is_op=is_op)
                self.invalid_card_back_notified = True
            return False

        card_back_scaled = cv2.resize(card_back, None, fx=self.scale, fy=self.scale, interpolation=cv2.INTER_AREA)
        if is_op:
            self.op_card_back_scaled = card_back_scaled
        else:
            self.my_card_back_scaled = card_back_scaled
        self._scaled_card_back_ids[side] = id(card_back)
        return True

    def _DetectDeck(self, is_op):
        if not self._IsCardBackValid(is_op):
            return

        now = self.ctx.clock.PerfCounter()
        side = 1 if is_op else 0
        card_back = self.op_card_back_scaled if is_op else self.my_card_back_scaled
        deck_crop = self.op_deck_crop if is_op else self.my_deck_crop
        name = "op_deck" if is_op else "my_deck"
        dependencies = (id(self.fm.op_card_back if is_op else self.fm.my_card_back), card_back.shape)
        if self.CanSkip(name, deck_crop, idle=True, dependencies=dependencies):
            if self._deck_absent_since[side] is None:
                self._deck_absent_since[side] = now
            return
        deck_buffer = self.frame_buffer[
            deck_crop.top  : deck_crop.bottom, 
            deck_crop.left : deck_crop.right
        ]

        # Convert to grayscale
        gray = cv2.cvtColor(deck_buffer[::2, ::2], cv2.COLOR_BGR2GRAY)
        # Resize to a relative small size for performance
        gray = cv2.resize(gray, self.deck_dst_size, interpolation=cv2.INTER_AREA)
        # Template matching
        result = cv2.matchTemplate(gray, card_back, cv2.TM_CCOEFF_NORMED)

        # Set threshold
        threshold = 0.8
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        found = max_val > threshold
        self.ObserveRegion(name, deck_crop, not found, dependencies=dependencies)

        if self.ctx.cfg.DEBUG:
            bboxes = []
            if not is_op:
                self.my_deck_buffer = deck_buffer
                self.my_deck_bboxes = bboxes
            else:
                self.op_deck_buffer = deck_buffer
                self.op_deck_bboxes = bboxes

        if found:
            self._RecordDeckBurst(is_op, now, max_loc[0], self._deck_absent_since[side])
            self._deck_absent_since[side] = None
        elif self._deck_absent_since[side] is None:
            self._deck_absent_since[side] = now

    def _RecordDeckBurst(self, is_op, now, x, absent_since=None):
        queue = self.op_deck_queue if is_op else self.my_deck_queue
        while queue and now - queue[0].t_end > self.QUEUE_TIME_RANGE:
            queue.popleft()
        burst = queue[-1] if queue else None
        dx = x - burst.x_last if burst is not None else 0
        max_step = max(45, round(0.30 * self.deck_dst_size[0])) if self.deck_dst_size else 45
        reversal = burst is not None and abs(burst.vx) >= 3 and (
            (dx >= 4 and burst.vx < 0) or (dx <= -4 and burst.vx > 0))
        if (burst is None or reversal or abs(dx) >= max_step or now - burst.t_end >= 0.40
                or (absent_since is not None and now - absent_since >= 0.08)):
            queue.append(DeckBurst(now, x))
        else:
            burst.Update(now, x)

    def _PrepareFlipTemplates(self, box):
        my_gray, op_gray = self.fm.my_card_back, self.fm.op_card_back
        my_bgr, op_bgr = self.fm.my_card_back_bgr, self.fm.op_card_back_bgr
        key = (id(my_gray), id(op_gray), id(my_bgr), id(op_bgr),
               my_bgr.size > 0, op_bgr.size > 0, box.width, box.height)
        if key == self._flip_ids:
            return
        self._flip_ids, self._flip_cache = key, {}
        pw = min(48, max(1, box.width // 2))
        ph = max(1, round(box.height * (pw / max(1, box.width))))
        self._flip_patch_size = (pw, ph)
        for side, gray, bgr in (("my", my_gray, my_bgr), ("op", op_gray, op_bgr)):
            is_bgr = bgr.size > 0
            back = bgr if is_bgr else gray
            if back.size:
                templates = [cv2.resize(np.rot90(back, k),
                    (max(1, round(pw * scale)), max(1, round(ph * scale))),
                    interpolation=cv2.INTER_AREA) for k in (0, 1, 3) for scale in (0.60, 0.65, 0.70, 1.0)]
                self._flip_cache[side] = (is_bgr, templates)
        self._backs_distinguishable = False
        backs = (my_bgr, op_bgr) if my_bgr.size and op_bgr.size else (my_gray, op_gray)
        if all(back.size for back in backs):
            left, right = [cv2.resize(back, (32, 32), interpolation=cv2.INTER_AREA) for back in backs]
            self._backs_distinguishable = float(cv2.matchTemplate(left, right, cv2.TM_CCOEFF_NORMED)[0, 0]) < 0.85

    def _ProbeDeparture(self, info):
        now = self.ctx.clock.PerfCounter()
        if not self.need_dump or info.t_disappear is None or not info.slot_boxes:
            return
        deadline = info.t_disappear + (0.90 if max(info.max_my_flip, info.max_op_flip) >= 0.58 else 0.45)
        if self.respect_board_guard and getattr(getattr(self.fm, "board_guard", None), "is_dimmed", False):
            if now <= deadline:
                info.occluded = True
            return
        if now > deadline or info.last_probe_t == now:
            return
        info.last_probe_t = now
        info.probe_frames += 1
        box = info.slot_boxes[0]
        self._PrepareFlipTemplates(box)
        pw, ph = getattr(self, "_flip_patch_size", None) or (max(1, box.width // 2), max(1, box.height // 2))
        crop = self.frame_buffer[box.top:box.bottom, box.left:box.right, :3]
        bgr_patch = gray_patch = None
        if any(is_bgr for is_bgr, _ in self._flip_cache.values()):
            bgr_patch = cv2.resize(crop, (pw, ph), interpolation=cv2.INTER_AREA)
        if any(not is_bgr for is_bgr, _ in self._flip_cache.values()):
            gray_patch = (cv2.cvtColor(bgr_patch, cv2.COLOR_BGR2GRAY) if bgr_patch is not None else
                          cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (pw, ph), interpolation=cv2.INTER_AREA))
        shared_back = (not self._backs_distinguishable and "my" in self._flip_cache and "op" in self._flip_cache
                       and self._flip_cache["my"][0] == self._flip_cache["op"][0])
        probes = (("my", self._flip_cache["my"]),) if shared_back else self._flip_cache.items()
        for side, (is_bgr, templates) in probes:
            patch = bgr_patch if is_bgr else gray_patch
            score = max(float(cv2.minMaxLoc(cv2.matchTemplate(patch, template, cv2.TM_CCOEFF_NORMED))[1]) for template in templates)
            name = "max_" + side + "_flip"
            setattr(info, name, max(getattr(info, name), score))
            if shared_back:
                info.max_op_flip = max(info.max_op_flip, score)
        if info.max_down_glide >= 0.65 or not info.slot_thumbs:
            return
        height, width = self.frame_buffer.shape[:2]
        left, right = max(0, box.left - round(0.14*width)), min(width, box.right + round(0.14*width))
        top, bottom = max(0, box.bottom - round(0.04*height)), min(height, round(0.96*height))
        corridor = self.frame_buffer[top:bottom, left:right]
        size = (round((right-left)*24/box.width), round((bottom-top)*36/box.height))
        if size[0] < 24 or size[1] < 36:
            return
        gray = cv2.resize(cv2.cvtColor(corridor, cv2.COLOR_BGR2GRAY), size, interpolation=cv2.INTER_AREA)
        score = max(cv2.minMaxLoc(cv2.matchTemplate(gray, cv2.resize(info.slot_thumbs[0],
            (round(24 * scale), round(36 * scale)), interpolation=cv2.INTER_AREA), cv2.TM_CCOEFF_NORMED))[1]
            for scale in (0.50, 0.65, 0.80, 1.0))
        info.max_down_glide = max(info.max_down_glide, float(score))

    def DirtyRegions(self):
        return super().DirtyRegions() + [("my_deck", self.my_deck_crop), ("op_deck", self.op_deck_crop)]

    '''
        Return (bool): whether this signal is dumped
    '''
    def _DumpDetected(self, info):
        if info.num_cards == 0:
            return True
        now = self.ctx.clock.PerfCounter()
        disappear = info.t_disappear if info.t_disappear is not None else info.t_end
        flip = max(info.max_my_flip, info.max_op_flip) >= 0.58
        deadline = disappear + (0.90 if flip else 0.45)
        pre_exit = next((b for b in self.my_deck_queue if not b.consumed
            and (b.direction == "exit" or (b.direction == "unknown" and b.t_end < info.t_begin))
            and info.t_begin - 1.2 <= b.t_start <= info.t_begin + 0.05), None)
        my_enter = next((b for b in self.my_deck_queue if not b.consumed
            and (b.direction == "enter" or (b.direction == "unknown" and flip and b.t_start > disappear))
            and info.t_begin <= b.t_start <= deadline), None)
        op_enter = next((b for b in self.op_deck_queue if not b.consumed
            and (b.direction == "enter" or (b.direction == "unknown" and flip))
            and disappear <= b.t_start <= deadline), None)
        event_type = EGameEvent.Invalid
        if (pre_exit is not None and info.max_my_flip < 0.58 and self.fm.my_card_back.size
                and (pre_exit.t_end < info.t_begin or now - disappear >= 0.15)):
            pre_exit.consumed = True
            if info.num_cards >= 2:
                consumed = 1
                for burst in self.my_deck_queue:
                    if consumed >= info.num_cards:
                        break
                    if (not burst.consumed and pre_exit.t_start <= burst.t_start <= pre_exit.t_start + 0.60
                            and burst.t_end < info.t_onset):
                        burst.consumed = True
                        consumed += 1
            event_type = EGameEvent.MyDrawn
        elif my_enter is not None:
            my_enter.consumed = True
            event_type = EGameEvent.MyCreateDeck
        elif now < deadline:
            return False
        elif op_enter is not None:
            op_enter.consumed = True
            event_type = EGameEvent.OpCreateDeck
        elif flip:
            if self._backs_distinguishable:
                if info.max_my_flip >= info.max_op_flip + 0.08:
                    event_type = EGameEvent.MyCreateDeck
                elif info.max_op_flip >= info.max_my_flip + 0.08:
                    event_type = EGameEvent.OpCreateDeck
        elif info.max_down_glide >= 0.55:
            if self.fm.my_card_back.size:
                event_type = EGameEvent.MyCreateHand
            elif not self.invalid_card_back_notified:
                self.ctx.LogDebug(info="card_back_uncalibrated_skip")
                self.invalid_card_back_notified = True
        elif self.fm.my_card_back.size and info.probe_frames >= 2 and info.observed_turn == ETurn.My and not info.occluded:
            event_type = EGameEvent.MyDiscard
        if event_type == EGameEvent.Invalid:
            self.ctx.LogDebug(info="card_flow_unresolved", cards=info.cards)
        self._DumpEventType(event_type, info)
        return True

    def _DumpEventType(self, event_type, info):
        if event_type != EGameEvent.Invalid:
            cards = info.cards
            if not info.valid:
                self.ctx.LogError(info=f"{event_type.name}: Some cards are not detected.")
            self.ctx.EmitEvent(event_type,
                    cards=cards,
                    names=[CardName(card, self.db) for card in cards],
                    **({"reason": "effect"} if event_type == EGameEvent.MyDiscard else {}))

    def GetRecordedCards(self, num_cards):
        recorder = self.card_recorder.get(num_cards, [])
        if not recorder:
            return [], False

        valid = True
        cards = [-1] * num_cards
        for i, votes in enumerate(recorder):
            weights = defaultdict(float)
            hits = defaultdict(int)
            best_dists = {}
            for _, card_id, weight, dist in votes:
                weights[card_id] += weight
                hits[card_id] += 1
                best_dists[card_id] = min(best_dists.get(card_id, dist), dist)
            card = max(weights, key=weights.get) if weights else -1
            if card >= 0 and hits[card] == 1 and best_dists[card] > self.ctx.cfg.strict_threshold:
                card = -1
            if card == -1:
                valid = False
            cards[i] = card
        return cards, valid
