"""Visual sampling and scheduling; game state and event arbitration live in logic."""

from collections import deque
from types import SimpleNamespace
import math

import cv2
import numpy as np

from ..enums import ERegionType, ETurn
from ..feature import CharacterCardHandler
from ..regions import AuxiliaryRegion
from ..text_cv import MatchReplayControlBar, MatchTuningChevron, ReadDiceCount
from ..logic.observation import FrameObservation, DepartureProbeObs


class VisualSensorPipeline:
    def __init__(self, manager):
        self.ctx = manager.ctx
        self.registry = manager.task_registry
        self.board_guard = manager.board_guard
        self.dirty_gate = manager.dirty_gate
        self.my_card_back = np.zeros((0,))
        self.op_card_back = np.zeros((0,))
        self.my_card_back_bgr = np.zeros((0,))
        self.op_card_back_bgr = np.zeros((0,))
        self._timers = {}
        self._last_t = None
        self._char_cursor = 0
        self._snapshot_sequence = 0
        self.snapshots = {}
        self._resized = False
        self._sized = False
        self._ClearTuning()

    def _ClearTuning(self):
        self.tuning_ring = deque(maxlen=36)
        self.observer_ring = deque(maxlen=36)
        self.frozen_previews = []
        self.pre_dice_lab = None
        self.pre_dice_count = -1
        self._preview_valid_after = float("-inf")
        self._last_sample_t = float("-inf")

    def OnResize(self, width, height, ratio):
        self.replay_box = AuxiliaryRegion(ratio, "ReplayControlBar", width, height)
        self.badge_box = AuxiliaryRegion(ratio, "DiceCount", width, height)
        self._timers.clear()
        self.snapshots.clear()
        self._ClearTuning()
        self._sized = True
        self._resized = True

    def _Due(self, name, t, interval, phase, idle=True):
        tick = math.floor((t - phase + 1e-9) / interval)
        previous = self._timers.get(name)
        if previous is None or tick != previous or not idle:
            self._timers[name] = tick
            return True
        return False

    def _Crop(self, frame, box):
        return frame[box.top:box.bottom, box.left:box.right]

    def _Apply(self, directive):
        if directive.dirty_invalidate:
            self.dirty_gate.Invalidate()
        if directive.clear_card_backs:
            self.my_card_back = np.zeros((0,))
            self.op_card_back = np.zeros((0,))
            self.my_card_back_bgr = np.zeros((0,))
            self.op_card_back_bgr = np.zeros((0,))
            self.registry.CardBack._calibration.clear()
            self.registry.CardBack._history_stability.clear()
            self.board_guard.Reset()
        if directive.clear_tuning_state:
            self._ClearTuning()
        if directive.clear_dice_baseline:
            self.pre_dice_lab = None
            self.pre_dice_count = -1
        if directive.invalidate_preview_before_t is not None:
            self._preview_valid_after = directive.invalidate_preview_before_t
            self._last_sample_t = directive.invalidate_preview_before_t

    def Sense(self, frame_buffer, t, now_iso, directive):
        self._Apply(directive)
        rolled_back = self._last_t is not None and t < self._last_t
        if rolled_back:
            self.board_guard.Reset()
            self._timers.clear()
            self.snapshots.clear()
            self._ClearTuning()
            self.registry.CardBack._calibration.clear()
            self.registry.CardBack._history_stability.clear()
        self._last_t = t
        obs = FrameObservation(t, now_iso.isoformat() if hasattr(now_iso, "isoformat") else now_iso,
                               resized=self._resized)
        self._resized = False
        if not self._sized:
            return obs
        r = self.registry
        self.board_guard.Tick(frame_buffer, directive.need_tuning_chevron and self.board_guard.is_dimmed)
        obs.board_calibrated = bool(self.board_guard.is_calibrated)
        obs.board_dimmed = bool(self.board_guard.is_dimmed)
        obs.board_v = float(self.board_guard.board_v)
        tasks = []
        for name, task in (("game_start", r.GameStart), ("game_over", r.GameOver),
                           ("game_phase", r.GamePhase), ("round", r.Round), ("history", r.CardBack),
                           ("my_played", r.MyPlayed), ("op_played", r.OpPlayed), ("center", r.CardFlow)):
            task.sensor_idle = directive.idle_flags.get(name, True)
            task.SetFrameBuffer(frame_buffer)
            tasks.append(task)
        r.AllCharacters.SetFrameBuffer(frame_buffer)
        r.ElementalTuning.SetFrameBuffer(frame_buffer)
        self.dirty_gate.Prepare(frame_buffer, tasks)
        recovery_due = (not directive.card_back_pre_game or self._Due("recovery", t, 0.10, 0.0,
            all(directive.idle_flags.get(name, True) for name in ("round", "turn", "history"))
            and not r.CardBack._calibration and not r.CardBack._history_stability))
        if directive.need_turn and recovery_due:
            turn, obs.turn_dist = r.Round.DetectTurn()
            obs.turn_raw = turn.name
        if directive.need_game_start and self._Due("start", t, 0.10, 0.0, r.GameStart.sensor_idle):
            if not r.GameStart.CanSkip("main", r.GameStart.crop_box):
                obs.game_start, obs.game_start_dist = r.GameStart.DetectStart()
                r.GameStart.ObserveRegion("main", r.GameStart.crop_box, not obs.game_start)
        if directive.need_game_over and self._Due("over", t, 0.10, 0.033, r.GameOver.sensor_idle):
            if not r.GameOver.CanSkip("main", r.GameOver.crop_box):
                result, obs.game_over_dist = r.GameOver.DetectGameResult()
                obs.game_over = result.name
                r.GameOver.ObserveRegion("main", r.GameOver.crop_box, result.name == "Null")
        if directive.need_game_phase and not r.GamePhase.CanSkip("main", r.GamePhase.crop_box):
            result, obs.game_phase_dist = r.GamePhase.DetectGamePhase()
            obs.game_phase = result.name
            r.GamePhase.ObserveRegion("main", r.GamePhase.crop_box, result.name == "Null")
        if directive.need_round and recovery_due and not r.Round.CanSkip("main", r.Round.crop_box):
            obs.round_num = int(r.Round.DetectCurrentRound(self._Crop(frame_buffer, r.Round.crop_box)))
            r.Round.ObserveRegion("main", r.Round.crop_box, obs.round_num < 0)
        action = directive.state_name == "ActionPhase"
        for side, task in (("my", r.MyPlayed), ("op", r.OpPlayed)):
            eligible = getattr(directive, "need_" + side + "_played") or obs.turn_raw == side.title()
            if action and eligible:
                card, dist = task.SenseCard((directive.state_name, eligible))
                setattr(obs, side + "_played", (int(card), float(dist), task.card_handler.quality))
        if directive.need_card_back and recovery_due:
            obs.history_detected, obs.history_dist = r.CardBack.DetectHistory()
            if directive.card_back_allow_calibrate:
                r.CardBack.CaptureStableDecks(r.CardBack._calibration, 0.25, 3)
            if (directive.history_sampling or obs.history_detected):
                allowed = not directive.card_back_pre_game or directive.card_back_allow_calibrate
                if allowed:
                    r.CardBack.CaptureStableDecks(r.CardBack._history_stability, 0.05, 2,
                                                  commit=directive.history_capture_armed)
        obs.my_card_back_ready = bool(self.my_card_back.size)
        obs.op_card_back_ready = bool(self.op_card_back.size)
        if directive.need_observer_bar and self._Due("observer", t, 0.50, 0.05):
            obs.observer_bar_detected = MatchReplayControlBar(self._Crop(frame_buffer, self.replay_box))[0]
        self._Characters(obs, directive)
        flow = r.CardFlow
        if directive.need_center and not (directive.center_respect_board_guard and obs.board_dimmed):
            boxes, costs = flow.DetectCenterCards()
            obs.center_count = len(boxes)
            handlers, results = flow._RecognizeCenterSlots(boxes, costs, t)
            obs.center_slots = [(int(card), float(dist), handler.quality)
                                for (card, dist, _), handler in zip(results, handlers)]
            distances = [dist for card, dist, _ in obs.center_slots if card >= 0]
            if boxes and distances:
                mean = sum(distances) / len(distances)
                prev_best = None if rolled_back else directive.center_best_dists.get(len(boxes))
                if prev_best is None or mean < prev_best:
                    self._snapshot_sequence += 1
                    box = boxes[0]
                    thumb = cv2.resize(cv2.cvtColor(self._Crop(frame_buffer, box), cv2.COLOR_BGR2GRAY),
                                       (24, 36), interpolation=cv2.INTER_AREA)
                    self.snapshots[self._snapshot_sequence] = (box, thumb)
                    obs.center_snapshot_id = self._snapshot_sequence
        if directive.need_deck:
            obs.my_deck_x = flow.DetectDeckPosition(False)
            obs.op_deck_x = flow.DetectDeckPosition(True)
            obs.deck_dst_w = flow.deck_dst_size[0]
        self._Departure(obs, frame_buffer, directive)
        obs.backs_distinguishable = bool(flow._backs_distinguishable)
        self._Dice(obs, frame_buffer, directive)
        retained = {p.snapshot_id for p in directive.departure_probes}
        retained.update(directive.center_best_snapshot_ids)
        retained.add(obs.center_snapshot_id)
        retained.add(directive.active_center_snapshot_id)
        self.snapshots = {key: value for key, value in self.snapshots.items() if key in retained}
        if directive.card_back_pre_game:
            self.board_guard.Reset()
        return obs

    def _Characters(self, obs, directive):
        indices = directive.unknown_char_slots
        if not indices or directive.char_mode == "none":
            return
        chars = self.registry.AllCharacters
        region = ERegionType.CharVS if directive.char_mode == "vs" else ERegionType.CharInGame
        if chars.region != region:
            chars.SetRegionType(region)
        if directive.char_mode == "vs":
            handlers = [chars.tasks[i].handler for i in indices]
            results = CharacterCardHandler.UpdateBatch(handlers, chars.frame_buffer, self.ctx.db)
            obs.char_vs = [(i, int(card), float(dist), handler.quality)
                           for i, handler, (card, dist, _) in zip(indices, handlers, results)]
        elif self._Due("characters", obs.t, 0.06, 0.017):
            index = next((i for i in indices if i >= self._char_cursor), indices[0])
            self._char_cursor = (index + 1) % 6
            result = chars.SenseInGame([index]).get(chars.tasks[index], (-1, 100, None))
            obs.char_ingame = [(index, int(result[0]), float(result[1]), result[2])]

    def _Departure(self, obs, frame, directive):
        if obs.board_dimmed:
            return
        for request in directive.departure_probes:
            if request.snapshot_id == directive.active_center_snapshot_id and obs.center_count > 0:
                continue
            snapshot = self.snapshots.get(request.snapshot_id)
            if snapshot is None:
                continue
            box, thumb = snapshot
            info = SimpleNamespace(t_disappear=obs.t, slot_boxes=[box], slot_thumbs=[thumb],
                max_my_flip=0.0, max_op_flip=0.0, max_down_glide=0.0, last_probe_t=None,
                probe_frames=0, occluded=False, need_glide=request.need_glide, need_flip=request.need_flip)
            self.registry.CardFlow._ProbeDeparture(info)
            obs.departure_probes[request.snapshot_id] = DepartureProbeObs(
                info.max_my_flip, info.max_op_flip, info.max_down_glide)

    def _Badge(self, frame):
        return cv2.cvtColor(self._Crop(frame, self.badge_box), cv2.COLOR_BGR2GRAY)

    def _Dice(self, obs, frame, d):
        task = self.registry.ElementalTuning
        if d.freeze_dice_baseline_before_s is not None:
            ring = self.observer_ring if d.need_observer_dice_ring else self.tuning_ring
            ref_t = d.freeze_dice_entry_t if d.freeze_dice_entry_t is not None else obs.t
            candidates = [sample for sample in ring if self._preview_valid_after < sample[0] <= ref_t - 0.15]
            selected = min(candidates, key=lambda sample: abs(sample[0] - (ref_t - d.freeze_dice_baseline_before_s))) if candidates else None
            self.pre_dice_lab = selected[2] if selected is not None else None
            self.pre_dice_count = ReadDiceCount(selected[3], self.ctx.db.templates) if selected is not None else -1
            self.frozen_previews = list(self.tuning_ring)
        if d.eval_dice_change_token is not None:
            lab = task._DiceLab()
            obs.post_dice_count = ReadDiceCount(self._Badge(frame), self.ctx.db.templates)
            obs.pre_dice_count = self.pre_dice_count
            obs.has_pre_dice = self.pre_dice_lab is not None
            obs.dice_visible = bool(obs.post_dice_count >= 0 or np.std(lab[:, :, 0]) >= 12.0)
            if self.pre_dice_lab is not None:
                delta = np.linalg.norm(lab - self.pre_dice_lab, axis=2)
                obs.dice_delta_frac = float(np.mean(delta > 18.0))
                obs.dice_delta_mean = float(delta.mean())
        if d.need_tuning_chevron and obs.board_dimmed:
            gray = cv2.cvtColor(task._Crop(task.chev_search), cv2.COLOR_BGR2GRAY)
            obs.tuning_chevron_score = MatchTuningChevron(gray, task.chevron, task.chev_box.width, task.chev_box.height)
            obs.tuning_chevron_threshold = task.chevron_threshold
        interval = 0.10 if d.need_observer_dice_ring else 0.05
        if ((d.need_tuning_ring or d.need_observer_dice_ring) and not obs.board_dimmed
                and obs.board_calibrated and obs.t - self._last_sample_t >= interval - 1e-9):
            preview = None if d.need_observer_dice_ring else cv2.resize(task._Crop(task.preview_box), (96, 144),
                                                                 interpolation=cv2.INTER_LINEAR)[:, :, :3]
            ring = self.observer_ring if d.need_observer_dice_ring else self.tuning_ring
            ring.append((obs.t, preview, task._DiceLab(), self._Badge(frame)))
            self._last_sample_t = obs.t

    def ResolveTuningPreview(self, valid_after, enter_t, lookback_s=1.80):
        return self.registry.ElementalTuning._ResolvePreview(enter_t, self.frozen_previews,
                                                             valid_after, lookback_s)
