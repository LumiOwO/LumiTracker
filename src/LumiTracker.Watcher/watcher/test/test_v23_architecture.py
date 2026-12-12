"""Strict package boundaries and exact-input CV optimization regressions."""

import ast
import inspect
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).parent)]
os.chdir(REPO)

import cv2
import numpy as np
from watcher.cv import text
from watcher.cv.feature import ActionCardHandler, CropBox
from watcher.cv.recognition import extract_l2, safe_mask, score_l2, score_l2_batch, RecognitionResult
from watcher.enums import ECtrlType, ETurn
from watcher.logic import FrameObservation, SensorDirective
from watcher.sensors import VisualSensorPipeline
from watcher.sensors.dirty_gate import DirtyGate
from watcher.sensors.controls import RoundTurnSensor
from test_center_layout import make_context, make_task
from test_cv_engine import make_art, make_recognizer


class ArchitectureTests(unittest.TestCase):
    def test_fresh_import_boundaries(self):
        for package, forbidden in (("logic", ("cv2", "watcher.cv", "watcher.sensors", "watcher.engine")),
                                   ("cv", tuple("watcher." + name for name in ("db", "sensors", "logic", "engine", "capture")))):
            code = """
import importlib, pathlib, sys
sys.path.insert(0, sys.argv[1])
package = sys.argv[2]
importlib.import_module('watcher.' + package)
if package == 'cv':
    for path in (pathlib.Path(sys.argv[1]) / 'watcher/cv').glob('*.py'):
        importlib.import_module('watcher.cv.' + path.stem)
assert not any(name in sys.modules for name in sys.argv[3:]), sorted(sys.modules)
"""
            result = subprocess.run([sys.executable, "-E", "-B", "-c", code,
                                     str(REPO / "src/LumiTracker.Watcher"), package, *forbidden],
                                    capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    def test_package_dag_and_root_contract(self):
        root = REPO / "src/LumiTracker.Watcher/watcher"
        packages = {"cv", "db", "logic", "sensors", "engine", "capture", "protocol"}
        self.assertEqual({path.stem for path in root.glob("*.py")},
                         {"__init__", "__main__", "main", "config", "enums", "_enums_gen", "database"})
        self.assertFalse((root / "tasks").exists())
        self.assertFalse((root / "states").exists())
        graph = {package: set() for package in packages}
        for package in packages:
            for path in (root / package).rglob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    modules = []
                    if isinstance(node, ast.ImportFrom):
                        module = "watcher." + ".".join(path.relative_to(root).with_suffix("").parts)
                        parent = module.rsplit(".", 1)[0]
                        target = (importlib.util.resolve_name("." * node.level + (node.module or ""), parent)
                                  if node.level else node.module)
                        modules = [target] + [target + "." + item.name for item in node.names]
                    elif isinstance(node, ast.Import):
                        modules = [item.name for item in node.names]
                    for module in modules:
                        parts = (module or "").split(".")
                        if len(parts) > 1 and parts[0] == "watcher" and parts[1] in packages - {package}:
                            graph[package].add(parts[1])
                    if package == "sensors" and isinstance(node, ast.Attribute):
                        self.assertNotEqual(node.attr, "EmitEvent", str(path))
        self.assertEqual(graph["cv"], set())
        self.assertEqual(graph["logic"], set())
        def visit(package, trail):
            self.assertNotIn(package, trail, graph)
            for dependency in graph[package]:
                visit(dependency, trail + [package])
        for package in packages:
            visit(package, [])

    def test_context_only_static_sensor_registration(self):
        self.assertEqual(list(inspect.signature(VisualSensorPipeline).parameters), ["ctx"])
        pipeline = VisualSensorPipeline(make_context())
        registry = pipeline._sensors
        self.assertIs(registry[0], pipeline.board_guard)
        self.assertEqual(len(registry), len({id(sensor) for sensor in registry}))
        for sensor in registry:
            self.assertIs(sensor.ctx, pipeline.ctx)
            self.assertFalse(hasattr(sensor, "fm"))
            inactive = SensorDirective(need_game_start=False, need_round=False, need_turn=False,
                                       need_card_back=False, need_observer_bar=False)
            self.assertEqual(sensor.DirtyRegions(inactive), ())
        pipeline.Reset()
        self.assertIs(pipeline._sensors, registry)

    def test_no_cross_subpackage_relative_imports(self):
        root = REPO / "src/LumiTracker.Watcher/watcher"
        self.assertFalse((root / "logic/card_flow.py").exists())
        for path in root.rglob("*.py"):
            if "test" in path.relative_to(root).parts:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
                if isinstance(node, ast.ImportFrom):
                    self.assertLessEqual(node.level, 1, str(path))


class EquivalenceTests(unittest.TestCase):
    def test_game_over_reuses_only_full_height_binary(self):
        from watcher.sensors.controls import GameOverSensor
        win = next(i for i in text.GAME_OVER_IDS if ECtrlType.IsGameWin(i))
        for padding in (0, 8):
            image = np.zeros((40 + 2 * padding, 120, 4), np.uint8)
            image[padding:padding + 40, 10:28, :3] = (20, 190, 240)
            image[padding + 5:padding + 35, 45:85, :3] = (20, 190, 240)
            gray = cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)
            sensor = make_task(task_type=GameOverSensor)
            bounds = sensor.MainContentBounds(gray, sensor.ctx)
            actual, binary = sensor.MainContentBounds(gray, sensor.ctx, return_binary=True)
            self.assertEqual(actual, bounds)
            np.testing.assert_array_equal(binary, text.foreground(gray)[0])
            start, end = bounds
            query, meta = text.ExtractControlStrip(image[start:end], gray[start:end])
            bank = {"ctrls_strips": np.zeros((13, 16, 48), np.float32),
                    "ctrls_meta": np.tile(meta, (13, 1))}
            bank["ctrls_strips"][win] = query
            expected = text.MatchControlBanner(image[start:end], gray[start:end], bank, text.GAME_OVER_IDS, True)
            if not padding:
                with patch.object(text, "foreground", side_effect=AssertionError("Repeated Otsu")):
                    self.assertEqual(text.MatchControlBanner(image, gray, bank, text.GAME_OVER_IDS,
                                                            True, binary), expected)
            sensor.frame_buffer = image
            sensor.crop_box = CropBox(0, 0, image.shape[1], image.shape[0])
            sensor.db.templates = bank
            with patch.object(cv2, "threshold", wraps=cv2.threshold) as threshold:
                result, distance = sensor.DetectGameResult()
            self.assertEqual(result.name, "Win")
            self.assertEqual(distance, expected[1])
            self.assertEqual(threshold.call_count, 2 if padding else 1)
        for gray in (np.zeros((40, 120), np.uint8), np.pad(np.ones((2, 20), np.uint8) * 255, 10)):
            self.assertIsNone(GameOverSensor.MainContentBounds(gray))
            bounds, binary = GameOverSensor.MainContentBounds(gray, return_binary=True)
            self.assertIsNone(bounds)
            np.testing.assert_array_equal(binary, text.foreground(gray)[0])

    def test_scaled_retry_shared_mask_hybrid_and_flat_statistics_cache(self):
        from watcher.cv import recognition as r
        images = [make_art(i + 40) for i in range(5)]
        recognizer = make_recognizer(images)
        with patch.object(r, "_align_l2", wraps=r._align_l2), \
                patch.object(r, "score_l2_batch", wraps=r.score_l2_batch) as batch:
            recognizer._Recognize(images[0], "action", np.linspace(.8, .7, 5), None, None, scale=1.20)
        search, templates, kind, masks, prepared, cache = batch.call_args.args
        self.assertTrue(all(mask is masks[0] for mask in masks))
        self.assertTrue(all(p.align_mask is prepared[0].align_mask for p in prepared))
        self.assertIn(id(prepared[0].align_mask), cache)
        self.assertIn("blocks_by_offset", cache)
        results = r.score_l2_batch(search, templates, kind, masks, prepared)
        for template, mask, p, result in zip(templates, masks, prepared, results):
            scalar = r.score_l2(search, template, kind, mask)
            self.assertLessEqual(abs(result[0] - scalar[0]), 1e-5)
            self.assertEqual(result[2], scalar[2])
            np.testing.assert_array_equal(result[1], scalar[1])
            expected = p.StatisticsFlat(*result[2])
            with patch.object(p, "Statistics", side_effect=AssertionError("Flat cache miss")):
                self.assertIs(p.StatisticsFlat(*result[2]), expected)

    def test_partition_top_five_matches_stable_order_and_canonical_fallback(self):
        from watcher.cv import recognition as r
        image = make_art()
        recognizer = make_recognizer([image] * 40)
        cases = [(.8 - np.arange(40) * .001, None, False),
                 (np.full(40, .75), None, True),
                 (np.r_[np.full(5, .8), np.linspace(.79, .7, 35)], None, False),
                 (np.linspace(.8, .7, 20), None, True),
                 (np.linspace(.8, .7, 40), lambda i, *_: 0 if i < 26 else i, True),
                 (np.linspace(.8, .7, 40), lambda i, *_: -1 if i < 26 else i, True)]
        for similarities, canonical, full_sort in cases:
            mapping = canonical or (lambda i, *_: i)
            expected = {}
            for index in np.argsort(-similarities, kind="stable"):
                identity = mapping(int(index))
                if identity >= 0 and identity not in expected:
                    expected[identity] = int(index)
                    if len(expected) == 5:
                        break
            with patch.object(recognizer, "_CanonicalId", side_effect=mapping), \
                    patch.object(r.np, "argsort", wraps=np.argsort) as sort, \
                    patch.object(r, "score_l2_batch", side_effect=lambda search, templates, *args:
                                 [(.9 - i * .04, None, (0, 0)) for i in range(len(templates))]):
                result = recognizer._Recognize(image, "action", similarities, None, None)
            actual = {item["card_id"]: item["template_id"] for item in result.details["candidates"]}
            self.assertEqual(list(actual.items()), list(expected.items()))
            self.assertEqual(sort.call_count, int(full_sort))

    def test_bgra_descriptors_and_array_batch_match_scalar(self):
        from watcher.cv import recognition as r
        rng = np.random.default_rng(81)
        images = rng.integers(0, 256, (3, 216, 144, 4), dtype=np.uint8)
        for kind in ("action", "char", "char_ingame"):
            for extract in (r.extract_l1_lab, r.extract_l2, r.extract_search):
                for image in images:
                    np.testing.assert_array_equal(extract(image, kind), extract(image[:, :, :3], kind))
            labs = r.extract_l1_labs_batch(images, kind)
            self.assertIsInstance(labs, np.ndarray)
            self.assertTrue(labs.flags["C_CONTIGUOUS"])
            mask = safe_mask(kind, r.L1_SIZE)
            expected = np.stack([r.vector_from_lab(lab, mask) for lab in labs])
            with patch.object(r.np, "stack", side_effect=AssertionError("Array batch copied")):
                actual = r.vectors_from_labs_batch(labs, mask, np.flatnonzero(mask))
            np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-6)
            invalid = r.extract_l1_labs_batch([images[0], None, images[2]], kind)
            self.assertIsNone(invalid[1])
            fallback = r.vectors_from_labs_batch(invalid, mask)
            np.testing.assert_allclose(fallback[[0, 2]], expected[[0, 2]], rtol=0, atol=1e-6)
            self.assertFalse(fallback[1].any())

    def test_l2_alignment_hybrid_cache_and_fallback_paths(self):
        from watcher.cv import recognition as r
        template = extract_l2(make_art())
        templates = [template, np.roll(template, 2, axis=1)]
        prepared = [r.PreparedTemplate(t, "action") for t in templates]
        query = np.pad(template, ((4, 4), (4, 4), (0, 0)), mode="edge")
        cache = {}
        with patch.object(r, "_align_l2", wraps=r._align_l2) as align:
            results = score_l2_batch(query, templates, prepared=prepared, alignment_cache=cache)
        self.assertEqual(align.call_count, 2)
        key = id(r._alignment_mask("action"))
        windows, planes = cache[key][0], cache["search_planes"]
        score_l2_batch(query, templates, prepared=prepared, alignment_cache=cache)
        self.assertIs(cache[key][0], windows)
        self.assertIs(cache["search_planes"], planes)
        for candidate, result in zip(templates, results):
            self.assertLessEqual(abs(result[0] - score_l2(query, candidate)[0]), 1e-5)
        custom = safe_mask().copy()
        custom[12:24, 12:24] = False
        for image, masks in ((query, [custom] * 2), (query[1:-1, 1:-1], None),
                             (np.full(query.shape, np.nan, np.float32), None)):
            with patch.object(r, "_align_l2", wraps=r._align_l2) as align:
                results = score_l2_batch(image, templates, masks=masks)
            self.assertEqual(align.call_count, 2)
            for i, candidate in enumerate(templates):
                scalar = score_l2(image, candidate, template_mask=None if masks is None else masks[i])
                self.assertLessEqual(abs(results[i][0] - scalar[0]), 1e-5)
                self.assertEqual(results[i][2], scalar[2])
                np.testing.assert_array_equal(results[i][1], scalar[1])

    def test_dirty_min_local_points_packed_and_fallback(self):
        for prepare in (False, True):
            gate = DirtyGate(SimpleNamespace(PerfCounter=lambda: 0))
            owner, box = object(), CropBox(0, 0, 64, 64)
            frame = np.zeros((64, 64, 4), np.uint8)
            gate.Observe(owner, "roi", box, frame, True)
            ys, xs = gate._Coordinates(box, frame.shape)
            for count in (0, 1, 5, 6):
                frame[:] = 0
                frame[ys[:count], xs[:count], :3] = 8
                if prepare:
                    gate.Prepare(frame, [(owner, "roi", box)])
                    self.assertIsInstance(gate._mads[owner, "roi"], float)
                    self.assertIsInstance(gate._local_counts[owner, "roi"], int)
                self.assertEqual(gate.CanSkip(owner, "roi", box, frame, True), count == 0)
                self.assertEqual(gate.CanSkip(owner, "roi", box, frame, True, min_local_points=6), count < 6)

    def test_center_confirm_full_mask_handoff_avoids_second_l2(self):
        from watcher.cv import recognition as r
        sensor = make_task()
        box = sensor._layout_boxes[1][0]
        art = cv2.resize(make_art(), (box.width, box.height))
        sensor.frame_buffer[box.top:box.bottom, box.left:box.right, :3] = art
        lab = r.extract_l1_lab(art)
        center = r.vector_from_lab(lab, r.action_center_mask())
        full = r.vector_from_lab(lab, r.safe_mask("action", r.L1_SIZE))
        sensor._center_l1 = center[None, :] * .8
        sensor._center_l1_T = np.ascontiguousarray(sensor._center_l1.T)
        sensor._action_l1_T = full[:, None]
        sensor._layout_boxes = {n: [box] if n == 1 else [] for n in range(1, 11)}
        sensor._sentinel_boxes, sensor._sentinel_counts = [box], [1]
        sensor.db.recognizer = SimpleNamespace(member_clusters={})
        sensor.db.RecognizeCards = Mock(return_value=[RecognitionResult(7, 5, 1, {})])
        with patch.object(sensor, "_ReadCost", return_value=-1):
            boxes, costs = sensor.DetectCenterCards()
        self.assertEqual(boxes, [box])
        self.assertIn((id(sensor.frame_buffer), sensor._BoxKey(box), 1044), sensor._confirm_cache)
        precomputed = sensor.db.RecognizeCards.call_args.kwargs["precomputed_l1"]
        self.assertEqual(precomputed[0][0].size, 1044)
        with patch.object(ActionCardHandler, "UpdateBatch", side_effect=AssertionError("Repeated L2")):
            _, results = sensor._RecognizeCenterSlots(boxes, costs, 0)
        self.assertEqual(results[0][0], 7)
        sensor.db.RecognizeCards.assert_called_once()

    def test_character_l1_ordered_early_exit_and_second_box_fallback(self):
        from watcher.cv import recognition as r
        from watcher.cv.feature import CharacterCardHandler
        from watcher.sensors import cards
        sensor = cards.CharacterSensor(make_context())
        sensor.frame_buffer = np.zeros((432, 144, 4), np.uint8)
        art = make_art()
        sensor.frame_buffer[216:, :, :3] = art
        slot = sensor.slots[0]
        slot.crop_box, slot.active_deltaY = CropBox(0, 0, 144, 216), 216
        sensor.db.recognizer = SimpleNamespace(
            l1_mask_indices={"char_ingame": np.flatnonzero(safe_mask("char_ingame", r.L1_SIZE))},
            templates_l1_T={"char_ingame": r.extract_l1(art, "char_ingame")[:, None]})
        for outcomes, count in (([(7, 5, {})], 1), ([(-1, 100, {}), (8, 6, {})], 2)):
            with patch.object(sensor, "_IsDefeated", return_value=False), \
                    patch.object(cards, "extract_l1_labs_batch", wraps=r.extract_l1_labs_batch) as extract, \
                    patch.object(CharacterCardHandler, "UpdateBatch", side_effect=[[v] for v in outcomes]) as update:
                best = sensor.SenseInGame([0])
            extract.assert_called_once()
            self.assertEqual(len(extract.call_args.args[0]), 2)
            self.assertEqual(update.call_count, count)
            self.assertIs(update.call_args_list[0].args[0][0], slot.fallback_handlers[1])
            self.assertEqual(update.call_args_list[0].kwargs["precomputed_l1"][0][0].size, 774)
            self.assertEqual(best[slot][0], outcomes[-1][0])

    def test_played_sides_share_one_full_mask_batch_and_keep_observer_hooks(self):
        from watcher.cv import recognition
        pipeline = VisualSensorPipeline(make_context())
        pipeline.OnResize(640, 360, pipeline.ctx.regions.GetRatioType(640, 360))
        observer = SimpleNamespace(OnTaskFrame=Mock(), OnCardUpdated=Mock())
        pipeline.ctx.observer = observer
        recognizer = make_recognizer([make_art()])
        pipeline.ctx.db.recognizer = recognizer
        pipeline.ctx.db.RecognizeCards = recognizer.RecognizeBatch
        frame = np.random.default_rng(3).integers(0, 256, (360, 640, 4), dtype=np.uint8)
        directive = SensorDirective(state_name="ActionPhase", need_my_played=True, need_op_played=True)
        obs = FrameObservation(0)
        with patch.object(recognizer, "_Recognize", return_value=RecognitionResult(7, 5, .95, {})), \
                patch.object(recognition, "extract_l1_labs_batch", wraps=recognition.extract_l1_labs_batch) as extract:
            pipeline.my_played.Sense(frame, 0, directive, obs)
            pipeline.op_played.Sense(frame, 0, directive, obs)
        self.assertEqual(extract.call_count, 1)
        self.assertEqual(len(extract.call_args.args[0]), 2)
        self.assertEqual(extract.call_args.args[1], "action")
        self.assertEqual(recognizer.templates_l1_T["action"].shape[0], 1044)
        self.assertEqual(observer.OnCardUpdated.call_count, 2)
        self.assertEqual(obs.my_played, obs.op_played)
        self.assertEqual(obs.my_played[0], 7)
        with patch.object(pipeline.op_played, "CanSkip", return_value=True), \
                patch.object(recognizer, "_Recognize", return_value=RecognitionResult(7, 5, .95, {})), \
                patch.object(recognition, "extract_l1_labs_batch", wraps=recognition.extract_l1_labs_batch) as extract:
            pipeline.my_played.Sense(frame, .1, directive, FrameObservation(.1))
            self.assertEqual(len(extract.call_args.args[0]), 1)

    def test_turn_template_cache_matches_scalar_through_threshold_transitions(self):
        def scalar(image, bank):
            lab = cv2.cvtColor(cv2.resize(image[:, :, :3], (16, 16), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2LAB)
            if float(lab[:, :, 0].mean()) < 55:
                return ETurn.Null, 100.0
            scores = []
            for template in bank:
                light = float(np.sum(text.normalize(lab[:, :, 0]) * text.normalize(template[:, :, 0])))
                color = lab[:, :, 1:].astype(np.float32) - 128
                reference = template[:, :, 1:].astype(np.float32) - 128
                chroma = float(np.sum(color * reference) / max(np.linalg.norm(color) * np.linalg.norm(reference), 1e-8))
                scores.append(.6 * light + .4 * chroma)
            index = int(np.argmax(scores))
            b = float(lab[:, :, 2].mean()) - 128
            accepted = scores[index] >= .62 and scores[index] > scores[1-index]
            accepted = accepted and (b >= 12 if index == 0 else b <= 3)
            return ((ETurn.My if index == 0 else ETurn.Op) if accepted else ETurn.Null), max(0, (1-scores[index])*100)

        y, x = np.mgrid[:16, :16]
        images = []
        for blue in range(50, 181):
            image = np.empty((16, 16, 3), np.uint8)
            image[:] = (blue, 130, 150)
            image[(x + y) % 3 == 0] //= 2
            images.append(image)
        bank = np.stack([cv2.cvtColor(images[i], cv2.COLOR_BGR2LAB) for i in (0, -1)])
        states = set()
        for image in images:
            expected, actual = scalar(image, bank), text.MatchTurn(image, {"turn_lab": bank})
            self.assertEqual(actual[0], expected[0])
            self.assertLessEqual(abs(actual[1] - expected[1]), 1e-5)
            states.add(actual[0])
        self.assertEqual(states, {ETurn.My, ETurn.Op, ETurn.Null})

    def test_vectorized_l2_matches_scalar_all_kinds_masks_and_shifts(self):
        rng = np.random.default_rng(23)
        for kind in ("action", "char", "char_ingame"):
            template = extract_l2(make_art(), kind)
            candidates = np.stack([template, np.roll(template, 3, axis=0),
                                   rng.integers(0, 256, template.shape, dtype=np.uint8),
                                   np.full_like(template, 128)])
            custom = safe_mask(kind).copy()
            custom[12:24, 12:24] = False
            for masks in (None, [custom] * len(candidates)):
                for dx, dy in ((0, 0), (-4, -4), (4, 4), (-4, 4), (4, -4)):
                    query = np.pad(template, ((4, 4), (4, 4), (0, 0)), mode="edge")
                    query[4+dy:76+dy, 4+dx:52+dx] = template
                    batch = score_l2_batch(query, candidates, kind, masks)
                    for i, candidate in enumerate(candidates):
                        scalar = score_l2(query, candidate, kind, None if masks is None else masks[i])
                        self.assertLessEqual(abs(scalar[0] - batch[i][0]), 1e-5)
                        self.assertEqual(scalar[2], batch[i][2])
                        np.testing.assert_array_equal(scalar[1], batch[i][1])

    def test_lazy_chroma_reranks_every_candidate_with_native_foreground(self):
        win = next(i for i in text.GAME_OVER_IDS if ECtrlType.IsGameWin(i))
        lose = next(i for i in text.GAME_OVER_IDS if ECtrlType.IsGameLose(i))
        for color, correct, wrong in (((20, 190, 240), win, lose), ((240, 160, 50), lose, win)):
            image = np.zeros((40, 120, 3), np.uint8)
            cv2.putText(image, "WIN", (4, 29), cv2.FONT_HERSHEY_SIMPLEX, .9, color, 2)
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            query, meta = text.ExtractControlStrip(image, gray)
            bank = {"ctrls_strips": np.zeros((13, 16, 48), np.float32),
                    "ctrls_meta": np.tile(meta, (13, 1))}
            bank["ctrls_strips"][correct] = query * .86
            bank["ctrls_strips"][wrong] = query * .96
            with patch.object(text.cv2, "cvtColor", wraps=cv2.cvtColor) as convert:
                result, distance = text.MatchControlBanner(image, gray, bank, (wrong, correct), True)
            self.assertEqual(result, correct)
            self.assertAlmostEqual(distance, 14, places=3)
            self.assertEqual(convert.call_count, 1)
            _, (x, y, width, height) = text.foreground(gray)
            np.testing.assert_array_equal(convert.call_args.args[0], image[y:y+height, x:x+width])
            bank["ctrls_strips"][:] = 0
            with patch.object(text.cv2, "cvtColor", side_effect=AssertionError("Unnecessary Lab conversion")):
                self.assertEqual(text.MatchControlBanner(image, gray, bank, (win, lose), True)[0], -1)

    def test_turn_resize_cache_uses_exact_bytes_and_idle_age(self):
        sensor = make_task(task_type=RoundTurnSensor)
        sensor.db.templates["turn_lab"] = np.zeros((2, 16, 16, 3), np.uint8)
        sensor.turn_crop_box = CropBox(0, 0, 16, 16)
        sensor.frame_buffer = np.full((16, 16, 4), 100, np.uint8)
        sensor._directive = SensorDirective(idle_flags={"turn": True})
        with patch("watcher.sensors.controls.MatchTurn", side_effect=[(ETurn.My, 1), (ETurn.Op, 2),
                                                                    (ETurn.My, 3), (ETurn.Op, 4)]) as match:
            first = sensor.DetectTurn()
            sensor.ctx.clock.AdvanceTo(.03)
            self.assertEqual(sensor.DetectTurn(), first)
            sensor.frame_buffer[0, 0, 0] += 1
            self.assertEqual(sensor.DetectTurn(), (ETurn.Op, 2.0))
            sensor._directive.idle_flags["turn"] = False
            self.assertEqual(sensor.DetectTurn(), (ETurn.My, 3.0))
            sensor._directive.idle_flags["turn"] = True
            sensor.ctx.clock.AdvanceTo(.14)
            self.assertEqual(sensor.DetectTurn(), (ETurn.Op, 4.0))
            self.assertEqual(match.call_count, 4)
        rng = np.random.default_rng(5)
        frame = rng.integers(0, 256, (65, 103, 4), dtype=np.uint8)[:, 3:99]
        bank = {"turn_lab": rng.integers(0, 256, (2, 16, 16, 3), dtype=np.uint8)}
        resized = cv2.resize(frame[:, :, :3], (16, 16), interpolation=cv2.INTER_AREA)
        self.assertEqual(text.MatchTurn(frame, bank), text.MatchTurn(resized, bank))
        with patch.object(text.cv2, "resize", side_effect=AssertionError("Second resize")):
            text.MatchTurn(resized, bank)
        cached = text._turn_templates(bank["turn_lab"])
        bank["turn_lab"][0, 0, 0, 0] ^= 255
        self.assertFalse(np.array_equal(cached[0], text._turn_templates(bank["turn_lab"])[0]))

    def test_dirty_gather_strides_and_in_place_snapshot_refresh(self):
        rng = np.random.default_rng(11)
        padded = rng.integers(0, 256, (80, 140, 4), dtype=np.uint8)
        view = padded[:, 11:131]
        contiguous = np.ascontiguousarray(view)
        owner, box = object(), CropBox(4, 5, 115, 72)
        active = [(owner, "roi", box)]
        samples = []
        calls = []
        class GatherFrame(np.ndarray):
            def __getitem__(self, indices):
                if self.ndim == 1 and isinstance(indices, np.ndarray):
                    calls.append(self)
                return super().__getitem__(indices)
        for frame, expected_calls in ((contiguous.view(GatherFrame), 1), (view.view(GatherFrame), 0)):
            calls.clear()
            gate = DirtyGate(SimpleNamespace(PerfCounter=lambda: 0))
            gate.Observe(owner, "roi", box, frame, True)
            with patch("watcher.sensors.dirty_gate.np.take", wraps=np.take) as take:
                gate.Prepare(frame, active)
            self.assertEqual(take.call_count, 0)
            self.assertEqual(len(calls), expected_calls)
            if expected_calls:
                self.assertTrue(np.shares_memory(calls[0], frame))
            samples.append(gate.samples[(owner, "roi")].copy())
            keys, snapshots = gate._packed_keys, gate._snapshots
            frame[5:72, 4:115, :3] ^= 1
            gate.Prepare(frame, active)
            gate.Observe(owner, "roi", box, frame, True)
            self.assertIs(gate._packed_keys, keys)
            self.assertIs(gate._snapshots, snapshots)
            self.assertFalse(gate._snapshots_dirty)
            np.testing.assert_array_equal(snapshots[gate._key_to_span[(owner, "roi")]], gate.samples[(owner, "roi")])
            gate.Prepare(frame, [])
            self.assertEqual(gate._packed_keys, ())
        np.testing.assert_array_equal(*samples)

    def test_center_confirm_handoff_guards_frame_mask_and_cluster(self):
        for size, cached_size, same_frame, clustered, reuse in ((864, 864, True, False, True),
                (1044, 864, True, False, False), (1044, 1044, True, False, True),
                (864, 864, False, False, False), (864, 864, True, True, False)):
            sensor = make_task()
            box = CropBox(10, 10, 90, 130)
            sensor.db.recognizer = SimpleNamespace(member_clusters={7: []} if clustered else {})
            sensor.ctx.observer = SimpleNamespace(OnCardUpdated=Mock())
            result = RecognitionResult(7, 5, .95, {})
            key = (id(sensor.frame_buffer) if same_frame else -1, sensor._BoxKey(box), cached_size)
            sensor._confirm_cache[key] = result
            with patch.object(sensor, "_ConsumePrecomputedL1", return_value=[(np.ones(size), np.ones(8))]), \
                    patch.object(ActionCardHandler, "UpdateBatch", return_value=[(8, 10, {})]) as update:
                actual = sensor._RecognizeCenterSlots([box], [-1], 0)
            self.assertEqual(update.call_count, int(not reuse))
            if reuse:
                self.assertEqual(sensor.ctx.observer.OnCardUpdated.call_count, 1)

    def test_bright_low_contrast_l2_batch_has_no_float32_cancellation(self):
        rng = np.random.default_rng(24)
        q_l = rng.integers(197, 204, (72, 48), dtype=np.uint8)
        q_lab = np.stack([q_l, np.full((72, 48), 153, np.uint8), np.full((72, 48), 140, np.uint8)], axis=2)
        search = np.pad(q_lab, ((4, 4), (4, 4), (0, 0)), mode="edge")
        t_l = (120 + 3 * (q_l.astype(np.int16) - 200)).astype(np.uint8)
        t_lab = np.stack([t_l, np.full((72, 48), 140, np.uint8), np.full((72, 48), 150, np.uint8)], axis=2)
        scalar_score, _, scalar_off = score_l2(search, t_lab, "action")
        batch_score, _, batch_off = score_l2_batch(search, [t_lab], "action")[0]
        self.assertEqual(batch_off, scalar_off)
        self.assertLessEqual(abs(batch_score - scalar_score), 1e-5)

    def test_sensor_debug_runs_cleanly_under_headless_opencv(self):
        from watcher.test import sensor_debug
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            img_path = os.path.join(tmp, "frame.png")
            out_path = os.path.join(tmp, "out.png")
            cv2.imwrite(img_path, np.zeros((180, 320, 3), dtype=np.uint8))
            with patch.object(sys, "argv", ["game_start.py", img_path]):
                sensor_debug.inspect_sensor("game_start")
            with patch.object(sys, "argv", ["game_start.py", img_path, "--output", out_path]):
                sensor_debug.inspect_sensor("game_start")
            self.assertTrue(os.path.exists(out_path))

    def test_card_flow_reports_missing_op_back_through_error_logger(self):
        from watcher.logic import GameStateMachine
        from watcher.logic.observation import FrameObservation
        errors, debugs = [], []
        sm = GameStateMachine(logger=lambda **kw: debugs.append(kw), error_logger=lambda **kw: errors.append(kw))
        sm.round = 2
        sm.my_card_back_ready = True
        sm.op_card_back_ready = False
        sm.trackers["CardFlow"].Observe(FrameObservation(t=5.0, now_iso="2024-01-01T00:00:05"))
        self.assertEqual(len(errors), 1)
        self.assertEqual(len(debugs), 0)
        self.assertIn("card back", errors[0].get("info", "").lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
