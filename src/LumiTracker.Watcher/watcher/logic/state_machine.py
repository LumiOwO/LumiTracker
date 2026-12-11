"""Deterministic temporal game arbitration over scalar observations."""

from collections import Counter
from enum import IntEnum


class EGameState(IntEnum):
    GameNotStarted = 0
    StartingHand = 1
    ActionPhase = 2
    NatureAndWisdom = 3

from datetime import datetime, timedelta

from watcher.config import cfg as default_cfg
from watcher.enums import EActionCard, EGameEvent, ETurn
from watcher.logic.stream_filter import StreamFilter, DEFAULT_PROFILE, FAST_PROFILE, CARD_PLAYED_PROFILE, CHAR_IN_GAME_FALLBACK_PROFILE, TURN_PROFILE, ROUND_PROFILE, PHASE_PROFILE
from watcher.logic.card_flow import CardFlowLogic
from watcher.logic.observation import EmittedEvent, SensorDirective, DepartureDirective


class _ObservationClock:
    def __init__(self):
        self.t = 0.0
        self.now = datetime(2000, 1, 1)

    def Update(self, obs):
        self.t = obs.t
        self.now = datetime.fromisoformat(obs.now_iso) if obs.now_iso else datetime(2000, 1, 1) + timedelta(seconds=obs.t)

    def PerfCounter(self):
        return self.t

    def Now(self):
        return self.now


class _CardSelect:
    def __init__(self, engine, count=1, starting=False):
        self.engine = engine
        self.starting = starting
        self.Reset(count)

    def Reset(self, count=None, previous=()):
        self.n_cards = self.n_cards if count is None else count
        self.prev_counts = Counter(previous)
        self.cards = [-1] * self.n_cards
        self.filters = [StreamFilter(-1, ctx=self.engine, **FAST_PROFILE) for _ in self.cards]

    def Observe(self, obs):
        valid = obs.center_count == self.n_cards and len(obs.center_slots) == self.n_cards
        for i, flt in enumerate(self.filters):
            card = flt.Filter(*(obs.center_slots[i] if valid else (-1, 0, None)))
            if card >= 0:
                self.cards[i] = card

    def Flush(self, need_reset=True):
        current = Counter(self.cards)
        if not self.starting:
            current.pop(-1, None)
        drawn, create = [], []
        for card in dict.fromkeys([*current, *self.prev_counts]):
            count = current[card] - self.prev_counts[card]
            if count > 0:
                drawn.extend([card] * count)
            elif count < 0 and not (self.prev_counts and -1 in self.cards):
                create.extend([card] * -count)
        if self.starting:
            drawn = list(self.cards)
        if drawn:
            self.engine.EmitEvent(EGameEvent.MyDrawn, cards=drawn)
            if self.starting:
                self.engine.starting_hand = drawn
        if create:
            self.engine.EmitEvent(EGameEvent.MyCreateDeck, cards=create, from_hand=True)
        if need_reset:
            self.Reset()


class _Played:
    def __init__(self, engine, turn):
        self.engine, self.expected_turn = engine, turn
        self.Reset()

    def Reset(self):
        self.filter = StreamFilter(-1, ctx=self.engine, **CARD_PLAYED_PROFILE)
        self.pending_card, self.pending_t = -1, None
        self.epochs = {}
        self.card_id_signal = -1

    def TrailingCandidate(self):
        e = self.engine
        card = self.filter.DominantCandidate()
        if (0 <= e.clock.t - e.turn_changed_at <= 0.45 and card >= 0
                and self.epochs.get(card) == e.turn_epoch - 1):
            return card
        return -1

    def Mode(self, raw_turn):
        if self.engine.turn == self.expected_turn:
            return "normal"
        if raw_turn == self.expected_turn:
            return "leading"
        return "trailing" if self.TrailingCandidate() >= 0 else None

    def Observe(self, reading, raw_turn):
        e, now = self.engine, self.engine.clock.t
        emitted = []
        if self.pending_card >= 0:
            if now - self.pending_t > 0.65:
                self.pending_card = -1
            elif e.turn == self.expected_turn:
                emitted.append(self.pending_card)
                self.filter.HoldConfirmed(self.pending_card)
                self.pending_card = -1
        mode, trailing = self.Mode(raw_turn), self.TrailingCandidate()
        card, dist, quality = reading
        held = not self.filter.PrevSignalHasLeft() and card == self.filter.value
        if (mode is None and not held) or (mode == "trailing" and card != trailing):
            card, dist, quality = -1, 100, None
        if mode == "leading" and card >= 0 and card == trailing:
            mode = "trailing"
        signal = self.filter.Filter(card, dist, quality)
        if mode == "normal" and card >= 0:
            self.epochs[card] = e.turn_epoch
        self.epochs = {c: epoch for c, epoch in self.epochs.items() if c in self.filter._records}
        if signal >= 0:
            if mode == "leading" and signal != trailing:
                self.pending_card, self.pending_t = signal, now
            elif mode == "normal" or (mode == "trailing" and signal == trailing):
                emitted.append(signal)
        self.card_id_signal = emitted[-1] if emitted else -1
        for card in emitted:
            e.EmitEvent(EGameEvent.MyPlayed if self.expected_turn == ETurn.My else EGameEvent.OpPlayed, card_id=card)
        return self.card_id_signal


class GameStateMachine:
    def __init__(self, observer_mode="auto", cfg=None, logger=None, error_logger=None):
        if observer_mode not in ("auto", "self", "observer"):
            raise ValueError("observer_mode must be auto, self, or observer")
        self.cfg = cfg or default_cfg
        self.clock = _ObservationClock()
        self.logger = logger
        self.error_logger = error_logger
        self.observer_mode = observer_mode
        self.state_name = "GameNotStarted"
        self.reset_epoch = 0
        self._prev_t = None
        self._events = []
        self._ignore_mid_match_until = float("-inf")
        self._last_recovery_poll_t = float("-inf")
        self.game_start_filter = StreamFilter(False, ctx=self, **DEFAULT_PROFILE)
        self.round = 0
        self.turn = self.first_turn = ETurn.Null
        self.turn_epoch = 0
        self.turn_changed_at = 0.0
        self.game_started = False
        self.game_start_time = self.clock.Now()
        self.mid_match_join = False
        self.op_characters = [-1] * 3
        self.starting_hand = []
        self.my_card_back_ready = self.op_card_back_ready = False
        self._ResetComponents()
        self.directive = self._Directive(SensorDirective())

    def EmitEvent(self, event, **payload):
        self._events.append(EmittedEvent(event.name if hasattr(event, "name") else event, payload))

    def LogDebug(self, **payload):
        if self.logger:
            self.logger(**payload)

    def LogError(self, **payload):
        if self.error_logger:
            self.error_logger(**payload)
        else:
            self.LogDebug(**payload)

    def _ResetComponents(self):
        self.game_over_filter = StreamFilter("Null", ctx=self, **DEFAULT_PROFILE)
        self.phase_filter = StreamFilter("Null", ctx=self, **PHASE_PROFILE)
        self.round_filter = StreamFilter(-1, ctx=self, **ROUND_PROFILE)
        self.turn_filter = StreamFilter(ETurn.Null, ctx=self, **TURN_PROFILE)
        self.history_filter = StreamFilter(False, ctx=self, **DEFAULT_PROFILE)
        self.history_capture_armed = False
        self.my_played = _Played(self, ETurn.My)
        self.op_played = _Played(self, ETurn.Op)
        self.my_played_filter, self.op_played_filter = self.my_played.filter, self.op_played.filter
        self.observer_tune_filter = StreamFilter(-1, ctx=self, **CARD_PLAYED_PROFILE)
        self.starting_select = _CardSelect(self, 5, starting=True)
        self.nature_draw = _CardSelect(self)
        self.nature_select = _CardSelect(self)
        self.card_flow = CardFlowLogic(self)
        self.nature_count = CardFlowLogic(self, need_dump=False, respect_board_guard=False)
        self.characters = [-1] * 6
        self.char_filters = [StreamFilter(-1, ctx=self, **DEFAULT_PROFILE) for _ in range(6)]
        self.fallback_filters = [StreamFilter(-1, ctx=self, **CHAR_IN_GAME_FALLBACK_PROFILE) for _ in range(6)]
        self.my_characters_emitted = self.op_characters_emitted = False
        self.is_observer = self.observer_mode == "observer"
        self._observer_hits = 0
        self._ResetTuning()
        self._ResetNature()

    def _ResetTuning(self):
        self.in_tuning = False
        self.pending_confirm = None
        self.pending_observer = None
        self._preview_valid_after = float("-inf")
        self._entry_valid_after = float("-inf")
        self._play_invalidated_dim = False
        self._eval_token = 0
        self._awaiting_dice = False
        self.observer_tune_filter.Reset()

    def Resize(self):
        self.card_flow.Reset()
        self.nature_count.Reset()
        self._ResetTuning()

    def SetTurn(self, turn):
        if turn == ETurn.Null or turn == self.turn:
            return
        self.turn = turn
        self.turn_epoch += 1
        self.turn_changed_at = self.clock.t
        if self.first_turn == ETurn.Null and not self.mid_match_join:
            self.first_turn = turn

    def StartNewGame(self, clear_backs=True):
        self.game_start_time = self.clock.Now()
        self.round = 0
        self.turn = self.first_turn = ETurn.Null
        self.turn_epoch += 1
        self.turn_changed_at = self.clock.t
        self.mid_match_join = False
        self.op_characters = [-1] * 3
        self.starting_hand = []
        if clear_backs:
            self.my_card_back_ready = self.op_card_back_ready = False
        self._ResetComponents()

    def _Transition(self, name, directive, fresh=False):
        old = self.state_name
        if old == name and not fresh:
            return
        if old == "StartingHand" and name == "ActionPhase":
            if any(card >= 0 for card in self.starting_select.cards):
                self.starting_select.Flush()
            else:
                self.starting_select.Reset()
        if old == "NatureAndWisdom" and name == "ActionPhase":
            if self._forced_exit:
                self.nature_select.Reset()
            else:
                self.nature_select.Flush()
        if old == "ActionPhase" or name == "GameNotStarted":
            self._ResetTuning()
            directive.clear_tuning_state = True
        if name == "NatureAndWisdom":
            self._ResetNature()
        if name == "GameNotStarted":
            self.game_started = False
            self.round = 0
            self.turn = self.first_turn = ETurn.Null
            self.mid_match_join = False
            self.my_card_back_ready = self.op_card_back_ready = False
            self.round_filter.Reset()
            self.turn_filter.Reset()
            self.history_filter.Reset()
            self.history_capture_armed = False
            self._ignore_mid_match_until = self.clock.t + 2.0
            directive.clear_card_backs = True
        self.state_name = name
        self.reset_epoch += 1
        directive.dirty_invalidate = True
        self.LogDebug(info=f"[GameState] {old} ---> {name}")

    def _Rollback(self, directive):
        self.Resize()
        directive.clear_tuning_state = directive.dirty_invalidate = True
        for select in (self.starting_select, self.nature_draw, self.nature_select):
            for flt in select.filters:
                flt.Reset()
        for flt in (self.game_start_filter, self.game_over_filter, self.phase_filter,
                    self.round_filter, self.turn_filter, self.history_filter, *self.char_filters, *self.fallback_filters):
            flt.Reset()
        self.my_played.Reset()
        self.op_played.Reset()
        self.my_played_filter, self.op_played_filter = self.my_played.filter, self.op_played.filter
        self._last_progress_t = self.clock.t
        self._turn_since = None
        if self.state_name == "GameNotStarted":
            self._ignore_mid_match_until = self._last_recovery_poll_t = float("-inf")
            self.round = 0
            self.turn = self.first_turn = ETurn.Null
            self.mid_match_join = False
            self.history_capture_armed = False
            self.my_card_back_ready = self.op_card_back_ready = False
            directive.clear_card_backs = True

    def Step(self, obs, resolve_preview=None):
        self.clock.Update(obs)
        self._events = []
        directive = SensorDirective()
        if self._prev_t is not None and obs.t < self._prev_t:
            self._Rollback(directive)
        self._prev_t = obs.t
        if obs.resized:
            self.Resize()
            directive.clear_tuning_state = directive.dirty_invalidate = True
        self.my_card_back_ready = obs.my_card_back_ready and not directive.clear_card_backs
        self.op_card_back_ready = obs.op_card_back_ready and not directive.clear_card_backs
        start = self.game_start_filter.Filter(obs.game_start, obs.game_start_dist)
        if start:
            self.EmitEvent(EGameEvent.GameStart, info=f"Game Started, last dist in window = {obs.game_start_dist}")
            self.StartNewGame()
            self.game_started = True
            directive.clear_card_backs = directive.clear_tuning_state = True
            self._Transition("StartingHand", directive, fresh=True)
            self.directive = self._Directive(directive)
            return self._events, self.directive
        if self.observer_mode == "auto" and not self.is_observer and obs.observer_bar_detected:
            self._observer_hits += 1
            if self._observer_hits >= 2:
                self.is_observer = True
                self._ResetTuning()
                directive.clear_tuning_state = True
        raw_turn = ETurn[obs.turn_raw]
        if self.state_name != "GameNotStarted" or obs.t >= self._ignore_mid_match_until:
            signal = self.turn_filter.Filter(raw_turn, obs.turn_dist)
            self.SetTurn(signal)
            signal = self.round_filter.Filter(obs.round_num, 0)
            if signal >= 0 and signal != self.round:
                self.round = signal
                if self.state_name != "GameNotStarted":
                    self.EmitEvent(EGameEvent.Round, info="Found Round Text", round=self.round)
            if self.history_filter.Filter(obs.history_detected, obs.history_dist):
                self.history_capture_armed = True
            if self.my_card_back_ready and self.op_card_back_ready:
                self.history_capture_armed = False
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
                self.directive = self._Directive(directive)
                return self._events, self.directive
        self._Characters(obs)
        if self.state_name == "GameNotStarted":
            if obs.t >= self._ignore_mid_match_until and (self.round >= 1 or (self.turn != ETurn.Null and self.my_card_back_ready)):
                round_num, turn = self.round, self.turn
                self.StartNewGame(clear_backs=False)
                self.round, self.turn = round_num, turn
                self.game_started, self.mid_match_join = True, True
                self.EmitEvent(EGameEvent.GameStart, info="Mid-match join detected", mid_match=True)
                if self.round > 0:
                    self.EmitEvent(EGameEvent.Round, info="Found Round Text", round=self.round)
                self._Transition("ActionPhase", directive)
        elif self.state_name == "StartingHand":
            self.starting_select.Observe(obs)
            if self.round > 0 or (self.my_card_back_ready and (self.op_card_back_ready or self.turn != ETurn.Null)):
                self._Transition("ActionPhase", directive)
        elif self.state_name == "ActionPhase":
            my_signal = self.my_played.Observe(obs.my_played, raw_turn)
            op_signal = self.op_played.Observe(obs.op_played, raw_turn)
            self.card_flow.Observe(obs)
            self._Tuning(obs, raw_turn, my_signal, op_signal, directive, resolve_preview)
            if my_signal == EActionCard.NatureAndWisdom.value:
                self._Transition("NatureAndWisdom", directive)
        else:
            self._Nature(obs, raw_turn, directive)
        self.directive = self._Directive(directive)
        return self._events, self.directive

    def _Characters(self, obs):
        for samples, filters in ((obs.char_vs, self.char_filters), (obs.char_ingame, self.fallback_filters)):
            for slot, card, dist, quality in samples:
                if self.characters[slot] >= 0:
                    continue
                signal = filters[slot].Filter(card, dist, quality)
                if signal >= 0:
                    self.characters[slot] = signal
        my_ready = all(card >= 0 for card in self.characters[:3])
        op_ready = all(card >= 0 for card in self.characters[3:])
        if op_ready:
            self.op_characters = list(self.characters[3:])
        if my_ready and not self.my_characters_emitted:
            self.my_characters_emitted = True
            self.EmitEvent(EGameEvent.MyCharacters, cards=list(self.characters[:3]))
        if my_ready and op_ready and not self.op_characters_emitted:
            self.op_characters_emitted = True
            self.EmitEvent(EGameEvent.OpCharacters, cards=list(self.characters))

    def _ResetNature(self):
        self.stage = "Draw"
        self.drawn_card = -1
        self.drawn_end_t = None
        self._enter_round = self.round
        self._last_progress_t = self.clock.t
        self._turn_since = self._count_since = self._count_cards = None
        self._forced_exit = False
        self.nature_draw.Reset()
        self.nature_count.Reset()
        self.nature_select.Reset()

    def _Nature(self, obs, raw_turn, directive):
        now = obs.t
        if self.stage == "Draw":
            self.nature_draw.Observe(obs)
        elif self.stage == "Count":
            self.nature_count.Observe(obs)
        else:
            self.nature_select.Observe(obs)
        phase = self.phase_filter.Filter(obs.game_phase, obs.game_phase_dist)
        if phase == "Action" or self.round > self._enter_round:
            self._Transition("ActionPhase", directive)
            return
        if self.stage == "Select":
            if obs.center_count > 0:
                self._last_progress_t = now
            if raw_turn != ETurn.Null:
                if self._turn_since is None:
                    self._turn_since = now
                elif now - self._turn_since >= 0.25:
                    self._Transition("ActionPhase", directive)
                    return
            else:
                self._turn_since = None
        timeout = 10.0 if self.stage == "Select" else 15.0
        if now - self._last_progress_t >= timeout:
            self._forced_exit = True
            self._Transition("ActionPhase", directive)
            return
        if self.stage == "Draw":
            if self.drawn_card < 0:
                if self.nature_draw.cards[0] >= 0:
                    self.drawn_card = self.nature_draw.cards[0]
                    self.nature_draw.Flush(need_reset=False)
                    self.drawn_end_t = now
            elif not self.nature_draw.filters[0].PrevSignalHasLeft():
                self.drawn_end_t = now
            elif now - self.drawn_end_t >= 0.15:
                self.stage = "Count"
                self._last_progress_t = now
                self.nature_count.Reset()
        elif self.stage == "Count":
            count = self.nature_count.signaled_num_cards
            cards, valid = self.nature_count.GetRecordedCards(count)
            if not count or not valid:
                self._count_cards = self._count_since = None
            else:
                if cards != self._count_cards:
                    self._count_cards, self._count_since = list(cards), now
                if self.drawn_card in cards or now - self._count_since >= 0.25:
                    self.stage = "Select"
                    self._last_progress_t = now
                    self.nature_select.Reset(count, cards)
                    self.nature_count.Reset()

    @staticmethod
    def _DiceChanged(obs):
        return (obs.has_pre_dice and obs.dice_delta_frac is not None and obs.dice_delta_mean is not None
                and obs.dice_delta_frac >= 0.04 and obs.dice_delta_mean >= 3.5
                and (obs.pre_dice_count < 0 or obs.post_dice_count < 0 or obs.post_dice_count >= obs.pre_dice_count))

    def _RequestDice(self, directive):
        self._eval_token += 1
        directive.eval_dice_change_token = self._eval_token
        self._awaiting_dice = True

    def _Tuning(self, obs, raw_turn, my_signal, op_signal, directive, resolve_preview):
        if self.is_observer:
            self._ObserverTuning(obs, raw_turn, op_signal, directive)
            return
        now = obs.t
        if not obs.board_dimmed:
            self._play_invalidated_dim = False
        if my_signal >= 0:
            self._preview_valid_after = now
            directive.invalidate_preview_before_t = now
            self.in_tuning = False
            self.pending_confirm = None
            self._awaiting_dice = False
            self._play_invalidated_dim = obs.board_dimmed
            directive.clear_dice_baseline = True
        if not obs.board_calibrated or self.turn != ETurn.My:
            self.in_tuning = False
            self.pending_confirm = None
            self._awaiting_dice = False
            directive.clear_tuning_state = True
            return
        if obs.board_dimmed:
            self.pending_confirm = None
            self._awaiting_dice = False
            if self._play_invalidated_dim:
                return
            if obs.tuning_chevron_score >= obs.tuning_chevron_threshold and not self.in_tuning:
                self.in_tuning = True
                self.enter_t = now
                self._entry_valid_after = self._preview_valid_after
                directive.freeze_dice_baseline_before_s = 0.40
                directive.freeze_dice_entry_t = now
            return
        if self.in_tuning:
            self.in_tuning = False
            self.pending_confirm = (now, self.enter_t, self._entry_valid_after)
        if self.pending_confirm is not None:
            exit_t, enter_t, valid_after = self.pending_confirm
            if self._awaiting_dice:
                if self._DiceChanged(obs):
                    card = resolve_preview(valid_after, enter_t, lookback_s=1.80) if resolve_preview else -1
                    self.EmitEvent(EGameEvent.MyDiscard, cards=[card], reason="tuned")
                    self._preview_valid_after = now
                    directive.invalidate_preview_before_t = now
                self.pending_confirm = None
                self._awaiting_dice = False
                directive.clear_dice_baseline = True
            elif now >= exit_t + 0.25:
                self._RequestDice(directive)

    def _ObserverTuning(self, obs, raw_turn, op_signal, directive):
        now = obs.t
        card, dist, quality = obs.op_played
        owned = (self.op_played.TrailingCandidate() >= 0 or self.op_played.pending_card >= 0
                 or (not self.op_played_filter.PrevSignalHasLeft() and card == self.op_played_filter.value))
        eligible = self.turn == ETurn.My and raw_turn != ETurn.Op and not owned
        signal = self.observer_tune_filter.Filter(card if eligible else -1, dist, quality)
        if self.turn == ETurn.Op or raw_turn == ETurn.Op or op_signal >= 0:
            self.pending_observer = None
            self._awaiting_dice = False
            self.observer_tune_filter.Reset()
            directive.clear_dice_baseline = True
            return
        if signal >= 0 and eligible and self.pending_observer is None:
            self.pending_observer = [signal, now, None, self.turn == raw_turn == ETurn.My]
            directive.freeze_dice_baseline_before_s = 0.40
            directive.freeze_dice_entry_t = now
        pending = self.pending_observer
        if pending is None:
            return
        pending[3] = pending[3] and self.turn == raw_turn == ETurn.My
        if card == pending[0]:
            pending[2] = None
        elif pending[2] is None:
            pending[2] = now
        if self._awaiting_dice:
            accepted = self._DiceChanged(obs) if obs.dice_visible else pending[3]
            if accepted:
                self.EmitEvent(EGameEvent.MyDiscard, cards=[pending[0]], reason="tuned")
            self.pending_observer = None
            self._awaiting_dice = False
            directive.clear_dice_baseline = True
        elif now - pending[1] >= 0.55 or (pending[2] is not None and now - pending[2] >= 0.25):
            self._RequestDice(directive)

    def _Directive(self, d):
        d.reset_epoch, d.state_name = self.reset_epoch, self.state_name
        active = self.state_name != "GameNotStarted"
        action = self.state_name == "ActionPhase"
        d.need_game_over = active
        d.need_game_phase = self.state_name == "NatureAndWisdom"
        recovery = self.clock.t >= self._ignore_mid_match_until
        d.need_round = d.need_turn = active or recovery
        d.need_card_back = (active or recovery) and not (self.my_card_back_ready and self.op_card_back_ready)
        d.card_back_allow_calibrate = self.round >= 1 or self.turn != ETurn.Null
        d.card_back_pre_game = not active
        d.history_capture_armed = self.history_capture_armed
        d.history_sampling = self.history_capture_armed or self.history_filter.HasPendingCandidate()
        d.need_my_played = action and (self.turn == ETurn.My or self.my_played.TrailingCandidate() >= 0)
        d.need_op_played = action and (self.turn == ETurn.Op or self.op_played.TrailingCandidate() >= 0 or self.is_observer)
        d.need_center = active
        d.center_respect_board_guard = action
        d.need_deck = action
        d.char_mode = "ingame" if action else "vs" if self.state_name == "StartingHand" and not self.game_start_filter.PrevSignalHasLeft() else "none"
        d.unknown_char_slots = tuple(i for i, card in enumerate(self.characters) if card < 0)
        d.need_observer_bar = self.observer_mode == "auto" and not self.is_observer
        d.need_tuning_ring = action and not self.is_observer and self.turn == ETurn.My
        d.need_observer_dice_ring = action and self.is_observer
        d.need_tuning_chevron = d.need_tuning_ring
        d.active_center_snapshot_id = None
        d.departure_probes = []
        d.center_best_dists = {k: v[0] for k, v in self.card_flow._best_slots.items()
                               if v[1] is not None} if action else {}
        d.center_best_snapshot_ids = tuple(v[1] for v in self.card_flow._best_slots.values() if v[1] is not None) if action else ()
        info = self.card_flow._active_info
        if action and info is not None and self.card_flow.signaled_num_cards > 0:
            d.active_center_snapshot_id = info.snapshot_id
        if action:
            for item in list(self.card_flow.signal_queue) + ([info] if info else []):
                if item.snapshot_id is None:
                    continue
                if item.t_disappear is not None and self.clock.t >= self.card_flow._ProbeDeadline(item):
                    continue
                d.departure_probes.append(DepartureDirective(item.snapshot_id, True,
                    max(item.max_my_flip, item.max_op_flip) < 0.58 and item.max_down_glide < 0.65))
        d.idle_flags = {name: flt.IsIdle() for name, flt in (
            ("game_start", self.game_start_filter), ("game_over", self.game_over_filter),
            ("game_phase", self.phase_filter), ("round", self.round_filter), ("turn", self.turn_filter),
            ("history", self.history_filter),
            ("my_played", self.my_played_filter), ("op_played", self.op_played_filter),
            ("center", self.card_flow.filter))}
        return d
