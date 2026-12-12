"""Center layout, preprocessing, handoff and stable-slot regression coverage."""

import os
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)

import cv2
import numpy as np
from watcher.engine.clock import VirtualClock
from watcher.engine.context import RuntimeContext
from watcher.cv.recognition import L1_SIZE, RecognitionResult, action_center_mask, extract_l1, extract_l1_lab, extract_l1_labs_batch, safe_mask, vector_from_lab, vectors_from_labs_batch
from watcher.db import CardDatabase
from watcher.enums import EAnnType, EGameEvent, ERatioType
from watcher.cv.feature import ActionCardHandler, CropBox, ExtractFeature_Control_Grayed, ExtractFeature_Digit_Binalized, PHash_D
from watcher.cv.regions import GetRatioType
from watcher.sensors.cards import CenterLayoutSensor
from watcher.sensors.dirty_gate import DirtyGate
from watcher.logic import GameStateMachine, FrameObservation, SensorDirective
from watcher.sensors.controls import GameOverSensor
from watcher.sensors.controls import GamePhaseSensor
from watcher.sensors.controls import RoundTurnSensor
from pipeline import config, sources
from pipeline.test_pipeline import fake_database
from test_cv_engine import make_art, make_recognizer


def make_context(db=None):
    ctx = RuntimeContext(db=fake_database() if db is None else db, clock=VirtualClock(),
                         event_sink=lambda *args: None)
    ctx.cfg.dirty_roi_gating = False
    ctx.cfg.DEBUG = False
    ctx.cfg.DEBUG_SAVE = False
    return ctx


def make_task(ctx=None, task_type=CenterLayoutSensor, **kwargs):
    task = task_type(ctx=make_context() if ctx is None else ctx)
    task.dirty_gate = DirtyGate(task.ctx.clock)
    task.OnResize(1920, 1080, ERatioType.E16_9)
    task.frame_buffer = np.zeros((1080, 1920, 4), np.uint8)
    return task


def sense_center(sensor):
    t = sensor.ctx.clock.PerfCounter()
    obs = FrameObservation(t)
    sensor.Sense(sensor.frame_buffer, t, SensorDirective(need_center=True), obs)
    return obs


class PreprocessingTests(unittest.TestCase):
    def TestDigitHasCompactCubicThenFloatAreaMeanHash(self):
        binary = (np.random.default_rng(17).random((54, 39)) > 0.6).astype(np.uint8) * 255
        compact = cv2.resize(binary, (32, 32), interpolation=cv2.INTER_CUBIC).astype(np.float32)
        expected = cv2.resize(compact, (10, 10), interpolation=cv2.INTER_AREA)
        with patch('watcher.cv.feature.cv2.resize', wraps=cv2.resize) as resize:
            actual = ExtractFeature_Digit_Binalized(binary)
        self.assertEqual(resize.call_count, 2)
        self.assertEqual([call.args[1] for call in resize.call_args_list], [(32, 32), (10, 10)])
        self.assertEqual([call.kwargs['interpolation'] for call in resize.call_args_list],
                         [cv2.INTER_CUBIC, cv2.INTER_AREA])
        self.assertEqual([call.args[0].dtype for call in resize.call_args_list], [np.uint8, np.float32])
        np.testing.assert_array_equal(actual, (expected > expected.mean()).ravel())

    def TestControlKeepsFloatResizeAndLegacyDctBits(self):
        gray = np.random.default_rng(1).integers(0, 256, (160, 230), dtype=np.uint8)
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        expected = PHash_D(binary.astype(np.float32) / 255.0, hash_size=10).hash.flatten()
        with patch('watcher.cv.feature.cv2.resize', wraps=cv2.resize) as resize:
            actual = ExtractFeature_Control_Grayed(gray)
        self.assertEqual(resize.call_count, 1)
        self.assertEqual(resize.call_args.args[0].dtype, np.float32)
        np.testing.assert_array_equal(resize.call_args.args[0], binary.astype(np.float32))
        np.testing.assert_array_equal(actual, expected)

    def TestGameOverSingleGrayConversionAndLegacyCrop(self):
        task = make_task(task_type=GameOverSensor)
        box = task.crop_box
        image = task.frame_buffer[box.top:box.bottom, box.left:box.right]
        image[15:45, 10:120, :3] = 255
        content, valid = task.CropMainContent(image, ctx=task.ctx)
        self.assertTrue(valid)
        self.assertTrue(np.shares_memory(content, image))
        with patch('watcher.sensors.controls.cv2.cvtColor', wraps=cv2.cvtColor) as convert:
            task.DetectGameResult()
        self.assertEqual(convert.call_count, 1)
        task.ctx.cfg.DEBUG_SAVE = True
        with patch('watcher.sensors.controls.SaveImage') as save:
            task.DetectGameResult()
        np.testing.assert_array_equal(save.call_args.args[0], content)
        self.assertEqual(save.call_args.args[0].shape[2], 4)

    def TestPoolIdentityAndCleanResizeForBothTasks(self):
        for task_type in (CenterLayoutSensor, CenterLayoutSensor):
            task = make_task(task_type=task_type)
            first = task._Handlers(task._layout_boxes[5])
            first[0].quality, first[0].details = 1.25, {'l2': .95}
            task.Reset()
            second = task._Handlers(task._layout_boxes[2])
            self.assertIs(first[0], second[0])
            self.assertEqual((second[0].quality, second[0].details), (0.0, {}))
            self.assertEqual(len(task._handler_pool), 10)
            self.assertEqual(len(task._Handlers([task._layout_boxes[1][0]] * 11)), 11)
            self.assertIs(first[0], task._handler_pool[0])

    def TestBothTasksReusePoolAcrossTicks(self):
        for task_type, options in ((CenterLayoutSensor, {}), (CenterLayoutSensor, {})):
            task = make_task(task_type=task_type, **options)
            task.DetectCenterCards = lambda read_costs=True: (task._layout_boxes[2], [-1, -1])
            seen = []
            def update(handlers, *args, **kwargs):
                seen.append(tuple(id(handler) for handler in handlers))
                return [(-1, 100.0, {}) for _ in handlers]
            with patch.object(ActionCardHandler, 'UpdateBatch', side_effect=update):
                sense_center(task)
                task.ctx.clock.AdvanceTo(.02)
                sense_center(task)
            self.assertEqual(seen[0], seen[1])


class HandoffTests(unittest.TestCase):
    def TestBatchLabTilesMatchSinglesWithOneConversion(self):
        art = make_art()
        images = [art, cv2.cvtColor(make_art(2), cv2.COLOR_BGR2BGRA), art[::2, ::2],
                  art.astype(np.float32), None, np.ones((1, 1, 3), np.uint8),
                  np.full(art.shape, np.nan, np.float32)]
        for kind in ('action', 'char', 'char_ingame'):
            expected = [extract_l1_lab(image, kind) for image in images]
            with patch('watcher.cv.recognition.cv2.cvtColor', wraps=cv2.cvtColor) as convert, \
                    patch('watcher.cv.recognition.cv2.resize', wraps=cv2.resize) as resize:
                actual = extract_l1_labs_batch(images, kind)
            self.assertEqual(convert.call_count, 1)
            self.assertEqual(resize.call_count, 4)
            for single, batched in zip(expected, actual):
                if single is None:
                    self.assertIsNone(batched)
                else:
                    np.testing.assert_array_equal(batched, single)
        with patch('watcher.cv.recognition.cv2.cvtColor', side_effect=AssertionError('Empty batch')):
            self.assertEqual(extract_l1_labs_batch([]), [])
            self.assertEqual(extract_l1_labs_batch([None]), [None])

    def TestBatchVectorsMatchSinglesAndKeepZeroEnergySafety(self):
        labs = list(extract_l1_labs_batch([make_art(i) for i in range(6)]))
        labs += [None, np.full((24, 16, 3), [0, 128, 128], np.uint8),
                 np.full((24, 16, 3), np.nan, np.float32)]
        for mask in (action_center_mask(), safe_mask('action', L1_SIZE),
                     safe_mask('char', L1_SIZE), safe_mask('char_ingame', L1_SIZE)):
            expected = np.stack([vector_from_lab(lab, mask) for lab in labs])
            actual = vectors_from_labs_batch(labs, mask)
            self.assertEqual(actual.dtype, np.float32)
            self.assertTrue(np.isfinite(actual).all())
            np.testing.assert_allclose(actual, expected, rtol=2e-6, atol=1e-7)
            np.testing.assert_array_equal(actual[-3:], 0)
            self.assertEqual(vectors_from_labs_batch([], mask).shape, (0, int(mask.sum()) * 3))

    def TestSharedLabAndCanonicalCenterDescriptor(self):
        image = make_art()
        recognizer = make_recognizer([image, make_art(2)])
        self.assertEqual(recognizer.action_center_l1.shape, (2, 864))
        self.assertEqual(recognizer.action_center_l1.dtype, np.float32)
        with patch('watcher.cv.recognition.cv2.resize', wraps=cv2.resize) as resize, \
                patch('watcher.cv.recognition.cv2.cvtColor', wraps=cv2.cvtColor) as convert:
            lab = extract_l1_lab(image)
            full = vector_from_lab(lab, safe_mask('action', L1_SIZE))
            overlap = vector_from_lab(lab, action_center_mask())
        self.assertEqual((resize.call_count, convert.call_count), (1, 1))
        self.assertEqual(overlap.shape, (864,))
        np.testing.assert_array_equal(full, extract_l1(image))
        expected = vector_from_lab(cv2.resize(recognizer.templates['action_l2'][0], L1_SIZE,
                                              interpolation=cv2.INTER_AREA), action_center_mask())
        np.testing.assert_array_equal(expected, recognizer.action_center_l1[0])

    def TestPrecomputedSkipsExtractionIncludingScaleRetry(self):
        image = make_art()
        engine = make_recognizer([image, make_art(2)])
        vector = extract_l1(image)
        sims = engine.templates['action_l1'] @ vector
        rejected = RecognitionResult(-1, 25.0, 0.0, {'reason': 'margin', 'l1': .9, 'l2': .8})
        accepted = RecognitionResult(0, 5.0, 1.25, {'l2': .95, 'margin': .2})
        with patch('watcher.cv.recognition.extract_l1', side_effect=AssertionError('Duplicate L1')), \
                patch.object(engine, '_Recognize', side_effect=[rejected, accepted]) as recognize:
            result = engine.RecognizeBatch([image], ['action'], precomputed_l1=[(vector, sims)])[0]
        self.assertIs(result, accepted)
        self.assertEqual(recognize.call_args.kwargs['scale'], 1.20)
        self.assertIs(recognize.call_args.args[2], sims)

    def TestInvalidOrPartialHandoffUsesNormalExtraction(self):
        image = make_art()
        engine = make_recognizer([image])
        vector = extract_l1(image)
        for entry in (None, (np.zeros_like(vector), np.ones(1)), (vector, np.array([np.nan]))):
            with patch('watcher.cv.recognition.extract_l1_labs_batch', wraps=extract_l1_labs_batch) as extract:
                engine.RecognizeBatch([image], ['action'], precomputed_l1=[entry])
            self.assertEqual(extract.call_count, 1)
        with self.assertRaises(ValueError):
            engine.RecognizeBatch([image], ['action'], precomputed_l1=[])

    def TestFourArgumentDatabaseCompatibility(self):
        db = SimpleNamespace(RecognizeCards=lambda images, kinds, events, costs: [
            RecognitionResult(3, 8.0, 1.25, {}) for _ in images])
        handler = ActionCardHandler()
        handler.OnResize(CropBox(0, 0, 20, 30))
        result = handler.UpdateBatch([handler], np.zeros((30, 20, 4), np.uint8), db)
        self.assertEqual(result[0][0], 3)

    def TestNegativeCostNeverAddsClusterBonus(self):
        images = [make_art(1), make_art(2)]
        engine = make_recognizer(images, {'0': {'members': [0, 1], 'patches': [[20, 30, 30, 40]]}})
        engine.data['actions'][1]['cost'] = [-1]
        with patch('watcher.cv.recognition.score_l2_batch',
                   side_effect=lambda search, templates, kind, *args: [(.90, template, (0, 0)) for template in templates]), \
                patch('watcher.cv.recognition.score_patch', return_value=.90):
            unknown = engine._Recognize(images[0], 'action', np.array([1., .99]), None, -1)
            absent = engine._Recognize(images[0], 'action', np.array([1., .99]), None, None)
        self.assertEqual(unknown, absent)
        self.assertEqual(unknown.card_id, -1)

    def TestCacheRequiresFrameIdentityExactBoxesAndSingleConsumption(self):
        task = make_task()
        boxes = task._layout_boxes[2]
        vectors = [np.ones(4), np.ones(4)]
        def fill():
            task._last_l1_cache = (task.frame_buffer, tuple(task._BoxKey(b) for b in boxes), vectors, vectors)
        fill()
        self.assertIsNone(task._ConsumePrecomputedL1(task.frame_buffer.copy(), boxes))
        fill()
        self.assertIsNone(task._ConsumePrecomputedL1(task.frame_buffer, task._layout_boxes[1]))
        fill()
        self.assertEqual(len(task._ConsumePrecomputedL1(task.frame_buffer, boxes)), 2)
        self.assertIsNone(task._ConsumePrecomputedL1(task.frame_buffer, boxes))
        for reset in (task.Reset, lambda: task.OnResize(1920, 1080, ERatioType.E16_9), task.DetectCenterCards):
            fill(); reset()
            self.assertIsNone(task._last_l1_cache)


class LayoutTests(unittest.TestCase):
    def TestOuterEdgesMatchFullExpansionWithFewerBoxes(self):
        for count in (0, 5):
            task = make_task()
            task._center_l1 = task._center_l1_T = np.ones((1, 1), np.float32)
            task.db.recognizer = None
            task.db.templates['action_l1'] = np.zeros((1, 1044), np.float32)
            task._action_l1_T = np.ascontiguousarray(task.db.templates['action_l1'].T)
            values = {task._BoxKey(box): .55 for box in task._sentinel_boxes}
            if count:
                values.update({task._BoxKey(box): .95 for box in task._layout_boxes[count]})
            admitted = [n for n in range(1, 11) if values.get(
                task._BoxKey(task._layout_boxes[n][n // 2]), 0.) >= (.66 if n <= 4 else .52)]
            full_keys = {task._BoxKey(box) for n in admitted for box in task._layout_boxes[n]}
            full_keys.update(task._BoxKey(box) for box in task._sentinel_boxes)
            valid = []
            for n in admitted:
                row = np.array([values.get(task._BoxKey(box), 0.) for box in task._layout_boxes[n]])
                if row.mean() >= .74 and row.min() >= .52 and np.count_nonzero(row >= .66) >= n - (n >= 5):
                    valid.append((np.maximum(0., row - .64).sum(), n))
            full_count = max(valid)[1] if valid else 0
            evaluated = []
            def labs(images, kind="action"):
                result = []
                for image in images:
                    y, x_bytes = divmod(image.ctypes.data - task.frame_buffer.ctypes.data,
                                       task.frame_buffer.strides[0])
                    x = x_bytes // 4
                    key = (x, y, x + image.shape[1], y + image.shape[0])
                    evaluated.append(key)
                    result.append(values.get(key, 0.))
                return result
            def vectors(labs, mask, flat_indices=None):
                return (np.array(labs, np.float32)[:, None] if mask.sum() == 288
                        else np.zeros((len(labs), 1044), np.float32))
            with patch('watcher.sensors.cards.extract_l1_labs_batch', side_effect=labs), \
                    patch('watcher.sensors.cards.vectors_from_labs_batch', side_effect=vectors), \
                    patch.object(task, '_ReadCost', return_value=2):
                boxes, costs = task.DetectCenterCards()
            self.assertEqual([task._BoxKey(box) for box in boxes],
                             [task._BoxKey(box) for box in task._layout_boxes.get(full_count, [])])
            self.assertEqual(costs, [2] * full_count)
            self.assertEqual(full_count, count)
            self.assertLess(len(evaluated), len(full_keys))
            self.assertEqual(len(evaluated), len(set(evaluated)))

    def TestTwoStrikesSkipExpansionWithoutLosingIncompleteSupersetVeto(self):
        for incomplete_superset in (False, True):
            task = make_task()
            task._center_l1 = task._center_l1_T = np.ones((1, 1), np.float32)
            task.db.recognizer = None
            task.db.templates['action_l1'] = np.zeros((1, 1044), np.float32)
            task._action_l1_T = np.ascontiguousarray(task.db.templates['action_l1'].T)
            values = {task._BoxKey(box): .95 for box in task._layout_boxes[2]}
            if incomplete_superset:
                values.update({task._BoxKey(box): .95 for i, box in enumerate(task._layout_boxes[5]) if i != 2})
            evaluated = []
            def fake_labs(images, kind="action"):
                labs = []
                for image in images:
                    offset = image.ctypes.data - task.frame_buffer.ctypes.data
                    y, x_bytes = divmod(offset, task.frame_buffer.strides[0])
                    x = x_bytes // 4
                    key = (x, y, x + image.shape[1], y + image.shape[0])
                    evaluated.append(key)
                    labs.append(values.get(key, 0.0))
                return labs
            def fake_vectors(labs, mask, flat_indices=None):
                return (np.asarray(labs, np.float32)[:, None] if mask.sum() == 288
                        else np.zeros((len(labs), 1044), np.float32))
            with patch('watcher.sensors.cards.extract_l1_labs_batch', side_effect=fake_labs), \
                    patch('watcher.sensors.cards.vectors_from_labs_batch', side_effect=fake_vectors):
                boxes, _ = task.DetectCenterCards()
            self.assertEqual(len(boxes), 0 if incomplete_superset else 2)
            self.assertEqual(len(evaluated), len(set(evaluated)))
            if not incomplete_superset:
                self.assertEqual(len(evaluated), 9)
            else:
                self.assertTrue(all(task._BoxKey(box) in evaluated for box in task._layout_boxes[5]))

    def TestWeakSentinelAdmission(self):
        for count in (5, 6):
            task = make_task()
            task._center_l1 = task._center_l1_T = np.ones((1, 1), np.float32)
            task.db.recognizer = None
            task.db.templates['action_l1'] = np.zeros((1, 1044), np.float32)
            task._action_l1_T = np.ascontiguousarray(task.db.templates['action_l1'].T)
            boxes = task._layout_boxes[count]
            values = {task._BoxKey(box): .94 for box in boxes}
            values[task._BoxKey(boxes[count // 2])] = .55
            def fake_lab(image, kind='action'):
                dy = (image.ctypes.data - task.frame_buffer.ctypes.data) // task.frame_buffer.strides[0]
                dx = ((image.ctypes.data - task.frame_buffer.ctypes.data) % task.frame_buffer.strides[0]) // 4
                return values.get((dx, dy, dx + image.shape[1], dy + image.shape[0]), 0.0)
            def fake_vector(lab, mask):
                return np.array([lab], np.float32) if mask.shape == action_center_mask().shape and mask.sum() == 288 else np.zeros(1044, np.float32)
            with patch('watcher.sensors.cards.extract_l1_labs_batch',
                       side_effect=lambda images, kind="action": [fake_lab(image) for image in images]), \
                    patch('watcher.sensors.cards.vectors_from_labs_batch',
                          side_effect=lambda labs, mask, flat_indices=None: np.stack([fake_vector(lab, mask) for lab in labs])):
                actual, _ = task.DetectCenterCards()
            self.assertEqual(len(actual), count)

    def TestArtworkChangeInvalidatesDirtyGate(self):
        task = make_task()
        task.ctx.cfg.dirty_roi_gating = True
        task.DetectCenterCards()
        self.assertTrue(task.CanSkip('center', task.center_art_crop))
        box = task.center_art_crop
        task.frame_buffer[task.center_crop.bottom + 1:box.bottom, box.left:box.right, :3] = 220
        task.dirty_gate.Prepare(task.frame_buffer, [(task, "center", task.center_art_crop)])
        self.assertFalse(task.CanSkip('center', box))

    def TestBorderlineL2RejectsFalseArtwork(self):
        task = make_task()
        task._sentinel_counts = [1]
        task._sentinel_boxes = task._layout_boxes[1]
        task._layout_boxes = {n: task._layout_boxes[n] if n == 1 else [] for n in range(1, 11)}
        task._center_l1 = task._center_l1_T = np.array([[.8]], np.float32)
        task._action_l1_T = task._center_l1_T
        with patch('watcher.sensors.cards.extract_l1_labs_batch', return_value=[None]), \
                patch('watcher.sensors.cards.vectors_from_labs_batch', return_value=np.ones((1, 1), np.float32)):
            self.assertEqual(task.DetectCenterCards(), ([], []))


class StableSlotTests(unittest.TestCase):
    def setUp(self):
        self.task = make_task()
        self.logic = GameStateMachine(cfg=self.task.ctx.cfg)
        self.task.db.recognizer.member_clusters = {}
        self.boxes = self.task._layout_boxes[2]
        self.vectors = [np.array([1., 0.], np.float32), np.array([0., 1.], np.float32)]
        self.details = {'l2': .95, 'margin': .2}
        self.calls = []
        self.result_id = 7
        def recognize(images, kinds, events=None, observed_costs=None, precomputed_l1=None, cost_readers=None):
            self.calls.append(len(images))
            return [RecognitionResult(self.result_id, 5.0, 1.25, self.details.copy()) for _ in images]
        self.task.db.RecognizeCards = recognize
        self.precomputed = True
        def detect(read_costs=True):
            if self.precomputed:
                self.task._last_l1_cache = (self.task.frame_buffer,
                    tuple(self.task._BoxKey(b) for b in self.boxes), self.vectors,
                    [np.ones(1, np.float32)] * len(self.boxes))
            return self.boxes, [-1] * len(self.boxes)
        self.task.DetectCenterCards = detect

    def Tick(self, seconds):
        self.task.ctx.clock.AdvanceTo(seconds)
        obs = sense_center(self.task)
        self.logic.clock.Update(obs)
        self.logic.trackers["CardFlow"]._ObserveCenter(obs)

    def TestReusePreservesObserverVotesAndOnlyBatchesFreshSubset(self):
        observer = Mock()
        self.task.ctx.observer = observer
        self.Tick(0)
        first = self.task._handler_pool[0]
        self.vectors[1] = np.array([1., 0.], np.float32)
        self.Tick(.02)
        self.assertEqual(self.calls, [2, 1])
        self.assertEqual(observer.OnCardUpdated.call_count, 4)
        self.assertIs(first, self.task._handler_pool[0])
        self.assertEqual(first.quality, 1.25)
        self.assertEqual(first.details, self.details)
        self.assertEqual(len(self.logic.trackers["CardFlow"].card_recorder[2][0]), 2)
        self.assertEqual(self.logic.trackers["CardFlow"].card_recorder[2][0][-1][0:2], (.02, 7))
        self.assertEqual(self.task._slot_l2_cache[0][2], 0)

    def TestGeometryChangeForcesFreshSlot(self):
        self.Tick(0)
        box = self.boxes[0]
        self.boxes = [CropBox(box.left + 1, box.top, box.right + 1, box.bottom), self.boxes[1]]
        self.Tick(.02)
        self.assertEqual(self.calls, [2, 1])

    def TestCountChangeClearsAllSlots(self):
        self.Tick(0)
        self.boxes = [self.boxes[0]]
        self.vectors = [self.vectors[0]]
        self.Tick(.02)
        self.assertEqual(self.calls, [2, 1])
        self.assertEqual(set(self.task._slot_l2_cache), {0})

    def TestConfusableMembersAlwaysRunFresh(self):
        self.task.db.recognizer.member_clusters = {7: {}}
        self.Tick(0); self.Tick(.02)
        self.assertEqual(self.calls, [2, 2])
        self.assertFalse(self.task._slot_l2_cache)

    def TestCosineAndShapeGuards(self):
        for vector in (np.array([.995, np.sqrt(1 - .995 ** 2)], np.float32), np.ones(3, np.float32)):
            self.setUp(); self.Tick(0)
            self.vectors[0] = vector
            self.Tick(.02)
            self.assertEqual(self.calls, [2, 1])

    def TestInvalidOrLowConfidenceDetailsNeverCache(self):
        for details in ({}, {'l2': .77, 'margin': .2}, {'l2': .95, 'margin': .09},
                        {'l2': float('nan'), 'margin': .2}, {'l2': .95, 'margin': float('inf')},
                        {'l2': '0.95', 'margin': .2}):
            self.setUp(); self.details = details
            self.Tick(0); self.Tick(.02)
            self.assertEqual(self.calls, [2, 2])
            self.assertFalse(self.task._slot_l2_cache)
        for details in (None, [], 'invalid', {'l2': True, 'margin': .2}):
            self.assertFalse(self.task._ReusableDetails(details))

    def TestRefreshCeilingUsesLastFreshEvaluation(self):
        self.Tick(0); self.Tick(.10); self.Tick(.999); self.Tick(1.0)
        self.assertEqual(self.calls, [2, 2])

    def TestBackwardClockAndLifecycleInvalidate(self):
        self.Tick(1); self.Tick(.9)
        self.assertEqual(self.calls, [2, 2])
        self.task.Reset()
        self.assertFalse(self.task._slot_l2_cache)
        self.Tick(1)
        self.task.OnResize(1920, 1080, ERatioType.E16_9)
        self.assertFalse(self.task._slot_l2_cache)

    def TestUncachedAndDisabledFallback(self):
        for option in ('handoff', 'recognizer', 'flag', 'negative'):
            self.setUp()
            if option == 'handoff': self.precomputed = False
            if option == 'recognizer': self.task.db.recognizer = None
            if option == 'flag': self.task.ctx.cfg.stable_slot_l2_reuse = False
            if option == 'negative': self.result_id = -1
            self.Tick(0); self.Tick(.02)
            self.assertEqual(self.calls, [2, 2])
            self.assertFalse(self.task._slot_l2_cache)


class SelectReuseTests(unittest.TestCase):
    def setUp(self):
        StableSlotTests.setUp(self)
        old = self.task
        self.task = make_task(task_type=CenterLayoutSensor)
        self.task.db.RecognizeCards = old.db.RecognizeCards
        self.task.DetectCenterCards = old.DetectCenterCards
        self.logic.substates["NatureAndWisdom"].nature_select.Reset(2)

    def Tick(self, seconds):
        self.task.ctx.clock.AdvanceTo(seconds)
        obs = sense_center(self.task)
        self.logic.clock.Update(obs)
        if self.logic._prev_t is not None and obs.t < self.logic._prev_t:
            self.logic._Rollback(SensorDirective())
        self.logic._prev_t = obs.t
        self.logic.substates["NatureAndWisdom"].nature_select.Observe(obs)

    def TestSelectReusesStableSlotsAndRefreshesMulligan(self):
        self.task.ctx.observer = Mock()
        self.Tick(0); self.Tick(.02)
        self.assertEqual(self.calls, [2])
        self.assertEqual(self.task.ctx.observer.OnCardUpdated.call_count, 4)
        self.vectors[1] = np.array([1., 0.], np.float32)
        self.result_id = 8
        self.Tick(.04)
        self.assertEqual(self.calls, [2, 1])
        self.assertEqual(self.task._slot_l2_cache[1][3][0], 8)
        self.Tick(1.0)
        self.assertEqual(self.calls, [2, 1, 1])

    def TestSelectInvalidCountResetResizeAndBackwardClockClear(self):
        self.Tick(1)
        saved = self.boxes
        self.boxes = []
        self.Tick(1.02)
        self.assertFalse(self.task._slot_l2_cache)
        self.boxes = saved
        self.Tick(1.04)
        self.Tick(.9)
        self.assertEqual(self.calls, [2, 2, 2])
        for clear in (self.task.Reset, lambda: self.task.OnResize(1920, 1080, ERatioType.E16_9)):
            clear()
            self.assertFalse(self.task._slot_l2_cache)
            self.Tick(1)

    def TestSelectClusterAndDisabledNeverReuse(self):
        for cluster in (False, True):
            self.setUp()
            if cluster:
                self.task.db.recognizer.member_clusters = {7: {}}
            else:
                self.Tick(0)
                self.calls.clear()
                self.task.ctx.cfg.stable_slot_l2_reuse = False
            self.Tick(.01); self.Tick(.02)
            self.assertEqual(self.calls, [2, 2])
            self.assertFalse(self.task._slot_l2_cache)

    def TestBackwardClockPreservesSelectionBaseline(self):
        self.task.db.data['actions'] = [{'zh-HANS': f'card-{i}', 'cost': [1]} for i in range(12)]
        self.logic.substates["NatureAndWisdom"].nature_select.Reset(2, [7, 8])
        results_by_slot = [7, 9]
        self.task.db.RecognizeCards = lambda images, kinds, events=None, observed_costs=None, precomputed_l1=None, cost_readers=None: [
            RecognitionResult(results_by_slot[i], 5.0, 1.25, {'l2': .95, 'margin': .2})
            for i in range(len(images))
        ]
        self.Tick(1.0)
        self.task.ctx.clock.AdvanceTo(0.9)
        obs = sense_center(self.task)
        self.logic.clock.Update(obs)
        if self.logic._prev_t is not None and obs.t < self.logic._prev_t:
            self.logic._Rollback(SensorDirective())
        self.logic._prev_t = obs.t
        self.logic.substates["NatureAndWisdom"].nature_select.Observe(obs)
        for dt in (0.04, 0.08, 0.12, 0.16, 0.20):
            self.Tick(0.9 + dt)
        events = []
        self.logic.EmitEvent = lambda event, **kwargs: events.append((event, kwargs.get('cards')))
        self.logic.substates["NatureAndWisdom"].nature_select.Flush()
        self.assertEqual(events, [(EGameEvent.MyDrawn, [9]), (EGameEvent.MyCreateDeck, [8])])


class ActiveLayoutTests(unittest.TestCase):
    def MakeActive(self, count=5):
        images = [make_art(i + 10) for i in range(count)]
        engine = make_recognizer(images)
        db = fake_database()
        db.data, db.templates, db.recognizer = engine.data, engine.templates, engine
        db.RecognizeCards = engine.RecognizeBatch
        task = make_task(make_context(db))
        for image, box in zip(images, task._layout_boxes[count]):
            task.frame_buffer[box.top:box.bottom, box.left:box.right, :3] = cv2.resize(
                image, (box.width, box.height), interpolation=cv2.INTER_AREA)
        boxes, costs = task.DetectCenterCards()
        self.assertEqual(len(boxes), count)
        self.assertIsNotNone(task._active_layout_cache)
        return task, boxes, costs

    def TestStableActiveLayoutExtractsOnlySlotsAndKeepsRefreshDeadline(self):
        for count in (2, 5, 9, 10):
            task, boxes, costs = self.MakeActive(count)
            cached = task._active_layout_cache
            task.ctx.clock.AdvanceTo(.1)
            with patch('watcher.sensors.cards.extract_l1_labs_batch', wraps=extract_l1_labs_batch) as extract, \
                    patch.object(task, '_ReadCost', side_effect=AssertionError('Repeated cost read')):
                self.assertEqual(task.DetectCenterCards(), (boxes, costs))
            self.assertEqual([len(call.args[0]) for call in extract.call_args_list], [count])
            self.assertIs(task._active_layout_cache, cached)
            handoff = task._ConsumePrecomputedL1(task.frame_buffer, boxes)
            self.assertEqual([v.size for v, _ in handoff], [864] * (count - 1) + [1044] if count >= 9 else [1044] * count)
            task.ctx.clock.AdvanceTo(1.0)
            with patch.object(task, '_ReadCost', wraps=task._ReadCost) as read:
                task.DetectCenterCards()
            self.assertEqual(read.call_count, count)

    def TestFlankingArtworkUsesMadAndSixLocalPoints(self):
        for mode in ('mad', 1, 5, 6):
            task, boxes, _ = self.MakeActive(2)
            ys, xs = task.dirty_gate._Coordinates(task.center_art_crop, task.frame_buffer.shape)
            flank = np.flatnonzero(xs < boxes[0].left)
            self.assertGreater(len(flank), 0)
            selected = flank if mode == 'mad' else flank[:mode]
            task.frame_buffer[ys[selected], xs[selected], :3] = 255 if mode == 'mad' else 8
            task.ctx.clock.AdvanceTo(.02)
            with patch('watcher.sensors.cards.extract_l1_labs_batch', wraps=extract_l1_labs_batch) as extract:
                task.DetectCenterCards()
            self.assertEqual(len(extract.call_args_list[0].args[0]), 6 if mode in ('mad', 6) else 2)

    def TestSlotCosineBoundaryShapeAndFlagInvalidate(self):
        for cosine in (.997, .995):
            task, boxes, _ = self.MakeActive()
            original = vectors_from_labs_batch
            def changed(labs, mask, flat_indices=None):
                vectors = original(labs, mask)
                if mask.sum() == 288:
                    row = vectors[0]
                    orthogonal = np.roll(row, 1)
                    orthogonal -= np.dot(orthogonal, row) * row
                    orthogonal /= np.linalg.norm(orthogonal)
                    vectors[0] = cosine * row + np.sqrt(1 - cosine ** 2) * orthogonal
                return vectors
            task.ctx.clock.AdvanceTo(.02)
            with patch('watcher.sensors.cards.vectors_from_labs_batch', side_effect=changed), \
                    patch('watcher.sensors.cards.extract_l1_labs_batch', wraps=extract_l1_labs_batch) as extract:
                task.DetectCenterCards()
            sizes = [len(call.args[0]) for call in extract.call_args_list]
            self.assertEqual(sizes == [5], cosine >= .996)
            if cosine < .996:
                self.assertEqual(sizes[:2], [5, 6])
        for mode in ('flag', 'shape', 'backward'):
            task, _, _ = self.MakeActive()
            if mode == 'flag': task.ctx.cfg.stable_slot_l2_reuse = False
            if mode == 'shape': task.frame_buffer = task.frame_buffer[:-1]
            if mode == 'backward': task.ctx.clock.AdvanceTo(-.01)
            with patch('watcher.sensors.cards.extract_l1_labs_batch', wraps=extract_l1_labs_batch) as extract:
                task.DetectCenterCards()
            self.assertEqual(len(extract.call_args_list[0].args[0]), 6)
            if mode == 'flag': self.assertIsNone(task._active_layout_cache)

    def TestLifecycleAndEmptyDetectionClearActiveLayout(self):
        for mode in ('reset', 'resize', 'empty'):
            task, _, _ = self.MakeActive()
            if mode == 'reset': task.Reset()
            if mode == 'resize': task.OnResize(1920, 1080, ERatioType.E16_9)
            if mode == 'empty':
                task.frame_buffer[:] = 0
                self.assertEqual(task.DetectCenterCards(), ([], []))
            self.assertIsNone(task._active_layout_cache)

    def TestFreshClusterSlotsReceiveCurrentSimilarities(self):
        task, boxes, costs = self.MakeActive()
        task._RecognizeCenterSlots(boxes, costs, 0)
        task.db.recognizer.member_clusters = {i: {'members': [i], 'patches': []} for i in range(5)}
        task.ctx.clock.AdvanceTo(.02)
        boxes, costs = task.DetectCenterCards()
        self.assertTrue(task._l1_sims_stale)
        frame, keys, vectors, sims = task._last_l1_cache
        task._last_l1_cache = frame, keys, vectors, [np.full_like(row, -1) for row in sims]
        with patch.object(task.db, 'RecognizeCards', wraps=task.db.RecognizeCards) as recognize:
            task._RecognizeCenterSlots(boxes, costs, .02)
        handoff = recognize.call_args.kwargs['precomputed_l1']
        for vector, row in handoff:
            np.testing.assert_allclose(row, vector @ task.db.templates['action_l1'].T, atol=1e-6)
        self.assertFalse(task._slot_l2_cache)


@unittest.skipUnless((REPO / 'cards/testcases/pack.json').is_file(), 'Private card fixtures unavailable')
class RealLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = CardDatabase(); cls.db.Load()
        cls.pack = config.load_pack('cards/testcases/pack.json')

    @classmethod
    def tearDownClass(cls):
        cls.db.Close()

    def CaseTask(self, case_id, task_type=CenterLayoutSensor, **kwargs):
        plan = config.make_plan(self.pack, self.pack['cases'][case_id])
        ctx = make_context(self.db)
        ctx.regions.ApplyOverride((plan.get('profile') or {}).get('regions', {}))
        frame = sources.bgra(sources.load_image(plan['source_path']))
        task = task_type(ctx=ctx)
        task.dirty_gate = DirtyGate(ctx.clock)
        h, w = frame.shape[:2]
        if plan['case'].get('context', {}).get('input_mode') == 'crop':
            task.OnResize(1920, 1080, ERatioType.E16_9)
            task.crop_box = CropBox(0, 0, w, h)
        else:
            task.OnResize(w, h, GetRatioType(w, h))
        task.frame_buffer = frame
        return task

    def TestTwentyDigitsKeepMinimumHammingSeparation(self):
        bits = []
        for i in range(20):
            gray = sources.load_image(REPO / 'cards/digits' / f'{i}.png')
            _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            bits.append(ExtractFeature_Digit_Binalized(binary))
        distances = [np.count_nonzero(a != b) for i, a in enumerate(bits) for b in bits[i + 1:]]
        self.assertGreaterEqual(min(distances), 19)
        np.testing.assert_array_equal(bits, self.db.templates['digits_bits'])

    def TestAllSeventeenControlsKeepLegacyBits(self):
        paths = [p for p in (REPO / 'cards/controls').glob('*.png') if p.name != 'control_tuning_chevron.png']
        self.assertEqual(len(paths), 17)
        for path in paths:
            with self.subTest(control=path.name):
                gray = cv2.cvtColor(sources.bgra(sources.load_image(path)), cv2.COLOR_BGRA2GRAY)
                _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                expected = PHash_D(binary.astype(np.float32) / 255.0, hash_size=10).hash.flatten()
                np.testing.assert_array_equal(ExtractFeature_Control_Grayed(gray), expected)

    def TestPreprocessingBoundaryFixtures(self):
        phase = self.CaseTask('frame-2024-07-14-22-15-02', GamePhaseSensor)
        result, distance = phase.DetectGamePhase()
        self.assertEqual(result.name, 'Null')
        self.assertGreater(distance, 28)
        task = self.CaseTask('frame-2024-10-09-22-22-00')
        boxes, costs = task.DetectCenterCards()
        self.assertEqual(len(boxes), 5)
        self.assertEqual(costs, [2, 2, 2, 2, 2])

    def TestAllTwentyCenterFixturesIncludingSplitContours(self):
        cases = [case for case in self.pack['cases'].values() if case['adapter'] == 'center_cards']
        self.assertEqual(len(cases), 20)
        for case in cases:
            with self.subTest(case=case['case_id']):
                task = self.CaseTask(case['case_id'])
                boxes, costs = task.DetectCenterCards()
                self.assertEqual(len(boxes), case['expect']['count'])
                self.assertEqual(costs, case['expect']['costs'])

    def TestIncompleteSupersetIsVetoed(self):
        for slot in (0, 2):
            task = self.CaseTask('center-1')
            box = task._layout_boxes[5][slot]
            task.frame_buffer[box.top:box.bottom, box.left:box.right] = 0
            self.assertEqual(task.DetectCenterCards(), ([], []))

    def TestSplitContourCostStillUsesBoundedMerge(self):
        task = self.CaseTask('center-9')
        original = CropBox.Merge
        with patch.object(CropBox, 'Merge', autospec=True, side_effect=original) as merge:
            boxes, costs = task.DetectCenterCards()
        self.assertGreater(merge.call_count, 0)
        self.assertEqual(costs, self.pack['cases']['center-9']['expect']['costs'])
        self.assertEqual(len(boxes), len(costs))

    def TestSelectTwoRejectsFiveAndRealTwoRemainsTwo(self):
        task = self.CaseTask('center-1')
        logic = GameStateMachine(cfg=task.ctx.cfg)
        logic.substates["NatureAndWisdom"].nature_select.Reset(2)
        obs = sense_center(task)
        logic.substates["NatureAndWisdom"].nature_select.Observe(obs)
        self.assertEqual(logic.substates["NatureAndWisdom"].nature_select.cards, [-1, -1])
        self.assertFalse(any(f.HasPendingCandidate() for f in logic.substates["NatureAndWisdom"].nature_select.filters))
        task = self.CaseTask('frame-2024-06-25-21-09-59')
        self.assertEqual(len(task.DetectCenterCards()[0]), 2)
        self.assertEqual(len(self.CaseTask('center-4').DetectCenterCards()[0]), 1)

    def TestBusyGameplayIsRejected(self):
        names = [name for name in self.pack['cases'] if name.startswith('round-frame-')]
        names.append('frame-2024-10-04-20-38-20')
        for name in names:
            with self.subTest(case=name):
                self.assertEqual(self.CaseTask(name).DetectCenterCards(), ([], []))

    def TestObscuredCostsPreserveBoxesAndRecognition(self):
        task = self.CaseTask('center-1')
        boxes, costs = task.DetectCenterCards()
        original = ActionCardHandler.UpdateBatch(task._Handlers(boxes), task.frame_buffer, self.db,
            costs, task._ConsumePrecomputedL1(task.frame_buffer, boxes))
        for box in boxes:
            cx = box.left + task.flow_anchor.left
            half = max(12, round(.14 * task.flow_anchor.width))
            task.frame_buffer[task.center_crop.top:task.center_crop.bottom, cx - half:cx + half, :3] = 255
        task.ctx.clock.AdvanceTo(1.0)
        boxes, costs = task.DetectCenterCards()
        self.assertEqual(len(boxes), 5)
        self.assertEqual(costs, [-1] * 5)
        result = ActionCardHandler.UpdateBatch(task._Handlers(boxes), task.frame_buffer, self.db,
            costs, task._ConsumePrecomputedL1(task.frame_buffer, boxes))
        self.assertEqual([r[0] for r in result], [r[0] for r in original])
        self.assertTrue(all(r[0] >= 0 for r in result))

    def TestRoundAndPhaseUseSingleGrayConversion(self):
        for task_type, adapter, method in ((RoundTurnSensor, 'round', 'DetectCurrentRound'),
                                           (GamePhaseSensor, 'game_phase', 'DetectGamePhase')):
            cases = [case for case in self.pack['cases'].values() if case['adapter'] == adapter]
            self.assertTrue(cases)
            exercised = False
            for case in cases:
                if case['kind'] != 'frame_observation':
                    continue
                task = self.CaseTask(case['case_id'], task_type)
                with patch('watcher.cv.feature.cv2.cvtColor', wraps=cv2.cvtColor) as convert:
                    if task_type is RoundTurnSensor:
                        box = task.crop_box
                        task.DetectCurrentRound(task.frame_buffer[box.top:box.bottom, box.left:box.right])
                    else:
                        getattr(task, method)()
                self.assertEqual(convert.call_count, 1)
                exercised = True
            self.assertTrue(exercised)

    def TestVariedSyntheticRowsOneThroughTen(self):
        paths = {}
        for folder, prefix, offset in [('actions', 'action', 0), ('actions/tokens', 'token', None)]:
            files = list((REPO / 'cards' / folder).glob(prefix + '_*.png'))
            if offset is None:
                offset = len(list((REPO / 'cards/actions').glob('action_*.png')))
            for path in files:
                paths[int(path.name.split('_')[1]) + offset] = path
        rng = np.random.default_rng(1206)
        exact = [210, 30, 241, 181, 253, 422, 72, 148, 81, 157]
        for count in range(1, 11):
            for run in range(4):
                ids = exact[:count] if run == 0 else rng.choice(sorted(paths), count, replace=False).tolist()
                with self.subTest(count=count, run=run, ids=ids):
                    task = make_task(make_context(self.db))
                    for card_id, box in zip(ids, task._layout_boxes[count]):
                        art = sources.bgra(sources.load_image(paths[card_id]))
                        task.frame_buffer[box.top:box.bottom, box.left:box.right] = cv2.resize(
                            art, (box.width, box.height), interpolation=cv2.INTER_AREA)
                    with patch('watcher.sensors.cards.extract_l1_labs_batch', wraps=extract_l1_labs_batch) as extract:
                        boxes, costs = task.DetectCenterCards()
                    self.assertEqual(len(boxes), count)
                    keys = [image.ctypes.data for call in extract.call_args_list for image in call.args[0]]
                    self.assertEqual(len(keys), len(set(keys)))
                    precomputed = task._ConsumePrecomputedL1(task.frame_buffer, boxes)
                    self.assertEqual([v.shape[0] for v, _ in precomputed],
                                     [864] * (count - 1) + [1044] if count >= 9 else [1044] * count)
                    with patch('watcher.cv.recognition.extract_l1', side_effect=AssertionError('Duplicate L1')):
                        result = ActionCardHandler.UpdateBatch(task._Handlers(boxes), task.frame_buffer,
                                                               self.db, costs, precomputed)
                    if run == 0:
                        self.assertEqual([r[0] for r in result], ids)
                    else:
                        self.assertTrue(all(r[0] in (-1, card_id) for r, card_id in zip(result, ids)))


def load_tests(loader, tests, pattern):
    loader.testMethodPrefix = 'Test'
    return unittest.TestSuite(loader.loadTestsFromTestCase(case) for case in (
        PreprocessingTests, HandoffTests, LayoutTests, StableSlotTests, SelectReuseTests,
        ActiveLayoutTests, RealLayoutTests))


if __name__ == '__main__':
    unittest.main(verbosity=2)
