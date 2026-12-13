"""Composition and lifecycle of visual sensors; no business-state ownership."""

from dataclasses import replace
import math

from .board_guard import BoardGuard
from .base import SensorBase
from .card_back_store import CardBackStore
from .card_back import CardBackSensor
from .cards import prepare_action_batch, PlayedCardSensor, CharacterSensor, CenterLayoutSensor, DeckFlowSensor, DepartureProbeSensor
from .controls import GameStartSensor, GameOverSensor, GamePhaseSensor, RoundTurnSensor, ReplayBarSensor
from .dirty_gate import DirtyGate
from .tuning import TuningDiceSensor
from watcher.logic.observation import FrameObservation


class VisualSensorPipeline:
    def __init__(self, ctx):
        self.ctx = ctx
        self.dirty_gate = DirtyGate(ctx.clock)
        self.board_guard = BoardGuard(ctx)
        self.card_backs = CardBackStore()
        self.game_start = GameStartSensor(ctx)
        self.game_over = GameOverSensor(ctx)
        self.game_phase = GamePhaseSensor(ctx)
        self.round_turn = RoundTurnSensor(ctx)
        self.card_back = CardBackSensor(ctx)
        self.my_played = PlayedCardSensor(ctx, "my")
        self.op_played = PlayedCardSensor(ctx, "op")
        self.my_played.batch_peer = self.op_played
        self.characters = CharacterSensor(ctx)
        self.center = CenterLayoutSensor(ctx)
        self.deck = DeckFlowSensor(ctx)
        self.departure = DepartureProbeSensor(ctx)
        self.tuning = TuningDiceSensor(ctx)
        self.replay_bar = ReplayBarSensor(ctx)
        self._sensors: list[SensorBase] = [self.board_guard, self.round_turn, self.game_start, self.game_over,
                         self.game_phase, self.my_played, self.op_played, self.card_back,
                         self.replay_bar, self.characters, self.center, self.deck,
                         self.departure, self.tuning]
        for sensor in self._sensors:
            sensor.dirty_gate = self.dirty_gate
        self.card_back.card_backs = self.deck.card_backs = self.departure.card_backs = self.card_backs
        self.card_back.board_guard = self.board_guard
        self.departure.center = self.center
        self._primary = (self.game_phase, self.my_played, self.op_played, self.card_back,
                         self.center, self.deck, self.departure, self.tuning)
        self._pollers = (self.game_start, self.game_over, self.replay_bar)
        self._last_poller_t = None
        self._shed_streak = 0
        self._last_t = None
        self._recovery_tick = None
        self._resized = False
        self._sized = False

    def Reset(self, scope="all"):
        self.dirty_gate.Invalidate()
        for sensor in self._sensors:
            sensor.Reset(scope)
        self.center.snapshots.clear()
        self._last_poller_t = None
        self._shed_streak = 0
        self._recovery_tick = None

    def OnResize(self, width, height, ratio_type):
        self.Reset()
        for sensor in self._sensors:
            sensor.OnResize(width, height, ratio_type)
        self._sized = self._resized = True

    def _Apply(self, directive):
        if directive.dirty_invalidate:
            self.dirty_gate.Invalidate()
        if directive.clear_card_backs:
            self.card_backs.Clear()
            self.card_back.Reset("card_backs")
            self.board_guard.Reset("match")
        if directive.clear_tuning_state:
            self.tuning.Reset("tuning")
        if directive.clear_dice_baseline:
            self.tuning.ClearDiceBaseline()
        if directive.invalidate_preview_before_t is not None:
            self.tuning.InvalidatePreviewBefore(directive.invalidate_preview_before_t)

    def Sense(self, frame, t, now_iso, directive):
        self._Apply(directive)
        if self._last_t is not None and t < self._last_t:
            self.Reset("rollback")
            self._last_t = None
            directive = replace(directive, center_best_dists={})
        prev_t = self._last_t
        frame_dt = (t - prev_t) if (prev_t is not None and t >= prev_t) else 0.0
        self._last_t = t
        obs = FrameObservation(t, now_iso.isoformat() if hasattr(now_iso, "isoformat") else now_iso,
                               resized=self._resized)
        self._resized = False
        if not self._sized:
            return obs
        region_directive = directive
        if directive.card_back_pre_game:
            tick = math.floor((t + 1e-9) / 0.10)
            idle = (all(directive.idle_flags.get(name, True) for name in ("round", "turn", "history"))
                    and not self.card_back.is_busy)
            if tick == self._recovery_tick and idle:
                directive = replace(directive, need_turn=False, need_round=False, need_card_back=False)
            self._recovery_tick = tick
        active_regions = [(sensor, name, box) for sensor in self._sensors
                          for name, box in sensor.DirtyRegions(region_directive)]
        self.dirty_gate.Prepare(frame, active_regions)
        self.board_guard.Sense(frame, t, directive, obs)
        self.round_turn.Sense(frame, t, directive, obs)
        prepare_action_batch(frame, t, directive, obs, (self.my_played, self.op_played), self.center)
        if directive.char_mode == "vs":
            self.characters.Sense(frame, t, directive, obs)
        self.center.last_fresh_l2_count = 0
        for sensor in self._primary:
            sensor.Sense(frame, t, directive, obs)
        heavy_frame = (len(obs.char_vs) >= 2
                       or self.center.last_fresh_l2_count >= 1
                       or bool(obs.departure_probes))
        shed = (heavy_frame and self._shed_streak < 2 and self._last_poller_t is not None
                and 0 <= t - self._last_poller_t and (t - self._last_poller_t) + frame_dt <= 0.08
                and all(directive.idle_flags.get(sensor.idle_key, True) for sensor in self._pollers))
        self._shed_streak = self._shed_streak + 1 if shed else 0
        if not shed:
            self._last_poller_t = t
        for sensor in self._pollers:
            if not shed or not directive.idle_flags.get(sensor.idle_key, True):
                sensor.Sense(frame, t, directive, obs)
                self._last_poller_t = t
                self._shed_streak = 0
        if directive.char_mode == "ingame" and (not shed or not directive.idle_flags.get("characters", True)):
            self.characters.Sense(frame, t, directive, obs)
        if directive.card_back_pre_game:
            self.board_guard.Reset()
        return obs

    def ResolveTuningPreview(self, valid_after, enter_t, lookback_s=1.80):
        return self.tuning.ResolveTuningPreview(valid_after, enter_t, lookback_s)

    def ResolveEntryOrigin(self, onset_t, snapshot_id):
        return self.departure.ResolveEntryOrigin(onset_t, snapshot_id)

    def EvaluatePendingDice(self, after_t):
        return self.tuning.EvaluatePendingDice(after_t)
