"""Shared pixel-free center episode accounting and departure arbitration."""

from collections import deque, defaultdict
from statistics import median

from watcher.enums import EGameEvent, ETurn
from watcher.logic.base import LogicTracker
from watcher.logic.observation import FLIP_THRESHOLD, DepartureDirective
from watcher.logic.stream_filter import StreamFilter, CARD_FLOW_PROFILE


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


class CardFlowLogic:
    QUEUE_TIME_RANGE = 8.0

    def __init__(self, engine, need_dump=True, respect_board_guard=True):
        self.machine = engine
        self.need_dump = need_dump
        self.respect_board_guard = respect_board_guard
        self.Reset()

    def Reset(self):
        self.filter = StreamFilter(ctx=self.machine, null_val=0, **CARD_FLOW_PROFILE)
        self.card_recorder = {}
        self._best_slots = {}
        self._active_info = None
        self._dim_since = None
        self._last_recognized_num_cards = 0
        self.signaled_num_cards = 0
        self.signal_queue = deque()
        self.my_deck_queue = deque()
        self.op_deck_queue = deque()
        self._deck_absent_since = [None, None]
        self.deck_dst_size = None
        self.invalid_card_back_notified = False
        self._backs_distinguishable = False
        self._current_obs = None
        self._resolve_entry = None

    @staticmethod
    def _ProbeDeadline(info):
        disappear = info.t_disappear if info.t_disappear is not None else info.t_end
        return disappear + (0.90 if max(info.max_my_flip, info.max_op_flip) >= FLIP_THRESHOLD else 0.45)

    def Observe(self, obs, resolve_entry=None):
        now = obs.t
        if (self.need_dump and self.machine.round > 1
                and not (self.machine.my_card_back_ready and self.machine.op_card_back_ready)
                and not self.invalid_card_back_notified):
            self.machine.LogError(info="[CardFlow] Deck observation has no calibrated card back")
            self.invalid_card_back_notified = True
        self.deck_dst_size = (obs.deck_dst_w, 0) if obs.deck_dst_w else None
        self._backs_distinguishable = obs.backs_distinguishable
        for side, x in enumerate((obs.my_deck_x, obs.op_deck_x)):
            if x is not None:
                self._RecordDeckBurst(bool(side), now, x, self._deck_absent_since[side])
                self._deck_absent_since[side] = None
            elif self._deck_absent_since[side] is None:
                self._deck_absent_since[side] = now
        if self.respect_board_guard and obs.board_dimmed:
            if self._active_info is not None:
                self._active_info.occluded = True
            if self._dim_since is None:
                self._dim_since = now
            elif now - self._dim_since > 0.35 and self.signaled_num_cards == 0:
                self.card_recorder.clear()
                self._best_slots.clear()
                self.filter.Reset()
        else:
            self._dim_since = None
            self._ObserveCenter(obs)
        for info in list(self.signal_queue) + ([self._active_info] if self._active_info else []):
            if info.t_disappear is None or now >= self._ProbeDeadline(info):
                continue
            probe = obs.departure_probes.get(info.snapshot_id)
            if obs.board_dimmed and self.respect_board_guard:
                info.occluded = True
            elif probe is not None:
                info.max_my_flip = max(info.max_my_flip, probe.my_flip)
                info.max_op_flip = max(info.max_op_flip, probe.op_flip)
                info.max_down_glide = max(info.max_down_glide, probe.down_glide)
                info.probe_frames += 1
        if self.need_dump:
            self._current_obs, self._resolve_entry = obs, resolve_entry
            try:
                while self.signal_queue and self._DumpDetected(self.signal_queue[0]):
                    self.signal_queue.popleft()
            finally:
                self._current_obs = self._resolve_entry = None

    def _ObserveCenter(self, obs):
        now, count = obs.t, obs.center_count
        if self.signaled_num_cards == 0:
            self._PruneRecordedCards(now)
        recorder = self.card_recorder.setdefault(count, [deque() for _ in range(count)]) if count else []
        distances = []
        for votes, (card, dist, _) in zip(recorder, obs.center_slots):
            if card >= 0:
                weight = max(1.0, (self.machine.cfg.threshold - dist) / self.machine.cfg.threshold * 3.0)
                votes.append((now, card, weight, dist))
                distances.append(dist)
        recognized = count if distances else 0
        if recognized:
            self._last_recognized_num_cards = count
            best = self._best_slots.get(count)
            distance = sum(distances) / len(distances)
            if best is None or distance < best[0] or (best[1] is None and obs.center_snapshot_id is not None):
                self._best_slots[count] = (distance, obs.center_snapshot_id)
        elif self._CanConfirmCountFromGeometry(count, now):
            recognized = count
        info = self._active_info
        if info is not None and count == self.signaled_num_cards:
            info.occluded = False
            if info.t_disappear is not None:
                info.t_disappear = None
                info.max_my_flip = info.max_op_flip = info.max_down_glide = 0.0
                info.probe_frames = 0
            best = self._best_slots.get(count)
            if best:
                info.snapshot_id = best[1]
        if info is not None and count == 0 and info.t_disappear is None:
            info.t_disappear = now
        signal = self.filter.Filter(recognized, dist=median(distances) if distances else self.machine.cfg.threshold)
        if signal > 0:
            self.signaled_num_cards = signal
            cards, valid = self.GetRecordedCards(signal)
            info = self.SignalInfo(signal, now, now, cards, valid)
            info.t_onset = min((v[0] for votes in self.card_recorder[signal] for v in votes), default=now)
            info.observed_turn = self.machine.turn
            info.snapshot_id = self._best_slots.get(signal, (0, None))[1]
            self._active_info = info
        if self.signaled_num_cards and self.filter.PrevSignalHasLeft():
            info = self._active_info
            info.cards, info.valid = self.GetRecordedCards(self.signaled_num_cards)
            info.t_end = now
            if info.t_disappear is None:
                info.t_disappear = now
            self.signal_queue.append(info)
            self._active_info = None
            self._best_slots.clear()
            self.card_recorder.clear()
            self.signaled_num_cards = self._last_recognized_num_cards = 0

    def _DumpEventType(self, event_type, info):
        if event_type != EGameEvent.Invalid:
            self.machine.EmitEvent(event_type, cards=info.cards,
                               **({"reason": "effect"} if event_type == EGameEvent.MyDiscard else {}))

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
            self.snapshot_id = None
            self.max_my_flip = self.max_op_flip = self.max_down_glide = 0.0
            self.probe_frames = 0
            self.occluded = False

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

    def _DumpDetected(self, info):
        if info.num_cards == 0:
            return True
        now = self.machine.clock.PerfCounter()
        disappear = info.t_disappear if info.t_disappear is not None else info.t_end
        flip = max(info.max_my_flip, info.max_op_flip) >= FLIP_THRESHOLD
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
        if (pre_exit is not None and info.max_my_flip < FLIP_THRESHOLD and self.machine.my_card_back_ready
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
            if self.machine.my_card_back_ready:
                event_type = EGameEvent.MyCreateHand
            elif not self.invalid_card_back_notified:
                self.machine.LogDebug(info="card_back_uncalibrated_skip")
                self.invalid_card_back_notified = True
        elif self.machine.my_card_back_ready and info.probe_frames >= 2 and not info.occluded:
            obs, resolve_entry = self._current_obs, self._resolve_entry
            origin = (resolve_entry(info.t_onset, info.snapshot_id) if resolve_entry is not None
                      else (obs.resolved_entry_origin if obs is not None and obs.resolved_entry_origin is not None else "unknown"))
            if origin == "my" or (origin == "unknown" and info.observed_turn == ETurn.My):
                event_type = EGameEvent.MyDiscard
        if event_type == EGameEvent.Invalid:
            self.machine.LogDebug(info="card_flow_unresolved", cards=info.cards)
        self._DumpEventType(event_type, info)
        return True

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
            if card >= 0 and hits[card] == 1 and best_dists[card] > self.machine.cfg.strict_threshold:
                card = -1
            if card == -1:
                valid = False
            cards[i] = card
        return cards, valid


class CardFlowTracker(CardFlowLogic, LogicTracker):
    name = "CardFlow"
    active_states = ("ActionPhase",)

    def Reset(self, scope="match", directive=None):
        if scope in ("match", "resize", "rollback"):
            super().Reset()

    def Step(self, ctx):
        self.Observe(ctx.obs, resolve_entry=ctx.resolve_entry)

    def FillDirective(self, machine, d):
        d.need_center = d.need_deck = d.center_respect_board_guard = True
        d.idle_flags["center"] = self.filter.IsIdle()
        d.need_op_deck = not d.idle_flags["center"] or self._active_info is not None or bool(self.signal_queue)
        d.active_center_snapshot_id = None
        d.departure_probes = []
        d.center_best_dists = {k: v[0] for k, v in self._best_slots.items()
                               if v[1] is not None}
        d.center_best_snapshot_ids = tuple(v[1] for v in self._best_slots.values() if v[1] is not None)
        info = self._active_info
        if info is not None and self.signaled_num_cards > 0:
            d.active_center_snapshot_id = info.snapshot_id
        for item in list(self.signal_queue) + ([info] if info else []):
            if item.snapshot_id is None:
                continue
            if item.t_disappear is not None and machine.clock.t >= self._ProbeDeadline(item):
                continue
            d.departure_probes.append(DepartureDirective(item.snapshot_id, True,
                max(item.max_my_flip, item.max_op_flip) < FLIP_THRESHOLD and item.max_down_glide < 0.65))
