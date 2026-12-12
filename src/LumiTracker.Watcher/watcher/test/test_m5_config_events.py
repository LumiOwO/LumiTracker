"""M5 config isolation and complete typed event payload compatibility."""

import copy
import io
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)

import numpy as np
from watcher import config
from watcher.engine.context import RuntimeContext
from watcher.enums import EGameEvent, ERegionType
from watcher.sensors.controls import EGameResult
from watcher.engine.frame_manager import FrameManager
from watcher.protocol.schema import InitConfig, ProtocolError
from watcher.protocol.mailer import ProtocolWriter
from pipeline.test_pipeline import fake_database, workspace
from test_protocol import RecordingStream, SID


class ConfigTests(unittest.TestCase):
    def TestFrontendOwnershipAndExactDefaults(self):
        frontend = json.loads((REPO / "assets/config.json").read_text(encoding="utf-8"))
        expected = {"LOG_INTERVAL", "proc_watch_interval", "lang", "closing_behavior", "theme", "client_type",
                    "capture_type", "show_ui_outside", "show_closing_dialog", "check_updates_on_startup",
                    "subscribe_to_beta_updates", "update_retries", "deck_window_width_ratio", "deck_window_height_ratio",
                    "ob_host", "ob_port", "update_feeds", "notices_url", "tracked_cards"}
        self.assertEqual(set(frontend), expected)
        cfg = config.LoadConfig()
        self.assertEqual(cfg.feature_crop_box0, [0.16666666666666666, 0.4444444444444444, 0.23809523809523808, 0.4166666666666667])
        self.assertEqual(cfg.feature_crop_box1, [0.42857142857142855, 0.3055555555555556, 0.23809523809523808, 0.2777777777777778])
        self.assertEqual(cfg.feature_crop_box2, [0.5285714285714286, 0.7055555555555556, 0.23809523809523808, 0.1388888888888889])
        cfg.feature_crop_box0[0] = -1
        self.assertEqual(config.LoadConfig().feature_crop_box0[0], 0.16666666666666666)
        self.assertEqual((cfg.threshold, cfg.strict_threshold, cfg.frame_limit, cfg.LOG_INTERVAL), (26, 19, 60, 10))

    def TestPostOverlayBoundsAndForwardedSnapshot(self):
        with workspace() as root:
            base, user = root / "base.json", root / "user.json"
            base.write_text('{"LOG_INTERVAL":20,"frame_limit":25,"threshold":22}', encoding="utf-8")
            user.write_text('{"LOG_INTERVAL":30,"frame_limit":35,"threshold":23}', encoding="utf-8")
            cfg = config.LoadConfig(user, {"LOG_INTERVAL":40, "frame_limit":None}, base)
            self.assertEqual((cfg.LOG_INTERVAL, cfg.frame_limit, cfg.threshold), (40, 35, 23))
            cfg = config.LoadConfig(user, base_config_path=base)
            self.assertEqual((cfg.LOG_INTERVAL, cfg.frame_limit), (30, 35))
            invalid = [True, False, "10", None, [], {}, float("nan"), float("inf"), -float("inf"), 5e-324, 10**400, -1, 4000]
            for value in invalid:
                with self.subTest(value=str(value)[:40]):
                    user.write_text(json.dumps({"LOG_INTERVAL":value, "frame_limit":value}), encoding="utf-8")
                    with patch.object(config, "LogWarning") as warn:
                        cfg = config.LoadConfig(user)
                    self.assertEqual((cfg.LOG_INTERVAL, cfg.frame_limit), (10, 60))
                    self.assertEqual(warn.call_count, 2)
                    self.assertEqual(config.LoadConfig(user, {"LOG_INTERVAL":7, "frame_limit":60}).LOG_INTERVAL, 7)
            user.write_text('[]', encoding="utf-8")
            with self.assertRaises(ValueError):
                config.LoadConfig(user)
            self.assertEqual(config.LoadConfig(root / "missing").LOG_INTERVAL, 10)
            for interval, limit in ((.1, 1), (3600, 1000)):
                cfg = config.LoadConfig(overrides={"LOG_INTERVAL": interval, "frame_limit": limit})
                self.assertEqual((cfg.LOG_INTERVAL, cfg.frame_limit), (interval, limit))

    def TestInitIntervalValidationAndOmission(self):
        with workspace() as root:
            path = root / "init.json"
            values = dict(hwnd=0, client_type="YuanShen", capture_type="Synthetic")
            path.write_text(json.dumps(values), encoding="utf-8")
            self.assertIsNone(InitConfig.Load(path).log_interval)
            for interval in (None, .1, 1, 7.5, 3600):
                path.write_text(json.dumps(dict(values, log_interval=interval)), encoding="utf-8")
                self.assertEqual(InitConfig.Load(path).log_interval, interval)
            for interval in (True, "1", [], {}, float("nan"), float("inf"), -float("inf"), 5e-324, 10**400, 0, 3600.1):
                path.write_text(json.dumps(dict(values, log_interval=interval)), encoding="utf-8")
                with self.assertRaises(ProtocolError) as raised:
                    InitConfig.Load(path)
                self.assertEqual(raised.exception.code, "INVALID_FRAME")

    def TestFreshProcessAndBuilderNeverReadFrontendConfig(self):
        bootstrap = r"""
import builtins, io, importlib.util, pathlib, sys
root = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(root / 'src/LumiTracker.Watcher'))
original_open = builtins.open
def guarded_open(path, *args, **kwargs):
    if not isinstance(path, int) and pathlib.Path(path).resolve() == (root / 'assets/config.json').resolve():
        raise AssertionError('Frontend config read')
    return original_open(path, *args, **kwargs)
builtins.open = guarded_open
io.open = guarded_open
from watcher.config import cfg, LoadConfig
assert cfg.frame_limit == 60 and LoadConfig().LOG_INTERVAL == 10
spec = importlib.util.spec_from_file_location('builder', root / 'cicd/card_studio/build_database.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)
instance = builder.DatabaseBuilder('unused-input', 'unused-assets', 'unused-repo')
assert instance.templates == {}
assert 'annoy' not in sys.modules
"""
        result = subprocess.run([sys.executable, "-E", "-B", "-c", bootstrap, str(REPO)],
                                cwd=REPO, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))


class TypedEventTests(unittest.TestCase):
    def TestValidationLegacySinksAndDiagnosticIsolation(self):
        for async_writer in (False, True):
            stream = RecordingStream()
            writer = ProtocolWriter(SID, stream, async_writer=async_writer)
            ctx = RuntimeContext(event_sink=writer, db=fake_database())
            try:
                for bad in ("GameStart", 1, None, EGameEvent.Invalid, EGameEvent.LogFps):
                    with self.assertRaises(ValueError):
                        ctx.EmitEvent(bad)
                for bad in ("LogFps", EGameEvent.Invalid, EGameEvent.GameStart, None):
                    with self.assertRaises(ValueError):
                        ctx.EmitTelemetry(bad)
                with self.assertRaises(ValueError):
                    ctx.EmitEvent(EGameEvent.GameStart, type="GameOver")
                with self.assertRaises(ValueError):
                    ctx.EmitTelemetry(EGameEvent.LogFps, type="GameStart")
                ctx.LogInfo(type="GameStart", info="note")
                ctx.EmitEvent(EGameEvent.GameStart, info="start")
                ctx.EmitTelemetry(EGameEvent.LogFps, fps="24.0")
                self.assertTrue(writer.Flush())
                messages = stream.messages
                by_info = {message["payload"].get("info"): message for message in messages}
                self.assertEqual(by_info["note"]["kind"], "diagnostic")
                self.assertEqual(by_info["note"]["payload"], {"type":"GameStart", "info":"note", "level":"INFO"})
                self.assertEqual(by_info["start"]["kind"], "event")
            finally:
                writer.Close()
        for sink_kind in ("callable", "receive"):
            received = []
            def receive(level, payload):
                received.append((level, payload))
            sink = receive if sink_kind == "callable" else SimpleNamespace(Receive=receive)
            ctx = RuntimeContext(event_sink=sink, db=fake_database())
            ctx.EmitEvent(EGameEvent.GameStart, info="start")
            ctx.EmitTelemetry(EGameEvent.LogFps, fps="24.0")
            self.assertEqual(received, [("INFO", {"type":"GameStart", "info":"start"}), ("INFO", {"type":"LogFps", "fps":"24.0"})])

    def TestUnsupportedRatioBothEngineAndCharacterPaths(self):
        stream = RecordingStream()
        writer = ProtocolWriter(SID, stream)
        manager = FrameManager(ctx=RuntimeContext(event_sink=writer, db=fake_database()))
        manager.Resize(500, 500)
        characters = manager.sensors.characters
        characters.SetFrameBuffer(np.zeros((500, 500, 4), np.uint8))
        characters.SetRegionType(ERegionType.CharVS)
        messages = [item for item in stream.messages if item["payload"].get("type") == "UnsupportedRatio"]
        self.assertEqual(len(messages), 2)
        self.assertTrue(all(item["kind"] == "event" for item in messages))
        self.assertTrue(all(item["payload"] == {"type":"UnsupportedRatio", "client_width":500, "client_height":500} for item in messages))

    def TestAllFullPayloadFixtures(self):
        received = []
        ctx = RuntimeContext(event_sink=lambda level, data: received.append(copy.deepcopy(data)), db=fake_database())
        from watcher.logic.observation import EmittedEvent
        manager = FrameManager(ctx=ctx)
        fixtures = json.loads((Path(__file__).parent / "fixtures/m5_event_payloads.json").read_text(encoding="utf-8"))
        for fixture in fixtures:
            with self.subTest(site=fixture["site"], payload=fixture["payload"]):
                received.clear()
                expected = fixture["payload"]
                event = expected["type"]
                if event == "UnsupportedRatio":
                    ctx.regions.GetRatioType(500, 500)
                elif event == "CaptureTest":
                    manager.log_dir = "capture-test"
                    with patch("watcher.engine.frame_manager.SaveImage"), patch.object(ctx.clock, "Now",
                            return_value=SimpleNamespace(strftime=lambda fmt: "capture")):
                        manager.CaptureTest(np.zeros((360, 640, 4)))
                elif event == "LogFps":
                    manager.frame_count = 24
                    manager.prev_log_time = 0
                    with patch.object(ctx.clock, "PerfCounter", return_value=1):
                        manager.EmitFpsIfDue()
                else:
                    payload = {key: value for key, value in expected.items() if key != "type"}
                    if "cards" in payload:
                        payload.pop("names", None)
                    if "card_id" in payload:
                        payload.pop("name", None)
                    with patch("watcher.engine.frame_manager.CardName", side_effect=lambda card, db: "card:" + str(card)), \
                            patch("watcher.engine.frame_manager.ChracterName", side_effect=lambda card, db: "character:" + str(card)):
                        manager.EmitEvents([EmittedEvent(event, payload)])
                self.assertEqual(received, [expected])
        self.assertEqual(len(fixtures), 14)


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
