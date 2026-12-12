"""Phase 10 control catalog and per-frame recognition limits."""

import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO), str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).parent)]

import cv2
import numpy as np
from cicd.card_studio.build_database import build_controls, resolve_font_path
from cicd.card_studio.svg_rasterizer import rasterize_svg
from pipeline.test_pipeline import workspace
from test_center_layout import make_task
from test_database_builder import SYNTHETIC_TEXT_SPECS, find_system_font, write_synthetic_controls
from watcher.cv.text import (
    ControlGroupForId, GroupControlIds, MatchControlBanner, MatchIconTemplate, MatchTurn,
    ValidateControlTemplates, normalize,
)
from watcher.db import CardDatabase
from watcher.logic import FrameObservation, SensorDirective
from watcher.sensors.cards import CharacterSensor


class Phase10Tests(unittest.TestCase):
    def test_font_priority(self):
        with workspace() as root:
            with self.assertRaisesRegex(FileNotFoundError, "LUMITRACKER_FONT_PATH"):
                resolve_font_path(root, env={})
            fonts = root / "fonts"
            fonts.mkdir()
            first = fonts / "a.otf"
            first.touch()
            self.assertEqual(resolve_font_path(root, env={}), first)
            default = fonts / "HYWenHei Extended.ttf"
            default.touch()
            self.assertEqual(resolve_font_path(root, env={}), default)
            controls = root / "controls"
            controls.mkdir()
            local = controls / "local.ttf"
            local.touch()
            (controls / "font.local.json").write_text(json.dumps({"font_path": local.name}), encoding="utf-8")
            self.assertEqual(resolve_font_path(root, env={}), local)
            env = {"LUMITRACKER_FONT_PATH": str(first)}
            self.assertEqual(resolve_font_path(root, env=env), first)
            self.assertEqual(resolve_font_path(root, default, env), default)

    def test_group_transform_and_path_commands(self):
        svg = io.StringIO("""<svg viewBox="0 0 32 32">
            <g fill="white" transform="translate(5 5) scale(2)">
                <path d="m0 0 h4 v4 l-4 0 z"/>
                <ellipse cx="9" cy="9" rx="2" ry="3"/>
                <polyline points="0,8 3,9 0,10" stroke="red" fill="none"/>
            </g></svg>""")
        pixels = np.asarray(rasterize_svg(svg))
        self.assertEqual(pixels.shape, (32, 32, 3))
        self.assertEqual(pixels[1, 1].sum(), 0)
        self.assertEqual(pixels[8, 8].sum(), 765)
        self.assertEqual(pixels[23, 23].sum(), 765)
        self.assertGreater(np.count_nonzero(pixels[:, :, 0] > pixels[:, :, 1]), 0)

    def test_extended_catalog(self):
        from PIL import Image, ImageDraw, ImageFont
        font = find_system_font()
        with workspace() as root:
            write_synthetic_controls(root, font)
            controls = root / "controls"
            spec = json.loads((controls / "text_specs.json").read_text(encoding="utf-8"))
            spec["groups"]["round"]["texts"].append("Tour")
            spec["groups"]["bonus"] = {"threshold": .88, "texts": ["Bonus"]}
            (controls / "text_specs.json").write_text(json.dumps(spec), encoding="utf-8")
            templates, meta = build_controls(root, font)
            db = SimpleNamespace(data={"cv_meta": meta})
            self.assertEqual(len(GroupControlIds(db, "round")[0]), 4)
            for group, value in (("round", "Tour"), ("bonus", "Bonus")):
                canvas = Image.new("L", (720, 300))
                ImageDraw.Draw(canvas).text((0, 0), value, font=ImageFont.truetype(str(font), 160), fill=255)
                ids, _, threshold = GroupControlIds(db, group)
                result, _ = MatchControlBanner(None, np.asarray(canvas), templates, ids, threshold=threshold)
                self.assertEqual(ControlGroupForId(meta["control_groups"], result), group)
                self.assertEqual(meta["control_texts"][result], value)
            with self.assertRaises(ValueError):
                ValidateControlTemplates({**templates, "ctrls_meta": templates["ctrls_meta"][:, None]}, meta)
            meta["control_groups"]["bonus"]["ids"] = [0]
            with self.assertRaises(ValueError):
                ValidateControlTemplates(templates, meta)

    def test_build_controls_requires_local_assets_and_valid_glyphs(self):
        font = find_system_font()
        with workspace() as root:
            with self.assertRaises(FileNotFoundError):
                build_controls(root, font)
            controls = root / "controls"
            controls.mkdir(parents=True)
            (controls / "text_specs.json").write_text(json.dumps(SYNTHETIC_TEXT_SPECS), encoding="utf-8")
            with self.assertRaises(FileNotFoundError):
                build_controls(root, font)
        with workspace() as root:
            write_synthetic_controls(root, font)
            spec = json.loads((root / "controls/text_specs.json").read_text(encoding="utf-8"))
            spec["groups"]["game_start"]["texts"] = ["VS", "VS"]
            (root / "controls/text_specs.json").write_text(json.dumps(spec), encoding="utf-8")
            templates, meta = build_controls(root, font)
            self.assertEqual(meta["control_groups"]["game_start"]["ids"], [0])
            spec["groups"]["round"]["texts"].append("VS")
            (root / "controls/text_specs.json").write_text(json.dumps(spec), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "indistinguishable"):
                build_controls(root, font)
        with workspace() as root:
            write_synthetic_controls(root, font)
            spec = json.loads((root / "controls/text_specs.json").read_text(encoding="utf-8"))
            spec["groups"]["game_over_win"]["texts"] = ["\u5bf9\u5c40\u80dc\u5229", "Victory", "\u5bfe\u6226\u52dd\u5229"]
            (root / "controls/text_specs.json").write_text(json.dumps(spec), encoding="utf-8")
            if font.stem.lower() == "arial":
                with self.assertRaisesRegex(ValueError, "indistinguishable"):
                    build_controls(root, font)

    def test_enlarged_action_card_retry_preserves_mid_l2_and_rank3_to_5(self):
        from watcher.cv.image_io import LoadImage
        from watcher.enums import EGameEvent
        db = CardDatabase(database_dir=REPO / "assets/database")
        db.Load()
        try:
            # Rectifying Processor (425) scores ordinary L2 ~0.687 (<0.72) when enlarged 1.20x.
            src = cv2.cvtColor(db.templates["action_l2"][425], cv2.COLOR_LAB2BGR)
            src = cv2.resize(src, (144, 216), interpolation=cv2.INTER_CUBIC)
            h, w = src.shape[:2]
            mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), 0.0, 1.20)
            enlarged = cv2.warpAffine(src, mat, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            result = db.RecognizeCards([enlarged], ["action"])[0]
            self.assertEqual(result.card_id, 425, result.details)
            self.assertAlmostEqual(result.details["scale"], 1.20)
            # Enlarged cards ranked 3..5 in L1 must not be discarded or misrecognized.
            for card_id, dx, dy in ((43, -6, -6), (2, -6, -2)):
                matches = list((REPO / "cards/actions").glob(f"action_{card_id}_*.png"))
                if not matches:
                    continue
                img = LoadImage(str(matches[0]))
                crop = cv2.resize(img[:, :, :3], (144, 216), interpolation=cv2.INTER_AREA)
                tmat = cv2.getRotationMatrix2D((72.0, 108.0), 0.0, 1.20)
                tmat[0, 2] += dx
                tmat[1, 2] += dy
                shifted = cv2.warpAffine(crop, tmat, (144, 216), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
                res = db.RecognizeCards([shifted], ["action"], events=[EGameEvent.MyPlayed])[0]
                self.assertEqual(res.card_id, card_id, (card_id, res.details))
        finally:
            db.Close()

    def test_fixed_and_sliding_icon(self):
        crop = np.random.default_rng(8).integers(0, 256, (24, 24), np.uint8)
        template = normalize(crop)
        self.assertAlmostEqual(MatchIconTemplate(crop, template), 1, places=5)
        padded = np.pad(crop, ((5, 6), (3, 9)))
        self.assertLess(MatchIconTemplate(padded, template), .5)
        self.assertAlmostEqual(MatchIconTemplate(padded, template, template_box_size=(24, 24), search=True),
                               1, places=5)

    def test_svg_reference_fidelity(self):
        icons = REPO / "cards/controls"
        if not (icons / "text_specs.json").is_file() or not (icons / "icons").is_dir():
            self.skipTest("Private cards control sources not present")
        try:
            font = resolve_font_path(REPO / "cards")
        except FileNotFoundError:
            self.skipTest("Commercial game font not present")
        arrays, _ = build_controls(REPO / "cards", font)
        checked = 0
        for name in ("history", "tuning_chevron", "my_turn", "op_turn"):
            ref_path = icons / ("control_" + name + ".png")
            if not ref_path.is_file():
                continue
            checked += 1
            with self.subTest(name=name):
                reference = cv2.imdecode(np.fromfile(ref_path, np.uint8), cv2.IMREAD_COLOR)
                if name.endswith("turn"):
                    turn, distance = MatchTurn(reference, arrays)
                    self.assertEqual(turn.name, "My" if name == "my_turn" else "Op")
                    score = 1 - distance / 100
                else:
                    key = "history_icon" if name == "history" else name
                    score = MatchIconTemplate(cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY), arrays[key])
                self.assertGreaterEqual(score, .92)
        if checked == 0:
            self.skipTest("No private PNG control references present")

    def test_fresh_budget_and_rotation(self):
        sensor = make_task()
        boxes = sensor._layout_boxes[5]
        visited = set()
        for frame in range(3):
            _, slots = sensor._RecognizeCenterSlots(boxes, [-1] * 5, frame / 30)
            self.assertEqual(sensor.last_fresh_l2_count, 2)
            self.assertEqual(sum(slot[0] == -2 for slot in slots), 3)
            visited.update(i for i, slot in enumerate(slots) if slot[0] != sensor.DEFERRED_SLOT)
        self.assertEqual(visited, set(range(5)))

    def test_confirmation_uses_one_budget_slot(self):
        sensor = make_task()
        boxes = sensor._layout_boxes[4]
        key = (id(sensor.frame_buffer), sensor._BoxKey(boxes[2]), 1044)
        sensor._confirm_cache[key] = SimpleNamespace(card_id=1, distance=5.0, quality=1, details={})
        _, slots = sensor._RecognizeCenterSlots(boxes, [-1] * 4, 0)
        self.assertEqual(sensor.last_fresh_l2_count, 2)
        self.assertEqual([s[0] for s in slots], [-1, -2, 1, -2])
        sensor._confirm_cache[(id(sensor.frame_buffer), sensor._BoxKey(boxes[0]), 1044)] = SimpleNamespace(
            card_id=2, distance=4.0, quality=1, details={})
        _, slots = sensor._RecognizeCenterSlots(boxes, [-1] * 4, 1 / 30)
        self.assertEqual(sensor.last_fresh_l2_count, 2)
        self.assertEqual([s[0] for s in slots], [2, -2, 1, -2])

    def test_scan_cost_never_starves_fresh_rotation(self):
        sensor = make_task()
        boxes = sensor._layout_boxes[6]
        visited = set()
        for frame in range(5):
            sensor._last_scan_boxes = 30
            sensor._confirm_cache = {
                (id(sensor.frame_buffer), sensor._BoxKey(boxes[1]), 1044): SimpleNamespace(
                    card_id=495, distance=5.0, quality=1, details={})
            }
            _, slots = sensor._RecognizeCenterSlots(boxes, [-1] * 6, frame / 30)
            self.assertEqual(sensor.last_fresh_l2_count, 2)
            visited.update(i for i, slot in enumerate(slots) if slot[0] != sensor.DEFERRED_SLOT)
        self.assertEqual(visited, set(range(6)))

    def test_vs_slices_unknown_slots(self):
        sensor = make_task(task_type=CharacterSensor)
        directive = SensorDirective(char_mode="vs", unknown_char_slots=(0, 2, 3, 5))
        for frame, expected in enumerate(([0, 2], [3, 5], [0, 2])):
            obs = FrameObservation(frame / 30)
            sensor.Sense(sensor.frame_buffer, frame / 30, directive, obs)
            self.assertEqual([row[0] for row in obs.char_vs], expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
