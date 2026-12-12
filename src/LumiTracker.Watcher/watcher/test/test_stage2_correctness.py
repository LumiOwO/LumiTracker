"""Regression coverage for Stage 2 task ordering, votes, and resize handling."""

import os
import sys
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)

import cv2
import numpy as np
from watcher.engine.clock import VirtualClock
from watcher.engine.context import RuntimeContext
from watcher.engine.frame_manager import FrameManager
from watcher.enums import EGameEvent, ERegionType, ERatioType, ETurn
from watcher.logic import StepContext, FrameObservation, SensorDirective
from sensor_test_support import flush_events
from watcher.logic.trackers.card_flow import CardFlowLogic
from pipeline.test_pipeline import fake_database


class Stage2CorrectnessTests(unittest.TestCase):
    def MakeManager(self, client_type="YuanShen"):
        clock = VirtualClock()
        ctx = RuntimeContext(clock=clock, db=fake_database(), event_sink=lambda *args: None)
        return FrameManager(client_type=client_type, ctx=ctx)

    def MakeFlow(self):
        manager = self.MakeManager()
        task = CardFlowLogic(manager.logic, need_dump=False)
        task.filter = Mock(window_time=1.0, min_frames=3, max_dt=0.10)
        task.filter.Filter.return_value = 0
        task.filter.PrevSignalHasLeft.return_value = False
        task.filter.HasPendingCandidate.return_value = False
        return manager, task

    def Detect(self, manager, task, when, detections):
        manager.ctx.clock.AdvanceTo(when)
        engine = manager.logic
        if when < engine.clock.t:
            task.Reset()
        obs = FrameObservation(when, center_count=len(detections),
                               center_slots=[(card, dist, None) for card, dist in detections])
        engine.clock.Update(obs)
        task.Observe(obs)


    def TestActionPhaseKeepsMissingCardBackThroughRoundOne(self):
        manager = self.MakeManager()
        manager.logic.state_name = "ActionPhase"
        for round_number in (0, 1, 2):
            manager.logic.round = round_number
            for my_missing, op_missing in ((True, True), (True, False), (False, True), (False, False)):
                manager.logic.my_card_back_ready = not my_missing
                manager.logic.op_card_back_ready = not op_missing
                directive = manager.logic.CurrentDirective()
                self.assertEqual(directive.need_card_back, my_missing or op_missing)
                self.assertEqual(manager.sensors._sensors.count(manager.sensors.card_back), 1)
            self.assertFalse(manager.logic.CurrentDirective().need_card_back)


    def TestMissingCardBackWarnsOnceOnlyAfterRoundOne(self):
        manager = self.MakeManager()
        task = manager.sensors.deck
        flow = manager.logic.trackers["CardFlow"]
        with patch.object(manager.logic, "LogError") as error:
            for round_number in (0, 1):
                manager.logic.round = round_number
                self.assertFalse(task._IsCardBackValid(False))
                self.assertFalse(task._IsCardBackValid(True))
                flow.Observe(FrameObservation(0))
            error.assert_not_called()
            self.assertFalse(flow.invalid_card_back_notified)
            manager.logic.round = 2
            for _ in range(2):
                self.assertFalse(task._IsCardBackValid(False))
                self.assertFalse(task._IsCardBackValid(True))
                flow.Observe(FrameObservation(0))
            error.assert_called_once()
        task.scale = 1.0
        manager.sensors.card_backs.my_card_back = np.ones((3, 3), np.uint8)
        self.assertTrue(task._IsCardBackValid(False))


    def TestCharacterCompletionOrdersEmitExactlyOnce(self):
        for first_side in ("my", "op", "both"):
            with self.subTest(first_side=first_side):
                manager = self.MakeManager()
                engine = manager.logic
                first_indices = range(3) if first_side == "my" else range(3, 6)
                if first_side == "both":
                    first_indices = range(6)
                for index in first_indices:
                    engine.trackers["Characters"].characters[index] = index
                with patch.object(manager.ctx, "EmitEvent") as emit, \
                        patch("watcher.engine.frame_manager.CharacterName", side_effect=lambda card, db: str(card)):
                    engine.trackers["Characters"].Step(StepContext(engine, FrameObservation(0), ETurn.Null, SensorDirective()))
                    flush_events(manager)
                    if first_side == "op":
                        self.assertEqual(manager.logic.op_characters, [3, 4, 5])
                        emit.assert_not_called()
                    engine.trackers["Characters"].characters = list(range(6))
                    engine.trackers["Characters"].Step(StepContext(engine, FrameObservation(0), ETurn.Null, SensorDirective()))
                    engine.trackers["Characters"].Step(StepContext(engine, FrameObservation(0), ETurn.Null, SensorDirective()))
                    flush_events(manager)
                    self.assertEqual([call.args[0] for call in emit.call_args_list],
                                     [EGameEvent.MyCharacters, EGameEvent.OpCharacters])
                    self.assertEqual(emit.call_args_list[0].kwargs["cards"], [0, 1, 2])
                    self.assertEqual(emit.call_args_list[1].kwargs["cards"], list(range(6)))
                    self.assertEqual(emit.call_args_list[1].kwargs["names"], ["3", "4", "5"])
                engine.StartNewGame()
                self.assertFalse(engine.trackers["Characters"].my_characters_emitted)
                self.assertFalse(engine.trackers["Characters"].op_characters_emitted)
                self.assertEqual(engine.trackers["Characters"].characters, [-1] * 6)


    def TestCardFlowUsesQualityVotesAndRejectsWeakSingleFrame(self):
        manager, task = self.MakeFlow()
        self.Detect(manager, task, 0.0, [(1, 25)])
        self.assertEqual(task.GetRecordedCards(1), ([-1], False))
        self.Detect(manager, task, 0.1, [(1, 25)])
        self.assertEqual(task.GetRecordedCards(1), ([1], True))
        self.Detect(manager, task, 0.2, [(2, 0)])
        self.assertEqual(task.GetRecordedCards(1), ([2], True))
        self.assertEqual(list(task.card_recorder[1][0]),
                         [(0.0, 1, 1.0, 25), (0.1, 1, 1.0, 25), (0.2, 2, 3.0, 0)])

    def TestCardFlowPassesMedianRecognizedDistance(self):
        manager, task = self.MakeFlow()
        self.Detect(manager, task, 0.0, [(1, 10), (-1, 100), (2, 22)])
        task.filter.Filter.assert_called_with(3, dist=16.0)
        self.Detect(manager, task, 0.1, [(-1, 100)])
        task.filter.Filter.assert_called_with(0, dist=manager.ctx.cfg.threshold)
        self.Detect(manager, task, 0.2, [])
        task.filter.Filter.assert_called_with(0, dist=manager.ctx.cfg.threshold)
        self.assertNotIn(0, task.card_recorder)

    def TestGeometryFinishesBriefTwentyHzCountWithoutFabricatedVotes(self):
        manager, task = self.MakeFlow()
        task.Reset()
        task.filter.confirm_time = 0.45
        self.Detect(manager, task, 0.0, [])
        for tick in range(1, 7):
            self.Detect(manager, task, tick / 20, [(2, 10)])
        self.assertEqual(task.signaled_num_cards, 0)
        votes = list(task.card_recorder[1][0])
        self.Detect(manager, task, 0.35, [(-1, 100)])
        self.assertEqual(task.signaled_num_cards, 1)
        self.assertEqual(task._active_info.t_begin, 0.35)
        self.assertEqual(list(task.card_recorder[1][0]), votes)
        self.assertEqual(len(votes), 6)
        self.assertEqual(votes[-1][0], 0.30)
        for tick in range(8, 13):
            self.Detect(manager, task, tick / 20, [(-1, 100)])
        self.assertEqual(task.signaled_num_cards, 0)
        self.assertEqual(len(task.signal_queue), 1)
        self.assertEqual(task.signal_queue[0].cards, [2])

    def TestGeometryCannotConfirmSingleFrameStaleOrDifferentCount(self):
        for condition in ("single", "stale", "different", "empty", "expired", "no_pending", "active"):
            with self.subTest(condition=condition):
                manager, task = self.MakeFlow()
                task.filter.HasPendingCandidate.return_value = True
                ticks = (0.0,) if condition == "single" else (0.0, 0.05, 0.1)
                for when in ticks:
                    self.Detect(manager, task, when, [(2, 10)])
                if condition == "no_pending":
                    task.filter.HasPendingCandidate.return_value = False
                if condition == "active":
                    task.signaled_num_cards = 1
                when = (1.2 if condition == "expired" else 0.25 if condition == "stale"
                        else 0.05 if condition == "single" else 0.15)
                detections = [] if condition == "empty" else [(-1, 100)] * (2 if condition == "different" else 1)
                real_votes = list(task.card_recorder[1][0])
                self.Detect(manager, task, when, detections)
                task.filter.Filter.assert_called_with(0, dist=manager.ctx.cfg.threshold)
                if condition != "expired":
                    self.assertEqual(list(task.card_recorder[1][0]), real_votes)

    def TestGeometryContinuityExpiresWithoutRefreshingIdentityTime(self):
        manager, task = self.MakeFlow()
        task.filter.HasPendingCandidate.return_value = True
        for when in (0.0, 0.05, 0.1):
            self.Detect(manager, task, when, [(2, 10)])
        votes = list(task.card_recorder[1][0])
        for when in (0.15, 0.20):
            self.Detect(manager, task, when, [(-1, 100)])
            task.filter.Filter.assert_called_with(1, dist=manager.ctx.cfg.threshold)
            self.assertEqual(list(task.card_recorder[1][0]), votes)
        self.Detect(manager, task, 0.25, [(-1, 100)])
        task.filter.Filter.assert_called_with(0, dist=manager.ctx.cfg.threshold)
        self.assertEqual(list(task.card_recorder[1][0]), votes)

    def TestGeometryRequiresRecentRealVotesForEveryWinningSlot(self):
        manager, task = self.MakeFlow()
        task.filter.HasPendingCandidate.return_value = True
        for when in (0.0, 0.05):
            self.Detect(manager, task, when, [(2, 10), (-1, 100)])
        self.Detect(manager, task, 0.1, [(2, 10), (3, 10)])
        self.Detect(manager, task, 0.15, [(-1, 100), (-1, 100)])
        task.filter.Filter.assert_called_with(0, dist=manager.ctx.cfg.threshold)

    def TestUnconfirmedVotesExpireEvenWithContinuingPulses(self):
        manager, task = self.MakeFlow()
        for when in (0.0, 0.4, 0.8, 1.2):
            self.Detect(manager, task, when, [(1, 25)])
        votes = task.card_recorder[1][0]
        self.assertEqual([vote[0] for vote in votes], [0.4, 0.8, 1.2])
        self.Detect(manager, task, 2.3, [])
        self.assertEqual(task.card_recorder, {})
        self.Detect(manager, task, 2.4, [(2, 0)])
        self.assertEqual(task.GetRecordedCards(1), ([2], True))

    def TestConfirmedEpisodeRetainsVotesUntilFlush(self):
        manager, task = self.MakeFlow()
        self.Detect(manager, task, 0.0, [(2, 0)])
        task.signaled_num_cards = 1
        task.signaled_timestamp = 0.0
        task._active_info = CardFlowLogic.SignalInfo(1, 0.0, 0.0, [2], True)
        self.Detect(manager, task, 5.0, [])
        self.assertEqual(task.GetRecordedCards(1), ([2], True))
        task.filter.PrevSignalHasLeft.return_value = True
        self.Detect(manager, task, 5.1, [])
        self.assertEqual(task.signaled_num_cards, 0)
        self.assertEqual(task.card_recorder, {})
        self.assertEqual(len(task.signal_queue), 1)
        info = task.signal_queue[0]
        self.assertEqual((info.cards, info.valid, info.t_begin, info.t_end), ([2], True, 0.0, 5.1))

    def TestBackwardClockClearsFutureVotesAndPendingEpisodes(self):
        manager, task = self.MakeFlow()
        self.Detect(manager, task, 10.0, [(2, 0)])
        task.signaled_num_cards = 1
        task.signaled_timestamp = 10.0
        task.signal_queue.append(CardFlowLogic.SignalInfo(1, 9.0, 10.0, [2], True))
        task.my_deck_queue.append(10.0)
        task.op_deck_queue.append(10.0)
        self.Detect(manager, task, 0.0, [(1, 0)])
        self.assertEqual(task.GetRecordedCards(1), ([1], True))
        self.assertEqual(task.signaled_num_cards, 0)
        self.assertFalse(task.signal_queue)
        self.assertFalse(task.my_deck_queue)
        self.assertFalse(task.op_deck_queue)
        self.assertEqual(task.filter._prev_t, 0.0)

    def TestNatureAndWisdomConsumptionClearsEpisodeVotes(self):
        manager = self.MakeManager()
        state = manager.logic
        state.EnterSubstate("NatureAndWisdom")
        state.substates["NatureAndWisdom"].stage, state.substates["NatureAndWisdom"].drawn_card = "Count", 2
        task = state.substates["NatureAndWisdom"].nature_count
        task.signaled_num_cards = 1
        task.card_recorder = {1: [deque([(0.0, 2, 3.0, 0)])]}
        with patch.object(task, "Observe"), patch.object(state.substates["NatureAndWisdom"].nature_select, "Reset") as select:
            state.substates["NatureAndWisdom"].Step(StepContext(state, FrameObservation(0), ETurn.Null, SensorDirective()))
        select.assert_called_once_with(1, [2])
        self.assertEqual(state.substates["NatureAndWisdom"].stage, "Select")
        self.assertEqual(task.card_recorder, {})
        self.assertEqual(task.signaled_num_cards, 0)


    def TestWemeetResizesCardBacksOncePerEffectiveSize(self):
        manager = self.MakeManager("WeMeet")
        manager.sensors.card_backs.my_card_back = np.arange(120, dtype=np.uint8).reshape(12, 10)
        manager.sensors.card_backs.op_card_back = manager.sensors.card_backs.my_card_back.copy()
        manager.sensors.Sense = lambda frame, t, now, directive: FrameObservation(t)
        manager.cropper.FindContentBox = lambda frame: setattr(manager.cropper, "content_box", (40, 20, 680, 380))
        frame = np.zeros((420, 760, 4), np.uint8)
        with patch.object(manager, "_ResizeCardBacks", wraps=manager._ResizeCardBacks) as resize_backs, \
                patch.object(manager.sensors, "OnResize", wraps=manager.sensors.OnResize) as resize_tasks, \
                patch("watcher.sensors.card_back_store.cv2.resize", wraps=cv2.resize) as resize_image:
            manager.Resize(720, 400)
            resize_backs.assert_not_called()
            manager.OnFrameArrived(frame)
            resize_backs.assert_called_once_with(640, 360, ERatioType.E16_9)
            resize_tasks.assert_called_with(640, 360, ERatioType.E16_9)
            self.assertEqual(resize_image.call_count, 2)
            manager.Resize(760, 420)
            manager.OnFrameArrived(frame)
            self.assertEqual(resize_backs.call_count, 1)
            self.assertEqual(resize_image.call_count, 2)
            manager.cropper.FindContentBox = lambda buffer: setattr(manager.cropper, "content_box", (20, 10, 740, 415))
            manager.Resize(760, 420)
            manager.OnFrameArrived(frame)
            resize_backs.assert_called_with(720, 405, ERatioType.E16_9)
            self.assertEqual(resize_image.call_count, 4)
        box = manager.ctx.regions[ERatioType.E16_9][ERegionType.CardBack]
        self.assertEqual(manager.sensors.card_backs.my_card_back.shape, (round(405 * box[3]), round(720 * box[2])))


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
