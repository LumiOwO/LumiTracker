"""Logic v2 invariants and optional private-corpus virtual-clock replays."""

import copy
import json
import os
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)
REPLAY = "--replay" in sys.argv
if REPLAY:
    sys.argv.remove("--replay")

import cv2
import numpy as np
from watcher.clock import VirtualClock
from watcher.context import RuntimeContext
from watcher.engine.frame_manager import FrameManager
from watcher.enums import EClientType, EGameEvent, EGamePhase, ERegionType, ERatioType, ETurn
from watcher.feature import CropBox
from watcher.regions import AuxiliaryRegion
from watcher.states.base import EGameState
from watcher.stream_filter import CARD_FLOW_PROFILE, CARD_PLAYED_PROFILE, StreamFilter
from watcher.tasks.card_flow import CardFlowTask, DeckBurst
from watcher.text_cv import ExtractDigitGlyph, MakeSyntheticChevron, MatchDigit, MatchTuningChevron, MatchTurn
from pipeline.test_pipeline import fake_database


class LogicPipelineV2Tests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.ctx = RuntimeContext(clock=VirtualClock(), db=fake_database(),
                                  event_sink=lambda level, payload: self.events.append(payload))
        self.fm = FrameManager(ctx=self.ctx)
        self.fm.Resize(640, 360)
        self.fm.game_started = True
        self.frame = np.full((360, 640, 4), 120, np.uint8)
        self.frame[:, :, 3] = 255
        self.fm.turn = ETurn.My

    def At(self, now):
        self.ctx.clock.AdvanceTo(now)

    def TestDigitLetterboxRejectsEmptyAndPreservesAllIdentities(self):
        glyphs = []
        for i in range(10):
            canvas = np.zeros((60, 50), np.uint8)
            cv2.putText(canvas, str(i), (5, 49), cv2.FONT_HERSHEY_SIMPLEX, 1.7, 255, 2, cv2.LINE_AA)
            glyphs.append(ExtractDigitGlyph(canvas))
        templates = {"digits_glyphs": np.array(glyphs * 2)}
        for i, glyph in enumerate(glyphs):
            self.assertAlmostEqual(float(np.linalg.norm(glyph)), 1.0, places=5)
            canvas = np.zeros((60, 50), np.uint8)
            cv2.putText(canvas, str(i), (5, 49), cv2.FONT_HERSHEY_SIMPLEX, 1.7, 255, 2, cv2.LINE_AA)
            for cost in (False, True):
                self.assertEqual(MatchDigit(canvas, templates, cost)[0], i)
        self.assertEqual(MatchDigit(np.zeros((10, 10), np.uint8), templates)[0], -1)

    def TestTurnPolarityAndDimRejection(self):
        gold = np.full((32, 32, 3), (30, 170, 210), np.uint8)
        blue = np.full((32, 32, 3), (210, 120, 30), np.uint8)
        for image in (gold, blue):
            image[8:24, 12:20] //= 2
        templates = {"turn_lab": np.array([cv2.cvtColor(cv2.resize(im, (16, 16)), cv2.COLOR_BGR2LAB)
                                           for im in (gold, blue)])}
        self.assertEqual(MatchTurn(gold, templates)[0], ETurn.My)
        self.assertEqual(MatchTurn(blue, templates)[0], ETurn.Op)
        self.assertEqual(MatchTurn(np.zeros_like(gold), templates)[0], ETurn.Null)

    def TestBoardGridIgnoresAlphaCalibratesAndResets(self):
        guard = self.fm.board_guard
        self.frame[:, :, :3] = 60
        guard.Tick(self.frame)
        self.assertFalse(guard.is_calibrated)
        self.frame[:, :, :3] = 120
        guard.Tick(self.frame)
        self.assertTrue(guard.is_calibrated)
        self.assertEqual(guard.board_v, 120)
        self.frame[:, :, 3] = 0
        guard.Tick(self.frame)
        self.assertEqual(guard.board_v, 120)
        ys, xs = guard._coordinates
        self.assertEqual(self.frame[ys, xs, :3].shape, (8, 8, 3))
        self.frame[:, :, :3] = 60
        self.At(1)
        guard.Tick(self.frame)
        self.assertTrue(guard.is_dimmed)
        self.At(0)
        guard.Tick(self.frame)
        self.assertFalse(guard.is_calibrated)
        self.fm.Resize(1280, 720)
        self.assertFalse(guard.is_calibrated)

    def TestAuxiliaryBoardHasNoOverlapAtAllRatios(self):
        for ratio, width, height in ((ERatioType.E16_9, 1920, 1080), (ERatioType.E16_10, 1920, 1200),
                                    (ERatioType.E64_27, 2560, 1080), (ERatioType.E43_18, 2580, 1080),
                                    (ERatioType.E12_5, 2592, 1080)):
            box = AuxiliaryRegion(ratio, "BoardLuminance", width, height)
            for region in (ERegionType.OpPlayed, ERegionType.Center, ERegionType.CharInGame):
                x, y, w, h = self.ctx.regions[ratio][region]
                right = x + w if region != ERegionType.CharInGame else 1 - x
                for top in (y, 1-y-h) if region == ERegionType.CharInGame else (y,):
                    overlap = max(0, min(box.right, round(right*width))-max(box.left, round(x*width))) * max(
                        0, min(box.bottom, round((top+h)*height))-max(box.top, round(top*height)))
                    self.assertEqual(overlap, 0, (ratio, region))

    def TestCardBackCalibrationRunsBeforeHistorySkip(self):
        task = self.fm.task_registry.CardBack
        self.fm.round = 3
        rng = np.random.RandomState(4)
        self.frame[:, :, :3] = rng.randint(0, 256, self.frame[:, :, :3].shape, dtype=np.uint8)
        task.SetFrameBuffer(self.frame)
        with patch.object(task, "CanSkip", return_value=True):
            for t in (0, .1, .26):
                self.At(t)
                task.Tick()
        self.assertGreater(self.fm.my_card_back.size, 0)
        self.assertGreater(self.fm.op_card_back.size, 0)
        self.assertNotIn(task, self.fm.states[EGameState.ActionPhase.value].CollectTasks())

    def TestFlowPauseDoesNotReleaseLatchAndPrunesUnconfirmed(self):
        task = self.fm.task_registry.CardFlow
        task.SetFrameBuffer(self.frame)
        self.fm.board_guard.is_dimmed = True
        task.filter.Filter(1)
        task._best_slots[1] = (0, [], [])
        with patch.object(task, "DetectCenterCards") as detect:
            task._DetectCards()
            self.At(.36)
            task._DetectCards()
            detect.assert_not_called()
        self.assertFalse(task.filter.HasPendingCandidate())
        self.assertEqual(task._best_slots, {})
        self.assertFalse(self.fm.task_registry.NatureAndWisdom_Count.respect_board_guard)

    def TestBurstStartupReversalAbsenceAndConsumedContinuation(self):
        task = self.fm.task_registry.CardFlow
        for t, x in ((0, 30), (.02, 20), (.04, 10)):
            task._RecordDeckBurst(False, t, x)
        self.assertEqual(len(task.my_deck_queue), 1)
        self.assertEqual(task.my_deck_queue[0].direction, "enter")
        task.my_deck_queue[0].consumed = True
        task._RecordDeckBurst(False, .06, 5)
        self.assertEqual(len(task.my_deck_queue), 1)
        task._RecordDeckBurst(False, .08, 15)
        self.assertEqual(len(task.my_deck_queue), 2)
        task._RecordDeckBurst(False, .10, 25)
        self.assertEqual(task.my_deck_queue[-1].direction, "exit")
        task._RecordDeckBurst(False, .20, 25, absent_since=.11)
        self.assertEqual(len(task.my_deck_queue), 3)

    def TestDeckBurstLowFpsContinuityAndObservedAbsence(self):
        task = self.fm.task_registry.CardFlow
        task.SetFrameBuffer(self.frame)
        for is_op in (False, True):
            with self.subTest(is_op=is_op):
                task.Reset()
                side = int(is_op)
                queue = task.op_deck_queue if is_op else task.my_deck_queue
                found = (0.0, .9, (0, 0), (30, 0))
                with patch.object(task, "_IsCardBackValid", return_value=True), patch.object(
                        task, "CanSkip", return_value=False) as skip, patch.object(task, "ObserveRegion"), patch(
                        "watcher.tasks.card_flow.cv2.matchTemplate", return_value=np.zeros((1, 1), np.float32)), patch(
                        "watcher.tasks.card_flow.cv2.minMaxLoc", return_value=found) as match:
                    for t, x in ((0, 30), (.10, 20), (.20, 10)):
                        self.At(t)
                        match.return_value = (0.0, .9, (0, 0), (x, 0))
                        task._DetectDeck(is_op)
                    self.assertEqual(len(queue), 1)
                    self.assertEqual(queue[0].direction, "enter")
                    self.assertIsNone(task._deck_absent_since[side])
                    self.At(.25)
                    match.return_value = (0.0, .1, (0, 0), (0, 0))
                    task._DetectDeck(is_op)
                    skip.return_value = True
                    self.At(.30)
                    task._DetectDeck(is_op)
                    self.assertEqual(task._deck_absent_since[side], .25)
                    self.assertIsNone(task._deck_absent_since[1-side])
                    skip.return_value = False
                    match.return_value = found
                    self.At(.34)
                    task._DetectDeck(is_op)
                    self.assertEqual(len(queue), 2)
                    self.assertIsNone(task._deck_absent_since[side])
                    skip.return_value = True
                    self.At(.36)
                    task._DetectDeck(is_op)
                    self.assertEqual(task._deck_absent_since[side], .36)
                    skip.return_value = False
                    self.At(.46)
                    task._DetectDeck(is_op)
                    self.assertEqual(len(queue), 3)
                    self.At(.90)
                    task._DetectDeck(is_op)
                    self.assertEqual(len(queue), 4)
                task.Reset()
                self.assertEqual(task._deck_absent_since, [None, None])

    def TestFlowSnapshotsExpireAndStayWithTheirLayoutCount(self):
        task = self.fm.task_registry.CardFlow
        task.SetFrameBuffer(self.frame)
        one = [CropBox(280, 120, 350, 240)]
        two = [CropBox(180, 120, 250, 240), CropBox(380, 120, 450, 240)]
        boxes, dist = one, 0
        with patch.object(task, "DetectCenterCards", side_effect=lambda: (boxes, [-1] * len(boxes))), patch.object(
                task, "_RecognizeCenterSlots", side_effect=lambda *args: ([], [(1, dist, {}) for _ in boxes])):
            task._DetectCards()
            self.assertIsNone(task._active_info)
            boxes, dist = two, 10
            self.At(.70)
            task._DetectCards()
            for t in (.78, .86):
                self.At(t)
                task._DetectCards()
            info = task._active_info
            self.assertEqual(info.num_cards, 2)
            self.assertEqual(info.slot_boxes, two)
            self.assertEqual(len(info.slot_thumbs), 2)
            self.assertNotIn(1, task._best_slots)
            boxes, dist = one, 0
            self.At(.88)
            task._DetectCards()
            self.assertEqual(info.slot_boxes, two)
            boxes = []
            for t in (1.0, 1.2, 1.4):
                self.At(t)
                task._DetectCards()
            self.assertIsNone(task._active_info)
            self.assertEqual(task._best_slots, {})
            self.assertEqual(task.signal_queue[0].slot_boxes, two)
        task.Reset()
        self.assertEqual(task._best_slots, {})

    def TestFlowReacquisitionResetsProvisionalDepartureEvidence(self):
        task = self.fm.task_registry.CardFlow
        task.SetFrameBuffer(self.frame)
        self.fm.my_card_back = np.ones((20, 20), np.uint8)
        box = CropBox(280, 120, 350, 240)
        boxes = [box]
        with patch.object(task, "DetectCenterCards", side_effect=lambda: (boxes, [-1] * len(boxes))), patch.object(
                task, "_RecognizeCenterSlots", side_effect=lambda *args: ([], [(1, 10, {}) for _ in boxes])), patch.object(
                task, "_PrepareFlipTemplates"), patch("watcher.tasks.card_flow.cv2.matchTemplate",
                                                     return_value=np.zeros((1, 1), np.float32)):
            for t in (0, .08, .16):
                self.At(t)
                task._DetectCards()
            info = task._active_info
            self.assertIsNotNone(info)
            boxes = []
            for t in (.20, .22):
                self.At(t)
                task._DetectCards()
            self.assertEqual(info.t_disappear, .20)
            self.assertEqual(info.probe_frames, 2)
            info.max_my_flip, info.max_op_flip, info.max_down_glide = .2, .3, .4
            info.occluded = True
            boxes = [box]
            self.At(.24)
            task._DetectCards()
            self.assertIs(task._active_info, info)
            self.assertIsNone(info.t_disappear)
            self.assertIsNone(info.last_probe_t)
            self.assertFalse(info.occluded)
            self.assertEqual((info.max_my_flip, info.max_op_flip, info.max_down_glide, info.probe_frames), (0, 0, 0, 0))
            boxes = []
            self.At(1.0)
            task._DetectCards()
            self.assertEqual(info.t_disappear, 1.0)
            self.assertEqual(info.last_probe_t, 1.0)
            self.assertEqual(info.probe_frames, 1)
        self.assertTrue(self.Dump(task, info, 1.6))
        self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))

    def Info(self):
        info = CardFlowTask.SignalInfo(1, 2.0, 2.5, [1], True)
        info.t_disappear = 2.4
        info.observed_turn = ETurn.My
        info.probe_frames = 3
        self.fm.my_card_back = np.ones((20, 20), np.uint8)
        return info

    def Dump(self, task, info, now):
        self.At(now)
        with patch("watcher.tasks.card_flow.CardName", return_value="card"):
            return task._DumpDetected(info)

    def TestFlowDrawAndEntryConsumeOnlyOneBurst(self):
        task = self.fm.task_registry.CardFlow
        info = self.Info()
        task._RecordDeckBurst(False, 1.5, 10)
        task._RecordDeckBurst(False, 1.52, 20)
        self.assertTrue(self.Dump(task, info, 2.5))
        self.assertEqual(self.events[-1]["type"], "MyDrawn")
        self.assertTrue(task.my_deck_queue[0].consumed)
        info = self.Info()
        task._RecordDeckBurst(False, 2.6, 30)
        task._RecordDeckBurst(False, 2.62, 20)
        self.assertTrue(self.Dump(task, info, 2.63))
        self.assertEqual(self.events[-1]["type"], "MyCreateDeck")

    def TestFlowFourClassesAndCoverageOwnershipGuards(self):
        for glide, flip, expected in ((.7, 0, "MyCreateHand"), (0, 0, "MyDiscard"), (0, .8, "MyCreateDeck")):
            task = self.fm.task_registry.CardFlow
            task.Reset()
            info = self.Info()
            info.max_down_glide, info.max_my_flip = glide, flip
            task._backs_distinguishable = True
            self.assertFalse(self.Dump(task, info, 2.6))
            self.assertTrue(self.Dump(task, info, 3.31))
            self.assertEqual(self.events[-1]["type"], expected)
        task.Reset()
        info = self.Info()
        task._RecordDeckBurst(True, 2.6, 20)
        task._RecordDeckBurst(True, 2.62, 10)
        self.Dump(task, info, 2.9)
        self.assertEqual(self.events[-1]["type"], "OpCreateDeck")
        for backs, frames, turn in ((False, 3, ETurn.My), (True, 1, ETurn.My), (True, 3, ETurn.Op)):
            task.Reset()
            info = self.Info()
            info.probe_frames, info.observed_turn = frames, turn
            if not backs:
                self.fm.my_card_back = np.zeros(0)
            before = len([e for e in self.events if e.get("type") == "MyDiscard"])
            self.Dump(task, info, 3.4)
            self.assertEqual(len([e for e in self.events if e.get("type") == "MyDiscard"]), before)

    def TestDimmedQueuedDepartureCannotFabricateDiscardCoverage(self):
        task = self.fm.task_registry.CardFlow
        task.need_deck = False
        task.SetFrameBuffer(np.zeros_like(self.frame))
        info = self.Info()
        info.probe_frames = 0
        info.slot_boxes = [CropBox(280, 120, 350, 240)]
        rng = np.random.RandomState(42)
        info.slot_thumbs = [rng.randint(0, 256, (36, 24), dtype=np.uint8)]
        self.fm.my_card_back = rng.randint(0, 256, (20, 20), dtype=np.uint8)
        self.fm.op_card_back = rng.randint(0, 256, (20, 20), dtype=np.uint8)
        task.signal_queue.append(info)
        self.fm.board_guard.is_dimmed = True
        for t in (2.4, 2.5, 2.9):
            self.At(t)
            task.Tick()
        self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))
        self.assertEqual(info.probe_frames, 0)
        self.assertIsNone(info.last_probe_t)
        self.assertEqual(len(task.signal_queue), 0)

    def TestDimmedActiveDepartureCannotDiscardAfterResume(self):
        task = self.fm.task_registry.CardFlow
        task.need_deck = False
        task.SetFrameBuffer(self.frame)
        self.fm.my_card_back = np.ones((20, 20), np.uint8)
        boxes = [CropBox(280, 120, 350, 240)]
        with patch.object(task, "DetectCenterCards", side_effect=lambda: (boxes, [-1] * len(boxes))), patch.object(
                task, "_RecognizeCenterSlots", side_effect=lambda *args: ([], [(1, 10, {}) for _ in boxes])), patch.object(
                task, "_PrepareFlipTemplates"), patch("watcher.tasks.card_flow.cv2.matchTemplate",
                                                     return_value=np.zeros((1, 1), np.float32)), patch.object(
                task, "_DumpDetected", wraps=task._DumpDetected) as dump, patch(
                "watcher.tasks.card_flow.CardName", return_value="card"):
            for t in (2.16, 2.24, 2.32, 2.38):
                self.At(t)
                task.Tick()
            info = task._active_info
            self.assertIsNotNone(info)
            boxes = []
            for t in (2.40, 2.42):
                self.At(t)
                task.Tick()
            self.assertEqual(info.t_disappear, 2.40)
            self.assertEqual(info.probe_frames, 2)
            self.assertIs(task._active_info, info)
            self.assertFalse(task.signal_queue)
            self.fm.board_guard.is_dimmed = True
            for t in (2.44, 2.60, 2.80):
                self.At(t)
                task.Tick()
            self.assertIs(task._active_info, info)
            dump.assert_not_called()
            self.fm.board_guard.is_dimmed = False
            self.At(2.90)
            task.Tick()
            dump.assert_called_once_with(info)
        self.assertIsNone(task._active_info)
        self.assertFalse(task.signal_queue)
        self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))
        self.assertTrue(info.occluded)
        self.assertEqual(info.probe_frames, 2)

    def TestWhollyOccludedDepartureBlocksDiscardAndVisibleReacquireClearsOcclusion(self):
        for reacquire in (False, True):
            with self.subTest(reacquire=reacquire):
                self.setUp()
                task = self.fm.task_registry.CardFlow
                task.need_deck = False
                task.SetFrameBuffer(self.frame)
                self.fm.my_card_back = np.ones((20, 20), np.uint8)
                box = CropBox(280, 120, 350, 240)
                boxes = [box]
                with patch.object(task, "DetectCenterCards", side_effect=lambda: (boxes, [-1] * len(boxes))), patch.object(
                        task, "_RecognizeCenterSlots", side_effect=lambda *args: ([], [(1, 10, {}) for _ in boxes])), patch.object(
                        task, "_PrepareFlipTemplates"), patch("watcher.tasks.card_flow.cv2.matchTemplate",
                                                             return_value=np.zeros((1, 1), np.float32)), patch(
                        "watcher.tasks.card_flow.CardName", return_value="card"):
                    for t in (2.00, 2.08, 2.16):
                        self.At(t)
                        task.Tick()
                    info = task._active_info
                    self.assertIsNotNone(info)
                    self.assertIsNone(info.t_disappear)
                    self.fm.board_guard.is_dimmed = True
                    self.At(2.20)
                    task.Tick()
                    self.assertTrue(info.occluded)
                    self.fm.board_guard.is_dimmed = False
                    if reacquire:
                        self.At(2.24)
                        task.Tick()
                        self.assertFalse(info.occluded)
                    boxes = []
                    for t in (2.28, 2.34, 2.42, 2.80):
                        self.At(t)
                        task.Tick()
                discards = [e for e in self.events if e.get("type") == "MyDiscard"]
                self.assertEqual(len(discards), int(reacquire))
                self.assertEqual(info.occluded, not reacquire)

    def TestDimAfterClearProbesBlocksDiscardButPreservesCreateHand(self):
        task = self.fm.task_registry.CardFlow
        task.SetFrameBuffer(self.frame)
        for offset, glide in enumerate((0.0, 0.7)):
            with self.subTest(glide=glide):
                task.Reset()
                self.events.clear()
                info = self.Info()
                info.t_disappear += offset
                info.probe_frames = 0
                info.slot_boxes = [CropBox(280, 120, 350, 240)]
                info.slot_thumbs = [np.zeros((36, 24), np.uint8)]
                self.fm.board_guard.is_dimmed = False
                with patch.object(task, "_PrepareFlipTemplates"), patch(
                        "watcher.tasks.card_flow.cv2.matchTemplate", return_value=np.full((1, 1), glide, np.float32)):
                    for t in (2.4, 2.5):
                        self.At(t + offset)
                        task._ProbeDeparture(info)
                self.assertEqual(info.probe_frames, 2)
                self.assertFalse(info.occluded)
                self.assertAlmostEqual(info.max_down_glide, glide)
                self.fm.board_guard.is_dimmed = True
                for t in (2.6, 2.85, 2.9):
                    self.At(t + offset)
                    task._ProbeDeparture(info)
                self.assertTrue(info.occluded)
                self.assertEqual(info.probe_frames, 2)
                self.assertTrue(self.Dump(task, info, 2.9 + offset))
                self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))
                self.assertEqual([e["type"] for e in self.events if "type" in e],
                                 ["MyCreateHand"] if glide else [])

    def TestFlipIdenticalBacksCannotAssignOwnershipAndTurnIsObserved(self):
        task = self.fm.task_registry.CardFlow
        info = self.Info()
        info.max_my_flip, info.max_op_flip = .9, .7
        self.Dump(task, info, 3.4)
        self.assertFalse(any(e.get("type") == "MyCreateDeck" for e in self.events))
        info = self.Info()
        self.fm.turn = ETurn.Op
        self.Dump(task, info, 3.4)
        self.assertEqual(self.events[-1]["type"], "MyDiscard")

    def TestEarlyProbeStartsBeforeLatchLeavesAndCountsUniqueFrames(self):
        task = self.fm.task_registry.CardFlow
        task.SetFrameBuffer(self.frame)
        info = self.Info()
        info.slot_boxes, info.slot_thumbs = [CropBox(280, 120, 350, 240)], [np.zeros((36, 24), np.uint8)]
        info.probe_frames = 0
        task._active_info, task.signaled_num_cards = info, 1
        info.t_disappear = None
        with patch.object(task, "DetectCenterCards", return_value=([], [])), patch.object(task.filter, "PrevSignalHasLeft", return_value=False):
            self.At(2.4)
            task._DetectCards()
        self.assertEqual(info.t_disappear, 2.4)
        self.assertEqual(info.probe_frames, 1)
        task._ProbeDeparture(info)
        self.assertEqual(info.probe_frames, 1)

    def TestColorFlipCacheModesReplacementAndContiguousProbe(self):
        task = self.fm.task_registry.CardFlow
        rng = np.random.RandomState(19)
        box = CropBox(200, 100, 260, 180)
        gray = rng.randint(0, 256, (40, 30), dtype=np.uint8)
        color = rng.randint(0, 256, (40, 30, 3), dtype=np.uint8)
        self.fm.my_card_back = gray
        self.fm.op_card_back = gray.copy()
        task.SetFrameBuffer(self.frame)
        for my_bgr, op_bgr in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(my_bgr=my_bgr, op_bgr=op_bgr):
                self.fm.my_card_back_bgr = color.copy() if my_bgr else np.zeros(0)
                self.fm.op_card_back_bgr = color.copy() if op_bgr else np.zeros(0)
                task._PrepareFlipTemplates(box)
                self.assertEqual(task._flip_ids, (id(gray), id(self.fm.op_card_back),
                    id(self.fm.my_card_back_bgr), id(self.fm.op_card_back_bgr), my_bgr, op_bgr, 60, 80))
                self.assertFalse(task._backs_distinguishable)
                cache = task._flip_cache
                task._PrepareFlipTemplates(box)
                self.assertIs(task._flip_cache, cache)
                self.assertEqual([cache[s][0] for s in ("my", "op")], [my_bgr, op_bgr])
                info = CardFlowTask.SignalInfo(1, 0, 0, [1], True)
                info.t_disappear, info.slot_boxes = 0, [box]
                calls = []
                def match(patch_image, template, method):
                    self.assertEqual(patch_image.ndim, template.ndim)
                    self.assertTrue(patch_image.flags.c_contiguous)
                    self.assertEqual(method, cv2.TM_CCOEFF_NORMED)
                    calls.append(patch_image)
                    return np.full((1, 1), .7, np.float32)
                self.At(0)
                with patch("watcher.tasks.card_flow.cv2.matchTemplate", side_effect=match):
                    task._ProbeDeparture(info)
                    task._ProbeDeparture(info)
                self.assertEqual(len(calls), 12 if my_bgr == op_bgr else 24)
                self.assertEqual(len({id(p) for p in calls}), 1 if my_bgr == op_bgr else 2)
                self.assertAlmostEqual(info.max_my_flip, .7)
        self.fm.op_card_back_bgr = 255 - color
        task._PrepareFlipTemplates(box)
        self.assertTrue(task._backs_distinguishable)
        cache = task._flip_cache
        self.fm.my_card_back = gray.copy()
        task._PrepareFlipTemplates(box)
        self.assertIsNot(task._flip_cache, cache)
        self.fm.my_card_back_bgr = np.zeros(0)
        task._PrepareFlipTemplates(box)
        self.assertFalse(task._backs_distinguishable)
        self.fm.op_card_back = 255 - gray
        task._PrepareFlipTemplates(box)
        self.assertTrue(task._backs_distinguishable)
        self.fm.op_card_back_bgr = np.zeros(0)
        task._PrepareFlipTemplates(CropBox(200, 100, 280, 200))
        self.assertEqual(task._flip_ids[-2:], (80, 100))
        self.fm.op_card_back = np.zeros(0)
        task._PrepareFlipTemplates(box)
        self.assertFalse(task._backs_distinguishable)
        self.assertNotIn("op", task._flip_cache)

    def TestDownsampledFlipProbeDeduplicatesIdenticalBgrBacks(self):
        task = self.fm.task_registry.CardFlow
        box = CropBox(200, 100, 320, 260)
        color = np.random.RandomState(28).randint(0, 256, (80, 60, 3), dtype=np.uint8)
        task.SetFrameBuffer(self.frame)
        self.fm.my_card_back_bgr = color
        self.fm.my_card_back = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
        for distinguishable in (False, True):
            with self.subTest(distinguishable=distinguishable):
                self.fm.op_card_back_bgr = 255 - color if distinguishable else color.copy()
                self.fm.op_card_back = cv2.cvtColor(self.fm.op_card_back_bgr, cv2.COLOR_BGR2GRAY)
                task._PrepareFlipTemplates(box)
                self.assertEqual(task._flip_patch_size, (48, 64))
                self.assertEqual(task._backs_distinguishable, distinguishable)
                self.assertEqual([template.shape for template in task._flip_cache["my"][1]],
                                 [(round(64 * scale), round(48 * scale), 3)
                                  for _ in (0, 1, 3) for scale in (.60, .65, .70, 1.0)])
                info = CardFlowTask.SignalInfo(1, 0, 0, [1], True)
                info.t_disappear, info.slot_boxes = 0, [box]
                self.At(0)
                with patch("watcher.tasks.card_flow.cv2.matchTemplate",
                           return_value=np.full((1, 1), .7, np.float32)) as match, patch(
                        "watcher.tasks.card_flow.cv2.resize", wraps=cv2.resize) as resize:
                    task._ProbeDeparture(info)
                self.assertEqual(match.call_count, 24 if distinguishable else 12)
                self.assertEqual(resize.call_count, 1)
                self.assertEqual(match.call_args.args[0].shape, (64, 48, 3))
                self.assertAlmostEqual(info.max_my_flip, .7)
                self.assertEqual(info.max_my_flip, info.max_op_flip)

    def TestDownGlideClassificationThreshold(self):
        task = self.fm.task_registry.CardFlow
        for score, event_type in ((.56, "MyCreateHand"), (.48, "MyDiscard")):
            with self.subTest(score=score):
                task.Reset()
                self.events.clear()
                info = self.Info()
                info.max_down_glide = score
                self.assertTrue(self.Dump(task, info, 3.4))
                self.assertEqual(self.events[-1]["type"], event_type)

    def TestBgrBacksCaptureResizeWeMeetAndNewGame(self):
        task = self.fm.task_registry.CardBack
        rng = np.random.RandomState(20)
        self.frame[:, :, :3] = rng.randint(0, 256, self.frame[:, :, :3].shape, dtype=np.uint8)
        task.SetFrameBuffer(self.frame)
        with patch.object(task, "CanSkip", return_value=True):
            for t in (0, .13, .26):
                self.At(t)
                task.Tick()
        for side in ("my", "op"):
            box = getattr(task, side + "_card_back_box")
            stored = getattr(self.fm, side + "_card_back_bgr")
            np.testing.assert_array_equal(stored, self.frame[box.top:box.bottom, box.left:box.right, :3])
            self.assertFalse(np.shares_memory(stored, self.frame))
        self.fm.Resize(1280, 720)
        self.assertEqual(self.fm.my_card_back_bgr.shape[:2], self.fm.my_card_back.shape)
        self.assertEqual(self.fm.op_card_back_bgr.shape[:2], self.fm.op_card_back.shape)
        self.fm.client_type = EClientType.WeMeet.name
        self.fm.Resize(800, 500)
        def find_content(frame):
            self.fm.content_box = (0, 0, 640, 360)
        self.fm.tasks = []
        with patch.object(self.fm, "FindContentBox", side_effect=find_content), patch.object(
                self.fm.state, "Next", return_value=EGameState.GameNotStarted):
            self.fm.OnFrameArrived(self.frame)
        self.assertEqual(self.fm.my_card_back_bgr.shape[:2], (task.my_card_back_box.height, task.my_card_back_box.width))
        self.assertEqual(self.fm.op_card_back_bgr.shape[:2], self.fm.op_card_back.shape)
        self.fm.match_state.mid_match_join = True
        self.fm.StartNewGame()
        self.assertFalse(self.fm.match_state.mid_match_join)
        for side in ("my", "op"):
            self.assertEqual(getattr(self.fm, side + "_card_back").size, 0)
            self.assertEqual(getattr(self.fm, side + "_card_back_bgr").size, 0)

    def TestPregameHistoryRequiresActiveTexturedUndimmedBoard(self):
        task = self.fm.task_registry.CardBack
        task.SetFrameBuffer(self.frame)
        box = task.my_card_back_box
        texture = np.random.RandomState(21).randint(0, 256, (box.height, box.width, 3), dtype=np.uint8)
        for dimmed, active, textured, op_textured in ((True, True, True, True), (False, False, True, True),
                (False, True, False, True), (False, True, True, False), (False, True, True, True)):
            with self.subTest(dimmed=dimmed, active=active, textured=textured, op_textured=op_textured):
                self.fm.StartNewGame()
                task.Reset()
                self.fm.round = int(active)
                self.fm.board_guard.is_dimmed = dimmed
                self.frame[:, :, :3] = 120
                for side, enabled in (("my", textured), ("op", op_textured)):
                    b = getattr(task, side + "_card_back_box")
                    if enabled:
                        self.frame[b.top:b.bottom, b.left:b.right, :3] = texture
                with patch.object(task, "_CalibrateDecks"), patch.object(task, "CanSkip", return_value=False), patch.object(
                        task.filter, "Filter", return_value=True):
                    task.Tick()
                    self.ctx.clock.AdvanceTo(self.ctx.clock.PerfCounter() + 0.06)
                    task.Tick()
                accepted = not dimmed and active and textured
                self.assertEqual(bool(self.fm.my_card_back.size), accepted)
                self.assertEqual(bool(self.fm.my_card_back_bgr.size), accepted)
                self.assertEqual(bool(self.fm.op_card_back.size), not dimmed and active and op_textured)
                self.assertEqual(bool(self.fm.op_card_back_bgr.size), not dimmed and active and op_textured)

    def TestTeleportThresholdSplitsUnknownAndEstablishedBursts(self):
        task = self.fm.task_registry.CardFlow
        for size, threshold in ((None, 45), ((100, 100), 45), ((300, 100), 90)):
            for sign in (-1, 1):
                task.Reset()
                task.deck_dst_size = size
                task._RecordDeckBurst(False, 0, 200)
                task._RecordDeckBurst(False, .02, 200 + sign * (threshold - 1))
                self.assertEqual(len(task.my_deck_queue), 1)
                task._RecordDeckBurst(False, .04, 200 + sign * (2 * threshold - 1))
                self.assertEqual(len(task.my_deck_queue), 2)
                self.assertEqual(task.my_deck_queue[-1].direction, "unknown")
                task._RecordDeckBurst(False, .06, 200 + sign * (3 * threshold - 1))
                self.assertEqual(len(task.my_deck_queue), 3)

    def TestUnknownEntryRequiresFlipOnEitherSide(self):
        task = self.fm.task_registry.CardFlow
        for is_op in (False, True):
            for flip in (0, .7):
                task.Reset()
                self.events.clear()
                info = self.Info()
                info.max_op_flip = flip
                task._RecordDeckBurst(is_op, 2.6, 20)
                self.Dump(task, info, 3.4)
                queue = task.op_deck_queue if is_op else task.my_deck_queue
                self.assertEqual(queue[0].consumed, bool(flip))
                expected = ("OpCreateDeck" if is_op else "MyCreateDeck") if flip else "MyDiscard"
                self.assertEqual(self.events[-1]["type"], expected)

    def TestDrawConsumesOnlyChronologicalPreOnsetBurstsWithinCountAndWindow(self):
        task = self.fm.task_registry.CardFlow
        for count, expected in ((1, [1]), (2, [1, 2]), (3, [1, 2, 4]), (8, [1, 2, 4])):
            task.Reset()
            info = self.Info()
            info.num_cards, info.t_onset = count, 1.9
            rows = [(1.1, 1.2, "enter"), (1.3, 1.32, "exit"), (1.4, 1.42, "enter"),
                    (1.5, 1.52, "unknown"), (1.6, 1.62, "unknown"), (1.7, 1.9, "enter"),
                    (1.92, 1.94, "enter")]
            for start, end, direction in rows:
                burst = DeckBurst(start, 10)
                burst.t_end, burst.direction = end, direction
                task.my_deck_queue.append(burst)
            task.my_deck_queue[3].consumed = True
            self.Dump(task, info, 2.6)
            self.assertEqual([i for i, b in enumerate(task.my_deck_queue) if b.consumed and i != 3], expected)
            self.assertEqual(self.events[-1]["type"], "MyDrawn")

    def TestOnsetUsesEarliestVoteAcrossSlotsBeforeConfirmation(self):
        task = self.fm.task_registry.CardFlow
        task.SetFrameBuffer(self.frame)
        boxes = [CropBox(100, 100, 160, 180), CropBox(300, 100, 360, 180)]
        with patch.object(task, "DetectCenterCards", return_value=(boxes, [-1, -1])), patch.object(
                task, "_RecognizeCenterSlots", return_value=([], [(-1, 100, {}), (1, 0, {})])) as recognize:
            self.At(.1)
            task._DetectCards()
            recognize.return_value = ([], [(2, 0, {}), (1, 0, {})])
            self.At(.2)
            task._DetectCards()
        self.assertEqual(task._active_info.t_onset, .1)
        self.assertEqual(task._active_info.t_begin, .2)
        self.assertEqual(CardFlowTask.SignalInfo(1, 3, 4, [1], True).t_onset, 3)

    def TestDownGlideFindsDiagonalWideHandOutsideOldCorridor(self):
        task = self.fm.task_registry.CardFlow
        box = CropBox(280, 100, 340, 190)
        thumb = np.random.RandomState(22).randint(0, 256, (36, 24), dtype=np.uint8)
        self.frame[:, :, :3] = 120
        self.frame[220:310, 365:425, :3] = cv2.resize(thumb, (60, 90))[:, :, None]
        task.SetFrameBuffer(self.frame)
        info = CardFlowTask.SignalInfo(1, 0, 0, [1], True)
        info.t_disappear, info.slot_boxes, info.slot_thumbs = 0, [box], [thumb]
        self.At(0)
        task._ProbeDeparture(info)
        self.assertGreaterEqual(info.max_down_glide, .58)

    def TestAgileProfilesPreserveCooldownsAndWarmColdConfirmation(self):
        for profile, confirm, leave in ((CARD_FLOW_PROFILE, .075, .12), (CARD_PLAYED_PROFILE, .10, .15)):
            self.assertEqual((profile["confirm_time"], profile["leave_time"], profile["min_frames"],
                              profile["max_dt"], profile["strict_weight"]), (confirm, leave, 2, .10, 1.35))
        for warm, expected in ((True, 1), (False, 0)):
            stream = StreamFilter(null_val=0, ctx=self.ctx, **CARD_FLOW_PROFILE)
            self.At(0)
            if warm:
                stream.Filter(0)
            self.At(1 / 30)
            self.assertEqual(stream.Filter(1, dist=0), 0)
            self.At(2 / 30)
            self.assertEqual(stream.Filter(1, dist=0), expected)
            if not warm:
                self.At(3 / 30)
                self.assertEqual(stream.Filter(1, dist=0), 1)

    def TestRecoveryPollTenHzAndEveryPendingEvidenceBypassesGate(self):
        state = self.fm.states[EGameState.GameNotStarted.value]
        registry = self.fm.task_registry
        state._last_recovery_poll_t = float("-inf")
        polled = []
        for i in range(61):
            self.At(i / 60)
            tasks = state.CollectTasks()
            self.assertIs(tasks[0], registry.GameStart)
            if registry.Round in tasks:
                polled.append(i)
                self.assertEqual(tasks, [registry.GameStart, registry.Round, registry.CardBack])
        self.assertEqual(polled, list(range(0, 61, 6)))
        for filter_ in (registry.Round.filter, registry.Round.turn_filter, registry.CardBack.filter):
            self.At(self.ctx.clock.PerfCounter() + .001)
            with patch.object(filter_, "HasPendingCandidate", return_value=True):
                self.assertEqual(len(state.CollectTasks()), 3)
        registry.CardBack._calibration["my"] = (None, 0, 1)
        self.At(1.01)
        self.assertEqual(len(state.CollectTasks()), 3)

    def SeedRecoveryEvidence(self):
        self.fm.round, self.fm.turn, self.fm.first_turn = 4, ETurn.Op, ETurn.My
        self.fm.match_state.mid_match_join = True
        for side in ("my", "op"):
            setattr(self.fm, side + "_card_back", np.ones((8, 8), np.uint8))
            setattr(self.fm, side + "_card_back_bgr", np.ones((8, 8, 3), np.uint8))

    def AssertNoRecoveryEvidence(self):
        self.assertEqual((self.fm.round, self.fm.turn, self.fm.first_turn), (0, ETurn.Null, ETurn.Null))
        self.assertFalse(self.fm.match_state.mid_match_join)
        for side in ("my", "op"):
            self.assertEqual(getattr(self.fm, side + "_card_back").size, 0)
            self.assertEqual(getattr(self.fm, side + "_card_back_bgr").size, 0)

    def TestRecoveryCooldownAndRollbackDiscardStaleEvidence(self):
        state = self.fm.states[EGameState.GameNotStarted.value]
        self.fm.game_started = False
        self.At(10)
        self.SeedRecoveryEvidence()
        state.OnEnter(EGameState.ActionPhase)
        self.AssertNoRecoveryEvidence()
        self.assertEqual(state._ignore_mid_match_until, 12)
        self.SeedRecoveryEvidence()
        with patch.object(self.fm.task_registry.Round.filter, "HasPendingCandidate", return_value=True):
            for t in (10, 11, 11.99):
                self.At(t)
                self.assertEqual(state.CollectTasks(), [self.fm.task_registry.GameStart])
                self.assertEqual(state.Next(), EGameState.GameNotStarted)
        self.At(12)
        self.assertEqual(len(state.CollectTasks()), 3)
        self.assertEqual(state.Next(), EGameState.ActionPhase)
        for method in (state.CollectTasks, state.Next):
            self.At(20)
            state.CollectTasks()
            self.SeedRecoveryEvidence()
            with patch.object(self.fm.task_registry.Round, "Reset", wraps=self.fm.task_registry.Round.Reset) as round_reset, patch.object(
                    self.fm.task_registry.CardBack, "Reset", wraps=self.fm.task_registry.CardBack.Reset) as back_reset:
                self.At(0)
                method()
                round_reset.assert_called_once()
                back_reset.assert_called_once()
            self.AssertNoRecoveryEvidence()
            self.assertEqual(state._ignore_mid_match_until, float("-inf"))

    def TestMidMatchRecoveryEmitsStartBeforeRoundAndNeverInventsFirstTurn(self):
        state = self.fm.states[EGameState.GameNotStarted.value]
        for round_number, turn, back, expected in ((0, ETurn.My, False, False), (0, ETurn.Null, True, False),
                (0, ETurn.My, True, True), (4, ETurn.Null, False, True)):
            self.fm.StartNewGame()
            self.fm.game_started = False
            self.fm.round, self.fm.turn = round_number, turn
            if back:
                self.fm.my_card_back = np.ones((8, 8), np.uint8)
                self.fm.my_card_back_bgr = np.ones((8, 8, 3), np.uint8)
            snapshot = self.fm.my_card_back, self.fm.my_card_back_bgr
            self.assertEqual(state.Next(), EGameState.ActionPhase if expected else EGameState.GameNotStarted)
            if not expected:
                continue
            self.events.clear()
            state.OnExit(EGameState.ActionPhase)
            events = [e for e in self.events if e.get("type") in ("GameStart", "Round")]
            self.assertEqual([e["type"] for e in events], ["GameStart", "Round"] if round_number else ["GameStart"])
            self.assertTrue(events[0]["mid_match"])
            self.assertTrue(self.fm.game_started)
            self.assertTrue(self.fm.match_state.mid_match_join)
            self.assertEqual(self.fm.round, round_number)
            self.assertEqual(self.fm.turn, turn)
            self.assertIs(self.fm.my_card_back, snapshot[0])
            self.assertIs(self.fm.my_card_back_bgr, snapshot[1])
            for new_turn in (ETurn.My, ETurn.Op, ETurn.My):
                self.fm.SetTurn(new_turn)
                self.assertEqual(self.fm.first_turn, ETurn.Null)
        self.fm.StartNewGame()
        self.fm.SetTurn(ETurn.Op)
        self.assertEqual(self.fm.first_turn, ETurn.Op)

    def TestSimultaneousVsRoundSuppressesPregameRoundAndNormalStartResetsIt(self):
        task = self.fm.task_registry.Round
        task.SetFrameBuffer(self.frame)
        self.fm.game_started = False
        from watcher.logic import FrameObservation
        observation = FrameObservation(0, game_start=True, game_start_dist=0, round_num=3)
        with patch.object(self.fm.sensors, "Sense", return_value=observation), patch.object(
                self.fm.logic.game_start_filter, "Filter", return_value=True):
            self.fm.OnFrameArrived(self.frame)
        self.assertEqual([e["type"] for e in self.events if e.get("type") in ("GameStart", "Round")], ["GameStart"])
        self.assertEqual(self.fm.state.GetState(), EGameState.StartingHand)
        self.assertEqual(self.fm.round, 0)
        self.assertFalse(self.fm.match_state.mid_match_join)
        with patch.object(task, "CanSkip", return_value=False), patch.object(task, "DetectCurrentRound", return_value=1), patch.object(
                task.filter, "Filter", return_value=1):
            task.TickRound()
        self.assertEqual(self.events[-1]["type"], "Round")

    def TestStartingHandPveExitAndSpectatorUnknownFlushGuard(self):
        state = self.fm.states[EGameState.StartingHand.value]
        self.fm.my_card_back = np.ones((8, 8), np.uint8)
        self.assertEqual(self.fm.op_card_back.size, 0)
        self.assertEqual(state.Next(), EGameState.ActionPhase)
        self.fm.turn = ETurn.Null
        self.assertEqual(state.Next(), EGameState.StartingHand)
        task = self.fm.task_registry.StartingHand
        for round_number, cards, flush_expected in ((0, [-1] * 5, False), (1, [-1] * 5, False),
                                                   (2, [-1] * 5, False), (3, [1, -1, -1, -1, -1], True)):
            self.fm.round, task.cards = round_number, cards
            with patch.object(task, "Flush") as flush, patch.object(task, "Reset") as reset:
                state.OnExit(EGameState.ActionPhase)
                self.assertEqual(flush.call_count, int(flush_expected))
                self.assertEqual(reset.call_count, int(not flush_expected))

    def Tuning(self):
        task = self.fm.task_registry.ElementalTuning
        task.SetFrameBuffer(self.frame)
        self.fm.board_guard.normal_board_ema = 120
        self.fm.task_registry.MyPlayed.card_id_signal = -1
        task._DiceLab = lambda: np.full((96, 16, 3), 40, np.float32)
        return task

    def TestTuningIdleDoesNoRecognitionAndIsThrottled(self):
        task = self.Tuning()
        with patch.object(self.ctx.db, "RecognizeCards") as recognize:
            for t in np.arange(0, 1, .01):
                self.At(float(t))
                task.Tick()
            recognize.assert_not_called()
        self.assertLessEqual(len(task.samples), 20)
        previous = list(task.samples)
        self.fm.task_registry.MyPlayed.card_id_signal = 2
        self.At(1.05)
        task.Tick()
        self.assertEqual(len(task.samples), len(previous))
        self.assertIs(task.samples[-1], previous[-1])
        self.fm.task_registry.MyPlayed.card_id_signal = -1
        self.At(1.09)
        task.Tick()
        self.assertEqual(len(task.samples), len(previous))
        self.At(1.10)
        task.Tick()
        self.assertEqual(len(task.samples), len(previous) + 1)
        task.Reset()
        self.fm.board_guard.Reset()
        task.Tick()
        self.assertEqual(len(task.samples), 0)

    def TestTuningPendingConfirmCancellationAndNullBaseline(self):
        for invalidation in ("none", "null", "play", "turn", "redim", "unchanged", "uncalibrated"):
            with self.subTest(invalidation=invalidation):
                self.setUp()
                task = self.Tuning()
                baseline = None if invalidation == "null" else np.zeros((96, 16, 3), np.float32)
                task.pending_confirm = (1.0, .5, baseline, [])
                if invalidation == "play": self.fm.task_registry.MyPlayed.card_id_signal = 1
                if invalidation == "turn": self.fm.turn = ETurn.Op
                if invalidation == "redim": self.fm.board_guard.is_dimmed = True
                if invalidation == "uncalibrated": self.fm.board_guard.Reset()
                if invalidation == "unchanged": task._DiceLab = lambda: baseline
                self.At(1.2)
                task.Tick()
                self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))
                self.At(1.26)
                task.Tick()
                events = [e for e in self.events if e.get("type") == "MyDiscard"]
                self.assertEqual(len(events), int(invalidation == "none"))
                if events:
                    self.assertEqual(events[0]["cards"], [-1])
                    self.assertEqual(events[0]["reason"], "tuned")

    def TestPlayDuringDimmedTuningInvalidatesUntilOverlayCloses(self):
        task = self.Tuning()
        preview = (.1, np.zeros((144, 96, 3), np.uint8), np.zeros((96, 16, 3), np.float32))
        task.samples.append(preview)
        self.fm.board_guard.is_dimmed = True
        with patch("watcher.tasks.elemental_tuning.MatchTuningChevron", return_value=1.0), patch.object(
                task, "_ResolvePreview", return_value=2), patch("watcher.tasks.elemental_tuning.CardName", return_value="card"):
            self.At(.5)
            task.Tick()
            self.assertTrue(task.in_tuning)
            self.fm.task_registry.MyPlayed.card_id_signal = 2
            self.At(.6)
            task.Tick()
            played_state = task.in_tuning
            self.fm.task_registry.MyPlayed.card_id_signal = -1
            self.At(.7)
            task.Tick()
            continuing_dim_state = task.in_tuning
            self.assertIs(task.samples[0], preview)
            self.fm.board_guard.is_dimmed = False
            for t in (.8, 1.06):
                self.At(t)
                task.Tick()
            self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))
            self.assertFalse(played_state)
            self.assertFalse(continuing_dim_state)
            self.assertIsNone(task.pending_confirm)
            self.assertFalse(task._play_invalidated_dim)
            self.fm.board_guard.is_dimmed = True
            self.At(1.2)
            task.Tick()
            self.assertTrue(task.in_tuning)
        task.Reset()
        self.assertFalse(task._play_invalidated_dim)

    def TestTuningNewestValidPreviewAndResetLifecycle(self):
        task = self.Tuning()
        previews = [(t, np.full((2, 2, 3), i, np.uint8), None) for i, t in enumerate((0, .5, .8, .9))]
        seen = []
        def recognize(images, kinds):
            seen.append(int(images[0][0, 0, 0]))
            return [SimpleNamespace(card_id=2, details={"l2": .8 if len(seen) == 2 else .5})]
        with patch.object(self.ctx.db, "RecognizeCards", side_effect=recognize):
            self.assertEqual(task._ResolvePreview(1.0, previews), 2)
        self.assertEqual(seen, [3, 2])
        task.pending_confirm = (1, 0, None, [])
        self.fm.states[EGameState.ActionPhase.value].OnExit(EGameState.NatureAndWisdom)
        self.assertIsNone(task.pending_confirm)
        task.in_tuning = True
        task.OnResize(640, 360, ERatioType.E16_9)
        self.assertFalse(task.in_tuning)
        task._last_tick_t, task.pending_confirm = 10, (10, 9, None, [])
        task.Tick()
        self.assertIsNone(task.pending_confirm)

    def TestChevronScaleNormalizationAtAllResolutions(self):
        template = MakeSyntheticChevron()
        pixels = np.uint8(np.clip((template - template.min()) / np.ptp(template) * 255, 0, 255))
        for width, height in ((1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)):
            box = AuxiliaryRegion(ERatioType.E16_9, "TuningChevron", width, height)
            search = AuxiliaryRegion(ERatioType.E16_9, "TuningChevronSearch", width, height)
            image = np.zeros((search.height, search.width), np.uint8)
            x, y = box.left-search.left, box.top-search.top
            image[y:y+box.height, x:x+box.width] = cv2.resize(pixels, (box.width, box.height))
            self.assertGreater(MatchTuningChevron(image, template, box.width, box.height), .80)

    def TestTuningPlayCancelRejectsPrePlayDiceBaseline(self):
        task = self.Tuning()
        old = (.8, np.zeros((2, 2, 3), np.uint8), np.zeros((96, 16, 3), np.float32))
        task.samples.append(old)
        self.At(1)
        self.fm.task_registry.MyPlayed.card_id_signal = 2
        task.Tick()
        self.assertIs(task.samples[0], old)
        self.assertEqual(task._preview_valid_after, 1)
        self.assertEqual(task._last_sample_t, 1)
        self.fm.task_registry.MyPlayed.card_id_signal = -1
        self.fm.board_guard.is_dimmed = True
        with patch("watcher.tasks.elemental_tuning.MatchTuningChevron", return_value=1.0):
            self.At(1.08)
            task.Tick()
        self.assertTrue(task.in_tuning)
        self.assertIsNone(task.pre_dice_lab)
        self.assertEqual(task._entry_valid_after, 1)
        self.fm.board_guard.is_dimmed = False
        for t in (1.15, 1.41):
            self.At(t)
            task.Tick()
        self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))
        self.assertIsNone(task.pending_confirm)
        self.assertEqual(task._pending_valid_after, float("-inf"))

    def TestTuningEpochTransferRejectsOldPreviewAndAcceptsPostPlayDuplicate(self):
        for post_play_card, expected in ((-1, -1), (2, 2), (3, 3)):
            with self.subTest(post_play_card=post_play_card):
                self.setUp()
                task = self.Tuning()
                dice = np.zeros((96, 16, 3), np.float32)
                old = (.8, np.full((2, 2, 3), 2, np.uint8), dice)
                task.samples.append(old)
                self.At(1)
                self.fm.task_registry.MyPlayed.card_id_signal = 2
                task.Tick()
                self.fm.task_registry.MyPlayed.card_id_signal = -1
                boundary = (1, np.full((2, 2, 3), 2, np.uint8), dice)
                new = (1.2, np.full((2, 2, 3), max(0, post_play_card), np.uint8), dice + 10)
                task.samples.extend((boundary, new))
                self.fm.board_guard.is_dimmed = True
                with patch("watcher.tasks.elemental_tuning.MatchTuningChevron", return_value=1.0):
                    self.At(1.5)
                    task.Tick()
                self.assertIs(task.pre_dice_lab, new[2])
                self.assertEqual(task._entry_valid_after, 1)
                self.assertIs(task.frozen_previews[0], old)
                self.fm.board_guard.is_dimmed = False
                self.At(1.6)
                task.Tick()
                self.assertEqual(len(task.pending_confirm), 4)
                self.assertEqual(task._pending_valid_after, 1)
                self.assertEqual(task._entry_valid_after, float("-inf"))
                task._preview_valid_after = 1.7
                seen = []
                def recognize(images, kinds):
                    seen.append(int(images[0][0, 0, 0]))
                    return [SimpleNamespace(card_id=post_play_card, details={"l2": .9})]
                with patch.object(self.ctx.db, "RecognizeCards", side_effect=recognize), patch(
                        "watcher.tasks.elemental_tuning.CardName", return_value="card"):
                    self.At(1.86)
                    task.Tick()
                    self.At(2)
                    task.Tick()
                self.assertEqual(seen, [max(0, post_play_card)])
                events = [e for e in self.events if e.get("type") == "MyDiscard"]
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["cards"], [expected])
                self.assertEqual(events[0]["reason"], "tuned")
                self.assertEqual(task._pending_valid_after, float("-inf"))

    def TestTuningEpochsClearOnEveryInvalidationAndReset(self):
        for invalidation in ("play", "turn", "redim", "uncalibrated", "null", "future_exit", "confirm"):
            with self.subTest(invalidation=invalidation):
                self.setUp()
                task = self.Tuning()
                task._preview_valid_after = task._entry_valid_after = task._pending_valid_after = .5
                task.pending_confirm = (2 if invalidation == "future_exit" else 1, .7,
                                        None if invalidation == "null" else task._DiceLab(), [])
                if invalidation == "play": self.fm.task_registry.MyPlayed.card_id_signal = 1
                if invalidation == "turn": self.fm.turn = ETurn.Op
                if invalidation == "redim": self.fm.board_guard.is_dimmed = True
                if invalidation == "uncalibrated": self.fm.board_guard.Reset()
                with patch("watcher.tasks.elemental_tuning.MatchTuningChevron", return_value=0):
                    self.At(1.3)
                    task.Tick()
                self.assertIsNone(task.pending_confirm)
                self.assertEqual(task._pending_valid_after, float("-inf"))
        for reset in (task.Reset, lambda: task.OnResize(640, 360, ERatioType.E16_9),
                      lambda: self.fm.states[EGameState.ActionPhase.value].OnExit(EGameState.GameNotStarted),
                      task.Tick):
            task._preview_valid_after = task._entry_valid_after = task._pending_valid_after = 10
            task._last_tick_t = 20
            self.At(0)
            reset()
            self.assertEqual((task._preview_valid_after, task._entry_valid_after, task._pending_valid_after),
                             (float("-inf"),) * 3)

    def TestSelectionUnknownSlotsAndFromHand(self):
        task = self.fm.task_registry.StartingHand
        task.cards = [1, -1, 2, -1, -1]
        with patch("watcher.tasks.card_select.CardName", return_value="card"):
            task.Flush()
        self.assertEqual(self.events[-1]["cards"], [1, -1, 2, -1, -1])
        task = self.fm.task_registry.NatureAndWisdom_Select
        task._Reset(2, [1, 2])
        task.cards = [1, -1]
        with patch("watcher.tasks.card_select.CardName", return_value="card"):
            task.Flush()
        self.assertFalse(any(e.get("type") == "MyCreateDeck" for e in self.events))
        task._Reset(1, [1, 2])
        task.cards = [1]
        with patch("watcher.tasks.card_select.CardName", return_value="card"):
            task.Flush()
        self.assertTrue(self.events[-1]["from_hand"])

    def TestNatureAndWisdomAllExitGuardsAndNoPlayedTasks(self):
        state = self.fm.states[EGameState.NatureAndWisdom.value]
        for mode in ("phase", "round", "turn", "watchdog"):
            state.Reset()
            self.fm.round = state._enter_round
            self.fm.task_registry.GamePhase.phase_signal = EGamePhase.Null
            self.fm.task_registry.Round.raw_turn = ETurn.Null
            if mode == "phase": self.fm.task_registry.GamePhase.phase_signal = EGamePhase.Action
            if mode == "round": self.fm.round += 1
            if mode == "turn":
                state.stage = state.EStage.Select
                self.fm.task_registry.Round.raw_turn = ETurn.My
                self.assertEqual(state.Next(), EGameState.NatureAndWisdom)
                self.At(self.ctx.clock.PerfCounter() + .26)
            if mode == "watchdog": self.At(self.ctx.clock.PerfCounter() + 25.1)
            self.assertEqual(state.Next(), EGameState.ActionPhase)
            select = self.fm.task_registry.NatureAndWisdom_Select
            with patch.object(select, "Flush") as flush, patch.object(select, "Reset") as reset:
                state.OnExit(EGameState.ActionPhase)
                self.assertEqual(flush.call_count, int(mode != "watchdog"))
                self.assertEqual(reset.call_count, int(mode == "watchdog"))
        state.Reset()
        tasks = state.CollectTasks()
        self.assertNotIn(self.fm.task_registry.MyPlayed, tasks)
        self.assertNotIn(self.fm.task_registry.OpPlayed, tasks)

    def TestNatureAndWisdomDrawSettleAndMissingDrawnCardProgress(self):
        state = self.fm.states[EGameState.NatureAndWisdom.value]
        task = self.fm.task_registry.NatureAndWisdom_Draw
        state.drawn_card, state.drawn_end_t = 1, 0
        with patch.object(task.filters[0], "PrevSignalHasLeft", return_value=True), patch("watcher.states.nature_and_wisdom.CardName", return_value="card"):
            self.At(.16)
            state.HandleDrawStage()
        self.assertEqual(state.stage, state.EStage.Count)
        count = self.fm.task_registry.NatureAndWisdom_Count
        count.signaled_num_cards = 2
        with patch.object(count, "GetRecordedCards", return_value=([2, 3], True)), patch("watcher.states.nature_and_wisdom.CardName", return_value="card"):
            state.HandleCountStage()
            self.At(.42)
            state.HandleCountStage()
        self.assertEqual(state.stage, state.EStage.Select)

    def TestTwoTimesOrdinary230msAndAdjacentEpisodes(self):
        for speed in (1, 2):
            flt = StreamFilter(0, ctx=self.ctx, **CARD_FLOW_PROFILE)
            events = []
            for frame in range(100):
                timestamp = frame * .01
                self.At(timestamp / speed)
                value = 1 if timestamp < .23 or .47 <= timestamp < .70 else 0
                signal = flt.Filter(value, dist=30)
                if signal: events.append(signal)
            self.assertEqual(events, [1, 1])

    def TestConsecutiveTuneCancelDoesNotDoubleEmit(self):
        task = self.Tuning()
        dice_before = np.zeros((96, 16, 3), np.float32)
        dice_after = np.full((96, 16, 3), 40, np.float32)
        current_dice = dice_before
        task._DiceLab = lambda: current_dice
        task.samples.append((0.1, np.zeros((144, 96, 3), np.uint8), dice_before))
        self.fm.board_guard.is_dimmed = True
        with patch("watcher.tasks.elemental_tuning.MatchTuningChevron", return_value=1.0), patch.object(
                task, "_ResolvePreview", return_value=2), patch("watcher.tasks.elemental_tuning.CardName", return_value="card"):
            self.At(0.4)
            task.Tick()
            self.fm.board_guard.is_dimmed = False
            current_dice = dice_after
            self.At(0.5)
            task.Tick()
            self.At(0.76)
            task.Tick()
            # Immediately re-enter tuning and cancel without changing dice again.
            self.fm.board_guard.is_dimmed = True
            self.At(0.77)
            task.Tick()
            self.fm.board_guard.is_dimmed = False
            self.At(0.80)
            task.Tick()
            self.At(1.06)
            task.Tick()
        tuned = [e for e in self.events if e.get("type") == "MyDiscard" and e.get("reason") == "tuned"]
        self.assertEqual(len(tuned), 1)
        self.assertEqual(task._preview_valid_after, 0.76)

    def TestBrightPregameScreenDoesNotLockMidMatchBoardGuard(self):
        self.fm.game_started = False
        self.fm.state = self.fm.states[EGameState.GameNotStarted.value]
        self.fm.tasks = self.fm.state.CollectTasks()
        bright = np.full((360, 640, 4), 220, np.uint8)
        bright[:, :, 3] = 255
        self.At(0.0)
        self.fm.OnFrameArrived(bright)
        self.assertFalse(self.fm.board_guard.is_calibrated)
        self.assertFalse(self.fm.board_guard.is_dimmed)
        # Normal board (120) must not look dimmed once game enters ActionPhase.
        self.fm.game_started = True
        self.fm.state = self.fm.states[EGameState.ActionPhase.value]
        self.fm.tasks = self.fm.state.CollectTasks()
        self.At(0.2)
        self.fm.OnFrameArrived(self.frame)
        self.assertTrue(self.fm.board_guard.is_calibrated)
        self.assertFalse(self.fm.board_guard.is_dimmed)

    def TestNatureAndWisdomClockRollbackRebasesWatchdog(self):
        state = self.fm.states[EGameState.NatureAndWisdom.value]
        self.At(100.0)
        state.Reset()
        self.fm.round = state._enter_round
        self.fm.task_registry.GamePhase.phase_signal = EGamePhase.Null
        self.fm.task_registry.Round.raw_turn = ETurn.Null
        self.At(0.0)
        self.assertEqual(state.Next(), EGameState.NatureAndWisdom)
        self.At(25.1)
        self.assertEqual(state.Next(), EGameState.ActionPhase)
        self.assertTrue(state._forced_exit)


@unittest.skipUnless(REPLAY, "Run with --replay for the private video corpus")
class LogicPipelineReplayTests(unittest.TestCase):
    def TestDeterministicOneAndTwoTimesCorpus(self):
        from pipeline import backend
        from pipeline.config import load_pack, make_plan
        pack = load_pack()
        for name in ("video-test0", "video-test1", "video-test2", "video-test3", "video-bv-tuning-interval"):
            results = []
            for speed in (1, 2):
                class ReplayClock(backend.MediaClock):
                    def PerfCounter(self): return self.seconds / speed
                    def Now(self): return self.epoch + timedelta(seconds=self.PerfCounter())
                case = copy.deepcopy(pack["cases"][name])
                with patch.object(backend, "MediaClock", ReplayClock):
                    session = backend.BackendSession()
                    try:
                        result = session.Execute(make_plan(pack, case))
                    finally:
                        session.Close()
                self.assertNotEqual(result["status"], "ERROR", result.get("traceback"))
                output = REPO / "agent/temp/logic-pipeline-v2-replays"
                output.mkdir(parents=True, exist_ok=True)
                (output / f"{name}-{speed}x.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                results.append(result)
            types = {"MyPlayed", "OpPlayed", "MyDrawn", "MyCreateDeck", "OpCreateDeck", "MyCreateHand", "MyDiscard"}
            sequences = [[(e["type"], e["payload"]) for e in r["events"] if e["type"] in types] for r in results]
            self.assertEqual(sequences[0], sequences[1], name)
            for result in results:
                tuned = [e for e in result["events"] if e["type"] == "MyDiscard" and e["payload"].get("reason") == "tuned"]
                self.assertEqual(len(tuned), int(name == "video-bv-tuning-interval"), name)
                if tuned: self.assertEqual(tuned[0]["payload"]["cards"], [44])
                if name == "video-test0":
                    self.assertEqual([e["payload"]["card_id"] for e in result["events"]
                        if e["type"] == "OpPlayed" and 62 <= e["time"] <= 64], [137, 104])
                    self.assertTrue({"MyDrawn", "MyCreateHand", "MyCreateDeck", "MyDiscard"}.issubset({e["type"] for e in result["events"]}))
                if name == "video-test1":
                    self.assertEqual([e["payload"]["card_id"] for e in result["events"] if e["type"] == "MyPlayed"], [185, 185, 119, 119])
                if name == "video-test2":
                    self.assertTrue(any("NatureAndWisdom ---> ActionPhase" in e["data"]["info"] for e in result["transitions"]))



class SensorPipelineV22Tests(unittest.TestCase):
    def TestReplayCapsuleIgnoresBothClickedIconCores(self):
        from watcher.text_cv import MatchReplayControlBar
        y, x = np.mgrid[:20, :42]
        left, right = np.hypot(x + .5 - 10.5, y + .5 - 10), np.hypot(x + .5 - 31.5, y + .5 - 10)
        image = np.full((31, 68), 45, np.uint8)
        patch = image[5:25, 14:56]
        patch[(left <= 6.4) | (right <= 6.4)] = 220
        for a, b in ((0, 255), (255, 0), (30, 180), (180, 30)):
            patch[left < 2.8] = a
            patch[right < 2.8] = b
            self.assertTrue(MatchReplayControlBar(image)[0])
        self.assertFalse(MatchReplayControlBar(np.full((31, 68), 120, np.uint8))[0])
        image[:] = 45
        cv2.circle(image, (24, 15), 6, 220, -1)
        self.assertFalse(MatchReplayControlBar(image)[0])

    def TestDiceCountGrayBgrZeroTenAndOcclusion(self):
        from watcher.text_cv import ReadDiceCount
        bank = []
        for digit in range(10):
            glyph = np.zeros((40, 40), np.uint8)
            cv2.putText(glyph, str(digit), (12, 26), cv2.FONT_HERSHEY_SIMPLEX, .6, 255, 1, cv2.LINE_8)
            bank.append(ExtractDigitGlyph(glyph))
        bank = np.array(bank * 2)
        for value in (0, 10):
            badge = np.zeros((40, 40), np.uint8)
            width = cv2.getTextSize(str(value), cv2.FONT_HERSHEY_SIMPLEX, .6, 1)[0][0]
            cv2.putText(badge, str(value), ((40-width)//2, 26), cv2.FONT_HERSHEY_SIMPLEX, .6, 255, 1, cv2.LINE_8)
            self.assertEqual(ReadDiceCount(badge, bank), value)
            self.assertEqual(ReadDiceCount(cv2.cvtColor(badge, cv2.COLOR_GRAY2BGR), bank), value)
            badge[:9] = 0
            self.assertEqual(ReadDiceCount(badge, bank), value)
            badge[15:27] = 0
            self.assertEqual(ReadDiceCount(badge, bank), -1)
        self.assertEqual(ReadDiceCount(np.zeros((40, 40), np.uint8), bank), -1)

    def Manager(self, mode="auto"):
        events = []
        ctx = RuntimeContext(clock=VirtualClock(), db=fake_database(),
                             event_sink=lambda level, payload: events.append(payload))
        manager = FrameManager(ctx=ctx, observer_mode=mode)
        manager.Resize(640, 360)
        manager.game_started = True
        manager.state = manager.states[EGameState.ActionPhase.value]
        manager.turn = ETurn.My
        frame = np.full((360, 640, 4), 120, np.uint8)
        frame[:, :, 3] = 255
        return manager, frame, events

    def TestHistoryCaptureRejectsDimFlatAndMovingAcrossStates(self):
        for state in (EGameState.GameNotStarted, EGameState.StartingHand, EGameState.ActionPhase):
            manager, frame, _ = self.Manager()
            manager.state = manager.states[state.value]
            manager.round = 1
            task = manager.task_registry.CardBack
            task.SetFrameBuffer(frame)
            texture = np.random.RandomState(8)
            with patch.object(task, "_CalibrateDecks"), patch.object(task, "DetectHistory", return_value=(True, 0)):
                for tick in range(7):
                    manager.ctx.clock.AdvanceTo(tick * .1)
                    for side in ("my", "op"):
                        box = getattr(task, side + "_card_back_box")
                        if tick != 6:
                            frame[box.top:box.bottom, box.left:box.right, :3] = (120 if tick == 0 else
                                texture.randint(0, 256, (box.height, box.width, 3)))
                    manager.board_guard.is_dimmed = tick == 1
                    task.Tick()
                    self.assertEqual(bool(manager.my_card_back.size), tick == 6)
                self.assertTrue(manager.op_card_back.size)

    def TestSensorSamplesOnlyOneCharacterSlotAndLeavesOtherFiltersUntouched(self):
        from watcher.logic import SensorDirective, FrameObservation
        manager, frame, _ = self.Manager()
        chars = manager.task_registry.AllCharacters
        calls = []
        def recognize(handlers, *args, **kwargs):
            calls.append(len(handlers))
            result = []
            for handler in handlers:
                owner = next(task.index for task in chars.tasks if handler in task.fallback_handlers)
                handler.quality = 1.25
                result.append((owner, 0, []))
            return result
        engine = manager.logic
        engine.state_name, engine.game_started, engine.turn = "ActionPhase", True, ETurn.My
        with patch("watcher.tasks.characters.CharacterCardHandler.UpdateBatch", side_effect=recognize):
            for tick in range(18):
                manager.ctx.clock.AdvanceTo(tick * .06)
                obs = FrameObservation(tick * .06)
                d = SensorDirective(char_mode="ingame", unknown_char_slots=tuple(i for i, c in enumerate(engine.characters) if c < 0))
                chars.SetFrameBuffer(frame)
                manager.sensors._Characters(obs, d)
                self.assertEqual(len(obs.char_ingame), 1)
                engine.Step(obs)
        self.assertEqual(engine.characters, list(range(6)))
        self.assertEqual(max(calls), 2)

    def TestFrameManagerObserverTuningAndObservationSink(self):
        manager, frame, events = self.Manager("observer")
        observations = []
        manager.observation_sink = observations.append
        r = manager.task_registry
        r.OpPlayed.card_handler.quality = 1.35
        with patch.object(r.GameStart, "DetectStart", return_value=(False, 100)), \
                patch.object(r.GameOver, "DetectGameResult", return_value=(__import__("watcher.tasks.game_over", fromlist=["EGameResult"]).EGameResult.Null, 100)), \
                patch.object(r.Round, "DetectTurn", return_value=(ETurn.My, 0)), \
                patch.object(r.Round, "DetectCurrentRound", return_value=-1), \
                patch.object(r.CardBack, "DetectHistory", return_value=(False, 100)), \
                patch.object(r.MyPlayed, "SenseCard", return_value=(-1, 100)), \
                patch.object(r.OpPlayed, "SenseCard", side_effect=lambda *args: (278, 0) if manager.ctx.clock.PerfCounter() < .3 else (-1, 100)), \
                patch.object(r.AllCharacters, "SenseInGame", return_value={}), \
                patch("watcher.sensors.pipeline.ReadDiceCount", return_value=-1) as read_count, \
                patch("watcher.engine.frame_manager.CardName", return_value="card"):
            for tick in range(30):
                manager.ctx.clock.AdvanceTo(tick * .05)
                manager.OnFrameArrived(frame)
        tuned = [event for event in events if event.get("type") == "MyDiscard"]
        self.assertEqual([event["cards"] for event in tuned], [[278]])
        self.assertTrue(all(event["reason"] == "tuned" for event in tuned))
        self.assertFalse(any(event.get("type") == "OpPlayed" for event in events))
        self.assertEqual(len(observations), 30)
        self.assertLessEqual(read_count.call_count, 2)
        self.assertFalse(manager.sensors.tuning_ring)
        self.assertTrue(all(sample[1] is None and sample[3].ndim == 2 for sample in manager.sensors.observer_ring))

    def TestSensorProbesFirstDisappearanceAndHonorsGlideDirective(self):
        from watcher.logic import FrameObservation
        manager, frame, _ = self.Manager()
        flow = manager.task_registry.CardFlow
        engine = manager.logic
        for t in (0, .05, .10):
            _, directive = engine.Step(FrameObservation(t, center_count=1,
                center_slots=[(4, 0, None)], center_snapshot_id=7))
        manager.sensors._resized = False
        box = flow._layout_boxes[1][0]
        manager.sensors.snapshots[7] = (box, np.zeros((36, 24), np.uint8))
        requested = []
        def probe(info):
            requested.append(info.need_glide)
            info.max_my_flip = .7
        for name in ("need_game_start", "need_game_over", "need_turn", "need_round", "need_deck",
                     "need_my_played", "need_op_played", "need_card_back", "need_observer_bar", "need_tuning_ring"):
            setattr(directive, name, False)
        directive.char_mode = "none"
        manager.ctx.clock.AdvanceTo(.15)
        with patch.object(flow, "DetectCenterCards", return_value=([], [])), \
                patch.object(flow, "_ProbeDeparture", side_effect=probe):
            obs = manager.sensors.Sense(frame, .15, None, directive)
            self.assertIn(7, obs.departure_probes)
            _, directive = engine.Step(obs)
            self.assertFalse(directive.departure_probes[0].need_glide)
            manager.sensors._Departure(FrameObservation(.2), frame, directive)
        self.assertEqual(requested, [True, False])

    def TestSameFrameTurnSensingAndIneligibleSideSkipping(self):
        from watcher.logic import SensorDirective
        manager, frame, _ = self.Manager()
        r = manager.task_registry
        d = SensorDirective(state_name="ActionPhase", need_game_start=False, need_round=False,
                            need_card_back=False, need_observer_bar=False)
        order = []
        with patch.object(r.Round, "DetectTurn", side_effect=lambda: (order.append("turn") or ETurn.My, 0)), \
                patch.object(r.MyPlayed, "SenseCard", side_effect=lambda *args: (order.append("my") or 4, 0)) as my, \
                patch.object(r.OpPlayed, "SenseCard") as op:
            obs = manager.sensors.Sense(frame, 0, None, d)
        self.assertEqual(order, ["turn", "my"])
        self.assertEqual(obs.my_played[0], 4)
        op.assert_not_called()
        self.assertEqual(manager.logic.my_played_filter._records, {})

    def TestResizeAndFacadeForwardBothDirections(self):
        from watcher.logic import FrameObservation, SensorDirective
        manager, frame, _ = self.Manager()
        manager.round = 4
        self.assertEqual(manager.logic.round, 4)
        manager.logic.round = 7
        self.assertEqual(manager.round, 7)
        manager.match_state.mid_match_join = True
        self.assertTrue(manager.logic.mid_match_join)
        manager.logic.state_name = "StartingHand"
        self.assertEqual(manager.state.GetState(), EGameState.StartingHand)
        back = np.ones((12, 8), np.uint8)
        manager.match_state.my_card_back = back
        self.assertIs(manager.my_card_back, back)
        manager.logic.card_flow.signal_queue.append(object())
        manager.logic.pending_confirm = (0, 0, 0)
        manager.Resize(640, 360)
        self.assertFalse(manager.logic.card_flow.signal_queue)
        self.assertIsNone(manager.logic.pending_confirm)
        d = SensorDirective(need_game_start=False, need_round=False, need_turn=False,
                            need_card_back=False, need_observer_bar=False)
        self.assertTrue(manager.sensors.Sense(frame, 0, None, d).resized)
        self.assertFalse(manager.sensors.Sense(frame, .1, None, d).resized)
        stored = manager.my_card_back
        d.dirty_invalidate = True
        manager.sensors.Sense(frame, .2, None, d)
        self.assertIs(manager.my_card_back, stored)

    def TestPreviewStrictEpochAndSlowDragWindow(self):
        manager, _, _ = self.Manager()
        crop = np.zeros((144, 96, 3), np.uint8)
        manager.sensors.frozen_previews = [(0.5, crop, None, None)]
        result = SimpleNamespace(card_id=44, details={"l2": .9})
        with patch.object(manager.db, "RecognizeCards", return_value=[result]) as recognize:
            self.assertEqual(manager.sensors.ResolveTuningPreview(.5, 1.9), -1)
            recognize.assert_not_called()
            self.assertEqual(manager.sensors.ResolveTuningPreview(.49, 1.9), 44)
            self.assertEqual(manager.sensors.ResolveTuningPreview(.49, 2.31), -1)

    def TestPass1FixesHistoryUnconfirmedStaleThumbDeferredFreezeAndSingleProbe(self):
        from watcher.logic import SensorDirective
        # 1) Single History hit + miss must NOT commit backs in StartingHand.
        manager, frame, _ = self.Manager()
        manager.state = manager.states[EGameState.StartingHand.value]
        manager.round = 0
        manager.turn = ETurn.Null
        rng = np.random.RandomState(42)
        cb = manager.task_registry.CardBack
        for side in ("my", "op"):
            box = getattr(cb, side + "_card_back_box")
            frame[box.top:box.bottom, box.left:box.right, :3] = rng.randint(0, 256, (box.height, box.width, 3))
        hits = iter([(True, 0.0), (False, 100.0)])
        with patch.object(cb, "DetectHistory", side_effect=lambda: next(hits)):
            manager.ctx.clock.AdvanceTo(0.0)
            manager.OnFrameArrived(frame)
            manager.ctx.clock.AdvanceTo(0.06)
            manager.OnFrameArrived(frame)
        self.assertEqual(manager.my_card_back.size, 0)
        self.assertEqual(manager.state.GetState(), EGameState.StartingHand)

        # 2) Deferred baseline freeze must use entry_t (1.04), rejecting sample at 0.90 (> 1.04 - 0.15 = 0.89).
        manager2, frame2, _ = self.Manager(mode="self")
        manager2.sensors._preview_valid_after = 0.84
        manager2.sensors.tuning_ring.append((0.90, None, np.zeros((16, 96, 3), np.float32), np.zeros((20, 20), np.uint8)))
        d = SensorDirective(state_name="ActionPhase", need_game_start=False, need_round=False,
                            need_turn=False, need_card_back=False, need_observer_bar=False,
                            freeze_dice_baseline_before_s=0.40, freeze_dice_entry_t=1.04)
        manager2.sensors.Sense(frame2, 1.06, None, d)
        self.assertIsNone(manager2.sensors.pre_dice_lab)

        # 3) New center episode must mint fresh snapshot even when its distance is worse than old episode.
        manager3, frame3, _ = self.Manager()
        box = CropBox(200, 100, 260, 190)
        d3 = SensorDirective(state_name="ActionPhase", need_game_start=False, need_round=False,
                             need_turn=False, need_card_back=False, need_observer_bar=False,
                             need_center=True, center_respect_board_guard=False, center_best_dists={})
        handler = SimpleNamespace(quality=None)
        with patch.object(manager3.task_registry.CardFlow, "DetectCenterCards", return_value=([box], [1])), \
             patch.object(manager3.task_registry.CardFlow, "_RecognizeCenterSlots", return_value=([handler], [(4, 1.0, 0)])):
            obs1 = manager3.sensors.Sense(frame3, 0.1, None, d3)
        # Logic cleared _best_slots -> center_best_dists={} again; card 5 with dist=10.0 gets a NEW snapshot ID.
        with patch.object(manager3.task_registry.CardFlow, "DetectCenterCards", return_value=([box], [1])), \
             patch.object(manager3.task_registry.CardFlow, "_RecognizeCenterSlots", return_value=([handler], [(5, 10.0, 0)])):
            obs2 = manager3.sensors.Sense(frame3, 0.5, None, d3)
        self.assertIsNotNone(obs1.center_snapshot_id)
        self.assertIsNotNone(obs2.center_snapshot_id)
        self.assertNotEqual(obs1.center_snapshot_id, obs2.center_snapshot_id)

        # 4) FrameManager.OnFrameArrived must invoke _ProbeDeparture ONCE per tick, not twice.
        manager4, frame4, _ = self.Manager()
        manager4.sensors.snapshots[9] = (box, np.zeros((36, 24), np.uint8))
        info = manager4.logic.card_flow.SignalInfo(1, 0.0, 0.1, [4], True)
        info.t_disappear = 0.1
        info.snapshot_id = 9
        manager4.logic.card_flow.signal_queue.append(info)
        manager4._directive = manager4.logic._Directive(SensorDirective())
        with patch.object(manager4.task_registry.CardFlow, "_ProbeDeparture") as probe_mock:
            manager4.ctx.clock.AdvanceTo(0.2)
            manager4.OnFrameArrived(frame4)
        self.assertEqual(probe_mock.call_count, 1)

    def TestRollbackMintFreshSnapshotAndSchedulesDepartureProbes(self):
        manager, frame, _ = self.Manager()
        manager.my_card_back = np.ones((20, 12), np.uint8)
        manager.op_card_back = np.ones((20, 12), np.uint8)
        box = CropBox(200, 100, 260, 190)
        handler = SimpleNamespace(quality=None)
        # Confirm card 4 at distance 1 over t=0.00, 0.05, 0.10.
        with patch.object(manager.task_registry.CardFlow, "DetectCenterCards", return_value=([box], [1])), \
             patch.object(manager.task_registry.CardFlow, "_RecognizeCenterSlots", return_value=([handler], [(4, 1.0, 0)])):
            for t in (0.00, 0.05, 0.10):
                manager.ctx.clock.AdvanceTo(t)
                manager.OnFrameArrived(frame)
        # Roll back to t=0.01 with card 5 at worse distance 10 -> must still mint a valid snapshot and schedule probes.
        with patch.object(manager.task_registry.CardFlow, "DetectCenterCards", return_value=([box], [1])), \
             patch.object(manager.task_registry.CardFlow, "_RecognizeCenterSlots", return_value=([handler], [(5, 10.0, 0)])):
            for t in (0.01, 0.06, 0.11):
                manager.ctx.clock.AdvanceTo(t)
                manager.OnFrameArrived(frame)
        self.assertIsNotNone(manager.logic.card_flow._active_info)
        self.assertIsNotNone(manager.logic.card_flow._active_info.snapshot_id)
        self.assertEqual(len(manager._directive.departure_probes), 1)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    capital = unittest.TestLoader()
    capital.testMethodPrefix = "Test"
    for test_class in (LogicPipelineV2Tests, SensorPipelineV22Tests, LogicPipelineReplayTests):
        suite.addTests(capital.loadTestsFromTestCase(test_class))
    return suite


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
