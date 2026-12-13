"""Core match lifecycle and ordered pixel-free slot dispatch."""

from watcher.config import cfg as default_cfg
from watcher.enums import EGameEvent, ETurn
from .base import ObservationClock, StepContext
from .stream_filter import StreamFilter, DEFAULT_PROFILE, TURN_PROFILE, ROUND_PROFILE
from .observation import EmittedEvent, SensorDirective, FrameObservation
from watcher.logic.trackers import characters, starting_hand, played, card_flow, tuning
from watcher.logic.substates.nature_wisdom import NatureWisdomSubstate


class GameStateMachine:
    def __init__(self, observer_mode="auto", cfg=None, logger=None, error_logger=None):
        if observer_mode not in ("auto", "self", "observer"):
            raise ValueError("observer_mode must be auto, self, or observer")
        self.cfg, self.clock = cfg or default_cfg, ObservationClock()
        self.logger, self.error_logger = logger, error_logger
        self.observer_mode, self.state_name = observer_mode, "GameNotStarted"
        self.reset_epoch, self.turn_epoch = 0, -1
        self._prev_t, self._events = None, []
        self._ignore_mid_match_until = float("-inf")
        self.game_start_filter = StreamFilter(False, ctx=self, **DEFAULT_PROFILE)
        self.game_started, self._active_substate = False, None
        self.trackers, self.substates = {}, {}
        self.directive = SensorDirective()
        self.StartNewGame(directive=self.directive)
        for tracker_type in (characters.CharactersTracker, starting_hand.StartingHandTracker,
                             played.PlayedCardsTracker, card_flow.CardFlowTracker, tuning.TuningTracker):
            self.RegisterTracker(tracker_type(self))
        self.RegisterSubstate(NatureWisdomSubstate(self))
        self._Directive(self.directive)

    def EmitEvent(self, event, **payload):
        self._events.append(EmittedEvent(event.name if hasattr(event, "name") else event, payload))

    def LogDebug(self, **payload):
        if self.logger: self.logger(**payload)

    def LogError(self, **payload): (self.error_logger or self.LogDebug)(**payload)

    def RegisterTracker(self, tracker):
        if tracker.name in self.trackers: raise ValueError("Duplicate tracker: " + tracker.name)
        self.trackers[tracker.name] = tracker

    def RegisterSubstate(self, substate):
        if substate.name in self.substates: raise ValueError("Duplicate substate: " + substate.name)
        self.substates[substate.name] = substate

    def _ResetSlots(self, scope, directive=None):
        for slot in (*self.trackers.values(), *self.substates.values()): slot.Reset(scope, directive)

    def Resize(self, directive=None):
        self._ResetSlots("resize", directive)
        if directive is None:
            self._Directive(self.directive)

    def EnterSubstate(self, name):
        substate = self.substates[name]
        self._EnterSubstate(substate, StepContext(self, FrameObservation(self.clock.t), self.turn, self.directive))
        self._Directive(self.directive)

    def _EnterSubstate(self, substate, ctx):
        old = self.state_name
        self._ExitSubstate(ctx.directive, forced=True, log_transition=False)
        for tracker in self.trackers.values():
            if tracker.name in substate.paused_trackers: tracker.Reset("pause", ctx.directive)
        self._active_substate, self.state_name = substate, substate.name
        self.reset_epoch, ctx.directive.dirty_invalidate = self.reset_epoch + 1, True
        substate.OnEnter(ctx)
        self.LogDebug(info=f"[GameState] {old} ---> {substate.name}")

    def _ExitSubstate(self, directive, forced=False, log_transition=True):
        if self._active_substate is None: return
        old = self.state_name
        self._active_substate.OnExit(self, directive, forced=forced)
        self._active_substate, self.state_name = None, "ActionPhase"
        self.reset_epoch += 1
        if directive is not None: directive.dirty_invalidate = True
        if log_transition: self.LogDebug(info=f"[GameState] {old} ---> ActionPhase")

    def _StepTrackers(self, ctx, global_only=False):
        paused = self._active_substate.paused_trackers if self._active_substate else ()
        for tracker in self.trackers.values():
            active = tracker.active_states
            if tracker.name not in paused and (active is None if global_only else active is not None and self.state_name in active):
                tracker.Step(ctx)

    def SetTurn(self, turn):
        self._SetTurn(turn)
        self.CurrentDirective()

    def _SetTurn(self, turn):
        if turn == ETurn.Null or turn == self.turn: return
        self.turn, self.turn_changed_at = turn, self.clock.t
        self.turn_epoch += 1
        if self.first_turn == ETurn.Null and not self.mid_match_join: self.first_turn = turn

    def StartNewGame(self, clear_backs=True, directive=None):
        self._ExitSubstate(self.directive if directive is None else directive,
                           forced=True, log_transition=False)
        self.game_start_time, self.turn_changed_at = self.clock.Now(), self.clock.t
        self.turn_epoch += 1
        self.op_characters, self.starting_hand = [-1] * 3, []
        self.game_over_filter = StreamFilter("Null", ctx=self, **DEFAULT_PROFILE)
        self.round_filter = StreamFilter(-1, ctx=self, **ROUND_PROFILE)
        self.turn_filter = StreamFilter(ETurn.Null, ctx=self, **TURN_PROFILE)
        self.history_filter = StreamFilter(False, ctx=self, **DEFAULT_PROFILE)
        self.is_observer, self._observer_hits = self.observer_mode == "observer", 0
        self._ResetMatch(clear_backs)
        self._ResetSlots("match")
        if directive is None:
            self._Directive(SensorDirective())

    def _Transition(self, name, directive, fresh=False, old=None):
        old = self.state_name if old is None else old
        if old == name and not fresh: return
        self._ExitSubstate(directive, forced=True, log_transition=False)
        for tracker in self.trackers.values(): tracker.OnStateChange(old, name, directive)
        if name == "GameNotStarted":
            self.game_started = False
            self._ResetMatch()
            directive.clear_card_backs = True
            self._ignore_mid_match_until = self.clock.t + 2.0
        self.state_name = name
        self.reset_epoch, directive.dirty_invalidate = self.reset_epoch + 1, True
        self.LogDebug(info=f"[GameState] {old} ---> {name}")

    def _Rollback(self, directive):
        self._ExitSubstate(directive, forced=True)
        self._ResetSlots("rollback", directive)
        directive.clear_tuning_state = directive.dirty_invalidate = True
        for flt in (self.game_start_filter, self.game_over_filter, self.round_filter,
                    self.turn_filter, self.history_filter):
            flt.Reset()
        if self.state_name == "GameNotStarted":
            self.game_started = False
            self._ignore_mid_match_until = float("-inf")
            self._ResetMatch()
            directive.clear_card_backs = True

    def _ResetMatch(self, clear_backs=True):
        self.mid_match_join = self.history_capture_armed = False
        self.round, self.turn, self.first_turn = 0, ETurn.Null, ETurn.Null
        if clear_backs: self.my_card_back_ready = self.op_card_back_ready = False
        for flt in (self.round_filter, self.turn_filter, self.history_filter): flt.Reset()

    def Step(self, obs, resolve_preview=None, resolve_entry=None, resolve_pending_dice=None):
        self.clock.Update(obs)
        self._events, directive = [], SensorDirective()
        if self._prev_t is not None and obs.t < self._prev_t: self._Rollback(directive)
        self._prev_t = obs.t
        if obs.resized:
            self.Resize(directive)
            directive.clear_tuning_state = directive.dirty_invalidate = True
        self.my_card_back_ready = obs.my_card_back_ready and not directive.clear_card_backs
        self.op_card_back_ready = obs.op_card_back_ready and not directive.clear_card_backs
        if self.game_start_filter.Filter(obs.game_start, obs.game_start_dist):
            self.EmitEvent(EGameEvent.GameStart, info=f"Game Started, last dist in window = {obs.game_start_dist}")
            old = self.state_name
            self.StartNewGame(directive=directive)
            self.game_started = True
            directive.clear_card_backs = directive.clear_tuning_state = True
            self._Transition("StartingHand", directive, fresh=True, old=old)
            return self._events, self._Directive(directive)
        if self.observer_mode == "auto" and not self.is_observer and obs.observer_bar_detected:
            self._observer_hits += 1
            if self._observer_hits >= 2:
                self.is_observer = True
                self._ResetSlots("observer", directive)
                directive.clear_tuning_state = True
        raw_turn = ETurn[obs.turn_raw]
        if self.state_name != "GameNotStarted" or obs.t >= self._ignore_mid_match_until:
            self._SetTurn(self.turn_filter.Filter(raw_turn, obs.turn_dist))
            signal = self.round_filter.Filter(obs.round_num, 0)
            if signal >= 0 and signal != self.round:
                self.round = signal
                if self.state_name != "GameNotStarted":
                    self.EmitEvent(EGameEvent.Round, info="Found Round Text", round=self.round)
            if self.history_filter.Filter(obs.history_detected, obs.history_dist): self.history_capture_armed = True
            if self.my_card_back_ready and self.op_card_back_ready: self.history_capture_armed = False
        if self.state_name != "GameNotStarted":
            result = self.game_over_filter.Filter(obs.game_over, obs.game_over_dist)
            if result != "Null":
                now = self.clock.Now()
                self.EmitEvent(EGameEvent.GameOver, info=f"Game Over, last dist in window = {obs.game_over_dist}",
                               win=result == "Win", duration=(now - self.game_start_time).total_seconds(),
                               rounds=self.round, endtime=now.strftime("%Y/%m/%d %H:%M:%S"),
                               op=list(self.op_characters), starting_hand=list(self.starting_hand),
                               starts_first=None if self.first_turn == ETurn.Null else self.first_turn == ETurn.My)
                self._Transition("GameNotStarted", directive)
                return self._events, self._Directive(directive)
        ctx = StepContext(self, obs, raw_turn, directive, resolve_preview,
                          resolve_entry=resolve_entry, resolve_pending_dice=resolve_pending_dice)
        self._StepTrackers(ctx, global_only=True)
        if self.state_name != "GameNotStarted": self._StepTrackers(ctx)
        if self.state_name == "GameNotStarted":
            if obs.t >= self._ignore_mid_match_until and (self.round >= 1 or (self.turn != ETurn.Null and self.my_card_back_ready)):
                round_num, turn = self.round, self.turn
                self.StartNewGame(clear_backs=False, directive=directive)
                self.round, self.turn = round_num, turn
                self.game_started, self.mid_match_join = True, True
                self.EmitEvent(EGameEvent.GameStart, info="Mid-match join detected", mid_match=True)
                if self.round > 0: self.EmitEvent(EGameEvent.Round, info="Found Round Text", round=self.round)
                self._Transition("ActionPhase", directive)
        elif self.state_name == "StartingHand":
            if self.round > 0 or (self.my_card_back_ready and (self.op_card_back_ready or self.turn != ETurn.Null)):
                self._Transition("ActionPhase", directive)
        elif self._active_substate is not None:
            if self._active_substate.Step(ctx):
                self._ExitSubstate(directive, forced=bool(getattr(self._active_substate, "forced_exit", False)))
        elif self.state_name == "ActionPhase":
            for substate in self.substates.values():
                if substate.ShouldEnter(ctx):
                    self._EnterSubstate(substate, ctx)
                    break
        return self._events, self._Directive(directive)

    def _DirectiveSignature(self):
        return (self.state_name, self.round, self.turn, self.is_observer, self.my_card_back_ready,
                self.op_card_back_ready, self.reset_epoch, self.game_started)

    def CurrentDirective(self):
        if self.directive is not None and self._directive_sig == self._DirectiveSignature():
            return self.directive
        return self._Directive(self.directive or SensorDirective())

    def _Directive(self, d):
        self.directive = d
        self._directive_sig = self._DirectiveSignature()
        d.ResetContinuous()
        d.reset_epoch, d.state_name = self.reset_epoch, self.state_name
        active = d.need_game_over = self.state_name != "GameNotStarted"
        recovery = self.clock.t >= self._ignore_mid_match_until
        d.need_round = d.need_turn = active or recovery
        d.need_card_back = (active or recovery) and not (self.my_card_back_ready and self.op_card_back_ready)
        d.card_back_allow_calibrate = self.round >= 1 or self.turn != ETurn.Null
        d.card_back_pre_game = not active
        # Replay controls can expose history while the opening hand is still visible.
        d.history_capture_armed = self.history_capture_armed and not (
            self.is_observer and self.state_name == "StartingHand")
        d.history_sampling = self.history_capture_armed or self.history_filter.HasPendingCandidate()
        d.need_observer_bar = self.observer_mode == "auto" and not self.is_observer
        d.idle_flags = {name: flt.IsIdle() for name, flt in (
            ("game_start", self.game_start_filter), ("game_over", self.game_over_filter),
            ("round", self.round_filter), ("turn", self.turn_filter), ("history", self.history_filter))}
        paused = self._active_substate.paused_trackers if self._active_substate else ()
        for tracker in self.trackers.values():
            if tracker.name not in paused and (tracker.active_states is None or self.state_name in tracker.active_states):
                tracker.FillDirective(self, d)
        if self._active_substate is not None: self._active_substate.FillDirective(self, d)
        return d
