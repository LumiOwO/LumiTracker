"""Logic v2 invariants and optional private-corpus virtual-clock replays."""

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
from pipeline.config import DEFAULT_PACK, load_pack, make_plan

parser = argparse.ArgumentParser(add_help=False)
parser.add_argument("--replay", action="store_true")
parser.add_argument("--jobs", type=int, default=min(5, os.cpu_count() or 1))
parser.add_argument("--pack", type=Path, default=DEFAULT_PACK)
parser.add_argument("--replay-out", type=Path, default=REPO / "agent/temp/logic-pipeline-v2-replays")
options, remaining = parser.parse_known_args()
options.pack = options.pack.resolve()
options.replay_out = options.replay_out.absolute()
os.chdir(REPO)
REPLAY = options.replay
if __name__ == "__main__":
    sys.argv[1:] = remaining

import watcher
import cv2
import numpy as np
from watcher.engine.clock import VirtualClock
from watcher.engine.context import RuntimeContext
from watcher.engine.frame_manager import FrameManager
from watcher.enums import EClientType, ERegionType, ERatioType, ETurn
from watcher.cv.feature import CropBox
from watcher.cv.regions import AuxiliaryRegion
from watcher.logic.stream_filter import CARD_FLOW_PROFILE, CARD_PLAYED_PROFILE, StreamFilter
from watcher.logic.trackers.card_flow import CardFlowLogic, DeckBurst
from watcher.logic import StepContext, FrameObservation, SensorDirective, DepartureProbeObs
from sensor_test_support import flush_events
from watcher.cv.text import ExtractDigitGlyph, MatchDigit, MatchTuningChevron, MatchTurn
from pipeline.test_pipeline import fake_database


class LogicPipelineV2Tests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.ctx = RuntimeContext(clock=VirtualClock(), db=fake_database(),
                                  event_sink=lambda level, payload: self.events.append(payload))
        self.fm = FrameManager(ctx=self.ctx)
        self.fm.Resize(640, 360)
        self.fm.logic.game_started = True
        self.frame = np.full((360, 640, 4), 120, np.uint8)
        self.frame[:, :, 3] = 255
        self.fm.logic.turn = ETurn.My


    def At(self, now):
        self.ctx.clock.AdvanceTo(now)
        self.fm.logic.clock.Update(FrameObservation(now))
        self.fm.logic.my_card_back_ready = bool(self.fm.sensors.card_backs.my_card_back.size)
        self.fm.logic.op_card_back_ready = bool(self.fm.sensors.card_backs.op_card_back.size)


    def FlowTick(self, flow):
        sensor = self.fm.sensors.center
        t = self.ctx.clock.PerfCounter()
        self.fm.logic.state_name = "ActionPhase"
        directive = self.fm.logic._Directive(SensorDirective())
        obs = FrameObservation(t, board_dimmed=self.fm.sensors.board_guard.is_dimmed)
        sensor.Sense(sensor.frame_buffer, t, directive, obs)
        self.fm.sensors.departure.Sense(sensor.frame_buffer, t, directive, obs)
        flow.Observe(obs)
        flush_events(self.fm)
        return obs


    def Probe(self, info):
        t = self.ctx.clock.PerfCounter()
        pipeline = self.fm.sensors
        flow = self.fm.logic.trackers["CardFlow"]
        if info.snapshot_id is None:
            info.snapshot_id = id(info)
        pipeline.center.snapshots[info.snapshot_id] = (info.slot_boxes[0], info.slot_thumbs[0] if getattr(info, "slot_thumbs", None) else np.zeros((36, 24), np.uint8))
        from watcher.logic import DepartureDirective
        directive = SensorDirective(departure_probes=[DepartureDirective(info.snapshot_id,
            need_glide=bool(getattr(info, "slot_thumbs", None)), need_flip=True)])
        obs = FrameObservation(t, center_count=flow.signaled_num_cards,
                               board_dimmed=self.fm.sensors.board_guard.is_dimmed)
        pipeline.departure.Sense(self.frame, t, directive, obs)
        if info is not flow._active_info and info not in flow.signal_queue:
            flow.signal_queue.append(info)
        with patch.object(flow, "_ObserveCenter"), patch.object(flow, "_DumpDetected", return_value=False):
            flow.Observe(obs)


    def BackTick(self, task, history=False):
        t = self.ctx.clock.PerfCounter()
        directive = SensorDirective(state_name=self.fm.logic.state_name,
            card_back_pre_game=self.fm.logic.state_name == "GameNotStarted",
            card_back_allow_calibrate=self.fm.logic.round >= 1 or self.fm.logic.turn != ETurn.Null,
            history_sampling=history, history_capture_armed=history)
        obs = FrameObservation(t)
        task.Sense(self.frame, t, directive, obs)
        return obs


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
        guard = self.fm.sensors.board_guard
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
        task = self.fm.sensors.card_back
        self.fm.logic.round = 3
        rng = np.random.RandomState(4)
        self.frame[:, :, :3] = rng.randint(0, 256, self.frame[:, :, :3].shape, dtype=np.uint8)
        task.SetFrameBuffer(self.frame)
        with patch.object(task, "CanSkip", return_value=True):
            for t in (0, .1, .26):
                self.At(t)
                self.BackTick(task)
        self.assertGreater(self.fm.sensors.card_backs.my_card_back.size, 0)
        self.assertGreater(self.fm.sensors.card_backs.op_card_back.size, 0)
        self.fm.logic.state_name = "ActionPhase"
        self.At(self.ctx.clock.PerfCounter())
        self.assertFalse(self.fm.logic._Directive(SensorDirective()).need_card_back)


    def TestFlowPauseDoesNotReleaseLatchAndPrunesUnconfirmed(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
        sensor.SetFrameBuffer(self.frame)
        self.fm.sensors.board_guard.is_dimmed = True
        task.filter.Filter(1)
        task._best_slots[1] = (0, None)
        with patch.object(sensor, "DetectCenterCards") as detect:
            self.FlowTick(task)
            self.At(.36)
            self.FlowTick(task)
            detect.assert_not_called()
        self.assertFalse(task.filter.HasPendingCandidate())
        self.assertEqual(task._best_slots, {})
        self.assertFalse(self.fm.logic.substates["NatureAndWisdom"].nature_count.respect_board_guard)


    def TestBurstStartupReversalAbsenceAndConsumedContinuation(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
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
        flow = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.deck
        sensor.SetFrameBuffer(self.frame)
        for is_op in (False, True):
            flow.Reset()
            side = int(is_op)
            queue = flow.op_deck_queue if is_op else flow.my_deck_queue
            def tick(t, x):
                self.At(t)
                obs = FrameObservation(t)
                with patch.object(sensor, "DetectDeckPosition", side_effect=lambda op: x if op == is_op else None):
                    sensor.Sense(self.frame, t, SensorDirective(need_deck=True, need_op_deck=True), obs)
                flow.Observe(obs)
            for t, x in ((0, 30), (.10, 20), (.20, 10)):
                tick(t, x)
            self.assertEqual(len(queue), 1)
            self.assertEqual(queue[0].direction, "enter")
            self.assertIsNone(flow._deck_absent_since[side])
            tick(.25, None); tick(.30, None)
            self.assertEqual(flow._deck_absent_since[side], .25)
            self.assertEqual(flow._deck_absent_since[1-side], 0)
            tick(.34, 30)
            self.assertEqual(len(queue), 2)
            self.assertIsNone(flow._deck_absent_since[side])
            tick(.36, None)
            self.assertEqual(flow._deck_absent_since[side], .36)
            tick(.46, 30)
            self.assertEqual(len(queue), 3)
            tick(.90, 30)
            self.assertEqual(len(queue), 4)
            flow.Reset()
            self.assertEqual(flow._deck_absent_since, [None, None])


    def TestFlowSnapshotsExpireAndStayWithTheirLayoutCount(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
        sensor.SetFrameBuffer(self.frame)
        one = [CropBox(280, 120, 350, 240)]
        two = [CropBox(180, 120, 250, 240), CropBox(380, 120, 450, 240)]
        boxes, dist = one, 0
        with patch.object(sensor, "DetectCenterCards", side_effect=lambda read_costs=True: (boxes, [-1] * len(boxes))), patch.object(
                sensor, "_RecognizeCenterSlots", side_effect=lambda *args, **kwargs: ([SimpleNamespace(quality=None) for _ in boxes], [(1, dist, {}) for _ in boxes])):
            self.FlowTick(task)
            self.assertIsNone(task._active_info)
            boxes, dist = two, 10
            self.At(.70)
            self.FlowTick(task)
            for t in (.78, .86):
                self.At(t)
                self.FlowTick(task)
            info = task._active_info
            self.assertEqual(info.num_cards, 2)
            self.assertEqual(self.fm.sensors.center.snapshots[info.snapshot_id][0], two[0])
            self.assertEqual(self.fm.sensors.center.snapshots[info.snapshot_id][1].shape, (36, 24))
            self.assertNotIn(1, task._best_slots)
            boxes, dist = one, 0
            self.At(.88)
            self.FlowTick(task)
            self.assertEqual(self.fm.sensors.center.snapshots[info.snapshot_id][0], two[0])
            boxes = []
            for t in (1.0, 1.2, 1.4):
                self.At(t)
                self.FlowTick(task)
            self.assertIsNone(task._active_info)
            self.assertEqual(task._best_slots, {})
            self.assertEqual(task.signal_queue[0].snapshot_id, info.snapshot_id)
        task.Reset()
        self.assertEqual(task._best_slots, {})


    def TestFlowReacquisitionResetsProvisionalDepartureEvidence(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
        sensor.SetFrameBuffer(self.frame)
        self.fm.sensors.card_backs.my_card_back = np.ones((20, 20), np.uint8)
        box = CropBox(280, 120, 350, 240)
        boxes = [box]
        with patch.object(sensor, "DetectCenterCards", side_effect=lambda read_costs=True: (boxes, [-1] * len(boxes))), patch.object(
                sensor, "_RecognizeCenterSlots", side_effect=lambda *args, **kwargs: ([SimpleNamespace(quality=None) for _ in boxes], [(1, 10, {}) for _ in boxes])), patch.object(
                self.fm.sensors.card_backs, "PrepareFlipTemplates"), patch("watcher.sensors.cards.cv2.matchTemplate",
                                                     return_value=np.zeros((1, 1), np.float32)):
            for t in (0, .08, .16):
                self.At(t)
                self.FlowTick(task)
            info = task._active_info
            self.assertIsNotNone(info)
            boxes = []
            for t in (.20, .22):
                self.At(t)
                self.FlowTick(task)
            self.assertEqual(info.t_disappear, .20)
            self.assertEqual(info.probe_frames, 2)
            info.max_my_flip, info.max_op_flip, info.max_down_glide = .2, .3, .4
            info.occluded = True
            boxes = [box]
            self.At(.24)
            self.FlowTick(task)
            self.assertIs(task._active_info, info)
            self.assertIsNone(info.t_disappear)
            self.assertNotIn(info.snapshot_id, self.fm.sensors.departure._probe_times)
            self.assertFalse(info.occluded)
            self.assertEqual((info.max_my_flip, info.max_op_flip, info.max_down_glide, info.probe_frames), (0, 0, 0, 0))
            boxes = []
            self.At(1.0)
            self.FlowTick(task)
            self.assertEqual(info.t_disappear, 1.0)
            self.assertEqual(self.fm.sensors.departure._probe_times[info.snapshot_id], 1.0)
            self.assertEqual(info.probe_frames, 1)
        self.assertTrue(self.Dump(task, info, 1.6))
        self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))


    def Info(self):
        info = CardFlowLogic.SignalInfo(1, 2.0, 2.5, [1], True)
        info.t_disappear = 2.4
        info.observed_turn = ETurn.My
        info.probe_frames = 3
        self.fm.sensors.card_backs.my_card_back = np.ones((20, 20), np.uint8)
        return info


    def Dump(self, task, info, now):
        self.At(now)
        with patch("watcher.engine.frame_manager.CardName", return_value="card"):
            result = task._DumpDetected(info)
            flush_events(self.fm)
            return result


    def TestFlowDrawAndEntryConsumeOnlyOneBurst(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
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
            task = self.fm.logic.trackers["CardFlow"]
            sensor = self.fm.sensors.center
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
                self.fm.sensors.card_backs.my_card_back = np.zeros(0)
            before = len([e for e in self.events if e.get("type") == "MyDiscard"])
            self.Dump(task, info, 3.4)
            self.assertEqual(len([e for e in self.events if e.get("type") == "MyDiscard"]), before)


    def TestDimmedQueuedDepartureCannotFabricateDiscardCoverage(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
        task.need_deck = False
        sensor.SetFrameBuffer(np.zeros_like(self.frame))
        info = self.Info()
        info.probe_frames = 0
        info.slot_boxes = [CropBox(280, 120, 350, 240)]
        rng = np.random.RandomState(42)
        info.slot_thumbs = [rng.randint(0, 256, (36, 24), dtype=np.uint8)]
        self.fm.sensors.card_backs.my_card_back = rng.randint(0, 256, (20, 20), dtype=np.uint8)
        self.fm.sensors.card_backs.op_card_back = rng.randint(0, 256, (20, 20), dtype=np.uint8)
        task.signal_queue.append(info)
        self.fm.sensors.board_guard.is_dimmed = True
        for t in (2.4, 2.5, 2.9):
            self.At(t)
            self.FlowTick(task)
        self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))
        self.assertEqual(info.probe_frames, 0)
        self.assertNotIn(info.snapshot_id, self.fm.sensors.departure._probe_times)
        self.assertEqual(len(task.signal_queue), 0)


    def TestDimmedActiveDepartureCannotDiscardAfterResume(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
        task.need_deck = False
        sensor.SetFrameBuffer(self.frame)
        self.fm.sensors.card_backs.my_card_back = np.ones((20, 20), np.uint8)
        boxes = [CropBox(280, 120, 350, 240)]
        with patch.object(sensor, "DetectCenterCards", side_effect=lambda read_costs=True: (boxes, [-1] * len(boxes))), patch.object(
                sensor, "_RecognizeCenterSlots", side_effect=lambda *args, **kwargs: ([SimpleNamespace(quality=None) for _ in boxes], [(1, 10, {}) for _ in boxes])), patch.object(
                self.fm.sensors.card_backs, "PrepareFlipTemplates"), patch("watcher.sensors.cards.cv2.matchTemplate",
                                                     return_value=np.zeros((1, 1), np.float32)), patch.object(
                task, "_DumpDetected", wraps=task._DumpDetected) as dump, patch(
                "watcher.engine.frame_manager.CardName", return_value="card"):
            for t in (2.16, 2.24, 2.32, 2.38):
                self.At(t)
                self.FlowTick(task)
            info = task._active_info
            self.assertIsNotNone(info)
            boxes = []
            for t in (2.40, 2.42):
                self.At(t)
                self.FlowTick(task)
            self.assertEqual(info.t_disappear, 2.40)
            self.assertEqual(info.probe_frames, 2)
            self.assertIs(task._active_info, info)
            self.assertFalse(task.signal_queue)
            self.fm.sensors.board_guard.is_dimmed = True
            for t in (2.44, 2.60, 2.80):
                self.At(t)
                self.FlowTick(task)
            self.assertIs(task._active_info, info)
            dump.assert_not_called()
            self.fm.sensors.board_guard.is_dimmed = False
            self.At(2.90)
            self.FlowTick(task)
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
                task = self.fm.logic.trackers["CardFlow"]
                sensor = self.fm.sensors.center
                task.need_deck = False
                sensor.SetFrameBuffer(self.frame)
                self.fm.sensors.card_backs.my_card_back = np.ones((20, 20), np.uint8)
                box = CropBox(280, 120, 350, 240)
                boxes = [box]
                with patch.object(sensor, "DetectCenterCards", side_effect=lambda read_costs=True: (boxes, [-1] * len(boxes))), patch.object(
                        sensor, "_RecognizeCenterSlots", side_effect=lambda *args, **kwargs: ([SimpleNamespace(quality=None) for _ in boxes], [(1, 10, {}) for _ in boxes])), patch.object(
                        self.fm.sensors.card_backs, "PrepareFlipTemplates"), patch("watcher.sensors.cards.cv2.matchTemplate",
                                                             return_value=np.zeros((1, 1), np.float32)), patch(
                        "watcher.engine.frame_manager.CardName", return_value="card"):
                    for t in (2.00, 2.08, 2.16):
                        self.At(t)
                        self.FlowTick(task)
                    info = task._active_info
                    self.assertIsNotNone(info)
                    self.assertIsNone(info.t_disappear)
                    self.fm.sensors.board_guard.is_dimmed = True
                    self.At(2.20)
                    self.FlowTick(task)
                    self.assertTrue(info.occluded)
                    self.fm.sensors.board_guard.is_dimmed = False
                    if reacquire:
                        self.At(2.24)
                        self.FlowTick(task)
                        self.assertFalse(info.occluded)
                    boxes = []
                    for t in (2.28, 2.34, 2.42, 2.80):
                        self.At(t)
                        self.FlowTick(task)
                discards = [e for e in self.events if e.get("type") == "MyDiscard"]
                self.assertEqual(len(discards), int(reacquire))
                self.assertEqual(info.occluded, not reacquire)


    def TestDimAfterClearProbesBlocksDiscardButPreservesCreateHand(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
        sensor.SetFrameBuffer(self.frame)
        for offset, glide in enumerate((0.0, 0.7)):
            with self.subTest(glide=glide):
                task.Reset()
                self.events.clear()
                info = self.Info()
                info.t_disappear += offset
                info.probe_frames = 0
                info.slot_boxes = [CropBox(280, 120, 350, 240)]
                info.slot_thumbs = [np.zeros((36, 24), np.uint8)]
                self.fm.sensors.board_guard.is_dimmed = False
                with patch.object(self.fm.sensors.card_backs, "PrepareFlipTemplates"), patch(
                        "watcher.sensors.cards.cv2.matchTemplate", return_value=np.full((1, 1), glide, np.float32)):
                    for t in (2.4, 2.5):
                        self.At(t + offset)
                        self.Probe(info)
                self.assertEqual(info.probe_frames, 2)
                self.assertFalse(info.occluded)
                self.assertAlmostEqual(info.max_down_glide, glide)
                self.fm.sensors.board_guard.is_dimmed = True
                for t in (2.6, 2.85, 2.9):
                    self.At(t + offset)
                    self.Probe(info)
                self.assertTrue(info.occluded)
                self.assertEqual(info.probe_frames, 2)
                self.assertTrue(self.Dump(task, info, 2.9 + offset))
                self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))
                self.assertEqual([e["type"] for e in self.events if "type" in e],
                                 ["MyCreateHand"] if glide else [])


    def TestFlipIdenticalBacksCannotAssignOwnershipAndTurnIsObserved(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
        info = self.Info()
        info.max_my_flip, info.max_op_flip = .9, .7
        self.Dump(task, info, 3.4)
        self.assertFalse(any(e.get("type") == "MyCreateDeck" for e in self.events))
        info = self.Info()
        self.fm.logic.turn = ETurn.Op
        self.Dump(task, info, 3.4)
        self.assertEqual(self.events[-1]["type"], "MyDiscard")


    def TestEarlyProbeStartsBeforeLatchLeavesAndCountsUniqueFrames(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
        sensor.SetFrameBuffer(self.frame)
        info = self.Info()
        info.slot_boxes, info.slot_thumbs = [CropBox(280, 120, 350, 240)], [np.zeros((36, 24), np.uint8)]
        info.probe_frames = 0
        task._active_info, task.signaled_num_cards = info, 1
        info.t_disappear = None
        info.snapshot_id = 99
        self.fm.sensors.center.snapshots[99] = (info.slot_boxes[0], info.slot_thumbs[0])
        with patch.object(sensor, "DetectCenterCards", return_value=([], [])), patch.object(task.filter, "PrevSignalHasLeft", return_value=False):
            self.At(2.4)
            self.FlowTick(task)
        self.assertEqual(info.t_disappear, 2.4)
        self.assertEqual(info.probe_frames, 1)
        self.Probe(info)
        self.assertEqual(info.probe_frames, 1)


    def TestColorFlipCacheModesReplacementAndContiguousProbe(self):
        task = self.fm.sensors.card_backs
        sensor = self.fm.sensors.center
        rng = np.random.RandomState(19)
        box = CropBox(200, 100, 260, 180)
        gray = rng.randint(0, 256, (40, 30), dtype=np.uint8)
        color = rng.randint(0, 256, (40, 30, 3), dtype=np.uint8)
        self.fm.sensors.card_backs.my_card_back = gray
        self.fm.sensors.card_backs.op_card_back = gray.copy()
        sensor.SetFrameBuffer(self.frame)
        for my_bgr, op_bgr in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(my_bgr=my_bgr, op_bgr=op_bgr):
                self.fm.sensors.card_backs.my_card_back_bgr = color.copy() if my_bgr else np.zeros(0)
                self.fm.sensors.card_backs.op_card_back_bgr = color.copy() if op_bgr else np.zeros(0)
                task.PrepareFlipTemplates(box)
                self.assertEqual(task._flip_ids, (id(gray), id(self.fm.sensors.card_backs.op_card_back),
                    id(self.fm.sensors.card_backs.my_card_back_bgr), id(self.fm.sensors.card_backs.op_card_back_bgr), my_bgr, op_bgr, 60, 80))
                self.assertFalse(task.backs_distinguishable)
                cache = task._flip_cache
                task.PrepareFlipTemplates(box)
                self.assertIs(task._flip_cache, cache)
                self.assertEqual([cache[s][0] for s in ("my", "op")], [my_bgr, op_bgr])
                info = CardFlowLogic.SignalInfo(1, 0, 0, [1], True)
                info.t_disappear, info.slot_boxes = 0, [box]
                calls = []
                def match(patch_image, template, method):
                    self.assertEqual(patch_image.ndim, template.ndim)
                    self.assertTrue(patch_image.flags.c_contiguous)
                    self.assertEqual(method, cv2.TM_CCOEFF_NORMED)
                    calls.append(patch_image)
                    return np.full((1, 1), .7, np.float32)
                self.At(0)
                with patch("watcher.sensors.cards.cv2.matchTemplate", side_effect=match):
                    self.Probe(info)
                    self.Probe(info)
                self.assertEqual(len(calls), 12 if my_bgr == op_bgr else 24)
                self.assertEqual(len({id(p) for p in calls}), 1 if my_bgr == op_bgr else 2)
                self.assertAlmostEqual(info.max_my_flip, .7)
        self.fm.sensors.card_backs.op_card_back_bgr = 255 - color
        task.PrepareFlipTemplates(box)
        self.assertTrue(task.backs_distinguishable)
        cache = task._flip_cache
        self.fm.sensors.card_backs.my_card_back = gray.copy()
        task.PrepareFlipTemplates(box)
        self.assertIsNot(task._flip_cache, cache)
        self.fm.sensors.card_backs.my_card_back_bgr = np.zeros(0)
        task.PrepareFlipTemplates(box)
        self.assertFalse(task.backs_distinguishable)
        self.fm.sensors.card_backs.op_card_back = 255 - gray
        task.PrepareFlipTemplates(box)
        self.assertTrue(task.backs_distinguishable)
        self.fm.sensors.card_backs.op_card_back_bgr = np.zeros(0)
        task.PrepareFlipTemplates(CropBox(200, 100, 280, 200))
        self.assertEqual(task._flip_ids[-2:], (80, 100))
        self.fm.sensors.card_backs.op_card_back = np.zeros(0)
        task.PrepareFlipTemplates(box)
        self.assertFalse(task.backs_distinguishable)
        self.assertNotIn("op", task._flip_cache)


    def TestDownsampledFlipProbeDeduplicatesIdenticalBgrBacks(self):
        task = self.fm.sensors.card_backs
        sensor = self.fm.sensors.center
        box = CropBox(200, 100, 320, 260)
        color = np.random.RandomState(28).randint(0, 256, (80, 60, 3), dtype=np.uint8)
        sensor.SetFrameBuffer(self.frame)
        self.fm.sensors.card_backs.my_card_back_bgr = color
        self.fm.sensors.card_backs.my_card_back = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
        for distinguishable in (False, True):
            with self.subTest(distinguishable=distinguishable):
                self.fm.sensors.card_backs.op_card_back_bgr = 255 - color if distinguishable else color.copy()
                self.fm.sensors.card_backs.op_card_back = cv2.cvtColor(self.fm.sensors.card_backs.op_card_back_bgr, cv2.COLOR_BGR2GRAY)
                task.PrepareFlipTemplates(box)
                self.assertEqual(task._flip_patch_size, (32, 43))
                self.assertEqual(task.backs_distinguishable, distinguishable)
                self.assertEqual([template.shape for template in task._flip_cache["my"][1]],
                                 [(round(43 * scale), round(32 * scale), 3)
                                  for _ in (0, 1, 3) for scale in (1.0, .70, .65, .60)])
                info = CardFlowLogic.SignalInfo(1, 0, 0, [1], True)
                info.t_disappear, info.slot_boxes = 0, [box]
                self.At(0)
                with patch("watcher.sensors.cards.cv2.matchTemplate",
                           return_value=np.full((1, 1), .7, np.float32)) as match, patch(
                        "watcher.sensors.cards.cv2.resize", wraps=cv2.resize) as resize:
                    self.Probe(info)
                self.assertEqual(match.call_count, 24 if distinguishable else 12)
                self.assertEqual(resize.call_count, 1)
                self.assertEqual(match.call_args.args[0].shape, (43, 32, 3))
                self.assertAlmostEqual(info.max_my_flip, .7)
                self.assertEqual(info.max_my_flip, info.max_op_flip)


    def TestDownGlideClassificationThreshold(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
        for score, event_type in ((.56, "MyCreateHand"), (.48, "MyDiscard")):
            with self.subTest(score=score):
                task.Reset()
                self.events.clear()
                info = self.Info()
                info.max_down_glide = score
                self.assertTrue(self.Dump(task, info, 3.4))
                self.assertEqual(self.events[-1]["type"], event_type)


    def TestBgrBacksCaptureResizeWeMeetAndNewGame(self):
        task = self.fm.sensors.card_back
        rng = np.random.RandomState(20)
        self.frame[:, :, :3] = rng.randint(0, 256, self.frame[:, :, :3].shape, dtype=np.uint8)
        task.SetFrameBuffer(self.frame)
        with patch.object(task, "CanSkip", return_value=True):
            for t in (0, .13, .26):
                self.At(t)
                self.BackTick(task)
        for side in ("my", "op"):
            box = getattr(task, side + "_card_back_box")
            stored = getattr(self.fm.sensors.card_backs, side + "_card_back_bgr")
            np.testing.assert_array_equal(stored, self.frame[box.top:box.bottom, box.left:box.right, :3])
            self.assertFalse(np.shares_memory(stored, self.frame))
        self.fm.Resize(1280, 720)
        self.assertEqual(self.fm.sensors.card_backs.my_card_back_bgr.shape[:2], self.fm.sensors.card_backs.my_card_back.shape)
        self.assertEqual(self.fm.sensors.card_backs.op_card_back_bgr.shape[:2], self.fm.sensors.card_backs.op_card_back.shape)
        self.fm.client_type = EClientType.WeMeet.name
        self.fm.Resize(800, 500)
        def find_content(frame):
            self.fm.cropper.content_box = (0, 0, 640, 360)
        with patch.object(self.fm.cropper, "FindContentBox", side_effect=find_content):
            self.fm.OnFrameArrived(self.frame)
        self.assertEqual(self.fm.sensors.card_backs.my_card_back_bgr.shape[:2], (task.my_card_back_box.height, task.my_card_back_box.width))
        self.assertEqual(self.fm.sensors.card_backs.op_card_back_bgr.shape[:2], self.fm.sensors.card_backs.op_card_back.shape)
        self.fm.logic.mid_match_join = True
        self.fm.StartNewGame()
        self.assertFalse(self.fm.logic.mid_match_join)
        for side in ("my", "op"):
            self.assertEqual(getattr(self.fm.sensors.card_backs, side + "_card_back").size, 0)
            self.assertEqual(getattr(self.fm.sensors.card_backs, side + "_card_back_bgr").size, 0)


    def TestPregameHistoryRequiresActiveTexturedUndimmedBoard(self):
        task = self.fm.sensors.card_back
        task.SetFrameBuffer(self.frame)
        box = task.my_card_back_box
        texture = np.random.RandomState(21).randint(0, 256, (box.height, box.width, 3), dtype=np.uint8)
        for dimmed, active, textured, op_textured in ((True, True, True, True), (False, False, True, True),
                (False, True, False, True), (False, True, True, False), (False, True, True, True)):
            with self.subTest(dimmed=dimmed, active=active, textured=textured, op_textured=op_textured):
                self.fm.StartNewGame()
                task.Reset()
                self.fm.logic.round = int(active)
                self.fm.sensors.board_guard.is_dimmed = dimmed
                self.frame[:, :, :3] = 120
                for side, enabled in (("my", textured), ("op", op_textured)):
                    b = getattr(task, side + "_card_back_box")
                    if enabled:
                        self.frame[b.top:b.bottom, b.left:b.right, :3] = texture
                with patch.object(task, "DetectHistory", return_value=(True, 0)):
                    self.BackTick(task, history=True)
                    self.ctx.clock.AdvanceTo(self.ctx.clock.PerfCounter() + 0.06)
                    self.BackTick(task, history=True)
                accepted = not dimmed and active and textured
                self.assertEqual(bool(self.fm.sensors.card_backs.my_card_back.size), accepted)
                self.assertEqual(bool(self.fm.sensors.card_backs.my_card_back_bgr.size), accepted)
                self.assertEqual(bool(self.fm.sensors.card_backs.op_card_back.size), not dimmed and active and op_textured)
                self.assertEqual(bool(self.fm.sensors.card_backs.op_card_back_bgr.size), not dimmed and active and op_textured)


    def TestTeleportThresholdSplitsUnknownAndEstablishedBursts(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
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
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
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
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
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
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
        sensor.SetFrameBuffer(self.frame)
        boxes = [CropBox(100, 100, 160, 180), CropBox(300, 100, 360, 180)]
        with patch.object(sensor, "DetectCenterCards", return_value=(boxes, [-1, -1])), patch.object(
                sensor, "_RecognizeCenterSlots", return_value=([SimpleNamespace(quality=None)] * 2, [(-1, 100, {}), (1, 0, {})])) as recognize:
            self.At(.1)
            self.FlowTick(task)
            recognize.return_value = ([SimpleNamespace(quality=None)] * 2, [(2, 0, {}), (1, 0, {})])
            self.At(.2)
            self.FlowTick(task)
        self.assertEqual(task._active_info.t_onset, .1)
        self.assertEqual(task._active_info.t_begin, .2)
        self.assertEqual(CardFlowLogic.SignalInfo(1, 3, 4, [1], True).t_onset, 3)


    def TestDownGlideFindsDiagonalWideHandOutsideOldCorridor(self):
        task = self.fm.logic.trackers["CardFlow"]
        sensor = self.fm.sensors.center
        box = CropBox(280, 100, 340, 190)
        thumb = np.random.RandomState(22).randint(0, 256, (36, 24), dtype=np.uint8)
        self.frame[:, :, :3] = 120
        self.frame[220:310, 365:425, :3] = cv2.resize(thumb, (60, 90))[:, :, None]
        sensor.SetFrameBuffer(self.frame)
        info = CardFlowLogic.SignalInfo(1, 0, 0, [1], True)
        info.t_disappear, info.slot_boxes, info.slot_thumbs = 0, [box], [thumb]
        self.At(0)
        self.Probe(info)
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
        self.fm.logic.state_name = "GameNotStarted"
        pipeline = self.fm.sensors
        d = SensorDirective(need_observer_bar=False)
        polled = []
        with patch.object(pipeline.round_turn, "DetectTurn", return_value=(ETurn.Null, 100)) as turn, \
                patch.object(pipeline.card_back, "DetectHistory", return_value=(False, 100)), \
                patch.object(pipeline.card_back, "CaptureStableDecks"):
            for i in range(61):
                self.At(i / 60)
                previous = turn.call_count
                pipeline.Sense(self.frame, i / 60, None, d)
                if turn.call_count > previous:
                    polled.append(i)
            self.assertEqual(polled, list(range(0, 61, 6)))
            for name in ("round", "turn", "history"):
                self.At(self.ctx.clock.PerfCounter() + .001)
                d.idle_flags = {name: False}
                previous = turn.call_count
                pipeline.Sense(self.frame, self.ctx.clock.PerfCounter(), None, d)
                self.assertEqual(turn.call_count, previous + 1)
            d.idle_flags = {}
            pipeline.card_back._calibration["my"] = (None, 0, 1)
            self.At(1.01)
            previous = turn.call_count
            pipeline.Sense(self.frame, 1.01, None, d)
            self.assertEqual(turn.call_count, previous + 1)


    def SeedRecoveryEvidence(self):
        self.fm.logic.round, self.fm.logic.turn, self.fm.logic.first_turn = 4, ETurn.Op, ETurn.My
        self.fm.logic.mid_match_join = True
        for side in ("my", "op"):
            setattr(self.fm.sensors.card_backs, side + "_card_back", np.ones((8, 8), np.uint8))
            setattr(self.fm.sensors.card_backs, side + "_card_back_bgr", np.ones((8, 8, 3), np.uint8))


    def AssertNoRecoveryEvidence(self):
        self.assertEqual((self.fm.logic.round, self.fm.logic.turn, self.fm.logic.first_turn), (0, ETurn.Null, ETurn.Null))
        self.assertFalse(self.fm.logic.mid_match_join)
        for side in ("my", "op"):
            self.assertEqual(getattr(self.fm.sensors.card_backs, side + "_card_back").size, 0)
            self.assertEqual(getattr(self.fm.sensors.card_backs, side + "_card_back_bgr").size, 0)


    def TestRecoveryCooldownAndRollbackDiscardStaleEvidence(self):
        engine = self.fm.logic
        engine.state_name = "ActionPhase"
        self.At(10)
        self.SeedRecoveryEvidence()
        directive = SensorDirective()
        engine._Transition("GameNotStarted", directive)
        self.fm.sensors._Apply(directive)
        self.AssertNoRecoveryEvidence()
        self.assertEqual(engine._ignore_mid_match_until, 12)
        for t in (10, 11, 11.99):
            self.At(t)
            _, d = engine.Step(FrameObservation(t, round_num=4, my_card_back_ready=True, turn_raw="My"))
            self.assertFalse(d.need_round)
            self.assertFalse(d.need_card_back)
            self.assertEqual(engine.state_name, "GameNotStarted")
        self.At(12)
        self.assertTrue(engine._Directive(SensorDirective()).need_round)
        for t in (12, 12.1, 12.3):
            engine.Step(FrameObservation(t, round_num=4, my_card_back_ready=True, turn_raw="My"))
        self.assertEqual(engine.state_name, "ActionPhase")
        engine.state_name = "GameNotStarted"
        engine._prev_t = 20
        self.SeedRecoveryEvidence()
        _, directive = engine.Step(FrameObservation(0))
        self.fm.sensors._Apply(directive)
        self.AssertNoRecoveryEvidence()
        self.assertEqual(engine._ignore_mid_match_until, float("-inf"))


    def TestMidMatchRecoveryEmitsStartBeforeRoundAndNeverInventsFirstTurn(self):
        for round_number, turn, back, expected in ((0, ETurn.My, False, False), (0, ETurn.Null, True, False),
                (0, ETurn.My, True, True), (4, ETurn.Null, False, True)):
            self.fm.StartNewGame()
            self.fm.logic.state_name = "GameNotStarted"
            self.fm.logic.game_started = False
            self.fm.logic._prev_t = None
            if back:
                self.fm.sensors.card_backs.my_card_back = np.ones((8, 8), np.uint8)
                self.fm.sensors.card_backs.my_card_back_bgr = np.ones((8, 8, 3), np.uint8)
            snapshot = self.fm.sensors.card_backs.my_card_back, self.fm.sensors.card_backs.my_card_back_bgr
            self.events.clear()
            for t in (0, .1, .2, .3):
                events, _ = self.fm.logic.Step(FrameObservation(t, round_num=round_number or -1,
                    turn_raw=turn.name, turn_dist=0, my_card_back_ready=back))
                self.fm.EmitEvents(events)
            self.assertEqual(self.fm.logic.state_name, "ActionPhase" if expected else "GameNotStarted")
            if not expected:
                continue
            events = [e for e in self.events if e.get("type") in ("GameStart", "Round")]
            self.assertEqual([e["type"] for e in events], ["GameStart", "Round"] if round_number else ["GameStart"])
            self.assertTrue(events[0]["mid_match"])
            self.assertTrue(self.fm.logic.game_started)
            self.assertTrue(self.fm.logic.mid_match_join)
            self.assertEqual(self.fm.logic.round, round_number)
            self.assertEqual(self.fm.logic.turn, turn)
            self.assertIs(self.fm.sensors.card_backs.my_card_back, snapshot[0])
            self.assertIs(self.fm.sensors.card_backs.my_card_back_bgr, snapshot[1])
            for new_turn in (ETurn.My, ETurn.Op, ETurn.My):
                self.fm.SetTurn(new_turn)
                self.assertEqual(self.fm.logic.first_turn, ETurn.Null)
        self.fm.StartNewGame()
        self.fm.SetTurn(ETurn.Op)
        self.assertEqual(self.fm.logic.first_turn, ETurn.Op)


    def TestSimultaneousVsRoundSuppressesPregameRoundAndNormalStartResetsIt(self):
        task = self.fm.sensors.round_turn
        task.SetFrameBuffer(self.frame)
        self.fm.logic.game_started = False
        observation = FrameObservation(0, game_start=True, game_start_dist=0, round_num=3)
        with patch.object(self.fm.sensors, "Sense", return_value=observation), patch.object(
                self.fm.logic.game_start_filter, "Filter", return_value=True):
            self.fm.OnFrameArrived(self.frame)
        self.assertEqual([e["type"] for e in self.events if e.get("type") in ("GameStart", "Round")], ["GameStart"])
        self.assertEqual(self.fm.logic.state_name, "StartingHand")
        self.assertEqual(self.fm.logic.round, 0)
        self.assertFalse(self.fm.logic.mid_match_join)
        with patch.object(task, "CanSkip", return_value=False), patch.object(task, "DetectCurrentRound", return_value=1), patch.object(
                self.fm.logic.round_filter, "Filter", return_value=1):
            obs = FrameObservation(.1)
            task.Sense(self.frame, .1, SensorDirective(), obs)
            events, _ = self.fm.logic.Step(obs)
            self.fm.EmitEvents(events)
        self.assertEqual(self.events[-1]["type"], "Round")


    def TestStartingHandPveExitAndSpectatorUnknownFlushGuard(self):
        engine = self.fm.logic
        engine.state_name = "StartingHand"
        engine.Step(FrameObservation(0, my_card_back_ready=True))
        self.assertFalse(engine.op_card_back_ready)
        self.assertEqual(engine.state_name, "ActionPhase")
        engine.state_name, engine.turn = "StartingHand", ETurn.Null
        engine.Step(FrameObservation(.1, my_card_back_ready=True))
        self.assertEqual(engine.state_name, "StartingHand")
        task = engine.trackers["StartingHand"].select
        for round_number, cards, flush_expected in ((0, [-1] * 5, False), (1, [-1] * 5, False),
                                                   (2, [-1] * 5, False), (3, [1, -1, -1, -1, -1], True)):
            engine.state_name, engine.round, task.cards = "StartingHand", round_number, cards
            with patch.object(task, "Flush") as flush, patch.object(task, "Reset") as reset:
                engine._Transition("ActionPhase", SensorDirective())
                self.assertEqual(flush.call_count, int(flush_expected))
                self.assertEqual(reset.call_count, int(not flush_expected))


    def Tuning(self):
        task = self.fm.sensors.tuning
        task.SetFrameBuffer(self.frame)
        self.fm.sensors.board_guard.normal_board_ema = 120
        self.fm.logic.trackers["Played"].my_played.card_id_signal = -1
        task._DiceLab = lambda: np.full((96, 16, 3), 40, np.float32)
        return task


    def TuningTick(self, task):
        engine = self.fm.logic
        t = self.ctx.clock.PerfCounter()
        engine.state_name = "ActionPhase"
        if engine._prev_t is not None and t < engine._prev_t:
            engine._Rollback(SensorDirective())
            task.Reset("rollback")
        engine._prev_t = t
        d = engine._Directive(SensorDirective())
        obs = FrameObservation(t, board_calibrated=self.fm.sensors.board_guard.is_calibrated,
                               board_dimmed=self.fm.sensors.board_guard.is_dimmed)
        task.Sense(self.frame, t, d, obs)
        result = SensorDirective()
        engine.trackers["Tuning"].Step(StepContext(engine, obs, engine.turn, result,
                       task.ResolveTuningPreview, {"my_played": engine.trackers["Played"].my_played.card_id_signal}))
        self.fm.sensors._Apply(result)
        if result.freeze_dice_baseline_before_s is not None or result.eval_dice_change_token is not None:
            task.Sense(self.frame, t, engine._Directive(result), obs)
            if result.eval_dice_change_token is not None:
                finished = SensorDirective()
                engine.trackers["Tuning"].Step(StepContext(engine, obs, engine.turn, finished, task.ResolveTuningPreview))
                self.fm.sensors._Apply(finished)
        flush_events(self.fm)


    def TestTuningIdleDoesNoRecognitionAndIsThrottled(self):
        task = self.Tuning()
        with patch.object(self.ctx.db, "RecognizeCards") as recognize:
            for t in np.arange(0, 1, .01):
                self.At(float(t))
                self.TuningTick(task)
            recognize.assert_not_called()
        self.assertLessEqual(len(task.tuning_ring), 31)
        previous = list(task.tuning_ring)
        self.fm.logic.trackers["Played"].my_played.card_id_signal = 2
        self.At(1.05)
        self.fm.sensors._Apply(SensorDirective(invalidate_preview_before_t=1.05))
        self.TuningTick(task)
        self.assertEqual(len(task.tuning_ring), len(previous))
        self.assertIs(task.tuning_ring[-1], previous[-1])
        self.fm.logic.trackers["Played"].my_played.card_id_signal = -1
        self.At(1.07)
        self.TuningTick(task)
        self.assertEqual(len(task.tuning_ring), len(previous))
        self.At(1.09)
        self.TuningTick(task)
        self.assertEqual(len(task.tuning_ring), len(previous) + 1)
        task.Reset()
        self.fm.sensors.board_guard.Reset()
        self.TuningTick(task)
        self.assertEqual(len(task.tuning_ring), 0)


    def TestTuningPendingConfirmCancellationAndNullBaseline(self):
        for invalidation in ("none", "null", "play", "turn", "redim", "unchanged", "uncalibrated"):
            with self.subTest(invalidation=invalidation):
                self.setUp()
                task = self.Tuning()
                baseline = None if invalidation == "null" else np.zeros((96, 16, 3), np.float32)
                task.pre_dice_lab = baseline
                self.fm.logic.trackers["Tuning"].pending_confirm = (1.0, .5, float("-inf"))
                if invalidation == "play": self.fm.logic.trackers["Played"].my_played.card_id_signal = 1
                if invalidation == "turn": self.fm.logic.turn = ETurn.Op
                if invalidation == "redim": self.fm.sensors.board_guard.is_dimmed = True
                if invalidation == "uncalibrated": self.fm.sensors.board_guard.Reset()
                if invalidation == "unchanged": task._DiceLab = lambda: baseline
                self.At(1.2)
                self.TuningTick(task)
                self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))
                self.At(1.26)
                self.TuningTick(task)
                events = [e for e in self.events if e.get("type") == "MyDiscard"]
                self.assertEqual(len(events), int(invalidation == "none"))
                if events:
                    self.assertEqual(events[0]["cards"], [-1])
                    self.assertEqual(events[0]["reason"], "tuned")


    def TestPlayDuringDimmedTuningInvalidatesUntilOverlayCloses(self):
        task = self.Tuning()
        preview = (.1, np.zeros((144, 96, 3), np.uint8), np.zeros((96, 16, 3), np.float32), np.zeros((20, 20), np.uint8))
        task.tuning_ring.append(preview)
        self.fm.sensors.board_guard.is_dimmed = True
        with patch("watcher.sensors.tuning.MatchTuningChevron", return_value=1.0), patch.object(
                task, "_ResolvePreview", return_value=2), patch("watcher.engine.frame_manager.CardName", return_value="card"):
            self.At(.5)
            self.TuningTick(task)
            self.assertTrue(self.fm.logic.trackers["Tuning"].in_tuning)
            self.fm.logic.trackers["Played"].my_played.card_id_signal = 2
            self.At(.6)
            self.TuningTick(task)
            played_state = self.fm.logic.trackers["Tuning"].in_tuning
            self.fm.logic.trackers["Played"].my_played.card_id_signal = -1
            self.At(.7)
            self.TuningTick(task)
            continuing_dim_state = self.fm.logic.trackers["Tuning"].in_tuning
            self.assertIs(task.tuning_ring[0], preview)
            self.fm.sensors.board_guard.is_dimmed = False
            for t in (.8, 1.06):
                self.At(t)
                self.TuningTick(task)
            self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))
            self.assertFalse(played_state)
            self.assertFalse(continuing_dim_state)
            self.assertIsNone(self.fm.logic.trackers["Tuning"].pending_confirm)
            self.assertFalse(self.fm.logic.trackers["Tuning"]._play_invalidated_dim)
            self.fm.sensors.board_guard.is_dimmed = True
            self.At(1.2)
            self.TuningTick(task)
            self.assertTrue(self.fm.logic.trackers["Tuning"].in_tuning)
        self.fm.logic.trackers["Tuning"].Reset()
        task.Reset()
        self.assertFalse(self.fm.logic.trackers["Tuning"]._play_invalidated_dim)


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
        engine = self.fm.logic
        engine.state_name = "ActionPhase"
        engine.trackers["Tuning"].pending_confirm = (1, 0, float("-inf"))
        d = SensorDirective()
        engine._Transition("NatureAndWisdom", d)
        self.fm.sensors._Apply(d)
        self.assertIsNone(engine.trackers["Tuning"].pending_confirm)
        engine.trackers["Tuning"].in_tuning = True
        self.fm.Resize(640, 360)
        self.assertFalse(engine.trackers["Tuning"].in_tuning)
        engine._prev_t, engine.trackers["Tuning"].pending_confirm = 10, (10, 9, float("-inf"))
        self.TuningTick(task)
        self.assertIsNone(engine.trackers["Tuning"].pending_confirm)


    def TestChevronScaleNormalizationAtAllResolutions(self):
        with np.load(REPO / "assets/database/templates.npz") as arrays:
            template = arrays["tuning_chevron"]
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
        old = (.8, np.zeros((2, 2, 3), np.uint8), np.zeros((96, 16, 3), np.float32), np.zeros((20, 20), np.uint8))
        task.tuning_ring.append(old)
        self.At(1)
        self.fm.logic.trackers["Played"].my_played.card_id_signal = 2
        self.TuningTick(task)
        self.assertIs(task.tuning_ring[0], old)
        self.assertEqual(task._preview_valid_after, 1)
        self.assertEqual(task._last_sample_t, 1)
        self.fm.logic.trackers["Played"].my_played.card_id_signal = -1
        self.fm.sensors.board_guard.is_dimmed = True
        with patch("watcher.sensors.tuning.MatchTuningChevron", return_value=1.0):
            self.At(1.08)
            self.TuningTick(task)
        self.assertTrue(self.fm.logic.trackers["Tuning"].in_tuning)
        self.assertIsNone(task.pre_dice_lab)
        self.assertEqual(self.fm.logic.trackers["Tuning"]._entry_valid_after, 1)
        self.fm.sensors.board_guard.is_dimmed = False
        for t in (1.15, 1.41):
            self.At(t)
            self.TuningTick(task)
        self.assertFalse(any(e.get("type") == "MyDiscard" for e in self.events))
        self.assertIsNone(self.fm.logic.trackers["Tuning"].pending_confirm)
        self.assertEqual((self.fm.logic.trackers["Tuning"].pending_confirm[2] if self.fm.logic.trackers["Tuning"].pending_confirm else float("-inf")), float("-inf"))


    def TestTuningEpochTransferRejectsOldPreviewAndAcceptsPostPlayDuplicate(self):
        for post_play_card, expected in ((-1, -1), (2, 2), (3, 3)):
            with self.subTest(post_play_card=post_play_card):
                self.setUp()
                task = self.Tuning()
                dice = np.zeros((96, 16, 3), np.float32)
                old = (.8, np.full((2, 2, 3), 2, np.uint8), dice, np.zeros((20, 20), np.uint8))
                task.tuning_ring.append(old)
                self.At(1)
                self.fm.logic.trackers["Played"].my_played.card_id_signal = 2
                self.TuningTick(task)
                self.fm.logic.trackers["Played"].my_played.card_id_signal = -1
                boundary = (1, np.full((2, 2, 3), 2, np.uint8), dice, np.zeros((20, 20), np.uint8))
                new = (1.2, np.full((2, 2, 3), max(0, post_play_card), np.uint8), dice + 10, np.zeros((20, 20), np.uint8))
                task.tuning_ring.extend((boundary, new))
                self.fm.sensors.board_guard.is_dimmed = True
                with patch("watcher.sensors.tuning.MatchTuningChevron", return_value=1.0):
                    self.At(1.5)
                    self.TuningTick(task)
                self.assertIs(task.pre_dice_lab, new[2])
                self.assertEqual(self.fm.logic.trackers["Tuning"]._entry_valid_after, 1)
                self.assertIs(task.frozen_previews[0], old)
                self.fm.sensors.board_guard.is_dimmed = False
                self.At(1.6)
                self.TuningTick(task)
                self.assertEqual(len(self.fm.logic.trackers["Tuning"].pending_confirm), 3)
                self.assertEqual((self.fm.logic.trackers["Tuning"].pending_confirm[2] if self.fm.logic.trackers["Tuning"].pending_confirm else float("-inf")), 1)
                self.assertEqual(self.fm.logic.trackers["Tuning"].pending_confirm[2], 1)
                task._preview_valid_after = 1.7
                seen = []
                def recognize(images, kinds):
                    seen.append(int(images[0][0, 0, 0]))
                    return [SimpleNamespace(card_id=post_play_card, details={"l2": .9})]
                with patch.object(self.ctx.db, "RecognizeCards", side_effect=recognize), patch(
                        "watcher.engine.frame_manager.CardName", return_value="card"):
                    self.At(1.86)
                    self.TuningTick(task)
                    self.At(2)
                    self.TuningTick(task)
                self.assertEqual(seen, [max(0, post_play_card)])
                events = [e for e in self.events if e.get("type") == "MyDiscard"]
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["cards"], [expected])
                self.assertEqual(events[0]["reason"], "tuned")
                self.assertEqual((self.fm.logic.trackers["Tuning"].pending_confirm[2] if self.fm.logic.trackers["Tuning"].pending_confirm else float("-inf")), float("-inf"))


    def TestTuningEpochsClearOnEveryInvalidationAndReset(self):
        for invalidation in ("play", "turn", "redim", "uncalibrated", "null", "future_exit", "confirm", "timeout"):
            with self.subTest(invalidation=invalidation):
                self.setUp()
                task = self.Tuning()
                engine = self.fm.logic
                engine.trackers["Tuning"]._preview_valid_after = engine.trackers["Tuning"]._entry_valid_after = .5
                engine.trackers["Tuning"].pending_confirm = (1, .7, .5)
                if invalidation == "null":
                    task.pre_dice_lab = None
                elif invalidation == "confirm":
                    task.pre_dice_lab = np.zeros((96, 16, 3), np.float32)
                else:
                    task.pre_dice_lab = task._DiceLab()
                if invalidation == "play": engine.trackers["Played"].my_played.card_id_signal = 1
                if invalidation == "turn": engine.turn = ETurn.Op
                if invalidation == "redim": self.fm.sensors.board_guard.is_dimmed = True
                if invalidation == "uncalibrated": self.fm.sensors.board_guard.Reset()
                if invalidation == "future_exit": engine._prev_t = 2
                with patch("watcher.sensors.tuning.MatchTuningChevron", return_value=0):
                    self.At(2.85 if invalidation == "timeout" else 1.3)
                    self.TuningTick(task)
                self.assertIsNone(engine.trackers["Tuning"].pending_confirm)
                self.assertFalse(engine.trackers["Tuning"]._awaiting_dice)
        for reset in (self.fm.StartNewGame, lambda: self.fm.Resize(640, 360),
                      lambda: self.fm.logic._Transition("GameNotStarted", SensorDirective()),
                      lambda: self.TuningTick(task)):
            engine.state_name = "ActionPhase"
            engine.trackers["Tuning"]._preview_valid_after = engine.trackers["Tuning"]._entry_valid_after = 10
            engine._prev_t = 20
            self.At(0)
            reset()
            self.assertIsNone(engine.trackers["Tuning"].pending_confirm)
            self.assertFalse(engine.trackers["Tuning"].in_tuning)
            self.assertFalse(engine.trackers["Tuning"]._awaiting_dice)


    def TestSelectionUnknownSlotsAndFromHand(self):
        task = self.fm.logic.trackers["StartingHand"].select
        task.cards = [1, -1, 2, -1, -1]
        with patch("watcher.engine.frame_manager.CardName", return_value="card"):
            task.Flush()
            flush_events(self.fm)
        self.assertEqual(self.events[-1]["cards"], [1, -1, 2, -1, -1])
        task = self.fm.logic.substates["NatureAndWisdom"].nature_select
        task.Reset(2, [1, 2])
        task.cards = [1, -1]
        with patch("watcher.engine.frame_manager.CardName", return_value="card"):
            task.Flush()
            flush_events(self.fm)
        self.assertFalse(any(e.get("type") == "MyCreateDeck" for e in self.events))
        task.Reset(1, [1, 2])
        task.cards = [1]
        with patch("watcher.engine.frame_manager.CardName", return_value="card"):
            task.Flush()
            flush_events(self.fm)
        self.assertTrue(self.events[-1]["from_hand"])


    def TestNatureAndWisdomAllExitGuardsAndNoPlayedTasks(self):
        state = self.fm.logic
        for mode in ("phase", "round", "turn", "watchdog"):
            state.EnterSubstate("NatureAndWisdom")
            t = state.clock.t
            if mode == "round": state.round += 1
            if mode == "turn": state.substates["NatureAndWisdom"].stage = "Select"
            obs = FrameObservation(t, game_phase="Action" if mode == "phase" else "Null")
            raw = ETurn.My if mode == "turn" else ETurn.Null
            obs.turn_raw = raw.name
            with patch.object(state.substates["NatureAndWisdom"].phase_filter, "Filter", return_value=obs.game_phase):
                if mode == "turn":
                    state.Step(obs)
                    self.assertEqual(state.state_name, "NatureAndWisdom")
                    obs.t += .26
                if mode == "watchdog": obs.t += 25.1
                with patch.object(state.substates["NatureAndWisdom"].nature_select, "Flush") as flush, patch.object(state.substates["NatureAndWisdom"].nature_select, "Reset") as reset:
                    state.Step(obs)
                    self.assertEqual(state.state_name, "ActionPhase")
                    self.assertEqual(flush.call_count, int(mode != "watchdog"))
                    self.assertEqual(reset.call_count, int(mode == "watchdog"))
        state.EnterSubstate("NatureAndWisdom")
        d = state._Directive(SensorDirective())
        self.assertFalse(d.need_my_played)
        self.assertFalse(d.need_op_played)


    def TestNatureAndWisdomDrawSettleAndMissingDrawnCardProgress(self):
        state = self.fm.logic
        state.EnterSubstate("NatureAndWisdom")
        state.substates["NatureAndWisdom"].drawn_card, state.substates["NatureAndWisdom"].drawn_end_t = 1, 0
        with patch.object(state.substates["NatureAndWisdom"].nature_draw.filters[0], "PrevSignalHasLeft", return_value=True):
            self.At(.16)
            state.substates["NatureAndWisdom"].Step(StepContext(state, FrameObservation(.16), ETurn.Null, SensorDirective()))
        self.assertEqual(state.substates["NatureAndWisdom"].stage, "Count")
        count = state.substates["NatureAndWisdom"].nature_count
        count.signaled_num_cards = 2
        with patch.object(count, "Observe"), patch.object(count, "GetRecordedCards", return_value=([2, 3], True)):
            state.substates["NatureAndWisdom"].Step(StepContext(state, FrameObservation(.16), ETurn.Null, SensorDirective()))
            self.At(.42)
            state.substates["NatureAndWisdom"].Step(StepContext(state, FrameObservation(.42), ETurn.Null, SensorDirective()))
        self.assertEqual(state.substates["NatureAndWisdom"].stage, "Select")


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
        task.tuning_ring.append((0.1, np.zeros((144, 96, 3), np.uint8), dice_before, np.zeros((20, 20), np.uint8)))
        self.fm.sensors.board_guard.is_dimmed = True
        with patch("watcher.sensors.tuning.MatchTuningChevron", return_value=1.0), patch.object(
                task, "_ResolvePreview", return_value=2), patch("watcher.engine.frame_manager.CardName", return_value="card"):
            self.At(0.4)
            self.TuningTick(task)
            self.fm.sensors.board_guard.is_dimmed = False
            current_dice = dice_after
            self.At(0.5)
            self.TuningTick(task)
            self.At(0.76)
            self.TuningTick(task)
            # Immediately re-enter tuning and cancel without changing dice again.
            self.fm.sensors.board_guard.is_dimmed = True
            self.At(0.77)
            self.TuningTick(task)
            self.fm.sensors.board_guard.is_dimmed = False
            self.At(0.80)
            self.TuningTick(task)
            self.At(1.06)
            self.TuningTick(task)
        tuned = [e for e in self.events if e.get("type") == "MyDiscard" and e.get("reason") == "tuned"]
        self.assertEqual(len(tuned), 1)
        self.assertEqual(task._preview_valid_after, 0.76)


    def TestBrightPregameScreenDoesNotLockMidMatchBoardGuard(self):
        self.fm.logic.game_started = False
        self.fm.logic.state_name = "GameNotStarted"
        self.fm.logic.CurrentDirective()
        bright = np.full((360, 640, 4), 220, np.uint8)
        bright[:, :, 3] = 255
        self.At(0.0)
        self.fm.OnFrameArrived(bright)
        self.assertFalse(self.fm.sensors.board_guard.is_calibrated)
        self.assertFalse(self.fm.sensors.board_guard.is_dimmed)
        # Normal board (120) must not look dimmed once game enters ActionPhase.
        self.fm.logic.game_started = True
        self.fm.logic.state_name = "ActionPhase"
        self.fm.logic.CurrentDirective()
        self.At(0.2)
        self.fm.OnFrameArrived(self.frame)
        self.assertTrue(self.fm.sensors.board_guard.is_calibrated)
        self.assertFalse(self.fm.sensors.board_guard.is_dimmed)


    def TestNatureAndWisdomClockRollbackRebasesWatchdog(self):
        engine = self.fm.logic
        engine.EnterSubstate("NatureAndWisdom")
        engine._prev_t = engine.substates["NatureAndWisdom"]._last_progress_t = 100
        engine.substates["NatureAndWisdom"].stage = "Select"
        with patch.object(engine.substates["NatureAndWisdom"].nature_select, "Flush") as flush:
            engine.Step(FrameObservation(0, center_count=1))
            flush.assert_not_called()
        self.assertEqual(engine.state_name, "ActionPhase")


def replay_video(plan):
    from pipeline.backend import BackendSession
    session = BackendSession()
    try:
        return session.ExecuteMultiSpeed(plan, speeds=(1, 2))
    finally:
        session.Close()


@unittest.skipUnless(REPLAY, "Run with --replay for the private video corpus")
class LogicPipelineReplayTests(unittest.TestCase):
    def TestDeterministicOneAndTwoTimesCorpus(self):
        pack = load_pack(options.pack)
        names = ("video-test0", "video-test1", "video-test2", "video-test3", "video-bv-tuning-interval")
        plans = [make_plan(pack, pack["cases"][name]) for name in names]
        with ProcessPoolExecutor(max_workers=options.jobs) as pool:
            corpus = list(pool.map(replay_video, plans))
        for name, runs in zip(names, corpus):
            results = []
            for speed, result in runs.items():
                self.assertNotEqual(result["status"], "ERROR", result.get("traceback"))
                output = options.replay_out
                output.mkdir(parents=True, exist_ok=True)
                (output / f"{name}-{speed}x.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                results.append(result)
            types = {"MyPlayed", "OpPlayed", "MyDrawn", "MyCreateDeck", "OpCreateDeck", "MyCreateHand", "MyDiscard"}
            sequences = [[(e["type"], e["payload"]) for e in r["events"] if e["type"] in types] for r in results]
            self.assertEqual(sequences[0], sequences[1], name)
            complete = [[(event["type"],
                          {k: v for k, v in event["payload"].items()
                           if not (event["type"] == "GameOver" and k in {"duration", "endtime"})})
                         for event in result["events"]] for result in results]
            self.assertEqual(complete[0], complete[1], name)
            for result in results:
                tuned = [e for e in result["events"] if e["type"] == "MyDiscard" and e["payload"].get("reason") == "tuned"]
                self.assertEqual(len(tuned), int(name == "video-bv-tuning-interval"), name)
                if tuned: self.assertEqual(tuned[0]["payload"]["cards"], [44])
                if name == "video-bv-tuning-interval":
                    effect = [e for e in result["events"] if e["type"] == "MyDiscard" and e["payload"].get("reason") == "effect"]
                    self.assertEqual([e["payload"]["cards"] for e in effect], [[443]])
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
        from watcher.cv.text import MatchReplayControlBar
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
        from watcher.cv.text import ReadDiceCount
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
        manager.logic.game_started = True
        manager.logic.state_name = "ActionPhase"
        manager.logic.turn = ETurn.My
        frame = np.full((360, 640, 4), 120, np.uint8)
        frame[:, :, 3] = 255
        return manager, frame, events

    def TestHistoryCaptureRejectsDimFlatAndMovingAcrossStates(self):
        for state in ("GameNotStarted", "StartingHand", "ActionPhase"):
            manager, frame, _ = self.Manager()
            manager.logic.state_name = state
            manager.logic.round = 1
            task = manager.sensors.card_back
            task.SetFrameBuffer(frame)
            texture = np.random.RandomState(8)
            with patch.object(task, "DetectHistory", return_value=(True, 0)):
                for tick in range(7):
                    manager.ctx.clock.AdvanceTo(tick * .1)
                    for side in ("my", "op"):
                        box = getattr(task, side + "_card_back_box")
                        if tick != 6:
                            frame[box.top:box.bottom, box.left:box.right, :3] = (120 if tick == 0 else
                                texture.randint(0, 256, (box.height, box.width, 3)))
                    manager.sensors.board_guard.is_dimmed = tick == 1
                    directive = SensorDirective(state_name=state, card_back_pre_game=state == "GameNotStarted",
                        card_back_allow_calibrate=True, history_sampling=True, history_capture_armed=True)
                    task.Sense(frame, tick * .1, directive, FrameObservation(tick * .1))
                    self.assertEqual(bool(manager.sensors.card_backs.my_card_back.size), tick == 6)
                self.assertTrue(manager.sensors.card_backs.op_card_back.size)

    def TestSensorSamplesOnlyOneCharacterSlotAndLeavesOtherFiltersUntouched(self):
        manager, frame, _ = self.Manager()
        manager.ctx.db.recognizer = None
        chars = manager.sensors.characters
        calls = []
        def recognize(handlers, *args, **kwargs):
            calls.append(len(handlers))
            result = []
            for handler in handlers:
                owner = next(task.index for task in chars.slots if handler in task.fallback_handlers)
                handler.quality = 1.25
                result.append((owner, 0, []))
            return result
        engine = manager.logic
        engine.state_name, engine.game_started, engine.turn = "ActionPhase", True, ETurn.My
        with patch("watcher.sensors.cards.CharacterCardHandler.UpdateBatch", side_effect=recognize):
            for tick in range(18):
                manager.ctx.clock.AdvanceTo(tick * .06)
                obs = FrameObservation(tick * .06)
                d = SensorDirective(char_mode="ingame", unknown_char_slots=tuple(i for i, c in enumerate(engine.trackers["Characters"].characters) if c < 0))
                chars.SetFrameBuffer(frame)
                chars.Sense(frame, obs.t, d, obs)
                self.assertEqual(len(obs.char_ingame), 1)
                engine.Step(obs)
        self.assertEqual(engine.trackers["Characters"].characters, list(range(6)))
        self.assertEqual(max(calls), 2)

    def TestFrameManagerObserverTuningAndObservationSink(self):
        manager, frame, events = self.Manager("observer")
        observations = []
        manager.observation_sink = observations.append
        r = manager.sensors
        r.op_played.card_handler.quality = 1.35
        r.my_played.batch_peer = None
        with patch("watcher.sensors.pipeline.prepare_action_batch"), patch.object(r.game_start, "DetectStart", return_value=(False, 100)), \
                patch.object(r.game_over, "DetectGameResult", return_value=(__import__("watcher.sensors.controls", fromlist=["EGameResult"]).EGameResult.Null, 100)), \
                patch.object(r.round_turn, "DetectTurn", return_value=(ETurn.My, 0)), \
                patch.object(r.round_turn, "DetectCurrentRound", return_value=-1), \
                patch.object(r.card_back, "DetectHistory", return_value=(False, 100)), \
                patch.object(r.my_played, "SenseCard", return_value=(-1, 100)), \
                patch.object(r.op_played, "SenseCard", side_effect=lambda *args: (278, 0) if manager.ctx.clock.PerfCounter() < .3 else (-1, 100)), \
                patch.object(r.characters, "SenseInGame", return_value={}), \
                patch("watcher.sensors.tuning.ReadDiceCount", return_value=-1) as read_count, \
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
        self.assertFalse(manager.sensors.tuning.tuning_ring)
        self.assertTrue(all(sample[1] is None and sample[3].ndim == 2 for sample in manager.sensors.tuning.observer_ring))

    def TestSensorProbesFirstDisappearanceAndHonorsGlideDirective(self):
        manager, frame, _ = self.Manager()
        flow = manager.sensors.center
        engine = manager.logic
        for t in (0, .05, .10):
            _, directive = engine.Step(FrameObservation(t, center_count=1,
                center_slots=[(4, 0, None)], center_snapshot_id=7))
        manager.sensors._resized = False
        box = flow._layout_boxes[1][0]
        manager.sensors.center.snapshots[7] = (box, np.zeros((36, 24), np.uint8))
        requested = []
        def probe(snapshot_id, box, thumb, need_flip, need_glide):
            requested.append(need_glide)
            return DepartureProbeObs(.7, 0, 0)
        for name in ("need_game_start", "need_game_over", "need_turn", "need_round", "need_deck",
                     "need_my_played", "need_op_played", "need_card_back", "need_observer_bar", "need_tuning_ring"):
            setattr(directive, name, False)
        directive.char_mode = "none"
        manager.ctx.clock.AdvanceTo(.15)
        with patch.object(flow, "DetectCenterCards", return_value=([], [])), \
                patch.object(manager.sensors.departure, "_ProbeDeparture", side_effect=probe):
            obs = manager.sensors.Sense(frame, .15, None, directive)
            self.assertIn(7, obs.departure_probes)
            _, directive = engine.Step(obs)
            self.assertFalse(directive.departure_probes[0].need_glide)
            manager.sensors.departure.Sense(frame, .2, directive, FrameObservation(.2))
        self.assertEqual(requested, [True, False])

    def TestSameFrameTurnSensingAndIneligibleSideSkipping(self):
        manager, frame, _ = self.Manager()
        r = manager.sensors
        d = SensorDirective(state_name="ActionPhase", need_game_start=False, need_round=False,
                            need_card_back=False, need_observer_bar=False)
        order = []
        with patch("watcher.sensors.pipeline.prepare_action_batch"), patch.object(r.round_turn, "DetectTurn", side_effect=lambda: (order.append("turn") or ETurn.My, 0)), \
                patch.object(r.my_played, "SenseCard", side_effect=lambda *args: (order.append("my") or 4, 0)) as my, \
                patch.object(r.op_played, "SenseCard") as op:
            obs = manager.sensors.Sense(frame, 0, None, d)
        self.assertEqual(order, ["turn", "my"])
        self.assertEqual(obs.my_played[0], 4)
        op.assert_not_called()
        self.assertEqual(manager.logic.trackers["Played"].my_played.filter._records, {})

    def TestResizeAndDirectiveSynchronization(self):
        manager, frame, _ = self.Manager()
        manager.logic.round = 4
        self.assertTrue(manager.logic.CurrentDirective().card_back_allow_calibrate)
        manager.logic.state_name = "StartingHand"
        self.assertEqual(manager.logic.CurrentDirective().state_name, "StartingHand")
        back = np.ones((12, 8), np.uint8)
        manager.sensors.card_backs.my_card_back = back
        self.assertIs(manager.sensors.card_backs.my_card_back, back)
        manager.logic.trackers["CardFlow"].signal_queue.append(object())
        manager.logic.trackers["Tuning"].pending_confirm = (0, 0, 0)
        manager.Resize(640, 360)
        self.assertEqual(manager.logic.directive.state_name, manager.logic.state_name)
        self.assertIs(manager.logic.CurrentDirective(), manager.logic.directive)
        self.assertFalse(manager.logic.trackers["CardFlow"].signal_queue)
        self.assertIsNone(manager.logic.trackers["Tuning"].pending_confirm)
        d = SensorDirective(need_game_start=False, need_round=False, need_turn=False,
                            need_card_back=False, need_observer_bar=False)
        self.assertTrue(manager.sensors.Sense(frame, 0, None, d).resized)
        self.assertFalse(manager.sensors.Sense(frame, .1, None, d).resized)
        stored = manager.sensors.card_backs.my_card_back
        d.dirty_invalidate = True
        manager.sensors.Sense(frame, .2, None, d)
        self.assertIs(manager.sensors.card_backs.my_card_back, stored)

    def TestPreviewStrictEpochAndSlowDragWindow(self):
        manager, _, _ = self.Manager()
        crop = np.zeros((144, 96, 3), np.uint8)
        manager.sensors.tuning.frozen_previews = [(0.5, crop, None, None)]
        result = SimpleNamespace(card_id=44, details={"l2": .9})
        with patch.object(manager.db, "RecognizeCards", return_value=[result]) as recognize:
            self.assertEqual(manager.sensors.ResolveTuningPreview(.5, 1.9), -1)
            recognize.assert_not_called()
            self.assertEqual(manager.sensors.ResolveTuningPreview(.49, 1.9), 44)
            self.assertEqual(manager.sensors.ResolveTuningPreview(.49, 2.31), -1)

    def TestPass1FixesHistoryUnconfirmedStaleThumbDeferredFreezeAndSingleProbe(self):
        # 1) Single History hit + miss must NOT commit backs in StartingHand.
        manager, frame, _ = self.Manager()
        manager.logic.state_name = "StartingHand"
        manager.logic.round = 0
        manager.logic.turn = ETurn.Null
        rng = np.random.RandomState(42)
        cb = manager.sensors.card_back
        for side in ("my", "op"):
            box = getattr(cb, side + "_card_back_box")
            frame[box.top:box.bottom, box.left:box.right, :3] = rng.randint(0, 256, (box.height, box.width, 3))
        hits = iter([(True, 0.0), (False, 100.0)])
        with patch.object(cb, "DetectHistory", side_effect=lambda: next(hits)):
            manager.ctx.clock.AdvanceTo(0.0)
            manager.OnFrameArrived(frame)
            manager.ctx.clock.AdvanceTo(0.06)
            manager.OnFrameArrived(frame)
        self.assertEqual(manager.sensors.card_backs.my_card_back.size, 0)
        self.assertEqual(manager.logic.state_name, "StartingHand")

        # 2) Deferred baseline freeze must use entry_t (1.04), rejecting sample at 0.90 (> 1.04 - 0.15 = 0.89).
        manager2, frame2, _ = self.Manager(mode="self")
        manager2.sensors.tuning._preview_valid_after = 0.84
        manager2.sensors.tuning.tuning_ring.append((0.90, None, np.zeros((16, 96, 3), np.float32), np.zeros((20, 20), np.uint8)))
        d = SensorDirective(state_name="ActionPhase", need_game_start=False, need_round=False,
                            need_turn=False, need_card_back=False, need_observer_bar=False,
                            freeze_dice_baseline_before_s=0.40, freeze_dice_entry_t=1.04)
        manager2.sensors.Sense(frame2, 1.06, None, d)
        self.assertIsNone(manager2.sensors.tuning.pre_dice_lab)

        # 3) New center episode must mint fresh snapshot even when its distance is worse than old episode.
        manager3, frame3, _ = self.Manager()
        box = CropBox(200, 100, 260, 190)
        d3 = SensorDirective(state_name="ActionPhase", need_game_start=False, need_round=False,
                             need_turn=False, need_card_back=False, need_observer_bar=False,
                             need_center=True, center_respect_board_guard=False, center_best_dists={})
        handler = SimpleNamespace(quality=None)
        with patch.object(manager3.sensors.center, "DetectCenterCards", return_value=([box], [1])), \
             patch.object(manager3.sensors.center, "_RecognizeCenterSlots", return_value=([handler], [(4, 1.0, 0)])):
            obs1 = manager3.sensors.Sense(frame3, 0.1, None, d3)
        # Logic cleared _best_slots -> center_best_dists={} again; card 5 with dist=10.0 gets a NEW snapshot ID.
        with patch.object(manager3.sensors.center, "DetectCenterCards", return_value=([box], [1])), \
             patch.object(manager3.sensors.center, "_RecognizeCenterSlots", return_value=([handler], [(5, 10.0, 0)])):
            obs2 = manager3.sensors.Sense(frame3, 0.5, None, d3)
        self.assertIsNotNone(obs1.center_snapshot_id)
        self.assertIsNotNone(obs2.center_snapshot_id)
        self.assertNotEqual(obs1.center_snapshot_id, obs2.center_snapshot_id)

        # 4) FrameManager.OnFrameArrived must invoke _ProbeDeparture ONCE per tick, not twice.
        manager4, frame4, _ = self.Manager()
        manager4.sensors.center.snapshots[9] = (box, np.zeros((36, 24), np.uint8))
        info = manager4.logic.trackers["CardFlow"].SignalInfo(1, 0.0, 0.1, [4], True)
        info.t_disappear = 0.1
        info.snapshot_id = 9
        manager4.logic.trackers["CardFlow"].signal_queue.append(info)
        manager4.logic.CurrentDirective()
        with patch.object(manager4.sensors.departure, "_ProbeDeparture", return_value=DepartureProbeObs(0, 0, 0)) as probe_mock:
            manager4.ctx.clock.AdvanceTo(0.2)
            manager4.OnFrameArrived(frame4)
        self.assertEqual(probe_mock.call_count, 1)

    def TestRollbackMintFreshSnapshotAndSchedulesDepartureProbes(self):
        manager, frame, _ = self.Manager()
        manager.sensors.card_backs.my_card_back = np.ones((20, 12), np.uint8)
        manager.sensors.card_backs.op_card_back = np.ones((20, 12), np.uint8)
        box = CropBox(200, 100, 260, 190)
        handler = SimpleNamespace(quality=None)
        # Confirm card 4 at distance 1 over t=0.00, 0.05, 0.10.
        with patch.object(manager.sensors.center, "DetectCenterCards", return_value=([box], [1])), \
             patch.object(manager.sensors.center, "_RecognizeCenterSlots", return_value=([handler], [(4, 1.0, 0)])):
            for t in (0.00, 0.05, 0.10):
                manager.ctx.clock.AdvanceTo(t)
                manager.OnFrameArrived(frame)
        # Roll back to t=0.01 with card 5 at worse distance 10 -> must still mint a valid snapshot and schedule probes.
        with patch.object(manager.sensors.center, "DetectCenterCards", return_value=([box], [1])), \
             patch.object(manager.sensors.center, "_RecognizeCenterSlots", return_value=([handler], [(5, 10.0, 0)])):
            for t in (0.01, 0.06, 0.11):
                manager.ctx.clock.AdvanceTo(t)
                manager.OnFrameArrived(frame)
        self.assertIsNotNone(manager.logic.trackers["CardFlow"]._active_info)
        self.assertIsNotNone(manager.logic.trackers["CardFlow"]._active_info.snapshot_id)
        self.assertEqual(len(manager.logic.directive.departure_probes), 1)

    def TestEntryOriginDistinguishesLowerAndUpperCorridors(self):
        manager, _, _ = self.Manager()
        dep = manager.sensors.departure
        rng = np.random.RandomState(7)
        thumb = rng.randint(30, 230, (36, 24), dtype=np.uint8)
        manager.sensors.center.snapshots[99] = (CropBox(280, 120, 360, 240), thumb)
        # Empty ring must return unknown so pure-logic fallback stays safe.
        self.assertEqual(dep.ResolveEntryOrigin(1.0, 99), "unknown")
        _, _, col_w, col_h, c_mid_y = dep._entry_geom
        card = cv2.resize(thumb, dep.ENTRY_THUMB_SIZE, interpolation=cv2.INTER_AREA)
        ch, cw = card.shape
        cx = (col_w - cw) // 2
        # Lower corridor rise -> "my".
        dep._entry_ring.clear()
        for ts in (0.75, 0.85, 0.92):
            col = np.full((col_h, col_w), 90, dtype=np.uint8)
            y0 = min(col_h - ch, int(round(c_mid_y)) + 5)
            col[y0:y0 + ch, cx:cx + cw] = card
            dep._entry_ring.append((ts, col))
        self.assertEqual(dep.ResolveEntryOrigin(1.0, 99), "my")
        # Lower corridor rise with a slight 5px bounce overshoot above center -> still "my".
        dep._entry_ring.clear()
        for ts, dy in ((0.75, 8), (0.85, 5), (0.92, -5)):
            col = np.full((col_h, col_w), 90, dtype=np.uint8)
            y0 = max(0, min(col_h - ch, int(round(c_mid_y - ch * 0.5)) + dy))
            col[y0:y0 + ch, cx:cx + cw] = card
            dep._entry_ring.append((ts, col))
        self.assertEqual(dep.ResolveEntryOrigin(1.0, 99), "my")
        # Upper corridor descent -> "op".
        dep._entry_ring.clear()
        for ts in (0.75, 0.85, 0.92):
            col = np.full((col_h, col_w), 90, dtype=np.uint8)
            y0 = max(0, int(round(c_mid_y)) - ch - 5)
            col[y0:y0 + ch, cx:cx + cw] = card
            dep._entry_ring.append((ts, col))
        self.assertEqual(dep.ResolveEntryOrigin(1.0, 99), "op")
        # Card sitting statically in bottom resting-hand strip (y > 0.84) must not trigger "my".
        dep._entry_ring.clear()
        for ts in (0.75, 0.85, 0.92):
            col = np.full((col_h, col_w), 90, dtype=np.uint8)
            y0 = col_h - ch
            col[y0:y0 + ch, cx:cx + cw] = card
            dep._entry_ring.append((ts, col))
        self.assertEqual(dep.ResolveEntryOrigin(1.0, 99), "op")
        # Blank bright ring with >= 2 frames (neither corridor) -> "op" (never fabricate my discard).
        dep._entry_ring.clear()
        for ts in (0.80, 0.90):
            dep._entry_ring.append((ts, np.full((col_h, col_w), 90, dtype=np.uint8)))
        self.assertEqual(dep.ResolveEntryOrigin(1.0, 99), "op")

    def TestEntryOriginMultiResolutionAndRedCardBgra(self):
        from watcher.logic.observation import FrameObservation, SensorDirective
        manager, _, _ = self.Manager()
        dep = manager.sensors.departure
        rng = np.random.default_rng(11)
        # Red-channel-rich card art (flat green channel) to verify BGRA grayscale anti-aliased sampling across 720p..4K.
        base_r = rng.integers(30, 240, size=(180, 120), dtype=np.uint8)
        base_r = cv2.GaussianBlur(base_r, (7, 7), 0)
        card_bgra = np.zeros((180, 120, 4), dtype=np.uint8)
        card_bgra[:, :, 2] = base_r
        card_bgra[:, :, 1] = 60
        card_bgra[:, :, 0] = 40
        card_bgra[:, :, 3] = 255
        thumb = cv2.cvtColor(cv2.resize(card_bgra, (24, 36), interpolation=cv2.INTER_AREA), cv2.COLOR_BGRA2GRAY)
        directive = SensorDirective(need_center=True)
        for width, height in ((1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)):
            dep.OnResize(width, height, ERatioType.E16_9)
            anchor = dep.ResolveRegion(ERegionType.FlowAnchor, width, height, ERatioType.E16_9)
            cw, ch = anchor.width, anchor.height
            scaled = cv2.resize(card_bgra, (cw, ch), interpolation=cv2.INTER_AREA)
            for ts, y_frac in ((0.72, 0.62), (0.80, 0.56), (0.88, 0.50)):
                frame = np.full((height, width, 4), (40, 60, 50, 255), dtype=np.uint8)
                x0 = (width - cw) // 2
                y0 = max(0, min(height - ch, int(round(height * y_frac - ch * 0.5))))
                frame[y0:y0 + ch, x0:x0 + cw] = scaled
                obs = FrameObservation(t=ts, center_count=0, board_dimmed=False)
                dep.Sense(frame, ts, directive, obs)
            manager.sensors.center.snapshots[7] = (anchor, thumb)
            self.assertEqual(dep.ResolveEntryOrigin(1.0, 7), "my", f"Failed at {width}x{height}")

    def TestDeckFlowDetectsBuffedOverlayDrawAndRejectsBackground(self):
        from watcher.sensors.cards import DeckFlowSensor
        manager, _, _ = self.Manager()
        sensor = manager.sensors.deck
        sensor.OnResize(1920, 1080, ERatioType.E16_9)
        crop = sensor.my_deck_crop
        # High-contrast structured synthetic card back placed inside my_deck_crop.
        cb_h, cb_w = int(round(crop.height * 0.45)), int(round(crop.height * 0.30))
        yy, xx = np.mgrid[0:cb_h, 0:cb_w]
        back = (((xx // 6 + yy // 6) % 2) * 140 + 40).astype(np.uint8)
        sensor.card_backs.my_card_back = back
        frame = np.full((1080, 1920, 3), 24, dtype=np.uint8)
        sensor.frame_buffer = frame
        self.assertIsNone(sensor.DetectDeckPosition(False))

        # Place card back with a bright cost-reduction buff overlay dropping NCC into (0.62, 0.80).
        buffed = back.copy()
        buffed[cb_h // 3 : (cb_h * 2) // 3, cb_w // 3 : cb_w // 3 + max(3, cb_w // 5)] = 250
        y0 = crop.top + (crop.height - cb_h) // 2
        x0 = crop.left + 30
        frame[y0:y0 + cb_h, x0:x0 + cb_w] = np.repeat(buffed[:, :, None], 3, axis=2)
        manager.sensors.dirty_gate.Invalidate()
        compact = cv2.resize(frame[crop.top:crop.bottom, crop.left:crop.right],
                             sensor.deck_dst_size, interpolation=cv2.INTER_LINEAR)
        gray = cv2.cvtColor(compact, cv2.COLOR_BGR2GRAY)
        sensor._IsCardBackValid(False)
        score = float(cv2.minMaxLoc(cv2.matchTemplate(
            gray, sensor.card_backs.my_card_back_scaled, cv2.TM_CCOEFF_NORMED))[1])
        self.assertGreater(score, DeckFlowSensor.DECK_MATCH_THRESHOLD)
        self.assertLess(score, 0.80)
        detected_x = sensor.DetectDeckPosition(False)
        self.assertIsNotNone(detected_x)

    def TestGameStartRejectsSmallPopupVsAndAcceptsFullVs(self):
        manager, _, _ = self.Manager()
        sensor = manager.sensors.game_start
        sensor.OnResize(1920, 1080, ERatioType.E16_9)
        box = sensor.crop_box
        with patch.object(sensor, "MatchBanner", return_value=("game_start", 1.7)) as match_mock:
            # Small ~38% matchmaking popup VS must be rejected before MatchBanner.
            small = np.full((1080, 1920, 3), 65, dtype=np.uint8)
            sw, sh = round(box.width * 0.38), round(box.height * 0.38)
            sx = box.left + (box.width - sw) // 2
            sy = box.top + (box.height - sh) // 2
            small[sy:sy + sh, sx:sx + sw] = 220
            sensor.frame_buffer = small
            hit, dist = sensor.DetectStart()
            self.assertFalse(hit)
            self.assertEqual(dist, 100.0)
            match_mock.assert_not_called()

            # Full-size ~96% real VS loading banner must pass through to MatchBanner.
            full = np.full((1080, 1920, 3), 180, dtype=np.uint8)
            fw, fh = round(box.width * 0.96), round(box.height * 0.95)
            fx = box.left + (box.width - fw) // 2
            fy = box.top + (box.height - fh) // 2
            full[fy:fy + fh, fx:fx + fw] = 252
            sensor.frame_buffer = full
            hit, dist = sensor.DetectStart()
            self.assertTrue(hit)
            self.assertEqual(dist, 1.7)
            match_mock.assert_called_once()

    def TestDownGlideRejectsStaticCorridorMatchAndPreservesMovingCard(self):
        from watcher.sensors.cards import _extract_glide_corridor
        manager, _, _ = self.Manager()
        dep = manager.sensors.departure
        center = manager.sensors.center
        h, w = 720, 1280
        box = CropBox(571, 241, 709, 477)
        rng = np.random.default_rng(7)
        thumb = cv2.resize(rng.integers(25, 235, (18, 12), dtype=np.uint8), (24, 36))
        static_frame = np.full((h, w, 3), 45, dtype=np.uint8)
        # Place a static background texture matching the card at scale 0.50 in the lower corridor.
        sw, sh = box.width // 2, box.height // 2
        patch = cv2.resize(thumb, (sw, sh))
        static_frame[510:510 + sh, 640:640 + sw] = patch[:, :, None]
        center.snapshots[11] = (box, thumb)
        center.corridor_baselines[11] = _extract_glide_corridor(static_frame, box)
        dep.SetFrameBuffer(static_frame)
        self.assertEqual(dep._ProbeDeparture(11, box, thumb, False, True).down_glide, 0.0)
        # Moving card appearing at a fresh location inside the corridor must still score high.
        moving_frame = static_frame.copy()
        gw, gh = round(box.width * 0.65), round(box.height * 0.65)
        moving_frame[490:490 + gh, 470:470 + gw] = cv2.resize(thumb, (gw, gh))[:, :, None]
        dep.SetFrameBuffer(moving_frame)
        self.assertGreater(dep._ProbeDeparture(11, box, thumb, False, True).down_glide, 0.65)

    def TestTuningGlowFilterAndDelayedConfirmWindow(self):
        from watcher.sensors.tuning import _compare_dice
        manager, _, _ = self.Manager(mode="self")
        ts = manager.sensors.tuning
        # Build realistic non-flat RightDice strips: dark borders + distinct bright die interiors.
        clean = np.full((96, 16, 3), (74.0, 129.0, 134.0), dtype=np.float32)
        for i in range(8):
            clean[i * 12 + 2:i * 12 + 10, 4:12] = (145.0, 120.0, 110.0)
        glow = clean.copy()
        glow[:, :2, 0] += 65.0
        glow[:, -2:, 0] += 65.0
        glow[:, :2, 2] += 25.0
        glow[:, -2:, 2] += 25.0
        glow[:, 2:-2, 0] += 40.0
        glow[:, 2:-2, 2] += 15.0
        # Global sidebar glow mismatch must be rejected as (0.0, 0.0).
        self.assertEqual(_compare_dice(glow, clean), (0.0, 0.0))
        # Single die conversion (slot 6 turns bright/warm) must be strongly detected.
        tuned = clean.copy()
        tuned[74:82, 4:12] = (230.0, 135.0, 165.0)
        frac, mean = _compare_dice(clean, tuned)
        self.assertGreater(frac, 0.12)
        self.assertGreater(mean, 6.0)
        # Border EMA + glow detector must mark glowing drag frames and keep clean fallback.
        ts._UpdateBorderBaseline(clean)
        self.assertFalse(ts._IsSidebarGlow(clean))
        self.assertTrue(ts._IsSidebarGlow(glow))
        # Logic layer: delayed confirmation at exit_t + 1.0s succeeds; count increase is rejected.
        engine = manager.logic
        engine.state_name = "ActionPhase"
        engine.turn = ETurn.My
        self.assertFalse(engine.trackers["Tuning"]._DiceStatsChanged(0.20, 12.0, 8, 9))
        self.assertTrue(engine.trackers["Tuning"]._DiceStatsChanged(0.20, 12.0, 8, 8))
        resolve = lambda *args, **kwargs: 44
        engine.Step(FrameObservation(1.0, board_calibrated=True, board_dimmed=True, tuning_chevron_score=0.9), resolve)
        engine.Step(FrameObservation(1.2, board_calibrated=True), resolve)
        # First check at +0.25s sees unchanged dice -> stays pending instead of giving up.
        _, d = engine.Step(FrameObservation(1.46, board_calibrated=True), resolve)
        self.assertIsNotNone(d.eval_dice_change_token)
        events, _ = engine.Step(FrameObservation(1.48, board_calibrated=True, has_pre_dice=True,
            dice_visible=True, dice_delta_frac=0.0, dice_delta_mean=2.0, pre_dice_count=8, post_dice_count=8), resolve)
        self.assertEqual(events, [])
        self.assertIsNotNone(engine.trackers["Tuning"].pending_confirm)
        # Delayed conversion arrives at +0.9s -> confirms cleanly.
        _, d2 = engine.Step(FrameObservation(2.10, board_calibrated=True), resolve)
        self.assertIsNotNone(d2.eval_dice_change_token)
        events2, _ = engine.Step(FrameObservation(2.12, board_calibrated=True, has_pre_dice=True,
            dice_visible=True, dice_delta_frac=0.22, dice_delta_mean=15.0, pre_dice_count=8, post_dice_count=8), resolve)
        self.assertEqual(len(events2), 1)
        self.assertEqual(events2[0].payload, {"cards": [44], "reason": "tuned"})
        self.assertIsNone(engine.trackers["Tuning"].pending_confirm)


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
