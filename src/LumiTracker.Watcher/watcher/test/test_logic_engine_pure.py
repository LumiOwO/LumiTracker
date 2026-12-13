"""Pure signal acceptance tests; deliberately isolated from all image libraries."""

from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from watcher.logic import GameStateMachine, FrameObservation, DepartureProbeObs, SensorDirective, LogicTracker, SubstateBase

assert "cv2" not in sys.modules, "watcher.logic must not load OpenCV"

from watcher.logic.tape import TapeWriter, read_tape, replay_tape
from watcher.enums import ETurn


class PureLogicTests(unittest.TestCase):
    def test_deferred_slot_preserves_filter_state_only_for_valid_layout(self):
        from watcher.logic.trackers.card_select import CardSelectHelper
        helper = CardSelectHelper(GameStateMachine(), 2)
        helper.filters = [Mock(), Mock()]
        for flt in helper.filters:
            flt.Filter.return_value = -1
        obs = FrameObservation(0, center_count=2, center_slots=[(-2, 100, None), (7, 0, None)])
        helper.Observe(obs)
        helper.filters[0].Filter.assert_not_called()
        helper.filters[1].Filter.assert_called_once_with(7, 0, None)
        obs.center_count = 0
        helper.Observe(obs)
        helper.filters[0].Filter.assert_called_once_with(-1, 0, None)

    def test_starting_hand_erases_replaced_slots_but_preserves_hand_departure(self):
        e = GameStateMachine()
        e.state_name = "StartingHand"
        e.game_started = True
        sh = e.trackers["StartingHand"]
        # Confirm initial 5 cards before mulligan
        init_slots = [(295, 0, None), (265, 0, None), (161, 0, None), (183, 0, None), (183, 0, None)]
        for i in range(6):
            e.Step(FrameObservation(1.0 + i * 0.05, center_count=5, center_slots=init_slots))
        self.assertEqual(sh.select.cards, [295, 265, 161, 183, 183])
        # Brief 1-frame dip (<0.25s) must NOT erase committed slots
        dip_slots = [(-1, 100, None), (265, 0, None), (161, 0, None), (183, 0, None), (183, 0, None)]
        e.Step(FrameObservation(1.40, center_count=5, center_slots=dip_slots))
        e.Step(FrameObservation(1.45, center_count=5, center_slots=init_slots))
        self.assertEqual(sh.select.cards, [295, 265, 161, 183, 183])
        # Slots 0 and 1 flip face-down for mulligan (>=0.25s while 5-card layout stays visible)
        mulligan_slots = [(-1, 100, None), (-1, 100, None), (161, 0, None), (183, 0, None), (183, 0, None)]
        for i in range(8):
            e.Step(FrameObservation(2.0 + i * 0.05, center_count=5, center_slots=mulligan_slots))
        self.assertEqual(sh.select.cards, [-1, -1, 161, 183, 183])
        # Replacement cards arrive in slot 0 and slot 1; kept cards stay intact
        final_slots = [(156, 0, None), (203, 0, None), (161, 0, None), (183, 0, None), (183, 0, None)]
        for i in range(6):
            e.Step(FrameObservation(3.0 + i * 0.05, center_count=5, center_slots=final_slots))
        self.assertEqual(sh.select.cards, [156, 203, 161, 183, 183])
        # All 5 cards fly down to hand (center_count=0 for >0.5s): must NOT erase final cards!
        for i in range(12):
            e.Step(FrameObservation(4.0 + i * 0.05, center_count=0, center_slots=[]))
        self.assertEqual(sh.select.cards, [156, 203, 161, 183, 183])
        # Transition to ActionPhase emits final replaced hand without stale 295/265
        emitted = []
        for i in range(8):
            evs, _ = e.Step(FrameObservation(5.0 + i * 0.05, round_num=1, center_count=0, center_slots=[]))
            emitted.extend(evs)
        drawn = [ev.payload["cards"] for ev in emitted if ev.event == "MyDrawn"]
        self.assertEqual(drawn, [[156, 203, 161, 183, 183]])

    def test_registered_slots_pause_order_and_forced_exit(self):
        calls = []

        class CustomTracker(LogicTracker):
            name = "CustomTracker"
            active_states = ("ActionPhase", "Custom")

            def Step(self, ctx):
                calls.append("tracker")
                self.signals = dict(ctx.signals)

            def Reset(self, scope="match", directive=None):
                calls.append(scope)

        class CustomSubstate(SubstateBase):
            name = "Custom"
            paused_trackers = ("CustomTracker", "Played", "CardFlow", "Tuning")

            def ShouldEnter(self, ctx):
                calls.append("should_enter")
                return ctx.obs.t > 0

            def OnEnter(self, ctx):
                calls.append("enter")

            def Step(self, ctx):
                calls.append("substate")

            def OnExit(self, machine, directive, forced=False):
                calls.append(("exit", forced))

            def FillDirective(self, machine, directive):
                directive.need_center = True
                directive.center_respect_board_guard = False
                directive.idle_flags["center"] = False

        e = self.Action()
        tracker = CustomTracker()
        e.RegisterTracker(tracker)
        e.RegisterSubstate(CustomSubstate())
        played = e.trackers["Played"].my_played
        played.filter.HoldConfirmed(9)
        flow = e.trackers["CardFlow"]
        queue = flow.signal_queue
        e.Step(FrameObservation(1))
        self.assertEqual(calls, ["tracker", "should_enter", "pause", "enter"])
        self.assertEqual(set(tracker.signals), {"my_played", "op_played", "op_played_owned"})
        self.assertIs(flow.signal_queue, queue)
        self.assertEqual(played.filter.value, 9)
        self.assertTrue(e.directive.clear_tuning_state)
        e.Step(FrameObservation(1.01))
        self.assertEqual(calls[-1], "substate")
        d = e._Directive(SensorDirective(clear_card_backs=True))
        first = repr(d)
        self.assertEqual(repr(e._Directive(d)), first)
        self.assertTrue(d.clear_card_backs)
        self.assertFalse(d.center_respect_board_guard)
        e.Step(FrameObservation(0))
        self.assertIn(("exit", True), calls)
        self.assertNotEqual(e.state_name, "Custom")

    def test_nature_pause_preserves_pending_flow_and_cooldown(self):
        e = self.Action()
        played, flow, tuning = e.trackers["Played"], e.trackers["CardFlow"], e.trackers["Tuning"]
        played.my_played.filter.HoldConfirmed(9)
        episode = object()
        flow.signal_queue.append(episode)
        tuning.pending_confirm = (1, 0, -1)
        e.EnterSubstate("NatureAndWisdom")
        self.assertIs(flow.signal_queue[0], episode)
        self.assertEqual(played.my_played.filter.value, 9)
        self.assertIsNone(tuning.pending_confirm)
        self.assertTrue(e.directive.clear_tuning_state)
        for trigger in ("GameOver", "GameStart", "new_game", "rollback"):
            e = self.Action()
            e.EnterSubstate("NatureAndWisdom")
            substate = e.substates["NatureAndWisdom"]
            substate.nature_select.Flush = Mock()
            substate.OnExit = Mock(wraps=substate.OnExit)
            if trigger == "new_game":
                e.StartNewGame()
            elif trigger == "rollback":
                e._prev_t = 10
                e.Step(FrameObservation(0))
            else:
                flt = e.game_over_filter if trigger == "GameOver" else e.game_start_filter
                flt.Filter = Mock(return_value="Win" if trigger == "GameOver" else True)
                e.Step(FrameObservation(1))
            substate.nature_select.Flush.assert_not_called()
            self.assertTrue(substate.OnExit.call_args.kwargs["forced"])
            self.assertIsNone(e._active_substate)

    def Action(self, mode="self"):
        engine = GameStateMachine(observer_mode=mode)
        engine.state_name = "ActionPhase"
        engine.game_started = True
        engine.turn = ETurn.My
        return engine

    def Feed(self, engine, times, **values):
        events = []
        for t in times:
            emitted, directive = engine.Step(FrameObservation(t, **values))
            events.extend(emitted)
        return events, directive

    def test_zero_cv_import(self):
        for module in ("cv2", "watcher.cv", "watcher.sensors", "watcher.engine"):
            self.assertNotIn(module, sys.modules)

    def test_nature_long_think_and_empty_watchdog(self):
        for normal in (True, False):
            e = self.Action()
            e.EnterSubstate("NatureAndWisdom")
            e.substates["NatureAndWisdom"].stage = "Select"
            e.substates["NatureAndWisdom"].nature_select.Reset(2, [1, 2])
            events, _ = self.Feed(e, [i / 10 for i in range(401)],
                                 center_count=2, center_slots=[(1, 0, None), (3, 0, None)])
            self.assertEqual(e.state_name, "NatureAndWisdom")
            self.assertEqual(events, [])
            if normal:
                events = []
                for i in range(5):
                    emitted, d = e.Step(FrameObservation(40.1 + i / 10, game_phase="Action", game_phase_dist=0))
                    events.extend(emitted)
                    if e.state_name == "ActionPhase":
                        break
                self.assertEqual([(v.event, v.payload.get("cards")) for v in events],
                                 [("MyDrawn", [3]), ("MyCreateDeck", [2])])
                self.assertTrue(events[1].payload["from_hand"])
            else:
                self.Feed(e, [49.9])
                self.assertEqual(e.state_name, "NatureAndWisdom")
                events, d = self.Feed(e, [50.0])
                self.assertEqual(events, [])
            self.assertEqual(e.state_name, "ActionPhase")
            self.assertTrue(d.dirty_invalidate)
            self.assertFalse(d.clear_card_backs)

    def test_nature_draw_count_select_flush_order(self):
        e = self.Action()
        e.EnterSubstate("NatureAndWisdom")
        events = []
        for tick in range(41):
            t = tick * .05
            obs = FrameObservation(t)
            if t < .4:
                obs.center_count, obs.center_slots = 1, [(27, 0, None)]
            elif .9 <= t < 1.4:
                obs.center_count, obs.center_slots = 2, [(3, 0, None), (27, 0, None)]
            elif 1.4 <= t < 1.8:
                obs.center_count, obs.center_slots = 2, [(3, 0, None), (4, 0, None)]
            elif t >= 1.8:
                obs.game_phase, obs.game_phase_dist = "Action", 0
            emitted, _ = e.Step(obs)
            events.extend(emitted)
        self.assertEqual(e.state_name, "ActionPhase")
        self.assertEqual([(v.event, v.payload.get("cards")) for v in events],
                         [("MyDrawn", [27]), ("MyDrawn", [4]), ("MyCreateDeck", [27])])

    def test_nature_animation_watchdog(self):
        for stage in ("Draw", "Count"):
            e = self.Action()
            e.EnterSubstate("NatureAndWisdom")
            e.substates["NatureAndWisdom"].stage = stage
            self.Feed(e, [14.9])
            self.assertEqual(e.state_name, "NatureAndWisdom")
            events, _ = self.Feed(e, [15.0])
            self.assertEqual(e.state_name, "ActionPhase")
            self.assertEqual(events, [])

    def test_starting_hand_unknown_skip_and_partial_preservation(self):
        for number in (0, 1, 11):
            for cards in ([-1] * 5, [4, -1, -1, -1, -1]):
                e = self.Action()
                e.state_name = "StartingHand"
                e.round = number
                e.trackers["StartingHand"].select.cards = cards[:]
                events, d = e.Step(FrameObservation(1, my_card_back_ready=True, op_card_back_ready=True))
                drawn = [event.payload["cards"] for event in events if event.event == "MyDrawn"]
                self.assertEqual(drawn, [] if cards[0] < 0 else [cards])
                self.assertTrue(d.dirty_invalidate)
                self.assertFalse(d.clear_card_backs)

    def test_history_latch_and_lifecycle_flags(self):
        e = self.Action()
        _, d = self.Feed(e, [i / 10 for i in range(6)], history_detected=True, history_dist=0)
        self.assertTrue(d.history_capture_armed)
        _, d = self.Feed(e, [1, 2, 3])
        self.assertTrue(d.history_capture_armed)
        _, d = e.Step(FrameObservation(4, my_card_back_ready=True, op_card_back_ready=True))
        self.assertFalse(d.history_capture_armed)
        e = GameStateMachine()
        events, d = self.Feed(e, [i / 10 for i in range(5)], round_num=5, my_card_back_ready=True)
        self.assertEqual([v.event for v in events], ["GameStart", "Round"])
        self.assertTrue(e.mid_match_join)
        self.assertEqual(e.first_turn, ETurn.Null)
        self.assertFalse(d.clear_card_backs)
        e = GameStateMachine()
        directives = [e.Step(FrameObservation(i / 10, game_start=True, game_start_dist=0))[1] for i in range(5)]
        self.assertTrue(any(d.clear_card_backs for d in directives))
        e = self.Action()
        directives = [e.Step(FrameObservation(i / 10, game_over="Win", game_over_dist=0))[1] for i in range(5)]
        self.assertTrue(any(d.clear_card_backs for d in directives))
        _, d = e.Step(FrameObservation(-1))
        self.assertTrue(d.clear_card_backs)
        self.assertEqual(e.round, 0)

    def test_tuning_slow_drag_callback_and_count_guard(self):
        for pre, post, expected in ((8, 8, True), (8, 7, False), (-1, 7, True), (8, -1, True)):
            e = self.Action()
            e.trackers["Tuning"]._preview_valid_after = 0.5
            resolve = Mock(return_value=44)
            e.Step(FrameObservation(2, board_calibrated=True, board_dimmed=True,
                                    tuning_chevron_score=0.9), resolve)
            _, d = e.Step(FrameObservation(2.1, board_calibrated=True), resolve)
            self.assertIsNotNone(e.trackers["Tuning"].pending_confirm)
            _, d = e.Step(FrameObservation(2.36, board_calibrated=True), resolve)
            self.assertIsNotNone(d.eval_dice_change_token)
            events, _ = e.Step(FrameObservation(2.4, board_calibrated=True, has_pre_dice=True,
                dice_visible=True, dice_delta_frac=0.10, dice_delta_mean=8,
                pre_dice_count=pre, post_dice_count=post), resolve)
            self.assertEqual(bool(events), expected)
            if expected:
                resolve.assert_called_once_with(0.5, 2, lookback_s=1.80)
                self.assertEqual(events[0].payload, {"cards": [44], "reason": "tuned"})
            else:
                resolve.assert_not_called()

    def test_observer_latch_modes(self):
        for mode in ("auto", "self", "observer"):
            e = self.Action(mode)
            _, d = self.Feed(e, [0.05, 0.55], observer_bar_detected=True)
            self.assertEqual(e.is_observer, mode != "self")
            self.assertEqual(d.need_observer_dice_ring, mode != "self")
            self.assertEqual(d.need_tuning_ring, mode == "self")
            e.StartNewGame()
            self.assertEqual(e.is_observer, mode == "observer")
        for invalid in (None, "AUTO", "", 1):
            with self.assertRaises(ValueError):
                GameStateMachine(invalid)

    def ObserverRun(self, visible, frac=0.1, mean=8, pre=8, post=8, raw="My"):
        e = self.Action("observer")
        events, _ = self.Feed(e, [0, 0.1, 0.2], turn_raw="My", turn_dist=0, op_played=(278, 0, None))
        self.assertEqual(events, [])
        self.assertIsNotNone(e.trackers["Tuning"].pending_observer)
        e.Step(FrameObservation(0.8, turn_raw=raw))
        events, _ = e.Step(FrameObservation(0.9, turn_raw=raw, dice_visible=visible, has_pre_dice=True,
            dice_delta_frac=frac, dice_delta_mean=mean, pre_dice_count=pre, post_dice_count=post))
        return events

    def test_observer_visible_unchanged_hidden_and_count_policy(self):
        for visible, frac, mean, pre, post, raw, expected in (
            (True, .1, 8, 8, 8, "My", True), (True, 0, 0, 8, 8, "My", False),
            (True, .1, 8, 8, 7, "My", False), (True, .1, 8, -1, 7, "My", True),
            (False, 0, 0, -1, -1, "My", True), (False, 0, 0, -1, -1, "Null", False)):
            with self.subTest(visible=visible, pre=pre, post=post, raw=raw):
                events = self.ObserverRun(visible, frac, mean, pre, post, raw)
                self.assertEqual(bool(events), expected)
                if expected:
                    self.assertEqual(events[0].payload, {"cards": [278], "reason": "tuned"})

    def test_observer_op_played_leading_trailing_and_cooldown_exclusion(self):
        e = self.Action("observer")
        self.Feed(e, [0, .04], turn_raw="Op", turn_dist=100, op_played=(10, 0, None))
        self.assertIsNone(e.trackers["Tuning"].pending_observer)
        e.turn = ETurn.Op
        self.Feed(e, [.08], turn_raw="Op", op_played=(10, 0, None))
        e.SetTurn(ETurn.My)
        self.Feed(e, [.10, .14], turn_raw="My", op_played=(10, 0, None))
        self.assertIsNone(e.trackers["Tuning"].pending_observer)
        e.trackers["Played"].op_played.filter.HoldConfirmed(10)
        self.Feed(e, [.20, .30, .40, .50], turn_raw="My", op_played=(10, 0, None))
        self.assertIsNone(e.trackers["Tuning"].pending_observer)
        self.assertFalse(e.trackers["Tuning"].observer_tune_filter.HasPendingCandidate())

    def test_characters_unsampled_slots_keep_votes(self):
        e = self.Action()
        events = []
        for tick in range(18):
            slot = tick % 6
            emitted, _ = e.Step(FrameObservation(tick * .06, char_ingame=[(slot, slot + 10, 0, None)]))
            events.extend(emitted)
        self.assertEqual(e.trackers["Characters"].characters, list(range(10, 16)))
        self.assertEqual([v.event for v in events], ["MyCharacters", "OpCharacters"])
        self.assertEqual(events[1].payload["cards"], list(range(10, 16)))

    def test_departure_first_frame_and_glide_pruning(self):
        e = self.Action()
        _, d = self.Feed(e, [0, .05, .10], center_count=1, center_slots=[(4, 0, None)], center_snapshot_id=7)
        self.assertEqual(d.active_center_snapshot_id, 7)
        self.assertTrue(d.departure_probes[0].need_glide)
        _, d = e.Step(FrameObservation(.15, departure_probes={7: DepartureProbeObs(.60, .1, .2)}))
        self.assertTrue(d.departure_probes[0].need_glide)
        self.assertEqual(e.trackers["CardFlow"]._active_info.probe_frames, 1)
        _, d = e.Step(FrameObservation(.20, departure_probes={7: DepartureProbeObs(.61, .1, .2)}))
        self.assertFalse(d.departure_probes[0].need_glide)
        self.assertEqual(e.trackers["CardFlow"]._active_info.probe_frames, 2)

    def test_rollback_preserves_select_but_clears_flow_and_tuning(self):
        e = self.Action()
        e.trackers["StartingHand"].select.cards = [1, -1, -1, -1, -1]
        e.substates["NatureAndWisdom"].nature_select.Reset(2, [3, 4])
        e.substates["NatureAndWisdom"].nature_select.cards = [3, 5]
        e.Step(FrameObservation(10))
        e.trackers["CardFlow"].signal_queue.append(object())
        e.trackers["Tuning"].pending_observer = [1, 10, None, True]
        e.Step(FrameObservation(1))
        self.assertEqual(e.trackers["StartingHand"].select.cards[0], 1)
        self.assertEqual(e.substates["NatureAndWisdom"].nature_select.cards, [3, 5])
        self.assertEqual(dict(e.substates["NatureAndWisdom"].nature_select.prev_counts), {3: 1, 4: 1})
        self.assertFalse(e.trackers["CardFlow"].signal_queue)
        self.assertIsNone(e.trackers["Tuning"].pending_observer)

    def test_resize_resets_pending_state(self):
        e = self.Action()
        self.Feed(e, [0, .05, .10], center_count=1, center_slots=[(4, 0, None)], center_snapshot_id=7)
        e.trackers["Tuning"].pending_confirm = (0, 0, -1)
        _, d = e.Step(FrameObservation(.2, resized=True))
        self.assertIsNone(e.trackers["CardFlow"]._active_info)
        self.assertIsNone(e.trackers["Tuning"].pending_confirm)
        self.assertTrue(d.clear_tuning_state)
        self.assertFalse(d.clear_card_backs)

    def Timeline(self, speed=1):
        observations = []
        for i in range(240):
            source_t = i * .05
            obs = FrameObservation(source_t / speed, round_num=3 if source_t < 1 else -1,
                turn_raw="My", turn_dist=0, board_calibrated=True)
            if 2 <= source_t < 3:
                obs.my_played = (10, 0, None)
            if 5 <= source_t < 6:
                obs.board_dimmed, obs.tuning_chevron_score = True, .9
            if 6 <= source_t < 8:
                obs.has_pre_dice, obs.dice_delta_frac, obs.dice_delta_mean = True, .1, 8
                obs.resolved_tuning_preview = 44
            obs.resized = source_t == 9
            observations.append(obs)
        return observations

    def test_fast_chain_tape_resolvers_and_legacy(self):
        observations = self.Timeline(1)[:100]
        observations.extend([
            FrameObservation(5, board_calibrated=True, board_dimmed=True, tuning_chevron_score=.9),
            FrameObservation(5.10, board_calibrated=True),
            FrameObservation(5.24, board_calibrated=True, board_dimmed=True, tuning_chevron_score=.9,
                             resolved_tuning_preview=44, resolved_entry_origin="my",
                             resolved_pending_dice=(.20, 12., 8, 8)),
        ])
        root = Path("agent/temp")
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as directory:
            path = Path(directory) / "fast.jsonl"
            with TapeWriter(path) as writer:
                for obs in observations:
                    writer(obs)
            self.assertEqual(list(read_tape(path)), observations)
            events = replay_tape(path, "self")
            self.assertEqual([e.payload["cards"] for e in events if e.event == "MyDiscard"], [[44]])
            legacy = observations[-1].to_dict()
            del legacy["resolved_pending_dice"]
            path.write_text(json.dumps(legacy), encoding="utf-8")
            self.assertIsNone(next(read_tape(path)).resolved_pending_dice)

    def test_lossless_tape_named_tuning_resize_and_speed_parity(self):
        root = Path("agent/temp")
        root.mkdir(parents=True, exist_ok=True)
        results = []
        for speed in (1, 2):
            e = GameStateMachine(observer_mode="self")
            events = []
            with tempfile.TemporaryDirectory(dir=root) as directory:
                path = Path(directory) / "observations.jsonl"
                observations = self.Timeline(speed)
                observations[0].departure_probes[8] = DepartureProbeObs(.1, .2, .3)
                with TapeWriter(path) as writer:
                    for obs in observations:
                        emitted, _ = e.Step(obs, lambda *args, **kwargs: 44)
                        events.extend(emitted)
                        writer(obs)
                self.assertEqual(list(read_tape(path)), observations)
                self.assertEqual(replay_tape(path, "self"), events)
                self.assertTrue(any(v.event == "MyDiscard" and v.payload["cards"] == [44] for v in events))
                results.append([(v.event, v.payload) for v in events])
        self.assertEqual(results[0], results[1])
        for module in ("cv2", "watcher.cv", "watcher.sensors", "watcher.engine"):
            self.assertNotIn(module, sys.modules)

    def test_departure_probe_deadline_and_idempotent_directive(self):
        e = self.Action()
        e.my_card_back_ready = e.op_card_back_ready = True
        # Confirm 1-card episode then disappear at t=0.15.
        for t in (0.0, 0.04, 0.08):
            e.Step(FrameObservation(t, my_card_back_ready=True, op_card_back_ready=True,
                                    backs_distinguishable=True, center_count=1,
                                    center_slots=[(4, 0.0, None)], center_snapshot_id=7))
        for t in (0.15, 0.25, 0.35, 0.45):
            _, d = e.Step(FrameObservation(t, my_card_back_ready=True, op_card_back_ready=True,
                                           backs_distinguishable=True,
                                           departure_probes={7: DepartureProbeObs(0.1, 0.1, 0.1)}))
        # Calling _Directive again must stay idempotent (no duplicated probes).
        d_again = e._Directive(d)
        self.assertEqual(len(d_again.departure_probes), 1)
        # Past deadline (0.15 + 0.45 = 0.60), late flip at 0.61 MUST NOT extend deadline or emit CreateDeck.
        events, d_late = e.Step(FrameObservation(0.61, my_card_back_ready=True, op_card_back_ready=True,
                                                 backs_distinguishable=True,
                                                 departure_probes={7: DepartureProbeObs(0.95, 0.1, 0.1)}))
        self.assertTrue(any(ev.event == "MyDiscard" for ev in events))
        self.assertFalse(any(ev.event == "MyCreateDeck" for ev in events))
        self.assertEqual(d_late.departure_probes, [])

    def test_history_pending_does_not_arm_commit_and_tuning_carries_entry_t(self):
        e = GameStateMachine(observer_mode="self")
        e.state_name = "StartingHand"
        e.game_started = True
        # Single History hit must sample (history_sampling=True) without arming commit (history_capture_armed=False).
        _, d = e.Step(FrameObservation(0.0, history_detected=True, history_dist=0.0))
        self.assertTrue(d.history_sampling)
        self.assertFalse(d.history_capture_armed)
        # Tuning entry must stamp freeze_dice_entry_t = entry timestamp.
        e2 = self.Action()
        _, d2 = e2.Step(FrameObservation(1.04, board_calibrated=True, board_dimmed=True,
                                         tuning_chevron_score=0.9, tuning_chevron_threshold=0.62))
        self.assertEqual(d2.freeze_dice_baseline_before_s, 0.40)
        self.assertEqual(d2.freeze_dice_entry_t, 1.04)

    def test_observer_tuning_flicker_resets_absence_timer_and_none_snapshot_excluded(self):
        # 1) Single-frame recognition flicker must reset absence timer so dice check waits for real departure.
        e = self.Action(mode="observer")
        for t in (1.00, 1.04, 1.08):
            e.Step(FrameObservation(t, turn_raw="My", op_played=(278, 0.0, None)))
        self.assertIsNotNone(e.trackers["Tuning"].pending_observer)
        # Brief 1-frame miss at 1.10 then card reappears at 1.12 -> must NOT evaluate dice prematurely at 1.36.
        _, d_miss = e.Step(FrameObservation(1.10, turn_raw="My", op_played=(-1, 100.0, None)))
        self.assertIsNone(d_miss.eval_dice_change_token)
        e.Step(FrameObservation(1.12, turn_raw="My", op_played=(278, 0.0, None)))
        self.assertIsNone(e.trackers["Tuning"].pending_observer[2])
        _, d_mid = e.Step(FrameObservation(1.36, turn_raw="My", op_played=(278, 0.0, None)))
        self.assertIsNone(d_mid.eval_dice_change_token)
        # At 1.65 (1.08 + 0.57 >= 0.55) dice check triggers and confirms.
        _, d_req = e.Step(FrameObservation(1.65, turn_raw="My", op_played=(-1, 100.0, None)))
        self.assertIsNotNone(d_req.eval_dice_change_token)
        ev, _ = e.Step(FrameObservation(1.68, turn_raw="My", dice_visible=True, has_pre_dice=True,
                                        dice_delta_frac=0.1, dice_delta_mean=8.0, pre_dice_count=6, post_dice_count=6))
        self.assertTrue(any(item.event == "MyDiscard" and item.payload["cards"] == [278] for item in ev))

        # 2) _best_slots entry with snapshot_id=None must be excluded from directive.center_best_dists.
        e2 = self.Action()
        e2.trackers["CardFlow"]._best_slots[1] = (10.0, None)
        d = e2._Directive(SensorDirective())
        self.assertNotIn(1, d.center_best_dists)

    def test_card_flow_discard_respects_physical_entry_origin_across_turns(self):
        cases = (
            (ETurn.Null, "my", True),
            (ETurn.Op, "my", True),
            (ETurn.My, "op", False),
            (ETurn.Null, "op", False),
            (ETurn.My, "unknown", True),
            (ETurn.Null, "unknown", False),
            (ETurn.My, None, True),
            (ETurn.Null, None, False),
        )
        for turn, origin, expected in cases:
            with self.subTest(turn=turn.name, origin=origin):
                e = self.Action()
                e.turn = turn
                for t in (1.00, 1.04, 1.08):
                    e.Step(FrameObservation(t, my_card_back_ready=True, op_card_back_ready=True,
                                            center_count=1, center_slots=[(443, 8.0, None)], center_snapshot_id=5))
                for t in (1.12, 1.16, 1.24, 1.32):
                    e.Step(FrameObservation(t, my_card_back_ready=True, op_card_back_ready=True,
                                            departure_probes={5: DepartureProbeObs(0.2, 0.2, 0.3)}))
                resolver = (lambda onset_t, snap_id, _o=origin: _o) if origin is not None else None
                ev, _ = e.Step(FrameObservation(1.60, my_card_back_ready=True, op_card_back_ready=True,
                                                departure_probes={5: DepartureProbeObs(0.2, 0.2, 0.3)}),
                               resolve_entry=resolver)
                discards = [x for x in ev if x.event == "MyDiscard"]
                self.assertEqual(len(discards), int(expected))
                if expected:
                    self.assertEqual(discards[0].payload["cards"], [443])
                    self.assertEqual(discards[0].payload["reason"], "effect")

    def test_tuning_fast_chain_redim_settles_previous_tune_before_starting_next(self):
        e = self.Action()
        # Tune #1: enter dim at 1.00, exit dim at 1.10 -> pending_confirm waits until 1.35.
        e.Step(FrameObservation(1.00, board_calibrated=True, board_dimmed=True,
                                tuning_chevron_score=0.9, tuning_chevron_threshold=0.62))
        e.Step(FrameObservation(1.10, board_calibrated=True, board_dimmed=False))
        self.assertIsNotNone(e.trackers["Tuning"].pending_confirm)
        # Re-dim early at 1.24 (< 1.35) for Tune #2 -> settles Tune #1 synchronously and starts Tune #2.
        seen_valid_after = []
        def preview(valid_after, enter_t, lookback_s=1.80):
            seen_valid_after.append((valid_after, enter_t))
            return 44 if enter_t == 1.00 else 156
        ev1, d1 = e.Step(
            FrameObservation(1.24, board_calibrated=True, board_dimmed=True,
                             tuning_chevron_score=0.9, tuning_chevron_threshold=0.62),
            resolve_preview=preview,
            resolve_pending_dice=lambda after_t: (0.20, 12.0, 8, 8) if after_t == 1.10 else None,
        )
        self.assertEqual([(x.event, x.payload["cards"]) for x in ev1], [("MyDiscard", [44])])
        self.assertEqual(d1.invalidate_preview_before_t, 1.10)
        self.assertTrue(e.trackers["Tuning"].in_tuning)
        self.assertEqual(e.trackers["Tuning"]._entry_valid_after, 1.10)
        # Tune #2 exits at 1.34 and confirms normally at 1.62.
        e.Step(FrameObservation(1.34, board_calibrated=True, board_dimmed=False))
        e.Step(FrameObservation(1.60, board_calibrated=True, board_dimmed=False))
        ev2, _ = e.Step(
            FrameObservation(1.62, board_calibrated=True, board_dimmed=False, has_pre_dice=True,
                             dice_delta_frac=0.18, dice_delta_mean=10.0, pre_dice_count=8, post_dice_count=8),
            resolve_preview=preview,
        )
        self.assertEqual([(x.event, x.payload["cards"]) for x in ev2], [("MyDiscard", [156])])
        self.assertEqual(seen_valid_after[1][0], 1.10)

        # Canceled tune #1 (dice unchanged) re-dimmed early must NOT emit.
        e2 = self.Action()
        e2.Step(FrameObservation(2.00, board_calibrated=True, board_dimmed=True,
                                 tuning_chevron_score=0.9, tuning_chevron_threshold=0.62))
        e2.Step(FrameObservation(2.10, board_calibrated=True, board_dimmed=False))
        ev_cancel, _ = e2.Step(
            FrameObservation(2.22, board_calibrated=True, board_dimmed=True,
                             tuning_chevron_score=0.9, tuning_chevron_threshold=0.62),
            resolve_preview=lambda *a, **kw: 44,
            resolve_pending_dice=lambda after_t: (0.01, 1.0, 8, 8),
        )
        self.assertEqual(ev_cancel, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
