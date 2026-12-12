"""Instance isolation, config overlays, observers and synthetic capture."""

import copy
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)

import numpy as np
from watcher import config
from watcher.cv import regions as regions
from watcher.engine.context import RuntimeContext
from watcher.db import CardDatabase
from watcher.enums import ERegionType, ERatioType, EActionCard
from watcher.cv.feature import ActionCardHandler, CardHandler, CropBox
from watcher.engine.frame_manager import FrameManager
from watcher.capture.base import CaptureBase
from watcher.capture.synthetic import SyntheticFrameSource
from watcher.protocol.session import SessionController
from watcher.protocol.mailer import ProtocolWriter
from watcher.sensors.base import VisualSensor
from watcher.logic.stream_filter import StreamFilter
from pipeline.backend import BackendSession, MediaClock, Observer
from pipeline.test_pipeline import fake_database, fixture_case, FakeCapture, workspace
from test_protocol import FakeManager, RecordingStream, SID, command


class RuntimeTests(unittest.TestCase):
    def TestOverlayAndStage1PublicOnly(self):
        with workspace() as root:
            public = root / "public.json"
            private = root / "Documents/LumiTracker/config/config.json"
            private.parent.mkdir(parents=True)
            public.write_text('{"threshold":26,"strict_threshold":19}', encoding="utf-8")
            private.write_text('{"threshold":9,"DEBUG":true,"unknown":{"retained":true}}', encoding="utf-8")
            merged = config.LoadConfig(base_config_path=public, user_config_path=private)
            self.assertEqual((merged.threshold, merged.strict_threshold), (9, 19))
            self.assertTrue(merged.DEBUG)
            self.assertTrue(merged.unknown.retained)
            self.assertFalse(merged.DEBUG_SAVE)
            self.assertEqual((merged.debug_dir, merged.cards_dir), ("temp", "cards"))
            self.assertEqual(config.LoadConfig(base_config_path=public, user_config_path=root / "missing").threshold, 26)
            self.assertEqual(json.loads(public.read_text())["threshold"], 26)
            db, session = fake_database(), BackendSession()
            plan = {"id": "config", "database": str(REPO / "assets/database"),
                    "source_path": str(root / "image.png"), "user_config_path": str(private),
                    "case": fixture_case(kind="card_crop", adapter="action")}
            from pipeline import backend
            original_load = config.LoadConfig
            with patch.dict(os.environ, USERPROFILE=str(root), LUMITRACKER_DATA_ROOT=str(root / "Documents/LumiTracker")), \
                    patch.object(config, "LoadConfig", wraps=original_load) as load, \
                    patch.object(session, "GetDatabase", return_value=(db, (db.data, {}, EActionCard.NumSharables.value))), \
                    patch.object(backend, "load_image", return_value=np.zeros((720, 420, 4), np.uint8)):
                result = session.Execute(plan)
                self.assertTrue(all(not call.kwargs.get("user_config_path") and len(call.args) < 2 for call in load.call_args_list))
                self.assertTrue(load.called)
            self.assertEqual(result["status"], "OBSERVED", result.get("reason"))

    def TestReadonlyDatabaseConstructLoadAndCleanup(self):
        with patch.object(Path, "mkdir", side_effect=AssertionError("Runtime mkdir")), \
                patch("os.makedirs", side_effect=AssertionError("Runtime makedirs")):
            db = CardDatabase()
            db.Load()
            self.assertTrue(db.data["actions"])
            self.assertEqual(set(db.templates), {"action_l1", "action_l2", "char_l1", "char_ingame_l1",
                                                 "char_l2", "history_icon", "digits_glyphs",
                                                 "ctrls_strips", "ctrls_meta", "turn_lab", "tuning_chevron"})
            db.Close()
            db.Close()
            self.assertFalse(db.templates)
        with workspace() as root:
            db = CardDatabase(database_dir=root)
            with self.assertRaises(FileNotFoundError):
                db.Load()
            (root / "db.json").write_text("[]", encoding="utf-8")
            with self.assertRaises(ValueError):
                db.Load()
            (root / "db.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                db.Load()
            (root / "db.json").write_bytes((REPO / "assets/database/db.json").read_bytes())
            with self.assertRaises(FileNotFoundError):
                db.Load()
            self.assertEqual(list(root.iterdir()), [root / "db.json"])

    def TestInterleavedFrameManagersAreIsolated(self):
        defaults = copy.deepcopy(regions._REGIONS)
        frame = np.zeros((360, 640, 4), np.uint8)
        def make_engine(index):
            cfg = config.LoadConfig()
            cfg.DEBUG = True
            cfg.threshold, cfg.strict_threshold = (26, 19) if index == 0 else (5, 2)
            table = regions.RegionTable()
            table.ApplyOverride({"E16_9": {"GameStart": [0, 0, .2, .2] if index == 0 else [.4, .4, .1, .1]}})
            clock = MediaClock("2000-01-01T00:00:00" if index == 0 else "2010-01-01T00:00:00")
            db = fake_database()
            db.data["actions"] = [{"zh-HANS": "action", "cost": [0, 0]} for _ in db.data["actions"]]
            db.data["characters"] = [{"zh-HANS": "character", "zh-HANS_short": "char"} for _ in db.data["characters"]]
            db.calls = 0
            events = []
            ctx = RuntimeContext(cfg, table, clock, lambda level, data: events.append((level, copy.deepcopy(data))), db)
            manager = FrameManager(ctx=ctx)
            def detect_start():
                db.calls += 1
                return 10 + index <= cfg.strict_threshold, 10 + index
            manager.sensors.game_start.DetectStart = detect_start
            manager.Resize(640, 360)
            return manager, events
        engines = [make_engine(i) for i in range(2)]
        references = [make_engine(i) for i in range(2)]
        for index, (manager, _) in enumerate(references):
            for tick in range(30):
                manager.ctx.clock.seconds = tick * (.1 if index == 0 else .02)
                manager.OnFrameArrived(frame)
        for tick in range(30):
            for index, (manager, _) in enumerate(engines):
                manager.ctx.clock.seconds = tick * (.1 if index == 0 else .02)
                manager.OnFrameArrived(frame)
        first, second = (entry[0] for entry in engines)
        self.assertIsNot(first.sensors, second.sensors)
        self.assertIsNot(first.db, second.db)
        self.assertIsNot(first.logic, second.logic)
        self.assertNotEqual(first.sensors.game_start.crop_box.left, second.sensors.game_start.crop_box.left)
        self.assertTrue(first.game_started)
        self.assertFalse(second.game_started)
        self.assertNotEqual(first.game_start_time.year, second.game_start_time.year)
        for actual, expected in zip(engines, references):
            self.assertEqual(actual[1], expected[1])
            self.assertEqual(actual[0].db.calls, expected[0].db.calls)
        first.starting_hand.append(42)
        first.ctx.regions.ResetOverrides()
        self.assertEqual(second.starting_hand, [])
        self.assertEqual(second.ctx.regions[ERatioType.E16_9][ERegionType.GameStart], [.4, .4, .1, .1])
        self.assertEqual(regions._REGIONS, defaults)

    def TestCardBatchContextAndStreamFilterContext(self):
        from watcher.cv.recognition import RecognitionResult
        cfg = config.LoadConfig()
        ctx = RuntimeContext(cfg=cfg, db=fake_database())
        handler = ActionCardHandler(ctx=ctx)
        handler.OnResize(CropBox(1, 2, 5, 7))
        frame = np.zeros((10, 8, 4), dtype=np.uint8)
        details = {"l1": .95, "l2": .91, "margin": .10, "alignment": (0, 0), "candidates": []}
        calls = []
        def recognize(images, kinds, events=None, observed_costs=None):
            calls.append((images, kinds, events, observed_costs))
            return [RecognitionResult(0, 9.0, 1.25, details)]
        db = SimpleNamespace(RecognizeCards=recognize)
        self.assertEqual(handler.Update(frame, db, observed_cost=2), (0, 9.0, details))
        self.assertEqual(handler.quality, 1.25)
        self.assertIs(handler.cfg, cfg)
        self.assertTrue(np.shares_memory(calls[0][0][0], frame))
        self.assertEqual(calls[0][0][0].shape, (5, 4, 4))
        self.assertEqual(calls[0][1], ["action"])
        self.assertEqual(calls[0][3], [2])
        a = RuntimeContext(clock=MediaClock())
        b = RuntimeContext(clock=MediaClock())
        a.cfg.strict_threshold, b.cfg.strict_threshold = 1, 19
        left, right = StreamFilter(-1, ctx=a), StreamFilter(-1, ctx=b)
        self.assertEqual(left.Filter(0, dist=10), -1)
        self.assertEqual(right.Filter(0, dist=10), -1)
        self.assertAlmostEqual(left._records[0].weighted_time, 0.02)
        self.assertAlmostEqual(right._records[0].weighted_time, 0.025)

    def TestObserversAndWorkerCleanupAreInstanceOwned(self):
        observer = Observer()
        db = fake_database()
        first = FrameManager(ctx=RuntimeContext(db=db, observer=observer))
        second = FrameManager(ctx=RuntimeContext(db=fake_database()))
        original = CardHandler.Update, VisualSensor.SetFrameBuffer
        frame = np.zeros((360, 640, 4), np.uint8)
        first.Resize(640, 360)
        second.Resize(640, 360)
        observer.Begin(0, 0, frame, (0, 0), (640, 360))
        first.OnFrameArrived(frame)
        boxes = copy.deepcopy(observer.search)
        second.OnFrameArrived(frame)
        self.assertEqual(observer.search, boxes)
        self.assertTrue(boxes)
        observer.End()
        observer.Close()
        self.assertIsNone(observer.frame)
        self.assertEqual((CardHandler.Update, VisualSensor.SetFrameBuffer), original)
        worker = BackendSession()
        db, _ = worker.GetDatabase(REPO / "assets/database")
        worker.Close()
        worker.Close()
        self.assertFalse(worker.databases)
        self.assertFalse(db.templates)

    def TestWemeetContentResizeUsesEffectiveRatio(self):
        manager = FrameManager(client_type="WeMeet", db=fake_database())
        manager.FindContentBox = lambda frame: setattr(manager, "content_box", (40, 20, 680, 380))
        manager.Resize(720, 400)
        with patch.object(manager.sensors, "OnResize", wraps=manager.sensors.OnResize) as resize:
            manager.OnFrameArrived(np.zeros((400, 720, 4), np.uint8))
        resize.assert_called_once_with(640, 360, ERatioType.E16_9)
        self.assertEqual(manager.sensors.game_start.frame_buffer.shape, (360, 640, 4))
        self.assertEqual(manager._last_card_back_size, (640, 360))


class CaptureTests(unittest.TestCase):
    def TestTimerCleanupDoubleCloseDestructorAndExceptions(self):
        from watcher.engine import pacer as pacer_module
        with patch.object(pacer_module.winmm, "timeBeginPeriod", return_value=0) as begin, \
                patch.object(pacer_module.winmm, "timeEndPeriod", return_value=0) as end:
            source = SyntheticFrameSource([])
            source.Start()
            source.Close()
            source.__del__()
            begin.assert_called_once_with(1)
            end.assert_called_once_with(1)
        for method in ("OnStart", "OnClosed", "RequestStop"):
            with patch.object(pacer_module.winmm, "timeBeginPeriod", return_value=0), \
                    patch.object(pacer_module.winmm, "timeEndPeriod", return_value=0) as end:
                source = SyntheticFrameSource([])
                with patch.object(source, method, side_effect=RuntimeError("fixture")):
                    with self.assertRaises(RuntimeError):
                        source.Start()
                source.Close()
                source.__del__()
                end.assert_called_once_with(1)
        with patch.object(pacer_module.winmm, "timeBeginPeriod", return_value=1), patch.object(pacer_module.winmm, "timeEndPeriod") as end:
            source = SyntheticFrameSource([])
            source.Close()
            source.__del__()
            end.assert_not_called()

    def TestSyntheticResizePauseResumeStepAndShutdown(self):
        frames = [np.zeros((2, 3, 4), np.uint8), np.zeros((4, 5, 4), np.uint8), np.zeros((4, 5, 4), np.uint8)]
        source, stream = SyntheticFrameSource(frames), RecordingStream()
        manager = FakeManager()
        session = SessionController(manager, ProtocolWriter(SID, stream), "replay", source)
        session.Handle(command("pause"))
        worker = threading.Thread(target=source.Start, args=(0, session.OnFrameArrived, session.Resize))
        worker.start()
        self.addCleanup(source.RequestStop)
        self.assertTrue(source.started.wait(1))
        self.assertEqual(manager.frames, [])
        session.Handle(command("step", "one", count=1))
        stream.Wait(lambda items: any(m.get("request_id") == "one" and m["payload"]["stage"] == "completed" for m in items))
        self.assertEqual(len(manager.frames), 1)
        self.assertEqual(manager.operations[0], ("resize", 3, 2))
        session.Handle(command("step", "two", count=1))
        stream.Wait(lambda items: any(m.get("request_id") == "two" and m["payload"]["stage"] == "completed" for m in items))
        self.assertEqual(len(manager.frames), 2)
        self.assertEqual(manager.operations[2], ("resize", 5, 4))
        session.Handle(command("resume"))
        worker.join(timeout=1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(manager.frames), 3)
        self.assertEqual([item[0] for item in manager.operations], ["resize", "frame", "resize", "frame", "frame"])
        self.assertFalse(source._timer_period_active)
        session.Close()


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
