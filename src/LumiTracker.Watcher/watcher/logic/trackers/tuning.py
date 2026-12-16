"""Self-view and observer elemental tuning arbitration."""

from watcher.enums import EGameEvent, ETurn
from watcher.logic.base import LogicTracker
from watcher.logic.stream_filter import StreamFilter, CARD_PLAYED_PROFILE


class TuningTracker(LogicTracker):
    name = "Tuning"
    active_states = ("ActionPhase",)

    def __init__(self, machine):
        self.machine = machine
        self.observer_tune_filter = StreamFilter(-1, ctx=machine, **CARD_PLAYED_PROFILE)
        self.Reset()

    def Reset(self, scope="match", directive=None):
        if directive is not None:
            directive.clear_tuning_state = True
        self.in_tuning = False
        self.pending_confirm = None
        self.pending_observer = None
        self._preview_valid_after = float("-inf")
        self._entry_valid_after = float("-inf")
        self._play_invalidated_dim = False
        self._eval_token = 0
        self._awaiting_dice = False
        self._next_eval_t = 0.0
        self.observer_tune_filter.Reset()

    @staticmethod
    def _DiceStatsChanged(delta_frac, delta_mean, pre_count, post_count):
        return (delta_frac is not None and delta_mean is not None
                and delta_frac >= 0.04 and delta_mean >= 3.5
                and (pre_count < 0 or post_count < 0 or post_count == pre_count))

    @classmethod
    def _DiceChanged(cls, obs):
        return obs.has_pre_dice and cls._DiceStatsChanged(
            obs.dice_delta_frac, obs.dice_delta_mean, obs.pre_dice_count, obs.post_dice_count)

    def _RequestDice(self, directive):
        self._eval_token += 1
        directive.eval_dice_change_token = self._eval_token
        self._awaiting_dice = True

    def Step(self, ctx):
        obs, raw_turn, directive = ctx.obs, ctx.raw_turn, ctx.directive
        my_signal, op_signal = ctx.signals.get("my_played", -1), ctx.signals.get("op_played", -1)
        resolve_preview = ctx.resolve_preview
        if self.machine.is_observer:
            self._ObserverTuning(obs, raw_turn, op_signal, directive, ctx.signals.get("op_played_owned", False))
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
            self._next_eval_t = 0.0
            self._play_invalidated_dim = obs.board_dimmed
            directive.clear_dice_baseline = True
        if not obs.board_calibrated or self.machine.turn != ETurn.My:
            self.in_tuning = False
            self.pending_confirm = None
            self._awaiting_dice = False
            self._next_eval_t = 0.0
            directive.clear_tuning_state = True
            return
        if obs.board_dimmed:
            if self.pending_confirm is not None and not self._awaiting_dice:
                exit_t, enter_t, valid_after = self.pending_confirm
                settled = ctx.resolve_pending_dice(exit_t) if ctx.resolve_pending_dice else None
                if settled is not None and self._DiceStatsChanged(*settled):
                    card = resolve_preview(valid_after, enter_t, lookback_s=1.80) if resolve_preview else -1
                    self.machine.EmitEvent(EGameEvent.MyDiscard, cards=[card], reason="tuned")
                    self._preview_valid_after = exit_t
                    directive.invalidate_preview_before_t = exit_t
                    directive.clear_dice_baseline = True
            self.pending_confirm = None
            self._awaiting_dice = False
            self._next_eval_t = 0.0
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
            self._next_eval_t = now + 0.25
        if self.pending_confirm is not None:
            exit_t, enter_t, valid_after = self.pending_confirm
            if self._awaiting_dice:
                self._awaiting_dice = False
                count_changed = (obs.pre_dice_count >= 0 and obs.post_dice_count >= 0
                                 and obs.post_dice_count != obs.pre_dice_count)
                if self._DiceChanged(obs):
                    card = resolve_preview(valid_after, enter_t, lookback_s=1.80) if resolve_preview else -1
                    self.machine.EmitEvent(EGameEvent.MyDiscard, cards=[card], reason="tuned")
                    self._preview_valid_after = now
                    directive.invalidate_preview_before_t = now
                    self.pending_confirm = None
                    self._next_eval_t = 0.0
                    directive.clear_dice_baseline = True
                elif not obs.has_pre_dice or count_changed or now >= exit_t + 1.80:
                    self.pending_confirm = None
                    self._next_eval_t = 0.0
                    directive.clear_dice_baseline = True
                else:
                    self._next_eval_t = now + 0.10
            elif now >= max(exit_t + 0.25, self._next_eval_t):
                self._RequestDice(directive)

    def _ObserverTuning(self, obs, raw_turn, op_signal, directive, owned):
        now = obs.t
        card, dist, quality = obs.op_played
        eligible = self.machine.turn == ETurn.My and raw_turn != ETurn.Op and not owned
        signal = self.observer_tune_filter.Filter(card if eligible else -1, dist, quality)
        if self.machine.turn == ETurn.Op or raw_turn == ETurn.Op or op_signal >= 0:
            self.pending_observer = None
            self._awaiting_dice = False
            self.observer_tune_filter.Reset()
            directive.clear_dice_baseline = True
            return
        if signal >= 0 and eligible and self.pending_observer is None:
            self.pending_observer = [signal, now, None, self.machine.turn == raw_turn == ETurn.My]
            directive.freeze_dice_baseline_before_s = 0.40
            directive.freeze_dice_entry_t = now
        pending = self.pending_observer
        if pending is None:
            return
        pending[3] = pending[3] and self.machine.turn == raw_turn == ETurn.My
        if card == pending[0]:
            pending[2] = None
        elif pending[2] is None:
            pending[2] = now
        if self._awaiting_dice:
            accepted = self._DiceChanged(obs) if obs.dice_visible else pending[3]
            if accepted:
                self.machine.EmitEvent(EGameEvent.MyDiscard, cards=[pending[0]], reason="tuned")
            self.pending_observer = None
            self._awaiting_dice = False
            directive.clear_dice_baseline = True
        elif now - pending[1] >= 0.55 or (pending[2] is not None and now - pending[2] >= 0.25):
            self._RequestDice(directive)

    def OnStateChange(self, old_state, new_state, directive):
        if old_state == "ActionPhase" or new_state == "GameNotStarted":
            self.Reset("match", directive)

    def FillDirective(self, machine, directive):
        directive.need_tuning_ring = not machine.is_observer and machine.turn == ETurn.My
        directive.need_observer_dice_ring = machine.is_observer
        directive.tuning_active = directive.need_tuning_ring
        directive.need_tuning_chevron = directive.need_tuning_ring and not self.in_tuning and not self._play_invalidated_dim
