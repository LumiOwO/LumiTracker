"""Dirty-region, turn-buffer, and in-game character behavior regressions."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)

import numpy as np
import cv2
from watcher.engine.clock import VirtualClock
from watcher.engine.context import RuntimeContext
from watcher.sensors.dirty_gate import DirtyGate
from watcher.engine.frame_manager import FrameManager
from watcher.enums import ERegionType, ETurn
from watcher.cv.feature import CropBox
from watcher.logic import FrameObservation, SensorDirective
from sensor_test_support import played_tick, characters_tick
from pipeline.test_pipeline import fake_database


class DirtyGateTests(unittest.TestCase):
    def TestSubtleDeckAnimationCannotHideInsideCompactRegionMean(self):
        gate = DirtyGate(VirtualClock())
        task = Mock()
        box = CropBox(0, 0, 160, 100)
        task.DirtyRegions.return_value = [("deck", box)]
        frame = np.zeros((100, 160, 4), np.uint8)
        gate.Observe(task, "deck", box, frame, True)
        frame[0, 0, :3] = 9
        gate.Prepare(frame, [(task, name, box) for name, box in task.DirtyRegions()])
        self.assertLess(gate._mads[(task, "deck")], 2.5)
        self.assertFalse(gate.CanSkip(task, "deck", box, frame, True))

    def TestLocalizedChangeCannotHideInsideWideRegionMean(self):
        gate = DirtyGate(VirtualClock())
        task = Mock()
        box = CropBox(0, 0, 320, 40)
        task.DirtyRegions.return_value = [("center", box)]
        frame = np.zeros((40, 320, 4), np.uint8)
        gate.Observe(task, "center", box, frame, True)
        frame[0, 0, :3] = 18
        gate.Prepare(frame, [(task, name, box) for name, box in task.DirtyRegions()])
        self.assertLess(gate._mads[(task, "center")], 2.5)
        self.assertFalse(gate.CanSkip(task, "center", box, frame, True))

    def TestPackedSamplingHandlesPaddedRowsAndRefresh(self):
        clock = VirtualClock()
        gate = DirtyGate(clock)
        frame = np.zeros((80, 140, 4), np.uint8)[:, :120]
        self.assertFalse(frame.flags.c_contiguous)
        tasks = []
        for box in (CropBox(0, 0, 120, 10), CropBox(10, 20, 40, 60)):
            task = Mock()
            task.DirtyRegions.return_value = [("main", box)]
            tasks.append(task)
            gate.Observe(task, "main", box, frame, True)
        gate.Prepare(frame, [(task, name, box) for task in tasks for name, box in task.DirtyRegions()])
        self.assertEqual([len(gate.samples[(task, "main")]) for task in tasks], [128, 64])
        for task in tasks:
            box = task.DirtyRegions()[0][1]
            self.assertTrue(gate.CanSkip(task, "main", box, frame, True))
        clock.AdvanceTo(0.25)
        self.assertFalse(gate.CanSkip(tasks[0], "main", tasks[0].DirtyRegions()[0][1], frame, True))

    def TestPositivePendingCooldownAndEpochAlwaysRequireFreshPixels(self):
        gate = DirtyGate(VirtualClock())
        owner, box = object(), CropBox(0, 0, 32, 32)
        frame = np.zeros((32, 32, 4), np.uint8)
        gate.Observe(owner, "main", box, frame, True, dependencies="turn-a")
        self.assertFalse(gate.CanSkip(owner, "main", box, frame, False, "turn-a"))
        self.assertFalse(gate.CanSkip(owner, "main", box, frame, True, "turn-b"))
        gate.Observe(owner, "main", box, frame, False)
        frame[15, 15, :3] = 255
        self.assertFalse(gate.CanSkip(owner, "main", box, frame, True))
        gate.Observe(owner, "main", box, frame, True)
        gate.Invalidate(owner)
        self.assertFalse(gate.CanSkip(owner, "main", box, frame, True))


class CvTaskTests(unittest.TestCase):
    def MakeManager(self, gating=True):
        self.events = []
        clock = VirtualClock()
        ctx = RuntimeContext(clock=clock, db=fake_database(),
                             event_sink=lambda level, payload: self.events.append((clock.PerfCounter(), payload)))
        ctx.cfg.dirty_roi_gating = gating
        manager = FrameManager(ctx=ctx)
        manager.Resize(640, 360)
        # Ownership fixtures use long candidates independently of production profiles.
        for task in (manager.logic.trackers["Played"].my_played, manager.logic.trackers["Played"].op_played):
            task.filter.confirm_time = 0.40
            task.filter.leave_time = 0.25
            task.filter.window_time = 1.0
        manager.logic.game_started = True
        self.frame = np.zeros((360, 640, 4), np.uint8)
        return manager

    def PlayTick(self, manager, task, when, card, raw_turn=ETurn.Null):
        manager.ctx.clock.AdvanceTo(when)
        sensor = manager.sensors.my_played if task.expected_turn == ETurn.My else manager.sensors.op_played
        sensor.card_handler.quality = 1.0
        with patch.object(sensor.card_handler, "Update", return_value=(card, 10, [])), \
                patch("watcher.engine.frame_manager.CardName", side_effect=lambda card_id, db: str(card_id)):
            played_tick(manager, task, self.frame, raw_turn)


    def Plays(self):
        return [payload for _, payload in self.events if payload.get("type") in ("MyPlayed", "OpPlayed")]

    def TestLeadingConfirmedPlayWaitsForTurnAndEmitsOnce(self):
        manager = self.MakeManager()
        manager.SetTurn(ETurn.Op)
        task = manager.logic.trackers["Played"].my_played
        for tick in range(21):
            self.PlayTick(manager, task, tick / 50, 3, ETurn.My)
        self.assertEqual(self.Plays(), [])
        self.assertEqual(task.pending_card, 3)
        manager.ctx.clock.AdvanceTo(0.45)
        manager.SetTurn(ETurn.My)
        for tick in range(23, 35):
            self.PlayTick(manager, task, tick / 50, 3, ETurn.My)
        self.assertEqual([event["card_id"] for event in self.Plays()], [3])

    def TestLeadingBufferExpiresAndNeverCrossesSides(self):
        manager = self.MakeManager()
        manager.SetTurn(ETurn.Op)
        my_task, op_task = manager.logic.trackers["Played"].my_played, manager.logic.trackers["Played"].op_played
        for tick in range(21):
            self.PlayTick(manager, my_task, tick / 50, 3, ETurn.My)
        self.PlayTick(manager, my_task, 1.1, -1)
        self.assertEqual(my_task.pending_card, -1)
        self.assertEqual(op_task.pending_card, -1)
        manager.SetTurn(ETurn.My)
        self.PlayTick(manager, my_task, 1.12, -1)
        self.assertEqual(self.Plays(), [])

    def TestLeadingBufferGapWithinTtlDoesNotEmitTheSamePlayTwice(self):
        manager = self.MakeManager()
        manager.SetTurn(ETurn.Op)
        task = manager.logic.trackers["Played"].my_played
        for tick in range(21):
            self.PlayTick(manager, task, tick / 50, 3, ETurn.My)
        for tick in range(21, 36):
            self.PlayTick(manager, task, tick / 50, 3, ETurn.Null)
        self.assertEqual(task.pending_card, 3)
        self.assertTrue(task.filter.PrevSignalHasLeft())
        manager.ctx.clock.AdvanceTo(0.72)
        manager.SetTurn(ETurn.My)
        for tick in range(36, 60):
            self.PlayTick(manager, task, tick / 50, 3, ETurn.My)
        self.assertEqual([event["card_id"] for event in self.Plays()], [3])

    def TestLeadingFlushRetainsDistinctCandidateEvidence(self):
        manager = self.MakeManager()
        manager.SetTurn(ETurn.Op)
        task = manager.logic.trackers["Played"].my_played
        for tick in range(21):
            self.PlayTick(manager, task, tick / 50, 3, ETurn.My)
        for tick in range(21, 36):
            self.PlayTick(manager, task, tick / 50, -1, ETurn.Null)
        for tick in range(36, 46):
            self.PlayTick(manager, task, tick / 50, 4, ETurn.My)
        self.assertEqual(task.pending_card, 3)
        self.assertTrue(task.filter.HasPendingCandidate())
        manager.ctx.clock.AdvanceTo(0.92)
        manager.SetTurn(ETurn.My)
        for tick in range(46, 56):
            self.PlayTick(manager, task, tick / 50, 4, ETurn.My)
        self.assertEqual([event["card_id"] for event in self.Plays()], [3, 4])
        self.assertAlmostEqual(self.events[-1][0], 1.10)

    def TestTrailingGraceFinishesOnlyTheExistingCandidate(self):
        for replacement in (3, 4):
            with self.subTest(replacement=replacement):
                manager = self.MakeManager()
                manager.SetTurn(ETurn.My)
                task = manager.logic.trackers["Played"].my_played
                for tick in range(13):
                    self.PlayTick(manager, task, tick / 50, 3, ETurn.My)
                manager.ctx.clock.AdvanceTo(0.26)
                manager.SetTurn(ETurn.Op)
                for tick in range(13, 40):
                    self.PlayTick(manager, task, tick / 50, replacement, ETurn.Op)
                expected = [3] if replacement == 3 else []
                self.assertEqual([event["card_id"] for event in self.Plays()], expected)

    def TestLeadingOnlyCandidateCannotBecomeATrailingPlay(self):
        manager = self.MakeManager(gating=False)
        manager.SetTurn(ETurn.My)
        manager.ctx.clock.AdvanceTo(10.0)
        manager.SetTurn(ETurn.Op)
        task = manager.logic.trackers["Played"].my_played
        for tick in range(16):
            self.PlayTick(manager, task, 10.0 + tick / 50, 3, ETurn.My)
        for tick in range(16, 21):
            self.PlayTick(manager, task, 10.0 + tick / 50, 3, ETurn.Op)
        self.assertEqual(self.Plays(), [])
        manager.ctx.clock.AdvanceTo(10.42)
        manager.SetTurn(ETurn.My)
        for tick in range(21, 31):
            self.PlayTick(manager, task, 10.0 + tick / 50, 3, ETurn.My)
        self.assertEqual([event["card_id"] for event in self.Plays()], [3])

    def TestOwnedTrailingCandidateCompletesAcrossRawTurnBounce(self):
        manager = self.MakeManager(gating=False)
        manager.SetTurn(ETurn.My)
        task = manager.logic.trackers["Played"].my_played
        for tick in range(13):
            self.PlayTick(manager, task, tick / 50, 3, ETurn.My)
        manager.ctx.clock.AdvanceTo(0.26)
        manager.SetTurn(ETurn.Op)
        self.PlayTick(manager, task, 0.26, 3, ETurn.Op)
        for tick in range(14, 21):
            self.PlayTick(manager, task, tick / 50, 3, ETurn.My)
        self.assertEqual([event["card_id"] for event in self.Plays()], [3])
        self.assertEqual(task.pending_card, -1)
        self.PlayTick(manager, task, 1.10, -1, ETurn.Op)
        self.assertEqual([event["card_id"] for event in self.Plays()], [3])

    def TestNewLeadingCardDoesNotInheritTrailingOwnership(self):
        manager = self.MakeManager(gating=False)
        manager.SetTurn(ETurn.My)
        task = manager.logic.trackers["Played"].my_played
        for tick in range(13):
            self.PlayTick(manager, task, tick / 50, 3, ETurn.My)
        manager.ctx.clock.AdvanceTo(0.26)
        manager.SetTurn(ETurn.Op)
        for tick in range(13, 34):
            self.PlayTick(manager, task, tick / 50, 4, ETurn.My)
        self.assertEqual(self.Plays(), [])
        self.assertEqual(task.pending_card, 4)
        manager.ctx.clock.AdvanceTo(0.70)
        manager.SetTurn(ETurn.My)
        self.PlayTick(manager, task, 0.70, 4, ETurn.My)
        self.assertEqual([event["card_id"] for event in self.Plays()], [4])

    def TestIneligibleSideDoesNotRunRecognitionOrStartCandidate(self):
        manager = self.MakeManager()
        manager.SetTurn(ETurn.Op)
        task = manager.logic.trackers["Played"].my_played
        sensor = manager.sensors.my_played if task.expected_turn == ETurn.My else manager.sensors.op_played
        sensor.SetFrameBuffer(self.frame)
        with patch.object(sensor.card_handler, "Update") as update:
            played_tick(manager, task, self.frame)
        update.assert_not_called()
        self.assertFalse(task.filter.HasPendingCandidate())

    def TestIneligibleExpirationDiscardsLeadingConfirmation(self):
        for gating in (False, True):
            with self.subTest(gating=gating):
                manager = self.MakeManager(gating)
                manager.SetTurn(ETurn.Op)
                task = manager.logic.trackers["Played"].my_played
                for tick in range(40):
                    card = 1 + tick % 2 if tick < 20 else 3
                    self.PlayTick(manager, task, tick / 50, card, ETurn.My)
                self.assertEqual(self.Plays(), [])
                self.assertEqual(task.pending_card, -1)
                self.assertAlmostEqual(task.filter._records[3].weighted_time, 0.40)

                self.PlayTick(manager, task, 1.04, -1, ETurn.Op)
                self.assertIsNone(task.Mode(ETurn.Op))
                self.assertEqual(task.filter.value, 3)
                self.assertFalse(task.filter.HasPendingCandidate())
                self.assertEqual(self.Plays(), [])
                self.assertEqual(task.card_id_signal, -1)
                self.assertEqual(task.pending_card, -1)
                self.assertIsNone(task.pending_t)

    def TestNoisyFramePreservesDominantTrailingCandidate(self):
        for own_turn, other_turn, name in ((ETurn.My, ETurn.Op, "MyPlayed"),
                                           (ETurn.Op, ETurn.My, "OpPlayed")):
            with self.subTest(side=name):
                manager = self.MakeManager()
                manager.SetTurn(own_turn)
                task = getattr(manager.logic.trackers["Played"], "my_played" if name == "MyPlayed" else "op_played")
                for tick in range(17):
                    self.PlayTick(manager, task, tick / 50, 3, own_turn)
                self.PlayTick(manager, task, 0.34, 4, own_turn)
                self.assertEqual(self.Plays(), [])
                manager.ctx.clock.AdvanceTo(0.36)
                manager.SetTurn(other_turn)
                self.assertEqual(task.TrailingCandidate(), 3)
                for tick in range(18, 24):
                    self.PlayTick(manager, task, tick / 50, 3, other_turn)
                self.assertEqual([(event["type"], event["card_id"]) for event in self.Plays()], [(name, 3)])
                self.assertEqual(task.pending_card, -1)
                self.assertEqual(task.filter.DominantCandidate(), -1)
                self.assertEqual(task.epochs, {})

    def TestPositiveCardAlwaysReevaluatesLocalPatchOutsideSampleGrid(self):
        manager = self.MakeManager()
        manager.SetTurn(ETurn.My)
        task = manager.logic.trackers["Played"].my_played
        sensor = manager.sensors.my_played if task.expected_turn == ETurn.My else manager.sensors.op_played
        sensor.SetFrameBuffer(self.frame)
        sensor.card_handler.quality = 1.0
        with patch.object(sensor.card_handler, "Update", return_value=(3, 10, [])) as update, \
                patch("watcher.engine.frame_manager.CardName", return_value="card"):
            for tick in range(30):
                manager.ctx.clock.AdvanceTo(tick / 50)
                self.frame[150, 80, 0] = tick
                played_tick(manager, task, self.frame)
        self.assertEqual(update.call_count, 30)

    def TestNegativeGatingOnOffPreservesConfirmationTimeline(self):
        timelines, evaluations = [], []
        for gating in (False, True):
            manager = self.MakeManager(gating)
            manager.SetTurn(ETurn.My)
            task = manager.logic.trackers["Played"].my_played
            sensor = manager.sensors.my_played
            sensor.card_handler.quality = 1.0
            def detect(*args):
                return (3, 10, []) if self.frame[0, 0, 0] else (-1, 100, [])
            with patch.object(sensor.card_handler, "Update", side_effect=detect) as update, \
                    patch("watcher.engine.frame_manager.CardName", return_value="card"):
                for tick in range(60):
                    manager.ctx.clock.AdvanceTo(tick / 50)
                    self.frame[:] = 255 if tick >= 20 else 0
                    sensor = manager.sensors.my_played if task.expected_turn == ETurn.My else manager.sensors.op_played
                    sensor.SetFrameBuffer(self.frame)
                    manager.sensors.dirty_gate.Prepare(self.frame, [(sensor, "main", sensor.card_handler.crop_box)])
                    played_tick(manager, task, self.frame)
            timelines.append([(time, payload) for time, payload in self.events if payload.get("type") == "MyPlayed"])
            evaluations.append(update.call_count)
        self.assertEqual(timelines[0], timelines[1])
        self.assertLess(evaluations[1], evaluations[0])

    def TestFallbackSlicesOneSlotPerTickAndStopsWhenKnown(self):
        manager = self.MakeManager()
        manager.ctx.db.recognizer = None
        task = manager.sensors.characters
        task.SetRegionType(ERegionType.CharInGame)
        task.SetFrameBuffer(self.frame)
        calls = []
        def recognize(handlers, frame, db, observed_costs=None):
            calls.append([handler.crop_box.top for handler in handlers])
            results = []
            for index, handler in enumerate(handlers):
                handler.quality = 1.0
                owner = next(child.index for child in task.slots if handler in child.fallback_handlers)
                results.append((owner, 10 if index % 2 else 20, []))
            return results
        with patch("watcher.sensors.cards.CharacterCardHandler.UpdateBatch", side_effect=recognize), \
                patch("watcher.engine.frame_manager.CharacterName", side_effect=lambda card, db: str(card)):
            for tick in range(61):
                manager.ctx.clock.AdvanceTo(tick / 50)
                characters_tick(manager, task, task.frame_buffer)
        self.assertEqual(len(calls), 18)
        self.assertTrue(all(len(boxes) == 2 for boxes in calls))
        self.assertNotEqual(calls[0][0], calls[0][1])
        self.assertEqual(manager.logic.trackers["Characters"].characters, list(range(6)))
        emitted = [payload for _, payload in self.events if payload.get("type") in ("MyCharacters", "OpCharacters")]
        self.assertEqual([event["type"] for event in emitted], ["MyCharacters", "OpCharacters"])
        self.assertEqual(emitted[1]["cards"], list(range(6)))
        self.assertFalse(any(payload.get("type") == "ActiveIndices" for _, payload in self.events))


    def TestFallbackRequiresStartedMatchAndRejectsDefeatedWash(self):
        manager = self.MakeManager()
        task = manager.sensors.characters
        task.SetRegionType(ERegionType.CharInGame)
        task.SetFrameBuffer(self.frame)
        manager.logic.game_started = False
        with patch("watcher.sensors.cards.CharacterCardHandler.UpdateBatch") as update:
            characters_tick(manager, task, task.frame_buffer)
        update.assert_not_called()
        manager.logic.game_started = True
        self.frame[:, :, :3] = (20, 20, 220)
        with patch("watcher.sensors.cards.CharacterCardHandler.UpdateBatch", return_value=[]) as update:
            for tick in range(5):
                manager.ctx.clock.AdvanceTo(tick * 0.2)
                characters_tick(manager, task, task.frame_buffer)
        self.assertTrue(all(not call.args[0] for call in update.call_args_list))
        self.assertTrue(all(card == -1 for card in manager.logic.trackers["Characters"].characters))


    def TestFallbackUsesLatestResizeAfterVsFrameStopsUpdating(self):
        manager = self.MakeManager()
        manager.ctx.db.recognizer = None
        task = manager.sensors.characters
        task.SetFrameBuffer(self.frame)
        self.assertEqual(task.region, ERegionType.CharVS)
        manager.logic.state_name = "StartingHand"
        self.assertEqual(manager.logic.CurrentDirective().char_mode, "none")
        width, height = 1280, 800
        manager.Resize(width, height)
        self.assertEqual(task.frame_buffer.shape[:2], (360, 640))
        manager.logic.state_name = "ActionPhase"
        task.SetRegionType(ERegionType.CharInGame)

        ratio = manager.ctx.regions.GetRatioType(width, height)
        region = manager.ctx.regions[ratio][ERegionType.CharInGame]
        left, top = round(width * region[0]), round(height * region[1])
        card_width, card_height = round(width * region[2]), round(height * region[3])
        box = task.slots[0].crop_box
        self.assertEqual((box.left, box.top, box.right, box.bottom),
                         (left, top, left + card_width, top + card_height))
        self.assertEqual(task.slots[3].crop_box.bottom, height - top)
        task.SetFrameBuffer(np.zeros((height, width, 4), np.uint8))
        with patch("watcher.sensors.cards.CharacterCardHandler.UpdateBatch", return_value=[]) as update:
            characters_tick(manager, task, task.frame_buffer)
        self.assertEqual(len(update.call_args.args[0]), 2)
        self.assertEqual(update.call_args.args[0][0].crop_box.top, top)


    def TestDeckPositiveFramesKeepEveryTimestampAndSourceChangesInvalidate(self):
        manager = self.MakeManager()
        task = manager.sensors.deck
        flow = manager.logic.trackers["CardFlow"]
        task.SetFrameBuffer(self.frame)
        manager.sensors.card_backs.my_card_back = np.arange(16, dtype=np.uint8).reshape(4, 4)
        directive = SensorDirective(need_deck=True)
        def tick():
            t = manager.ctx.clock.PerfCounter()
            obs = FrameObservation(t)
            manager.logic.clock.Update(obs)
            manager.sensors.dirty_gate.Prepare(self.frame, [(task, name, box) for name, box in task.DirtyRegions(directive)])
            task.Sense(self.frame, t, directive, obs)
            flow.Observe(obs)
        with patch("watcher.sensors.cards.cv2.matchTemplate", return_value=np.ones((1, 1))) as match:
            for i in range(8):
                manager.ctx.clock.AdvanceTo(i / 50)
                tick()
        self.assertEqual(match.call_count, 8)
        self.assertEqual(len(flow.my_deck_queue), 1)
        self.assertEqual((flow.my_deck_queue[0].t_start, flow.my_deck_queue[0].t_end), (0.0, 0.14))
        task.InvalidateDirtyCache()
        with patch("watcher.sensors.cards.cv2.matchTemplate", return_value=np.zeros((1, 1))) as match:
            tick(); tick()
            self.assertEqual(match.call_count, 1)
            manager.sensors.card_backs.my_card_back = manager.sensors.card_backs.my_card_back.copy()
            tick()
            self.assertEqual(match.call_count, 2)
            manager.sensors.card_backs.my_card_back = np.zeros((0,))
            tick()
            self.assertEqual(match.call_count, 2)


    def TestRoundIdleSchedulerKeepsPendingRoundAndTurnAtFullRate(self):
        manager = self.MakeManager()
        manager.logic.state_name = "ActionPhase"
        task = manager.sensors.round_turn
        directive = SensorDirective(state_name="ActionPhase", idle_flags={"round": True})
        with patch.object(task, "DetectTurn", return_value=(ETurn.Null, 100)) as turn, \
                patch.object(task, "DetectCurrentRound", return_value=-1) as detect:
            for when in (0, 0.02, 0.04, 0.41):
                manager.ctx.clock.AdvanceTo(when)
                task.Sense(self.frame, when, directive, FrameObservation(when))
            self.assertEqual(turn.call_count, 4)
            self.assertEqual(detect.call_count, 2)
            directive.idle_flags["round"] = False
            for when in (0.43, 0.45, 0.47):
                manager.ctx.clock.AdvanceTo(when)
                task.Sense(self.frame, when, directive, FrameObservation(when))
            self.assertEqual(turn.call_count, 7)
            self.assertEqual(detect.call_count, 5)


    def TestRoundPrecedesBothPlayedTasksAndResetInvalidatesCache(self):
        manager = self.MakeManager()
        tasks = manager.sensors._sensors
        self.assertLess(tasks.index(manager.sensors.round_turn), tasks.index(manager.sensors.my_played))
        self.assertLess(tasks.index(manager.sensors.round_turn), tasks.index(manager.sensors.op_played))
        task = manager.sensors.my_played
        sensor = task
        sensor.SetFrameBuffer(self.frame)
        box = sensor.card_handler.crop_box
        task.ObserveRegion("main", box, True)
        self.assertTrue(task.CanSkip("main", box))
        task.Reset()
        self.assertFalse(task.CanSkip("main", box))
        task.ObserveRegion("main", box, True)
        manager.Resize(640, 360)
        self.assertFalse(task.CanSkip("main", box))

    def TestLeadingPlayCannotBecomeAnOpponentPlay(self):
        manager = self.MakeManager()
        manager.SetTurn(ETurn.Op)
        my_task, op_task = manager.logic.trackers["Played"].my_played, manager.logic.trackers["Played"].op_played
        for tick in range(21):
            self.PlayTick(manager, my_task, tick / 50, 3, ETurn.My)
            self.PlayTick(manager, op_task, tick / 50, 4, ETurn.My)
        self.assertEqual([(event["type"], event["card_id"]) for event in self.Plays()], [("OpPlayed", 4)])
        manager.ctx.clock.AdvanceTo(0.42)
        manager.SetTurn(ETurn.My)
        self.PlayTick(manager, my_task, 0.42, 3, ETurn.My)
        self.assertEqual([(event["type"], event["card_id"]) for event in self.Plays()],
                         [("OpPlayed", 4), ("MyPlayed", 3)])

    def TestLivingFallbackAcrossFiveActualAspectRatios(self):
        fixtures = [
            ("Snipaste_2024-09-21_19-17-54.png", [46, 74, 48, 4, 20, 25]),
            ("Snipaste_2024-09-21_21-27-38.png", [46, 74, 48, 4, 20, 25]),
            ("Snipaste_2024-08-03_15-29-56.png", [90, 89, 88, 4, 20, 25]),
            ("Snipaste_2024-08-03_15-42-01.png", [90, 89, 88, 4, 20, 25]),
            ("Snipaste_2024-09-21_21-42-49.png", [46, 74, 48, 4, 20, 25]),
        ]
        source = REPO / "cards/testcases/media/frames"
        if not all((source / name).is_file() for name, _ in fixtures):
            self.skipTest("Private multi-ratio character fixtures are unavailable")
        ctx = RuntimeContext(clock=VirtualClock(), event_sink=lambda *args: None)
        manager = FrameManager(ctx=ctx)
        manager.logic.game_started = True
        for name, expected in fixtures:
            with self.subTest(frame=name):
                frame = cv2.cvtColor(cv2.imread(str(source / name)), cv2.COLOR_BGR2BGRA)
                manager.Resize(frame.shape[1], frame.shape[0])
                task = manager.sensors.characters
                task.Reset()
                manager.logic.trackers["Characters"].characters = [-1] * 6
                for flt in manager.logic.trackers["Characters"].fallback_filters:
                    flt.Reset()
                task.SetFrameBuffer(frame)
                task.SetRegionType(ERegionType.CharInGame)
                for when in (i * 0.06 for i in range(24)):
                    ctx.clock.AdvanceTo(when)
                    characters_tick(manager, task, task.frame_buffer)
                self.assertEqual(manager.logic.trackers["Characters"].characters, expected)


def load_tests(loader, tests, pattern):
    capital = unittest.TestLoader()
    capital.testMethodPrefix = "Test"
    return unittest.TestSuite(capital.loadTestsFromTestCase(cls) for cls in (CvTaskTests, DirtyGateTests))


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
