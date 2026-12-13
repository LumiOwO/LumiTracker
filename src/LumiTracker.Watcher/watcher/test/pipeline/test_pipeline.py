"""Stage 1A synthetic cases, runtime adapters and source-art audit."""

import contextlib
import copy
import io
import subprocess
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[5]
sys.path[:0] = [str(REPO), str(REPO / "src/LumiTracker.Watcher"), str(REPO / "src/LumiTracker.Watcher/watcher/test")]
os.chdir(REPO)

import cv2
import numpy as np
from pipeline import backend, checks, config, runner, sources
from watcher.engine import clock as clock
from watcher import config as live_config
from watcher.cv import regions as regions
from watcher.database import Database
from watcher.enums import EActionCard, ECharacterCard, ERatioType, ERegionType
from watcher.cv.feature import ActionCardHandler, CardHandler
from watcher.cv.recognition import CardRecognizer, RecognitionResult, descriptor_metadata, extract_l1, extract_l2
from watcher.engine.frame_manager import FrameManager


@contextlib.contextmanager
def workspace():
    root = REPO / "agent/temp/backend-tests"
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as directory:
        yield Path(directory)


def fixture_case(case_id="one", **kwargs):
    return {"case_id": case_id, "kind": "frame_observation", "adapter": "control", "description": "synthetic",
            "source": {"root": "media", "path": "frame.png"}, **kwargs}


def fake_database():
    db = Database.__new__(Database)
    db.data = {"actions": [{}] * EActionCard.NumActions.value, "characters": [{}] * ECharacterCard.NumCharacters.value,
               "cv_meta": {"control_texts": ["VS", "对局胜利", "Victory", "対戦勝利",
                                             "对局失败", "Defeat", "対戦敗北",
                                             "回合", "Round", "ラウンド",
                                             "行动阶段", "Action Phase", "アクションフェーズ"],
                           "control_groups": {
                               name: {"ids": ids, "threshold": threshold, "chroma": chroma}
                               for name, ids, threshold, chroma in (
                                   ("game_start", [0], .76, None), ("game_over_win", [1, 2, 3], .72, "warm"),
                                   ("game_over_lose", [4, 5, 6], .72, "cool"), ("round", [7, 8, 9], .72, None),
                                   ("phase_action", [10, 11, 12], .72, None))}}}
    db.templates = {"action_l1": np.zeros((EActionCard.NumActions.value, 1044), np.float32),
                    "action_l2": np.zeros((EActionCard.NumActions.value, 72, 48, 3), np.uint8),
                    "digits_glyphs": np.zeros((20, 20, 16), np.float32),
                    "ctrls_meta": np.zeros(13, np.float32),
                    "ctrls_strips": np.zeros((13, 16, 48), np.float32),
                    "turn_lab": np.zeros((2, 16, 16, 3), np.uint8),
                    "history_icon": np.zeros((24, 24), np.float32),
                    "tuning_chevron": np.zeros((24, 24), np.float32),
                    "char_ingame_l1": np.zeros((ECharacterCard.NumCharacters.value, 774), np.float32)}
    db.recognizer = CardRecognizer(db.data, db.templates)
    db.RecognizeCards = lambda images, kinds, events=None, observed_costs=None, precomputed_l1=None: [
        RecognitionResult(-1, 100.0, 0.0, {"reason": "synthetic_negative"}) for _ in images]
    return db


class FakeCapture:
    def __init__(self, count=8, fps=60, nominal=None):
        self.count, self.fps, self.nominal, self.index, self.closed = count, fps, nominal or count, 0, False

    def isOpened(self):
        return True

    def get(self, key):
        return self.fps if key == cv2.CAP_PROP_FPS else self.nominal

    def read(self):
        self.index += 1
        return (True, np.zeros((360, 640, 3), np.uint8)) if self.index <= self.count else (False, None)

    def release(self):
        self.closed = True


class PipelineTests(unittest.TestCase):
    def TestResizeAndSingleDecode(self):
        case = fixture_case()
        for size in (None, [2560, 1440], [3840, 2160]):
            case["source"]["resize"] = size
            config.validate_case(case)
        for size in ([0, 1080], [1920], [1920.5, 1080], [True, 1080]):
            case["source"]["resize"] = size
            with self.assertRaises(ValueError):
                config.validate_case(case)
        session = backend.BackendSession()
        self.addCleanup(session.Close)
        case["source"]["resize"] = [1280, 720]
        case["adapter"] = "game_start"
        plan = dict(case=case, id="test", database="assets/database", source_path=str(REPO / "frame.png"))
        with patch.object(backend, "load_image", return_value=np.zeros((360, 640, 3), np.uint8)):
            image = session.Execute(plan, collect_overlays=True)
        self.assertNotEqual(image["status"], "ERROR", image.get("traceback"))
        self.assertEqual(image["media"]["resized_to"], [1280, 720])
        boxes = [b["box"] for b in image["frames"][0]["boxes"]] + [b["box"] for r in image["search_regions"] for b in r]
        self.assertTrue(boxes)
        self.assertTrue(all(0 <= b[0] < b[2] <= 640 and 0 <= b[1] < b[3] <= 360 for b in boxes), boxes)
        case.update(kind="video", adapter="frame_manager")
        config.validate_case(case)
        banner = patch("watcher.sensors.controls.GameStartSensor.DetectStart", return_value=(True, 0.0))
        banner.start()
        self.addCleanup(banner.stop)
        capture = FakeCapture(18, 30)
        with patch.object(cv2, "VideoCapture", return_value=capture) as opened, patch.object(
                backend, "resize_frame", wraps=sources.resize_frame) as convert:
            runs = session.ExecuteMultiSpeed(plan, (1, 2))
        opened.assert_called_once()
        self.assertEqual(capture.index, 19)
        self.assertEqual(convert.call_count, 18)
        clock_type = backend.MediaClock
        for speed in (1, 2):
            with patch.object(cv2, "VideoCapture", return_value=FakeCapture(18, 30)), patch.object(
                    backend, "MediaClock", side_effect=lambda epoch, **kw: clock_type(epoch, speed)):
                separate = session.Execute(plan)
            self.assertNotEqual(runs[speed]["status"], "ERROR", runs[speed].get("traceback"))
            self.assertEqual(runs[speed]["media"]["resized_to"], [1280, 720])
            for field in ("events", "transitions"):
                self.assertTrue(separate[field], field)
                self.assertEqual(runs[speed][field], separate[field])

    def TestTapeCommands(self):
        with workspace() as root:
            (root / "cases").mkdir()
            config.write_json(root / "pack.json", dict(schema_version=1, pack_id="test", asset_roots={"media": "."}))
            video = fixture_case(kind="video", adapter="frame_manager", source={"root": "media", "path": "sample.mp4"})
            config.write_json(root / "cases/test.json", [video, fixture_case("image")])
            writer = cv2.VideoWriter(str(root / "sample.mp4"), cv2.VideoWriter_fourcc(*"avc1"), 10, (640, 360))
            self.assertTrue(writer.isOpened())
            try:
                for _ in range(3):
                    writer.write(np.zeros((360, 640, 3), np.uint8))
            finally:
                writer.release()
            script = Path(__file__).parents[1] / "run_pipeline.py"
            def invoke(*args):
                return subprocess.run([sys.executable, "-E", "-B", str(script), *args, "--tape-dir", str(root)],
                                      capture_output=True, text=True, encoding="utf-8")
            result = invoke("record-tapes", "--pack", str(root / "pack.json"), "--offline", "--all")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            manifest = root / "manifest.json"
            data = config.read_json(manifest)
            entry, = data["cases"]
            self.assertEqual((entry["tape"], entry["frames"]), ("one.jsonl", 3))
            self.assertEqual(set(entry), {"case_id", "observer_mode", "tape", "frames", "events", "status"})
            self.assertFalse(Path(entry["tape"]).is_absolute())
            self.assertNotIn(config.json_text(str(root))[1:-1], config.json_text(data))
            self.assertEqual(invoke("replay-tapes", "--case", "one").returncode, 0)
            # Truncated tape must fail even if emitted events stay identical.
            tape_file = root / entry["tape"]
            lines = tape_file.read_text(encoding="utf-8").splitlines()
            tape_file.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
            self.assertEqual(invoke("replay-tapes", "--case", "one").returncode, 1)
            tape_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
            entry["events"].append({"type": "GameStart", "payload": {}})
            config.write_json(manifest, data)
            self.assertEqual(invoke("replay-tapes").returncode, 1)
            # Case-colliding case IDs must be rejected before recording on Windows.
            config.write_json(root / "cases/test.json", [video, {**video, "case_id": "One"}])
            self.assertEqual(invoke("record-tapes", "--pack", str(root / "pack.json"), "--offline", "--all").returncode, 2)

    def TestClockAndLogging(self):
        try:
            clock.SetClock(lambda: 12.5, lambda: datetime(2000, 1, 2))
            self.assertEqual((clock.PerfCounter(), clock.Now()), (12.5, datetime(2000, 1, 2)))
            calls, payload = [], {"answer": 1}
            live_config.SetLogListener(lambda level, data: calls.append((level, data)), True)
            with patch.object(live_config.logging, "info") as log:
                log.__name__ = "info"
                live_config.LogInfo(payload, answer=2)
                log.assert_not_called()
            self.assertEqual(calls, [("INFO", {"answer": 2})])
            self.assertEqual(payload, {"answer": 1})
        finally:
            clock.ResetClock()
            live_config.ResetLogListener()
        self.assertIsInstance(clock.PerfCounter(), float)
        with patch.object(live_config.logging, "info") as log:
            live_config.LogInfo(answer=2)
            log.assert_called_once_with('{"answer":2}')

    def TestRegionsAndManagerReuse(self):
        defaults = copy.deepcopy(regions._REGIONS)
        try:
            regions.ApplyOverride({"E16_9": {"GameStart": [0, 0, 1, 1]}})
            self.assertEqual(regions.REGIONS[ERatioType.E16_9][ERegionType.GameStart], [0, 0, 1, 1])
            regions.ApplyOverride({ERatioType.E16_9: {ERegionType.Round: [0, 0, .1, .1]}})
            self.assertEqual(regions._REGIONS[ERatioType.E16_9][ERegionType.GameStart], defaults[ERatioType.E16_9][ERegionType.GameStart])
            for overrides in ({"bad": {}}, {"E16_9": {"bad": []}}):
                with self.assertRaises(ValueError):
                    regions.ApplyOverride(overrides)
        finally:
            regions.ResetOverrides()
        self.assertEqual(regions._REGIONS, defaults)
        db = fake_database()
        with patch("watcher.engine.context.CardDatabase", side_effect=AssertionError("Unexpected database construction")):
            self.assertIs(FrameManager(db=db).db, db)
            self.assertIs(FrameManager(db=db).db, db)
        with workspace() as root, patch.multiple(live_config.cfg, DEBUG=True, debug_dir="", database_dir=str(root)):
            with patch.object(Path, "mkdir") as mkdir:
                Database()
                mkdir.assert_not_called()
                self.assertFalse((root / "temp").exists())

    def TestDiscoverySelectionValidation(self):
        with workspace() as root:
            for directory in ("cases", "suites", "profiles"):
                (root / directory).mkdir()
            config.write_json(root / "pack.json", {"schema_version": 1, "pack_id": "p", "asset_roots": {"media": "."}})
            config.write_json(root / "cases/a.json", [fixture_case("a", tags=["smoke"])])
            config.write_json(root / "cases/b.json", {"defaults": fixture_case(), "cases": [{"case_id": "b"}]})
            config.write_json(root / "cases/c.json", fixture_case("c", enabled=False))
            config.write_json(root / "suites/smoke.json", {"suite_id": "smoke", "cases": [{"case_id": "b", "required": False}, "a"]})
            config.write_json(root / "profiles/current.json", {"schema_version": 1, "profile_id": "current", "provenance": "test", "regions": {}})
            pack = config.load_pack(root)
            self.assertEqual(list(pack["cases"]), ["a", "b", "c"])
            self.assertEqual([c["case_id"] for c in config.select_cases(pack, tag="smoke")], ["a"])
            self.assertEqual(len(config.select_cases(pack, all_cases=True)), 2)
            self.assertEqual(config.select_cases(pack, case="c")[0]["enabled"], False)
            self.assertFalse(config.select_cases(pack, suite="smoke")[0]["required"])
            cv2.imwrite(str(root / "frame.png"), np.zeros((20, 20, 3), np.uint8))
            plan = config.make_plan(pack, fixture_case(profile="current", expect={"present": False}))
            self.assertEqual(plan["expected"]["assertions"][0]["path"], "observation.present")
            for selection in ({"tags": ["smoke"]}, {"all": True}):
                config.write_json(root / "suites/selection.json", {"suite_id": "selection", **selection})
                self.assertTrue(config.select_cases(pack, suite="selection"))
            config.write_json(root / "pack.local.json", {"asset_roots": {"media": "elsewhere"}})
            self.assertEqual(config.load_pack(root)["roots"]["media"], root / "elsewhere")
            config.write_json(root / "cases/duplicate.json", fixture_case("a"))
            with self.assertRaises(ValueError):
                config.load_pack(root)
        for change in ({"adapter": "oops"}, {"enabled": "yes"}, {"perf_budget": {"p95_ms": -1}}, {"xfail": ""}):
            with self.assertRaises(ValueError):
                config.validate_case(fixture_case(**change))

    def TestAssertionsStatusAndTiming(self):
        case = fixture_case(expect={"identity": 211, "present": False, "observation.round": 12}, perf_budget={"p95_ms": 15})
        expected = {"case_id": "one", "assertions": config.assertions_for(case)}
        result = {"id": "p:one", "kind": "frame_observation", "observation": {"identity": 211, "present": False, "round": 12},
                  "timing": {"backend": checks.timing_stats([.008, .01])}}
        self.assertEqual(checks.evaluate(result, expected)["status"], "PASS")
        self.assertEqual(checks.evaluate({**result, "timing": {"backend": checks.timing_stats([.02])}}, expected)["status"], "FAIL")
        self.assertEqual(checks.evaluate(result, expected, xfail="fixed")["status"], "XPASS")
        result["observation"]["identity"] = -1
        self.assertEqual(checks.evaluate(result, expected, xfail="known")["status"], "XFAIL")
        self.assertEqual(checks.evaluate(result, expected)["status"], "FAIL")
        self.assertEqual(checks.evaluate(result, expected, observe=True)["status"], "OBSERVED")
        self.assertFalse(checks.compare_assertions([{"path": "observation.round", "op": "min", "value": 10},
            {"path": "observation", "op": "contains", "value": "round"}, {"path": "observation.round", "op": "eq", "value": 12.1, "tolerance": .2}], result))
        for statuses, code in (([], 3), (["PASS", "SKIP"], 3), (["OBSERVED"], 3), (["FAIL", "SKIP"], 1),
                               (["ERROR", "FAIL"], 2), (["PASS", "XFAIL", "XPASS"], 0)):
            self.assertEqual(checks.aggregate([{"status": s} for s in statuses])["exit_code"], code)
        timing = checks.timing_stats([.01, .02, .03])
        self.assertEqual((timing["mean_ms"], timing["p50_ms"], timing["max_fps"]), (20, 20, 50))
        self.assertAlmostEqual(timing["over_20ms_pct"], 100 / 3)
        self.assertIsNone(checks.timing_stats([])["p95_ms"])
        self.assertEqual(checks.perf_compare({"results": [{"id": "p", "timing": {"backend": timing}}]},
            {"results": [{"id": "p", "timing": {"backend": checks.timing_stats([.04])}}]})[0]["metrics"]["mean_ms"]["delta_pct"], 100)
        before = {"results": [{"id": "p", "timing": {"backend": timing, "backend_by_state": {"ActionPhase": timing}}}]}
        self.assertEqual(len(checks.perf_compare(before, before)), 2)
        self.assertEqual(checks.median_timings([{"timing": {"backend": timing}},
                                              {"timing": {"backend": checks.timing_stats([.04])}}])["backend"]["mean_ms"], 30)

    def TestEventFaults(self):
        def event(identity=1, timestamp=1, kind="MyPlayed"):
            return {"type": kind, "payload": {"card_id": identity}, "time": timestamp}
        expected = [{"type": "MyPlayed", "payload": {"card_id": 1}, "window": [1, 2]}]
        coverage = [{"start": 0, "end": 5, "types": ["MyPlayed"]}]
        for observed, fault in (([], "missing"), ([event(2)], "wrong_identity"), ([event(timestamp=.5)], "early"),
                                 ([event(timestamp=3)], "late"), ([event(), event()], "duplicate"), ([event(), event(9)], "extra")):
            self.assertIn(fault, [d["kind"] for d in checks.compare_events(expected, observed, coverage)["differences"]])
        second = {**expected[0], "payload": {"card_id": 2}}
        self.assertIn("order_violation", [d["kind"] for d in checks.compare_events(expected + [second], [event(2), event()], coverage)["differences"]])
        self.assertEqual(checks.compare_events(expected, [event(), event(9, 9)], coverage)["counts"]["unreviewed_actual"], 1)
        negative = [{**coverage[0], "negative": True}]
        self.assertIn("negative_interval", [d["kind"] for d in checks.compare_events([], [event()], negative)["differences"]])
        for kind, matches in (("MyDrawn", True), ("MyCharacters", False), ("OpCharacters", False)):
            a = {"type": kind, "payload": {"cards": [1, 2, 1]}}
            self.assertEqual(checks.payload_matches(a, {"type": kind, "payload": {"cards": [2, 1, 1]}}), matches)
            self.assertFalse(checks.payload_matches(a, {"type": kind, "payload": {"cards": [1, 2]}}))
        # Enum name identities work in both assertions and video event payloads (immune to token ID shifts)
        token_id = EActionCard.CountdownToTheShow2.value
        crop_res = {"id": "p:tok", "kind": "card_crop", "adapter": "action",
                    "observation": {"present": True, "identity": token_id, "identity_name": "CountdownToTheShow2"}}
        crop_exp = {"case_id": "tok", "assertions": config.assertions_for({"kind": "card_crop", "expect": {"present": True, "identity": "CountdownToTheShow2"}})}
        self.assertEqual(checks.evaluate(crop_res, crop_exp)["status"], "PASS")
        bad_exp = {"case_id": "tok", "assertions": config.assertions_for({"kind": "card_crop", "expect": {"identity": "NumSharables"}})}
        self.assertEqual(checks.evaluate(crop_res, bad_exp)["status"], "FAIL")
        ctrl_res = {"id": "p:c", "kind": "frame_observation", "adapter": "control",
                    "observation": {"present": True, "identity": checks.resolve_enum_id("round", "control")}}
        ctrl_exp = {"case_id": "c", "assertions": config.assertions_for({"kind": "frame_observation", "expect": {"identity": "round"}})}
        self.assertEqual(checks.evaluate(ctrl_res, ctrl_exp)["status"], "PASS")
        inline_res = {"id": "p:ic", "kind": "frame_observation", "adapter": "inline_control",
                      "observation": {"present": True, "identity": 1}}
        inline_exp = {"case_id": "ic", "assertions": config.assertions_for({"kind": "frame_observation", "expect": {"identity": "HISTORY"}})}
        self.assertEqual(checks.evaluate(inline_res, inline_exp)["status"], "PASS")
        self.assertTrue(checks.payload_matches(
            {"type": "MyPlayed", "payload": {"card_id": "CountdownToTheShow2"}},
            {"type": "MyPlayed", "payload": {"card_id": token_id}}))
        self.assertTrue(checks.payload_matches(
            {"type": "MyCharacters", "payload": {"cards": ["Ganyu", "Diona", "Kaeya"]}},
            {"type": "MyCharacters", "payload": {"cards": [ECharacterCard.Ganyu.value, ECharacterCard.Diona.value, ECharacterCard.Kaeya.value]}}))
        self.assertTrue(checks.payload_matches(
            {"type": "MyDrawn", "payload": {"cards": ["MintyMeatRolls", "CountdownToTheShow2"]}},
            {"type": "MyDrawn", "payload": {"cards": [token_id, EActionCard.MintyMeatRolls.value]}}))

    def TestVideoSamplingAndEOF(self):
        plan = {"source_path": "synthetic", "case": {"replay": {"start": 0, "max_hz": 50, "timestamp_mode": "cfr"}}}
        for changes, count, error in (({}, 6, False), ({"fps": 30}, 0, True), ({"end": .03}, 1, False)):
            capture = FakeCapture()
            current = copy.deepcopy(plan)
            current["case"]["replay"].update(changes)
            with patch.object(cv2, "VideoCapture", return_value=capture):
                if error:
                    with self.assertRaises(ValueError):
                        sources.VideoSource(current)
                else:
                    source = sources.VideoSource(current)
                    self.assertEqual(len(list(source.Frames())), count)
                    if "end" in changes:
                        self.assertEqual(source.info["decoded"], 3)
            self.assertTrue(capture.closed)
        for capture in (FakeCapture(fps=0), FakeCapture(nominal=12)):
            with patch.object(cv2, "VideoCapture", return_value=capture), self.assertRaises(ValueError):
                list(sources.VideoSource(plan).Frames())
        with patch.object(cv2, "VideoCapture", return_value=FakeCapture(nominal=12)), patch.object(
                sources, "video_stream_frames", return_value=8):
            source = sources.VideoSource(plan)
            self.assertEqual(len(list(source.Frames())), 6)
            self.assertEqual(source.info["verified_stream_frames"], 8)
        sidecar = {**plan, "timestamps": [0, 0, .1], "case": {"replay": {**plan["case"]["replay"], "timestamp_mode": "sidecar"}}}
        with patch.object(cv2, "VideoCapture", return_value=FakeCapture(count=3, fps=float("nan"))):
            source = sources.VideoSource(sidecar)
            self.assertEqual([f[1] for f in source.Frames()], [0, .1])
            self.assertEqual(source.info["duplicate_timestamps"], 1)
            config.json_text(source.info)
        with patch.object(cv2, "VideoCapture", return_value=FakeCapture(count=2)), self.assertRaises(ValueError):
            list(sources.VideoSource(sidecar).Frames())

    def TestSessionIsolationAndOverlay(self):
        db, session = fake_database(), backend.BackendSession()
        plan = {"id": "p:video", "database": str(REPO / "assets/database"), "source_path": str(REPO / "agent/temp/synthetic"),
                "case": fixture_case("video", kind="video", adapter="frame_manager",
                                     replay={"start": 0, "max_hz": 50, "timestamp_mode": "cfr"})}
        profiles = [{"profile_id": "pre52", "regions": {"E16_9": {"CharVS": [.1355, .3595, .087, .2585]}}},
                    {"profile_id": "current", "regions": {}}]
        original, defaults = CardHandler.Update, copy.deepcopy(regions._REGIONS)
        managers = []
        def create_manager(*args, **kwargs):
            manager = FrameManager(*args, **kwargs)
            managers.append(manager)
            return manager
        with patch.object(session, "GetDatabase", return_value=(db, (db.data, {}, EActionCard.NumSharables.value))), \
                patch("watcher.engine.frame_manager.FrameManager", side_effect=create_manager):
            results, geometry = [], []
            for profile in profiles + profiles[::-1]:
                with patch.object(cv2, "VideoCapture", side_effect=lambda _: FakeCapture(count=2)):
                    results.append(session.Execute({**plan, "profile": profile}, True))
                box = managers[-1].sensors.characters.slots[0].crop_box
                geometry.append((box.left, box.top, box.right, box.bottom))
                self.assertIs(CardHandler.Update, original)
                self.assertEqual(regions._REGIONS, defaults)
            self.assertTrue(all(r["status"] == "OBSERVED" for r in results), [r.get("reason") for r in results])
            semantic_frames = [[{k: v for k, v in f.items() if k != "ms"} for f in r["frames"]] for r in results]
            self.assertEqual(semantic_frames[0], semantic_frames[3])
            self.assertEqual(semantic_frames[1], semantic_frames[2])
            self.assertNotIn("frame_timings", results[0])
            self.assertTrue(all(isinstance(f["ms"], float) and f["ms"] >= 0 for f in results[0]["frames"]))
            self.assertEqual(results[0]["source_uri"], Path(plan["source_path"]).resolve().as_uri())
            self.assertEqual(geometry[0], geometry[3])
            self.assertEqual(geometry[1], geometry[2])
            self.assertNotEqual(geometry[0], geometry[1])
            self.assertEqual(len(results[0]["search_regions"]), 1)
            self.assertTrue(all("r" in f and all(b["role"] != "search" for b in f["boxes"]) for f in results[0]["frames"]))
            with patch.object(cv2, "VideoCapture", side_effect=lambda _: FakeCapture(count=2)), patch.object(backend.Observer, "__init__", side_effect=AssertionError("Benchmark observer")):
                with patch.object(runner, "_session", session):
                    result = runner.execute_case(({**plan, "expected": {"case_id": "video"}},
                        {"repeat": 2, "observe": True, "overlays": True, "benchmark": True}))
            self.assertEqual(result["frames"], [])
            self.assertEqual(result["repeat"], 2)
            self.assertEqual(len(result["repeat_timings"]), 2)
            self.assertEqual(len(result["repeat_statuses"]), 2)
            self.assertEqual(result["timing"]["backend_by_state"]["GameNotStarted"]["samples"], 1)
            self.assertIsNone(live_config._log_listener)
            with patch.object(cv2, "VideoCapture", side_effect=lambda _: FakeCapture(count=2)), patch.object(FrameManager, "OnFrameArrived", side_effect=RuntimeError("fixture failure")):
                failed = session.Execute(plan, True)
                self.assertEqual(failed["status"], "ERROR")
            bad_roi = copy.deepcopy(plan)
            bad_roi["case"]["source"]["roi"] = [0, 0, 9999, 9999]
            with patch.object(cv2, "VideoCapture", side_effect=lambda _: FakeCapture(count=2)):
                roi_err = session.Execute(bad_roi, False)
            self.assertEqual((roi_err["status"], roi_err["last_frame"]), ("ERROR", 0))
            self.assertIs(CardHandler.Update, original)
            self.assertEqual(regions._REGIONS, defaults)
            self.assertIsNone(live_config._log_listener)

    def TestReportPortabilityAndOpen(self):
        with workspace() as root:
            case = fixture_case(description="Spaces and Chinese paths")
            failed = runner.error_result(case, "p", ValueError("bad"))
            self.assertEqual(failed["description"], case["description"])
            result = {"id": "p:one", "kind": "frame_observation", "status": "OBSERVED",
                      "description": "</script><script>alert('x')</script>&>", "events": [],
                      "timing": {"backend": checks.timing_stats([.001])}}
            with patch.object(runner, "RUNS", root):
                report = runner.output_report({"results": [result]}, "unsafe <name>", True)
            html = Path(report["html"]).read_text(encoding="utf-8")
            self.assertNotIn("__REPORT__", html)
            self.assertNotIn(result["description"], html)
            self.assertIn("\\u003e", html)
            self.assertIn("\\u003c", html)
            self.assertIn("\\u0026", html)
            self.assertIn("connect-src 'none'", html)
            with patch.object(sys, "stderr", io.StringIO()) as output:
                runner.print_summary(report)
                self.assertIn("HTML: " + report["html"], output.getvalue())
            self.assertTrue(runner.parser().parse_args(["run", "--open", "--visualization"]).open)
            with patch.object(runner, "read_report", return_value=report), \
                    patch.object(runner, "read_json", return_value={"case_id": "one"}), \
                    patch.object(runner, "RUNS", root), patch.object(os, "startfile", side_effect=OSError("No browser")) as launch, \
                    patch.object(sys, "stdout", io.StringIO()), patch.object(sys, "stderr", io.StringIO()) as output:
                code = runner.main(["compare", "--run", "old", "--expectations", "truth", "--visualization", "--open"])
                self.assertEqual(code, 3)
                launch.assert_called_once()
                self.assertIn("Cannot open HTML", output.getvalue())
            session = SimpleNamespace(Execute=lambda *args, **kwargs: copy.deepcopy(result))
            with patch.object(runner, "_session", session):
                single = runner.execute_case(({"case": case, "expected": {"case_id": "one"}},
                    {"repeat": 1, "observe": False, "overlays": False, "benchmark": False}))
            self.assertNotIn("repeat_timings", single)
            self.assertNotIn("repeat_statuses", single)
            audit = {"kind": "database_audit", "expect": {"source_art.mismatched": 0}}
            self.assertEqual(config.assertions_for(audit)[0]["path"], "audit.source_art.mismatched")

    def TestSyntheticAuditAndSourceArt(self):
        with workspace() as root, contextlib.ExitStack() as cleanup:
            cards, directory = root / "cards", root / "db"
            directory.mkdir()
            for folder in ("actions/extras", "characters", "controls", "digits"):
                (cards / folder).mkdir(parents=True)
            image = np.random.RandomState(3).randint(0, 256, (720, 420, 4), dtype=np.uint8)
            matrices = {}
            for family, kind, prefix in (("actions", "action", "action"), ("characters", "char", "character")):
                cv2.imwrite(str(cards / family / (prefix + "_0_test.png")), image)
                for suffix, vector in (("_l1", extract_l1(image, kind)), ("_l2", extract_l2(image, kind))):
                    matrices[kind + suffix] = np.array([vector, vector] if family == "actions" else [vector])
            matrices["char_ingame_l1"] = np.array([extract_l1(image, "char_ingame")])
            cv2.imwrite(str(cards / "actions/extras/extra_0_action_0.png"), image)
            from test_database_builder import write_synthetic_controls
            write_synthetic_controls(cards)
            from cicd.card_studio.build_database import build_controls
            controls, meta = build_controls(cards)
            matrices.update(controls)
            np.savez(directory / "templates.npz", **matrices)
            data = {"actions": [{}], "characters": [{}], "extras": [0],
                    "share_to_internal": [0, 1, -1], "talent_to_character": {}, "artifacts_order": {},
                    "cv_meta": {**descriptor_metadata(), **meta, "confusable_clusters": {}}}
            config.write_json(directory / "db.json", data)
            plan = {"id": "p:audit", "database": str(directory), "cards_root": str(cards),
                    "case": fixture_case("audit", kind="database_audit", adapter="database",
                                         audit={"families": sorted(config.FAMILIES), "cutoff": 100, "source_art_check": True})}
            session = backend.BackendSession()
            cleanup.callback(session.Close)
            with patch.object(Database, "Load", autospec=True, side_effect=Database.Load) as load:
                result = session.Execute(plan)
                again = session.Execute(plan)
                self.assertEqual(load.call_count, 1)
            self.assertEqual(result["status"], "OBSERVED", result.get("reason"))
            self.assertEqual(result["audit"]["source_art"]["matched"], 40)
            self.assertEqual(result["audit"]["source_art"]["mismatched"], 0)
            self.assertTrue(result["audit"]["families"]["actions"]["close_pairs"][0]["same_identity"])
            self.assertIn("l2_similarity", result["audit"]["families"]["actions"]["close_pairs"][0])
            self.assertEqual(result["audit"]["families"]["controls"]["metric"], "Cosine")
            self.assertEqual(result["audit"]["families"]["inline_controls"]["pair_count"], 2)
            self.assertIn("cosine_distance", result["audit"]["families"]["inline_controls"]["minimum"])
            dup_features = {**controls, "turn_lab": np.stack([controls["turn_lab"][0], controls["turn_lab"][0]])}
            dup_plan = {**plan, "case": {**plan["case"], "audit": {"families": ["inline_controls"], "cutoff": 10}}}
            dup_audit = backend.audit_database(dup_plan, None, (data, dup_features, 1))
            self.assertEqual(len(dup_audit["families"]["inline_controls"]["close_pairs"]), 1)
            self.assertEqual(dup_audit["families"]["inline_controls"]["close_pairs"][0]["identities"], [2, 3])
            self.assertEqual(checks.evaluate({**result, "audit": dup_audit},
                                             {"case_id": "audit", "audit_policy": {"forbid_unlisted": True}})["status"], "FAIL")
            self.assertEqual(result["audit"]["source_art"]["counts"], {"canonical": 39, "retired_golden": 1})
            with patch.object(ActionCardHandler, "Update", return_value=(-1, 100.0, {})):
                rejected = session.Execute(plan)
            self.assertEqual(rejected["audit"]["source_art"]["mismatched"], 1)
            self.assertEqual(rejected["audit"]["source_art"]["mismatches"][0]["family"], "golden_extras")
            cv2.imwrite(str(cards / "actions/action_0_test.png"), np.zeros_like(image))
            changed = session.Execute(plan)
            self.assertEqual(changed["audit"]["source_art"]["mismatched"], 1)
            expected = {"case_id": "audit", "audit_policy": {"max_source_art_mismatches": 0}}
            self.assertEqual(checks.evaluate(changed, expected)["status"], "FAIL")
            self.assertEqual(again["audit"].keys(), result["audit"].keys())
            corrupted = {**controls, "digits_glyphs": controls["digits_glyphs"].copy()}
            corrupted["digits_glyphs"][19] *= -1
            with patch("cicd.card_studio.build_database.build_controls", return_value=(corrupted, meta)):
                changed = session.Execute(plan)
            self.assertEqual(changed["audit"]["source_art"]["mismatched"], 2)
            pack = {"pack_id": "synthetic", "root": root, "roots": {"db": directory}, "visualization": True}
            cases = [fixture_case(str(i), kind="database_audit", adapter="database", database={"root": "db", "path": "."},
                                  audit={"families": ["actions"], "cutoff": 0}, expect={"integrity_valid": True}) for i in range(5)]
            for case in cases:
                case.pop("source")
            options = SimpleNamespace(visualization=None, benchmark=True, repeat=1, observe=False, jobs=2)
            with patch.object(runner, "output_report", side_effect=lambda report, label, visualization: {**report, "visualization": visualization}):
                pooled = runner.run_cases(pack, cases, options)
            self.assertTrue(all(r["status"] == "PASS" for r in pooled["results"]), pooled)
            self.assertLessEqual(len({r["worker_pid"] for r in pooled["results"]}), 2)
            self.assertFalse(pooled["visualization"])

    def TestImageAdapters(self):
        db, session = fake_database(), backend.BackendSession()
        frame = np.zeros((360, 640, 3), np.uint8)
        with patch.object(session, "GetDatabase", return_value=(db, (db.data, {}, EActionCard.NumSharables.value))), patch.object(backend, "load_image", return_value=frame):
            for kind in ("card_crop", "frame_observation"):
                for adapter in sorted(config.ADAPTERS[kind]):
                    plan = {"id": "p:image", "database": str(REPO / "assets/database"), "source_path": str(REPO / "agent/temp/space \u4e2d\u6587.png"),
                            "case": fixture_case("image", kind=kind, adapter=adapter)}
                    with self.subTest(adapter=adapter):
                        result = session.Execute(plan, collect_overlays=True)
                        self.assertEqual(result["status"], "OBSERVED", result.get("traceback"))
                        self.assertTrue(result["observation"])

    def TestCharacterAdapterUsesFullFrameCoordinates(self):
        db = fake_database()
        manager = FrameManager(db=db)
        manager.Resize(640, 360)
        frame = np.zeros((360, 640, 4), dtype=np.uint8)
        for index, child in enumerate(manager.sensors.characters.slots):
            box = child.crop_box
            frame[box.top:box.bottom, box.left:box.right] = index + 1
        def recognize(images, kinds, events=None, observed_costs=None):
            self.assertEqual(kinds, ["char"] * 6)
            self.assertTrue(all(image is not None and image.size for image in images))
            return [RecognitionResult(int(image[0, 0, 0]) - 1, 0.0, 1.25, {}) for image in images]
        db.RecognizeCards = recognize
        plan = {"case": fixture_case(adapter="characters")}
        observation = backend.observe_image(plan, manager, frame, None)
        self.assertEqual([slot["identity"] for slot in observation["slots"]], list(range(6)))

    def TestApplyReview(self):
        with workspace() as root:
            for directory in ("cases", "suites", "profiles"):
                (root / directory).mkdir()
            config.write_json(root / "pack.json", {"schema_version": 1, "pack_id": "p", "asset_roots": {"media": "."}})
            config.write_json_preserving_order(root / "cases/images.json", [
                fixture_case("img1", description="first"),
                fixture_case("img2", description="second")
            ])
            config.write_json_preserving_order(root / "cases/videos.json", {
                "defaults": {"kind": "video", "adapter": "frame_manager", "tags": ["video"]},
                "cases": [{"case_id": "vid1", "description": "clip", "source": {"root": "media", "path": "clip.mp4"}}]
            })
            review_file = root / "review-draft.json"
            config.write_json(review_file, {
                "schema_version": 1,
                "kind": "lumitracker_review_batch",
                "pack_id": "p",
                "cases": {
                    "p:img1": {"decision": "approve", "expect": {"present": True, "identity": 8}},
                    "img2": {"decision": "xfail", "expect": {"present": True}, "xfail": "known miss"},
                    "vid1": {
                        "decision": "approve",
                        "expectation": {
                            "case_id": "p:vid1",
                            "reviewed": True,
                            "events": [{"type": "GameStart", "payload": {}, "window": [1.0, 2.0]}],
                            "coverage": [{"start": 0.0, "end": 5.0, "types": ["GameStart"]}]
                        }
                    }
                }
            })
            dry = config.apply_review(root / "pack.json", review_file, dry_run=True)
            self.assertTrue(dry["dry_run"])
            self.assertEqual(len(dry["updated_cases"]), 3)
            self.assertFalse((root / "expected/vid1.json").exists())

            with patch.object(sys, "stdout", io.StringIO()), patch.object(sys, "stderr", io.StringIO()):
                code = runner.main(["apply-review", "--pack", str(root / "pack.json"), "--review", str(review_file)])
            self.assertEqual(code, 0)
            reloaded = config.load_pack(root / "pack.json")
            self.assertEqual(reloaded["cases"]["img1"]["expect"], {"present": True, "identity": 8})
            self.assertEqual(reloaded["cases"]["img2"]["xfail"], "known miss")
            self.assertEqual(reloaded["cases"]["vid1"]["expectation"], "expected/vid1.json")
            self.assertTrue((root / "expected/vid1.json").is_file())
            saved_exp = config.read_json(root / "expected/vid1.json")
            self.assertEqual(saved_exp["case_id"], "vid1")
            self.assertTrue(saved_exp["reviewed"])
            # Clear decision removes expect/xfail cleanly
            config.write_json(review_file, {
                "schema_version": 1, "kind": "lumitracker_review_batch", "pack_id": "p",
                "cases": {"img2": {"decision": "clear"}}
            })
            config.apply_review(root / "pack.json", review_file)
            cleared = config.load_pack(root / "pack.json")["cases"]["img2"]
            self.assertNotIn("expect", cleared)
            self.assertNotIn("xfail", cleared)
            # Pack ID mismatch is rejected without modifying files
            config.write_json(review_file, {
                "schema_version": 1, "kind": "lumitracker_review_batch", "pack_id": "other",
                "cases": {"img1": {"decision": "clear"}}
            })
            with self.assertRaises(ValueError):
                config.apply_review(root / "pack.json", review_file)


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
