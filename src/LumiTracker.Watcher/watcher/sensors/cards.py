"""Card recognition, center layouts, and raw motion cues."""

from collections import deque
import os
import cv2
import numpy as np
from .base import VisualSensor
from watcher.enums import EGameEvent, ERegionType, ETurn
from watcher.cv.feature import CropBox, ActionCardHandler, CharacterCardHandler
from watcher.cv.text import MatchDigit
from watcher.cv.image_io import SaveImage
from watcher.cv.recognition import (L1_SIZE, action_center_mask, extract_l1_labs_batch,
    safe_mask, vector_from_lab, vectors_from_labs_batch)
from watcher.logic.observation import FLIP_THRESHOLD, DepartureProbeObs


class PlayedCardSensor(VisualSensor):
    def __init__(self, ctx, side="my"):
        super().__init__(ctx)
        self.side = self.idle_key = side + "_played"
        self.event_type = EGameEvent.OpPlayed if side == "op" else EGameEvent.MyPlayed
        self.expected_turn = ETurn.Op if side == "op" else ETurn.My
        self.card_handler = ActionCardHandler(self.event_type, ctx=ctx)
        self.batch_peer = None
        self._batch_result = None
        self._precomputed_l1 = None
        self._l2_cache = None

    def Reset(self, scope="all"):
        super().Reset(scope)
        self._batch_result = None
        self._precomputed_l1 = None
        self._l2_cache = None

    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        self._l2_cache = None
        self._precomputed_l1 = None
        region_type = ERegionType.OpPlayed if self.event_type == EGameEvent.OpPlayed else ERegionType.MyPlayed
        self.card_handler.OnResize(self.ResolveRegion(region_type, client_width, client_height, ratio_type))

    @staticmethod
    def _ReuseLifetime(result, recognizer):
        card_id, _, details = result
        if card_id >= 0:
            return 1.0 if (card_id not in recognizer.member_clusters
                           and CenterLayoutSensor._ReusableDetails(details)) else 0.0
        if isinstance(details, dict) and details.get("reason") == "l2_gate" and details.get("l2", 1.0) < 0.62:
            return 0.25
        return 0.0

    def SenseCard(self, dependencies=None, precomputed_l1=None):
        box = self.card_handler.crop_box
        if self.CanSkip("main", box, dependencies=dependencies):
            return -1, 100
        recognizer = getattr(self.db, "recognizer", None)
        can_cache = self.ctx.cfg.stable_slot_l2_reuse and precomputed_l1 is not None and recognizer is not None
        now = self.ctx.clock.PerfCounter()
        cached, self._l2_cache = self._l2_cache, None
        if can_cache and cached is not None:
            key, last_l1, timestamp, result, quality = cached
            cur_l1 = precomputed_l1[0]
            if (key == CenterLayoutSensor._BoxKey(box)
                    and cur_l1.shape == last_l1.shape and float(np.dot(cur_l1, last_l1)) >= 0.996
                    and 0.0 <= now - timestamp < self._ReuseLifetime(result, recognizer)):
                self._l2_cache = cached
                self.card_handler._ExtractRegion(self.frame_buffer)
                self.card_handler.quality, self.card_handler.details = quality, result[2]
                if self.ctx.observer is not None:
                    self.ctx.observer.OnCardUpdated(self.card_handler, self.frame_buffer, result)
                self.ObserveRegion("main", box, result[0] < 0, dependencies=dependencies)
                self._updated_this_tick = True
                return result[:2]
        if precomputed_l1 is None:
            card_id, dist, dists = self.card_handler.Update(self.frame_buffer, self.db)
        else:
            card_id, dist, dists = ActionCardHandler.UpdateBatch(
                [self.card_handler], self.frame_buffer, self.db, precomputed_l1=[precomputed_l1])[0]
        if can_cache and self._ReuseLifetime((card_id, dist, dists), recognizer) > 0:
            self._l2_cache = (CenterLayoutSensor._BoxKey(box), precomputed_l1[0].copy(), now,
                              (card_id, dist, dists), self.card_handler.quality)
        self.ObserveRegion("main", box, card_id < 0, dependencies=dependencies)
        self._updated_this_tick = True
        return card_id, dist

    def DirtyRegions(self, directive):
        return (("main", self.card_handler.crop_box),) if getattr(directive, "need_" + self.side) else ()

    def _PrecomputedL1(self, frame, t):
        cached = self._precomputed_l1
        return cached[2] if cached is not None and cached[0] is frame and cached[1] == t else None

    def Sense(self, frame, t, directive, obs):
        self.Begin(frame, directive)
        self._updated_this_tick = False
        if self._batch_result is None or self._batch_result[0] is not frame or self._batch_result[1] != t:
            self.card_handler.region_buffer = None
        eligible = getattr(directive, "need_" + self.side) or obs.turn_raw == self.expected_turn.name
        if directive.state_name == "ActionPhase" and eligible:
            dependencies = (directive.state_name, eligible)
            peer = self.batch_peer
            if (self._batch_result is None and peer is not None
                    and self._PrecomputedL1(frame, t) is None and peer._PrecomputedL1(frame, t) is None and (getattr(directive, "need_" + peer.side)
                                     or obs.turn_raw == peer.expected_turn.name)):
                peer.Begin(frame, directive)
                if (not self.CanSkip("main", self.card_handler.crop_box, dependencies=dependencies)
                        and not peer.CanSkip("main", peer.card_handler.crop_box, dependencies=dependencies)):
                    results = ActionCardHandler.UpdateBatch([self.card_handler, peer.card_handler], frame, self.db)
                    for sensor, result in zip((self, peer), results):
                        sensor._batch_result = (frame, t, result)
                        sensor.ObserveRegion("main", sensor.card_handler.crop_box, result[0] < 0,
                                             dependencies=dependencies)
            cached, self._batch_result = self._batch_result, None
            if cached is not None and cached[0] is frame and cached[1] == t:
                card, dist, _ = cached[2]
                self._updated_this_tick = True
            else:
                entry = self._PrecomputedL1(frame, t)
                card, dist = self.SenseCard(dependencies) if entry is None else self.SenseCard(dependencies, entry)
            setattr(obs, self.side, (int(card), float(dist), self.card_handler.quality))
            if self.ctx.cfg.DEBUG_SAVE and self._updated_this_tick:
                SaveImage(self.card_handler.region_buffer,
                          os.path.join(self.ctx.cfg.debug_dir, "save", f"{self.event_type.name}{t:.6f}.png"))


class CharacterSlot:
    def __init__(self, ctx, index):
        self.index = index
        self.handler = CharacterCardHandler(ctx=ctx)
        self.fallback_handlers = [CharacterCardHandler(ctx=ctx, kind="char_ingame") for _ in range(2)]
        self.crop_box = self.border_box = None
        self.active_deltaY = 0


class CharacterSensor(VisualSensor):
    MAX_CHAR_VS_PER_FRAME = 2

    def __init__(self, ctx):
        super().__init__(ctx)
        self.slots = [CharacterSlot(ctx, i) for i in range(6)]
        self.region = ERegionType.CharVS
        self._char_cursor = 0
        self._vs_cursor = 0

    def SetRegionType(self, region):
        self.InvalidateDirtyCache()
        self.region = region
        if hasattr(self, "_resize_size"):
            width, height = self._resize_size
            self.OnResize(width, height, self.ctx.regions.GetRatioType(width, height))
        elif self.frame_buffer is not None:
            height, width = self.frame_buffer.shape[:2]
            self.OnResize(width, height, self.ctx.regions.GetRatioType(width, height))

    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        self._resize_size = (client_width, client_height)
        region = self.ResolveRegion(self.region, client_width, client_height, ratio_type)
        left, top, width, height = region.left, region.top, region.width, region.height

        box          = self.ctx.regions[ratio_type][ERegionType.CharMargin]
        marginVS     = round(client_width  * box[0])
        marginInGame = round(client_width  * box[1])
        deltaY       = round(client_height * box[2])
        for i in range(6):
            offsetX = 0
            offsetY = 0
            border_offsetY = 0
            if self.region == ERegionType.CharVS:
                if i < 3:
                    offsetX = i * (width + marginVS)
                else:
                    op_left = client_width  - (left + width + 2 * (width + marginVS))
                    offsetX = op_left - left
                    offsetX += (i - 3) * (width + marginVS)

            elif self.region == ERegionType.CharInGame:
                offsetX = (i % 3) * (width + marginInGame)
                if i >= 3:
                    op_top = client_height - (top + height)
                    offsetY = op_top - top
                border_offsetY = -deltaY if i < 3 else deltaY
                self.slots[i].active_deltaY = border_offsetY
            else:
                raise NotImplementedError()

            crop_box = CropBox(
                left + offsetX,
                top  + offsetY,
                left + offsetX + width,
                top  + offsetY + height
                )

            box           = self.ctx.regions[ratio_type][ERegionType.CharBorder]
            border_left   = round(crop_box.width  * (1.0 - box[0]) * 0.5)
            border_width  = round(crop_box.width  * box[0])
            border_height = round(crop_box.height * box[1])
            border_box = CropBox(
                crop_box.left  + border_left,
                crop_box.top   + border_offsetY,
                crop_box.left  + border_left   + border_width,
                crop_box.top   + border_height + border_offsetY,
                )

            self.slots[i].crop_box = crop_box
            self.slots[i].handler.OnResize(crop_box)
            self.slots[i].border_box = border_box

    def _IsDefeated(self, box):
        pixels = self.frame_buffer[box.top:box.bottom:4, box.left:box.right:4, :3].astype(np.float32)
        blue, green, red = pixels[:, :, 0], pixels[:, :, 1], pixels[:, :, 2]
        washed = (red > 110) & (red > 1.4 * green) & (red > 1.4 * blue)
        return np.mean(washed) > 0.80

    def SenseInGame(self, indices):
        selected = [self.slots[i] for i in indices]
        height, width = self.frame_buffer.shape[:2]
        frame_box = CropBox(0, 0, width, height)
        handlers, owners = [], []
        for task in selected:
            for handler, dy in zip(task.fallback_handlers, (0, task.active_deltaY)):
                box = task.crop_box
                shifted = CropBox(box.left, box.top + dy, box.right, box.bottom + dy)
                if not shifted.Inside(frame_box) or self._IsDefeated(shifted):
                    continue
                handler.OnResize(shifted)
                handlers.append(handler)
                owners.append(task)
        recognizer = getattr(self.db, "recognizer", None)
        if handlers and recognizer is not None:
            labs = extract_l1_labs_batch([
                self.Crop(h.crop_box)
                for h in handlers], "char_ingame")
            vectors = vectors_from_labs_batch(labs, safe_mask("char_ingame", L1_SIZE),
                                               recognizer.l1_mask_indices["char_ingame"])
            similarities = vectors @ recognizer.templates_l1_T["char_ingame"]
            candidates = {}
            for task, handler, vector, row in zip(owners, handlers, vectors, similarities):
                candidates.setdefault(task, []).append((float(np.max(row)), handler, (vector, row)))
            best = {}
            for task, entries in candidates.items():
                entries.sort(key=lambda entry: entry[0], reverse=True)
                for _, handler, precomputed in entries:
                    card_id, dist, _ = CharacterCardHandler.UpdateBatch(
                        [handler], self.frame_buffer, self.db, precomputed_l1=[precomputed])[0]
                    if card_id >= 0:
                        best[task] = (card_id, dist, handler.quality)
                        break
            return best
        results = CharacterCardHandler.UpdateBatch(handlers, self.frame_buffer, self.db) if handlers else []
        best = {}
        for task, handler, result in zip(owners, handlers, results):
            card_id, dist, _ = result
            if card_id >= 0 and (task not in best or dist < best[task][1]):
                best[task] = (card_id, dist, handler.quality)
        return best

    def Reset(self, scope="all"):
        super().Reset(scope)
        self._char_cursor = 0
        self._vs_cursor = 0

    def Sense(self, frame, t, directive, obs):
        self.Begin(frame, directive)
        indices = directive.unknown_char_slots
        if not indices or directive.char_mode == "none":
            return
        region = ERegionType.CharVS if directive.char_mode == "vs" else ERegionType.CharInGame
        if self.region != region:
            self.SetRegionType(region)
        if directive.char_mode == "vs":
            indices = sorted(indices, key=lambda i: (i - self._vs_cursor) % 6)[:self.MAX_CHAR_VS_PER_FRAME]
            self._vs_cursor = (indices[-1] + 1) % 6
            handlers = [self.slots[i].handler for i in indices]
            results = CharacterCardHandler.UpdateBatch(handlers, frame, self.db)
            obs.char_vs = [(i, int(card), float(dist), handler.quality)
                          for i, handler, (card, dist, _) in zip(indices, handlers, results)]
        elif self.Due("characters", t, 0.06, 0.017):
            index = next((i for i in indices if i >= self._char_cursor), indices[0])
            self._char_cursor = (index + 1) % 6
            result = self.SenseInGame([index]).get(self.slots[index], (-1, 100, None))
            obs.char_ingame = [(index, int(result[0]), float(result[1]), result[2])]


class CenterLayoutSensor(VisualSensor):
    idle_key = "center"
    MAX_FRESH_L2_PER_FRAME = 2
    DEFERRED_SLOT = -2
    LAYOUT_SPAN_H = 4.90
    L1_STRONG = 0.66
    L1_FLOOR = 0.52
    L1_MEAN_MIN = 0.74

    def __init__(self, ctx):
        super().__init__(ctx)
        self.center_crop   = None
        self.flow_anchor   = None
        self.KERNEL        = None
        self.center_art_crop = None
        self._center_art_coords = None
        self._last_l1_cache = None
        self._frame_labs = None
        self._confirm_cache = {}
        self._active_layout_cache = None
        self._l1_sims_stale = False
        self._ClearSlotReuseCache()
        self.snapshots = {}
        self.corridor_baselines = {}
        self._snapshot_sequence = 0
        self._handler_pool = [ActionCardHandler(ctx=self.ctx) for _ in range(10)]

    def Reset(self, scope="all"):
        self.InvalidateDirtyCache()
        self._last_l1_cache = None
        self._confirm_cache.clear()
        self._frame_labs = None
        self._active_layout_cache = None
        self._l1_sims_stale = False
        self.corridor_baselines.clear()
        self._ClearSlotReuseCache()

    def _ClearSlotReuseCache(self):
        self.last_fresh_l2_count = 0
        self._slot_l2_cache = {}
        self._slot_count = 0
        self._fresh_cursor = 0
        self._slot_last_time = None
        self._last_scan_boxes = 0

    def _Handlers(self, bboxes):
        while len(self._handler_pool) < len(bboxes):
            self._handler_pool.append(ActionCardHandler(ctx=self.ctx))
        handlers = self._handler_pool[:len(bboxes)]
        for handler, bbox in zip(handlers, bboxes):
            handler.OnResize(bbox)
        return handlers

    def _RecognizeCenterSlots(self, bboxes, costs, now, cost_readers=None):
        num_bboxes = len(bboxes)
        if self._slot_last_time is not None and now < self._slot_last_time:
            self._ClearSlotReuseCache()
        self._slot_last_time = now
        handlers = self._Handlers(bboxes)
        precomputed_l1 = self._ConsumePrecomputedL1(self.frame_buffer, bboxes)
        recognizer = getattr(self.db, "recognizer", None)
        can_cache = self.ctx.cfg.stable_slot_l2_reuse and precomputed_l1 is not None and recognizer is not None
        if num_bboxes != self._slot_count:
            self._fresh_cursor = 0
        if num_bboxes != self._slot_count or not can_cache:
            self._slot_l2_cache.clear()
        self._slot_count = num_bboxes
        results = [None] * num_bboxes
        fresh = []
        confirmed_count = len(self._confirm_cache)
        for i, (bbox, handler) in enumerate(zip(bboxes, handlers)):
            cached = self._slot_l2_cache.get(i) if can_cache else None
            cur_l1 = None if precomputed_l1 is None or precomputed_l1[i] is None else precomputed_l1[i][0]
            size = cur_l1.size if cur_l1 is not None else 1044
            confirmed = self._confirm_cache.get((id(self.frame_buffer), self._BoxKey(bbox), size))
            if (confirmed is not None and recognizer is not None
                    and confirmed.card_id not in recognizer.member_clusters):
                handler._ExtractRegion(self.frame_buffer)
                handler.quality, handler.details = confirmed.quality, confirmed.details
                results[i] = (confirmed.card_id, confirmed.distance, confirmed.details)
                if self.ctx.observer is not None:
                    self.ctx.observer.OnCardUpdated(handler, self.frame_buffer, results[i])
                continue
            if cached is not None:
                key, last_l1, timestamp, result, quality = cached
                card_id, _, details = result
                if (key == self._BoxKey(bbox) and card_id >= 0
                        and card_id not in recognizer.member_clusters
                        and cur_l1 is not None and cur_l1.shape == last_l1.shape
                        and float(np.dot(cur_l1, last_l1)) >= 0.996
                        and self._ReusableDetails(details)
                        and 0.0 <= now - timestamp < 1.0):
                    handler._ExtractRegion(self.frame_buffer)
                    handler.quality, handler.details = quality, details
                    results[i] = result
                    if self.ctx.observer is not None:
                        self.ctx.observer.OnCardUpdated(handler, self.frame_buffer, result)
                    continue
            self._slot_l2_cache.pop(i, None)
            fresh.append(i)
        scan_cost = 1 if self._last_scan_boxes >= 24 else 0
        # Keep at least one rotating fresh slot while under the hard L2 cap to prevent starvation.
        floor = 1 if confirmed_count < self.MAX_FRESH_L2_PER_FRAME else 0
        remaining = max(floor, self.MAX_FRESH_L2_PER_FRAME - confirmed_count - scan_cost)
        if len(fresh) > remaining:
            fresh.sort(key=lambda i: (i - self._fresh_cursor) % num_bboxes)
            for i in fresh[remaining:]:
                results[i] = (self.DEFERRED_SLOT, 100.0, {})
                handlers[i].quality = 0.0
            fresh = fresh[:remaining]
            if fresh:
                self._fresh_cursor = (fresh[-1] + 1) % num_bboxes
        self.last_fresh_l2_count = len(fresh) + confirmed_count
        if fresh:
            if self._l1_sims_stale and precomputed_l1 is not None and recognizer is not None:
                # Stable cosine does not guarantee unchanged Top-5 ordering on fresh L2 paths.
                for size, matrix in ((864, self._center_l1_T), (1044, self._action_l1_T)):
                    slots = [i for i in fresh if precomputed_l1[i] is not None
                             and precomputed_l1[i][0].size == size]
                    if slots:
                        rows = np.asarray([precomputed_l1[i][0] for i in slots]) @ matrix
                        for i, row in zip(slots, rows):
                            precomputed_l1[i] = (precomputed_l1[i][0], row)
            fresh_results = ActionCardHandler.UpdateBatch(
                [handlers[i] for i in fresh], self.frame_buffer, self.db,
                observed_costs=[costs[i] for i in fresh],
                **({"cost_readers": [cost_readers[i] for i in fresh]} if cost_readers is not None else {}),
                precomputed_l1=None if precomputed_l1 is None else [precomputed_l1[i] for i in fresh])
            for i, result in zip(fresh, fresh_results):
                results[i] = result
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
        return values[0] >= 0.78 and values[1] >= 0.10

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

    def OnResize(self, client_width, client_height, ratio_type):
        self.InvalidateDirtyCache()
        self._ClearSlotReuseCache()
        self._active_layout_cache = None
        self._l1_sims_stale = False
        self.center_crop = self.ResolveRegion(ERegionType.Center, client_width, client_height, ratio_type)
        self.flow_anchor = self.ResolveRegion(ERegionType.FlowAnchor, client_width, client_height, ratio_type)

        self._last_l1_cache = None
        recognizer = getattr(self.db, "recognizer", None)
        self._center_l1 = getattr(recognizer, "action_center_l1", None)
        if self._center_l1 is None and getattr(self.db, "templates", None):
            count = len(self.db["actions"])
            self._center_l1 = np.asarray([
                vector_from_lab(cv2.resize(lab, L1_SIZE, interpolation=cv2.INTER_AREA), action_center_mask())
                for lab in self.db.templates["action_l2"][:count]
            ], dtype=np.float32)
        self._center_mask_idx = getattr(recognizer, "action_center_mask_indices", None)
        if self._center_mask_idx is None:
            self._center_mask_idx = np.flatnonzero(action_center_mask())
        self._action_mask_idx = np.flatnonzero(safe_mask("action", L1_SIZE))
        self._center_l1_T = getattr(recognizer, "action_center_l1_T", None)
        if self._center_l1_T is None and self._center_l1 is not None:
            self._center_l1_T = np.ascontiguousarray(self._center_l1.T)
        self._action_l1_T = (None if self._center_l1 is None else
                             np.ascontiguousarray(self.db.templates["action_l1"][:len(self._center_l1)].T))
        top, width, height = self.flow_anchor.top, self.flow_anchor.width, self.flow_anchor.height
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

    def _ActionLabs(self, boxes):
        cached = self._frame_labs
        if cached is None or cached[0] is not self.frame_buffer:
            return extract_l1_labs_batch([
                self.Crop(box) for box in boxes], "action")
        labs_by_box = cached[2]
        missing = [box for box in boxes if self._BoxKey(box) not in labs_by_box]
        if missing:
            labs = extract_l1_labs_batch([
                self.Crop(box) for box in missing], "action")
            labs_by_box.update((self._BoxKey(box), lab) for box, lab in zip(missing, labs))
        return [labs_by_box[self._BoxKey(box)] for box in boxes]

    def DetectCenterCards(self, read_costs=True):
        self._confirm_cache.clear()
        self._last_l1_cache = None
        self._l1_sims_stale = False
        if not self.ctx.cfg.stable_slot_l2_reuse:
            self._active_layout_cache = None
            self._slot_l2_cache.clear()
        if self.ctx.cfg.DEBUG:
            self.bboxes = []
            self.center_buffer = self.frame_buffer[
                self.center_crop.top:self.center_crop.bottom, self.center_crop.left:self.center_crop.right]
        if self.CanSkip("center", self.center_art_crop, min_local_points=6, max_age=0.40):
            self._active_layout_cache = None
            self._frame_labs = None
            return [], []
        result = self._DetectCenterCards(read_costs)
        self._frame_labs = None
        self.ObserveRegion("center", self.center_art_crop, not result[0])
        if self.ctx.cfg.DEBUG:
            self.bboxes = result[0]
        if result[0] and self.ctx.observer is not None:
            self.ctx.observer.OnCenterCards(self, result)
        return result

    def _DetectCenterCards(self, read_costs=True):
        self._last_scan_boxes = 0
        now = self.ctx.clock.PerfCounter()
        if self.ctx.cfg.stable_slot_l2_reuse and self._active_layout_cache is not None:
            result = self._TryActiveLayout(now, read_costs)
            if result is not None:
                return result
        self._active_layout_cache = None
        recognizer = getattr(self.db, "recognizer", None)
        if self._center_l1 is None or not len(self._center_l1):
            return [], []
        cache = {}

        def evaluate(boxes):
            pending = {self._BoxKey(box): box for box in boxes if self._BoxKey(box) not in cache}
            if not pending:
                return
            labs = self._ActionLabs(list(pending.values()))
            vectors = vectors_from_labs_batch(labs, action_center_mask(), self._center_mask_idx)
            sims = vectors @ self._center_l1_T
            for key, lab, vector, row in zip(pending, labs, vectors, sims):
                cache[key] = (lab, vector, row, float(np.max(row)))

        def scores(boxes):
            return np.asarray([cache[self._BoxKey(box)][3] for box in boxes])

        def confirm(boxes, full_mask=False):
            if recognizer is None:
                return len(boxes)
            entries = [cache[self._BoxKey(box)] for box in boxes]
            images = [self.Crop(box) for box in boxes]
            if full_mask:
                vectors = vectors_from_labs_batch([entry[0] for entry in entries],
                    safe_mask("action", L1_SIZE), self._action_mask_idx)
                precomputed = list(zip(vectors, vectors @ self._action_l1_T))
            else:
                precomputed = [(entry[1], entry[2]) for entry in entries]
            results = self.db.RecognizeCards(images, ["action"] * len(boxes), precomputed_l1=precomputed)
            for box, (vector, _), result in zip(boxes, precomputed, results):
                self._confirm_cache[(id(self.frame_buffer), self._BoxKey(box), vector.size)] = result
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
        if mean < 0.84 and recognizer is not None and not confirm(
                [boxes[int(np.argmax(scores(boxes)))]], full_mask=count <= 8):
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
            evaluate([box for _, layout in supersets if strikes(layout) < 2
                      for box in (layout[0], layout[-1])])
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
                # Stop once the remaining slots cannot change the superset veto.
                needed = larger - 1 - count
                extras.sort(key=lambda box: cache[self._BoxKey(box)][3])
                for index, extra in enumerate(extras):
                    if len(extras) - index < needed:
                        break
                    needed -= confirm([extra])
                    if needed == 0:
                        return [], []

        self._last_scan_boxes = len(cache)
        entries = [cache[self._BoxKey(box)] for box in boxes]
        vectors = [entry[1] for entry in entries]
        similarities = [entry[2] for entry in entries]
        full_slots = list(range(count)) if count <= 8 else [count - 1]
        full_vectors = vectors_from_labs_batch([entries[i][0] for i in full_slots], safe_mask("action", L1_SIZE), self._action_mask_idx)
        full_sims = full_vectors @ self._action_l1_T
        for i, vector, row in zip(full_slots, full_vectors, full_sims):
            vectors[i], similarities[i] = vector, row
        self._last_l1_cache = (self.frame_buffer, tuple(self._BoxKey(box) for box in boxes),
                               vectors, similarities)
        costs = [self._ReadCost(box) for box in boxes] if read_costs else None
        if self.ctx.cfg.stable_slot_l2_reuse:
            self._active_layout_cache = (self.frame_buffer.shape[:2], count, boxes, costs,
                                         np.asarray([entry[1] for entry in entries]), similarities,
                                         self._SampleCenterArt(), now)
        return boxes, costs if costs is not None else [-1] * len(boxes)

    def _SampleCenterArt(self):
        key = (self._BoxKey(self.center_art_crop), self.frame_buffer.shape[:2])
        if self._center_art_coords is None or self._center_art_coords[0] != key:
            self._center_art_coords = (key, self.dirty_gate._Coordinates(self.center_art_crop, self.frame_buffer.shape))
        ys, xs = self._center_art_coords[1]
        return self.frame_buffer[ys, xs, :3].astype(np.int16)

    def _TryActiveLayout(self, now, read_costs=True):
        shape, count, boxes, costs, previous, similarities, snapshot, timestamp = self._active_layout_cache
        if shape != self.frame_buffer.shape[:2] or not 0.0 <= now - timestamp < 1.0:
            return None
        if count <= 4:
            difference = np.abs(self._SampleCenterArt() - snapshot)
            if (not difference.size or np.mean(difference) >= self.dirty_gate.threshold
                    or int(np.count_nonzero(np.mean(difference, axis=1) >= self.dirty_gate.local_threshold)) >= 6):
                return None
        labs = self._ActionLabs(boxes)
        current = vectors_from_labs_batch(labs, action_center_mask(), self._center_mask_idx)
        if current.shape != previous.shape or not all(
                float(np.dot(cur, prev)) >= 0.996 for cur, prev in zip(current, previous)):
            return None
        vectors = list(current)
        full_slots = list(range(count)) if count <= 8 else [count - 1]
        full_vectors = vectors_from_labs_batch([labs[i] for i in full_slots], safe_mask("action", L1_SIZE), self._action_mask_idx)
        for i, vector in zip(full_slots, full_vectors):
            vectors[i] = vector
        self._last_l1_cache = (self.frame_buffer, tuple(self._BoxKey(box) for box in boxes),
                               vectors, similarities)
        self._l1_sims_stale = True
        if read_costs and costs is None:
            costs = [self._ReadCost(box) for box in boxes]
            self._active_layout_cache = (shape, count, boxes, costs, previous, similarities, snapshot, timestamp)
        return boxes, costs if costs is not None else [-1] * len(boxes)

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

            if 0 <= digit <= 6:
                digit_x = crop_left + bbox.left + (left + right) / 2.0
                detected.append((abs(digit_x - cx_orb), digit))

        return min(detected)[1] if detected else -1

    def DirtyRegions(self, directive):
        return (("center", self.center_art_crop),) if directive.need_center else ()

    def Sense(self, frame, t, directive, obs):
        self.Begin(frame, directive)
        if directive.need_center and not (directive.center_respect_board_guard and obs.board_dimmed):
            boxes, costs = self.DetectCenterCards(read_costs=False)
            obs.center_count = len(boxes)
            readers = [lambda box=box: self._ReadCost(box) for box in boxes]
            handlers, results = self._RecognizeCenterSlots(boxes, costs, t, cost_readers=readers)
            obs.center_slots = [(int(card), float(dist), handler.quality)
                                for (card, dist, _), handler in zip(results, handlers)]
            distances = [dist for card, dist, _ in obs.center_slots if card >= 0]
            if boxes and distances:
                mean = sum(distances) / len(distances)
                previous = directive.center_best_dists.get(len(boxes))
                if previous is None or mean < previous:
                    self._snapshot_sequence += 1
                    box = boxes[0]
                    crop = frame[box.top:box.bottom, box.left:box.right]
                    compact = cv2.resize(crop, (24, 36), interpolation=cv2.INTER_AREA)
                    thumb = cv2.cvtColor(compact, cv2.COLOR_BGRA2GRAY if compact.shape[2] == 4 else cv2.COLOR_BGR2GRAY)
                    self.snapshots[self._snapshot_sequence] = (box, thumb)
                    self.corridor_baselines[self._snapshot_sequence] = _extract_glide_corridor(frame, box)
                    obs.center_snapshot_id = self._snapshot_sequence


class DeckFlowSensor(VisualSensor):
    # Buffed draws (e.g. cost-reduction glow/arrows) drop card-back NCC to ~0.64-0.76 while non-draw noise stays <0.35.
    DECK_MATCH_THRESHOLD = 0.62

    def __init__(self, ctx):
        super().__init__(ctx)
        self.my_deck_crop = self.op_deck_crop = None
        self.deck_dst_size = None

    def OnResize(self, client_width, client_height, ratio_type):
        self.Reset()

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

    def _IsCardBackValid(self, is_op):
        card_back = self.card_backs.op_card_back if is_op else self.card_backs.my_card_back
        card_back_scaled = self.card_backs.op_card_back_scaled if is_op else self.card_backs.my_card_back_scaled
        side = 1 if is_op else 0
        if card_back_scaled.size > 0 and self.card_backs._scaled_card_back_ids[side] == id(card_back):
            return True

        if card_back.size == 0:
            return False

        card_back_scaled = cv2.resize(card_back, None, fx=self.scale, fy=self.scale, interpolation=cv2.INTER_AREA)
        if is_op:
            self.card_backs.op_card_back_scaled = card_back_scaled
        else:
            self.card_backs.my_card_back_scaled = card_back_scaled
        self.card_backs._scaled_card_back_ids[side] = id(card_back)
        return True

    def DetectDeckPosition(self, is_op):
        if not self._IsCardBackValid(is_op):
            return

        card_back = self.card_backs.op_card_back_scaled if is_op else self.card_backs.my_card_back_scaled
        deck_crop = self.op_deck_crop if is_op else self.my_deck_crop
        name = "op_deck" if is_op else "my_deck"
        dependencies = (id(self.card_backs.op_card_back if is_op else self.card_backs.my_card_back), card_back.shape)
        if self.CanSkip(name, deck_crop, idle=True, dependencies=dependencies, max_age=0.40):
            return
        deck_buffer = self.frame_buffer[
            deck_crop.top  : deck_crop.bottom,
            deck_crop.left : deck_crop.right
        ]

        # Convert to grayscale
        compact = cv2.resize(deck_buffer, self.deck_dst_size, interpolation=cv2.INTER_LINEAR)
        gray = cv2.cvtColor(compact, cv2.COLOR_BGRA2GRAY if compact.shape[2] == 4 else cv2.COLOR_BGR2GRAY)
        # Template matching
        result = cv2.matchTemplate(gray, card_back, cv2.TM_CCOEFF_NORMED)

        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        found = max_val > self.DECK_MATCH_THRESHOLD
        self.ObserveRegion(name, deck_crop, not found, dependencies=dependencies)

        return int(max_loc[0]) if found else None

    def DirtyRegions(self, directive):
        if not directive.need_deck:
            return ()
        regions = (("my_deck", self.my_deck_crop),)
        return regions + (("op_deck", self.op_deck_crop),) if directive.need_op_deck else regions

    def Sense(self, frame, t, directive, obs):
        self.Begin(frame, directive)
        if directive.need_deck:
            obs.my_deck_x = self.DetectDeckPosition(False)
            obs.op_deck_x = self.DetectDeckPosition(True) if directive.need_op_deck else None
            obs.deck_dst_w = self.deck_dst_size[0]


def _extract_glide_corridor(frame, box):
    height, width = frame.shape[:2]
    left, right = max(0, box.left - round(0.14 * width)), min(width, box.right + round(0.14 * width))
    top, bottom = max(0, box.bottom - round(0.04 * height)), min(height, round(0.96 * height))
    if right <= left or bottom <= top or box.width <= 0 or box.height <= 0:
        return None
    corridor = frame[top:bottom, left:right]
    size = (round((right - left) * 24 / box.width), round((bottom - top) * 36 / box.height))
    if size[0] < 24 or size[1] < 36:
        return None
    # Average a 4x4 grid of bilinear samples to avoid aliasing small card details.
    compact = cv2.resize(corridor, (size[0] * 4, size[1] * 4), interpolation=cv2.INTER_LINEAR)
    compact = cv2.resize(compact, (size[0] * 2, size[1] * 2), interpolation=cv2.INTER_LINEAR)
    compact = cv2.resize(compact, size, interpolation=cv2.INTER_LINEAR)
    return cv2.cvtColor(compact, cv2.COLOR_BGRA2GRAY if compact.shape[2] == 4 else cv2.COLOR_BGR2GRAY)


class DepartureProbeSensor(VisualSensor):
    ENTRY_SAMPLE_INTERVAL = 0.032
    ENTRY_THUMB_SIZE = (12, 18)

    def __init__(self, ctx):
        super().__init__(ctx)
        self._glide_templates = {}
        self._glide_base_maps = {}
        self._probe_times = {}
        self._entry_ring = deque(maxlen=45)
        self._last_entry_t = float("-inf")
        self._entry_geom = None

    def Reset(self, scope="all"):
        super().Reset(scope)
        self._glide_templates.clear()
        self._glide_base_maps.clear()
        self._probe_times.clear()
        self._entry_ring.clear()
        self._last_entry_t = float("-inf")

    def OnResize(self, client_width, client_height, ratio_type):
        self.Reset()
        anchor = self.ResolveRegion(ERegionType.FlowAnchor, client_width, client_height, ratio_type)
        aw, ah = max(1, anchor.width), max(1, anchor.height)
        cx = client_width // 2
        x0 = max(0, cx - round(1.5 * aw))
        x1 = min(client_width, cx + round(1.5 * aw))
        if x1 <= x0 or client_height <= 0:
            self._entry_geom = None
            return
        tw, th = self.ENTRY_THUMB_SIZE
        col_w = max(tw + 2, round((x1 - x0) * tw / aw))
        col_h = max(th * 3, round(client_height * th / ah))
        c_mid_y = (anchor.top + 0.5 * ah) * col_h / max(1, client_height)
        self._entry_geom = (x0, x1, col_w, col_h, c_mid_y)

    def ResolveEntryOrigin(self, onset_t, snapshot_id):
        if snapshot_id is None or self._entry_geom is None:
            return "unknown"
        snapshot = self.center.snapshots.get(snapshot_id)
        if snapshot is None:
            return "unknown"
        frames = [col for ts, col in self._entry_ring if onset_t - 0.38 <= ts <= onset_t - 0.02]
        if not frames:
            return "unknown"
        _, thumb = snapshot
        tw, th = self.ENTRY_THUMB_SIZE
        _, _, _, col_h, c_mid_y = self._entry_geom
        tmpls = (
            cv2.resize(thumb, (tw, th), interpolation=cv2.INTER_AREA),
            cv2.resize(thumb, (max(4, round(tw * 0.80)), max(6, round(th * 0.80))), interpolation=cv2.INTER_AREA),
        )
        up_max = dn_max = -1.0
        for col in reversed(frames):
            for tm in tmpls:
                if col.shape[0] < tm.shape[0] or col.shape[1] < tm.shape[1]:
                    continue
                res = cv2.matchTemplate(col, tm, cv2.TM_CCOEFF_NORMED)
                # Leave an 8px halo above center so multi-card rising overshoot does not pollute upper corridor.
                up_cut = max(1, int(round(c_mid_y - 8.0 - tm.shape[0] * 0.5)))
                dn_start = min(res.shape[0] - 1, int(round(c_mid_y + 4.0 - tm.shape[0] * 0.5)))
                # Exclude the bottom static resting-hand strip (y > 0.84) so identical hand cards cannot mimic a rise.
                dn_end = max(dn_start + 1, min(res.shape[0], int(round(col_h * 0.84 - tm.shape[0] * 0.5))))
                up_max = max(up_max, float(res[:up_cut].max()))
                dn_max = max(dn_max, float(res[dn_start:dn_end].max()))
        if dn_max >= 0.58 and dn_max >= up_max + 0.05:
            return "my"
        if len(frames) >= 2:
            return "op"
        return "unknown"

    def _ProbeDeparture(self, snapshot_id, box, thumb, need_flip, need_glide):
        my_flip = op_flip = down_glide = 0.0
        self.card_backs.PrepareFlipTemplates(box)
        pw, ph = getattr(self.card_backs, "_flip_patch_size", None) or (max(1, box.width // 2), max(1, box.height // 2))
        crop = self.Crop(box)
        bgr_patch = gray_patch = None
        if any(is_bgr for is_bgr, _ in self.card_backs._flip_cache.values()):
            bgr_patch = np.ascontiguousarray(cv2.resize(crop, (pw, ph), interpolation=cv2.INTER_AREA)[:, :, :3])
        if any(not is_bgr for is_bgr, _ in self.card_backs._flip_cache.values()):
            gray_patch = (cv2.cvtColor(bgr_patch, cv2.COLOR_BGR2GRAY) if bgr_patch is not None else
                          cv2.cvtColor(cv2.resize(crop, (pw, ph), interpolation=cv2.INTER_AREA),
                                       cv2.COLOR_BGRA2GRAY if crop.shape[2] == 4 else cv2.COLOR_BGR2GRAY))
        shared_back = (not self.card_backs.backs_distinguishable and "my" in self.card_backs._flip_cache and "op" in self.card_backs._flip_cache
                       and self.card_backs._flip_cache["my"][0] == self.card_backs._flip_cache["op"][0])
        probes = (("my", self.card_backs._flip_cache["my"]),) if shared_back else self.card_backs._flip_cache.items()
        if not need_flip:
            probes = ()
        for side, (is_bgr, templates) in probes:
            patch = bgr_patch if is_bgr else gray_patch
            score = -1.0
            for template in templates:
                score = max(score, float(cv2.minMaxLoc(cv2.matchTemplate(patch, template, cv2.TM_CCOEFF_NORMED))[1]))
                if shared_back and score >= 0.70:
                    break
            if side == "my":
                my_flip = max(my_flip, score)
            if side == "op" or shared_back:
                op_flip = max(op_flip, score)
        if not need_glide or max(my_flip, op_flip) >= FLIP_THRESHOLD:
            return DepartureProbeObs(my_flip, op_flip, down_glide)
        gray = _extract_glide_corridor(self.frame_buffer, box)
        if gray is None:
            return DepartureProbeObs(my_flip, op_flip, down_glide)
        templates = self._glide_templates.get(snapshot_id)
        if templates is None:
            templates = [cv2.resize(thumb, (round(24 * s), round(36 * s)),
                                    interpolation=cv2.INTER_AREA) for s in (1.0, 0.80, 0.65, 0.50)]
            self._glide_templates[snapshot_id] = templates
        center = getattr(self, "center", None)
        base_corridor = center.corridor_baselines.get(snapshot_id) if center is not None else None
        base_maps = None
        cumsum_diff = None
        if base_corridor is not None and base_corridor.shape == gray.shape:
            base_maps = self._glide_base_maps.get(snapshot_id)
            if base_maps is None:
                base_maps = [cv2.matchTemplate(base_corridor, tm, cv2.TM_CCOEFF_NORMED) for tm in templates]
                self._glide_base_maps[snapshot_id] = base_maps
            diff = np.abs(gray.astype(np.float32) - base_corridor.astype(np.float32))
            cumsum_diff = np.pad(diff, ((1, 0), (1, 0)), mode="constant").cumsum(axis=0).cumsum(axis=1)
        score = 0.0
        for index, template in enumerate(templates):
            result = cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED)
            if base_maps is not None:
                th, tw = template.shape
                patch_mad = (cumsum_diff[th:, tw:] - cumsum_diff[:-th, tw:]
                             - cumsum_diff[th:, :-tw] + cumsum_diff[:-th, :-tw]) / (tw * th)
                moving = (patch_mad >= 12.0) & ((result - base_maps[index]) >= 0.12)
                candidate = float(result[moving].max()) if np.any(moving) else 0.0
            else:
                candidate = float(cv2.minMaxLoc(result)[1])
            score = max(score, candidate)
            if score >= 0.65:
                break
        down_glide = max(down_glide, float(score))
        return DepartureProbeObs(my_flip, op_flip, down_glide)

    def Sense(self, frame, t, directive, obs):
        self.Begin(frame, directive)
        if (directive.need_center and not obs.board_dimmed and obs.center_count == 0
                and self._entry_geom is not None and t - self._last_entry_t >= self.ENTRY_SAMPLE_INTERVAL - 1e-9):
            x0, x1, col_w, col_h, _ = self._entry_geom
            # 3x bilinear SIMD downsample -> gray -> exact 3x3 INTER_AREA keeps 720p..4K alias-free at ~58us.
            scaled = cv2.resize(frame[:, x0:x1], (col_w * 3, col_h * 3), interpolation=cv2.INTER_LINEAR)
            if scaled.ndim == 3:
                scaled = cv2.cvtColor(scaled, cv2.COLOR_BGRA2GRAY if scaled.shape[2] == 4 else cv2.COLOR_BGR2GRAY)
            self._entry_ring.append((t, cv2.resize(scaled, (col_w, col_h), interpolation=cv2.INTER_AREA)))
            self._last_entry_t = t
        if not obs.board_dimmed:
            for request in directive.departure_probes:
                if request.snapshot_id == directive.active_center_snapshot_id and obs.center_count > 0:
                    self._probe_times.pop(request.snapshot_id, None)
                    continue
                if self._probe_times.get(request.snapshot_id) == t:
                    continue
                snapshot = self.center.snapshots.get(request.snapshot_id)
                if snapshot is None:
                    continue
                box, thumb = snapshot
                obs.departure_probes[request.snapshot_id] = self._ProbeDeparture(
                    request.snapshot_id, box, thumb, request.need_flip, request.need_glide)
                self._probe_times[request.snapshot_id] = t
        obs.backs_distinguishable = self.card_backs.backs_distinguishable
        retained = {p.snapshot_id for p in directive.departure_probes}
        retained.update(directive.center_best_snapshot_ids)
        retained.update((obs.center_snapshot_id, directive.active_center_snapshot_id))
        for key in list(self.center.snapshots):
            if key not in retained:
                del self.center.snapshots[key]
                self.center.corridor_baselines.pop(key, None)
                self._glide_templates.pop(key, None)
                self._glide_base_maps.pop(key, None)
                self._probe_times.pop(key, None)


def prepare_action_batch(frame, t, directive, obs, played, center):
    recognizer = getattr(center.db, "recognizer", None)
    if recognizer is None:
        return
    eligible = []
    for sensor in played:
        sensor.frame_buffer, sensor._directive = frame, directive
        sensor._precomputed_l1 = None
        active = getattr(directive, "need_" + sensor.side) or obs.turn_raw == sensor.expected_turn.name
        if (directive.state_name == "ActionPhase" and active
                and not sensor.CanSkip("main", sensor.card_handler.crop_box,
                                       dependencies=(directive.state_name, active))):
            eligible.append(sensor)
    if not eligible:
        center._frame_labs = None
        return
    center.frame_buffer, center._directive = frame, directive
    boxes = []
    if (directive.need_center and not (directive.center_respect_board_guard and obs.board_dimmed)
            and not center.CanSkip("center", center.center_art_crop, min_local_points=6, max_age=0.40)):
        cache = center._active_layout_cache
        boxes = cache[2] if cache is not None and 0 <= t - cache[-1] < 1.0 else center._sentinel_boxes
    images = [frame[box.top:box.bottom, box.left:box.right]
              for box in (sensor.card_handler.crop_box for sensor in eligible)]
    images.extend(frame[box.top:box.bottom, box.left:box.right] for box in boxes)
    if not images:
        center._frame_labs = None
        return
    labs = extract_l1_labs_batch(images, "action")
    center._frame_labs = (frame, t, {center._BoxKey(box): lab for box, lab in zip(boxes, labs[len(eligible):])})
    if eligible:
        vectors = vectors_from_labs_batch(labs[:len(eligible)], safe_mask("action", L1_SIZE),
                                         recognizer.l1_mask_indices["action"])
        rows = vectors @ recognizer.templates_l1_T["action"]
        for sensor, vector, row in zip(eligible, vectors, rows):
            sensor._precomputed_l1 = (frame, t, (vector, row))
