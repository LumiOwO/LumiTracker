"""Played-card ownership across leading and trailing turns."""

from watcher.enums import EGameEvent, ETurn
from watcher.logic.base import LogicTracker
from watcher.logic.stream_filter import StreamFilter, CARD_PLAYED_PROFILE


class PlayedCard:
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



class PlayedCardsTracker(LogicTracker):
    name = "Played"
    active_states = ("ActionPhase",)

    def __init__(self, machine):
        self.my_played = PlayedCard(machine, ETurn.My)
        self.op_played = PlayedCard(machine, ETurn.Op)

    def Reset(self, scope="match", directive=None):
        if scope in ("match", "rollback"):
            self.my_played.Reset()
            self.op_played.Reset()

    def IsOpOwned(self, card):
        op = self.op_played
        return (op.TrailingCandidate() >= 0 or op.pending_card >= 0
                or (not op.filter.PrevSignalHasLeft() and card == op.filter.value))

    def Step(self, ctx):
        ctx.signals["my_played"] = self.my_played.Observe(ctx.obs.my_played, ctx.raw_turn)
        ctx.signals["op_played"] = self.op_played.Observe(ctx.obs.op_played, ctx.raw_turn)
        ctx.signals["op_played_owned"] = self.IsOpOwned(ctx.obs.op_played[0])

    def FillDirective(self, machine, directive):
        directive.need_my_played = machine.turn == ETurn.My or self.my_played.TrailingCandidate() >= 0
        directive.need_op_played = machine.turn == ETurn.Op or self.op_played.TrailingCandidate() >= 0 or machine.is_observer
        directive.idle_flags.update(my_played=self.my_played.filter.IsIdle(), op_played=self.op_played.filter.IsIdle())
