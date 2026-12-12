"""Phase 9 timing epochs, lazy recognition, and bounded scheduling."""

from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).parent)]

import numpy as np
from watcher.cv import recognition as recognition
from watcher.engine.frame_manager import FrameManager
from watcher.engine.mailbox import FrameMailbox
from watcher.logic import FrameObservation, SensorDirective, LogicTracker, SubstateBase
from watcher.main import CapturePipeline, _low_1pct_fps
from watcher.sensors.pipeline import VisualSensorPipeline
from pipeline.checks import timing_stats, perf_compare
from test_center_layout import make_context, ActiveLayoutTests
from test_cv_engine import make_art, make_recognizer


class TimingTests(unittest.TestCase):
    def TestMailboxPauseEpochAndCompleteTail(self):
        now = [0.0]
        mailbox = FrameMailbox(record_intervals=True, perf_counter=lambda: now[0])
        frame = np.zeros((2, 2, 4), np.uint8)
        for i in range(1200):
            now[0] = i / 60
            mailbox.PublishFrame(frame)
        published, dropped, dts = mailbox.ConsumeLiveMetrics()
        self.assertEqual((published, dropped, len(dts)), (1200, 1199, 1199))
        mailbox.SetIntervalRecording(False)
        for _ in range(100):
            now[0] += 1
            mailbox.PublishFrame(frame)
        self.assertEqual(mailbox._publish_dts, [])
        mailbox.SetIntervalRecording(True)
        mailbox.ResetPublishTiming()
        self.assertEqual(mailbox.ConsumeLiveMetrics(), (0, 0, []))
        mailbox.PublishFrame(frame)
        now[0] += 1 / 60
        mailbox.PublishFrame(frame)
        self.assertAlmostEqual(mailbox.ConsumeLiveMetrics()[2][0], 1 / 60)
        mailbox.PublishFrame(frame)
        mailbox.ConsumeMetrics()
        self.assertEqual(mailbox._publish_dts, [])
        mailbox.PublishFrame(frame)
        mailbox.CloseAndReleaseOwnedSlots()
        self.assertEqual(mailbox._publish_dts, [])

    def TestPipelineSchemaWallDomainLogIntervalAndLowBounds(self):
        for interval in (0.1, 10, 3600):
            pipeline = CapturePipeline.__new__(CapturePipeline)
            now = [0.0]
            pipeline._ops_perf_counter = lambda: now[0]
            pipeline._log_interval = interval
            pipeline._log_info = Mock()
            pipeline._ResetFpsWindow(now[0])
            for i in range(1, 11):
                now[0] = interval * i / 10
                pipeline._OnLiveFpsWindow(500, 2, 3, 1, [.02, .04], [.02, .05], [1., 3.])
                self.assertEqual(pipeline._log_info.call_count, int(i == 10))
            payload = pipeline._log_info.call_args.kwargs
            self.assertEqual(set(payload), {"info", "capture_fps", "capture_low_1pct_fps", "logic_fps",
                                           "logic_low_1pct_fps", "logic_p99_ms", "logic_max_ms", "dropped"})
            self.assertEqual(payload["info"], "PipelineFps")
            self.assertEqual(payload["dropped"], 10)
            self.assertEqual(payload["logic_max_ms"], 3)
            self.assertEqual(payload["logic_p99_ms"], 3)
            self.assertEqual(payload["capture_fps"], round(30 / interval, 2))
            self.assertEqual(payload["logic_fps"], round(20 / interval, 2))
            for prefix in ("capture", "logic"):
                self.assertGreaterEqual(payload[prefix + "_low_1pct_fps"], 0)
                self.assertLessEqual(payload[prefix + "_low_1pct_fps"], payload[prefix + "_fps"])
        self.assertEqual(_low_1pct_fps([], 60), 0)
        self.assertEqual(_low_1pct_fps([0], 60), 0)

    def TestEpochResetIsIndependentOfStallAndPrecedesFrame(self):
        from watcher.protocol.session import SessionController
        from test_protocol import RecordingStream, SID, command
        from watcher.protocol.mailer import ProtocolWriter
        ctx = make_context()
        manager = FrameManager(ctx=ctx)
        writer = ProtocolWriter(SID, RecordingStream())
        session = SessionController(manager, writer)
        pipeline = CapturePipeline.__new__(CapturePipeline)
        pipeline.session = session
        pipeline.mailbox = FrameMailbox(record_intervals=True)
        session.mailbox = pipeline.mailbox
        pipeline._ops_perf_counter = lambda: 10.0
        pipeline._live_fps = True
        pipeline._timing_epoch_version = 0
        pipeline._ResetFpsWindow(0)
        pipeline._sum_processed = 42
        manager._logic_dts = [100]
        manager.frame_count = 42
        frame = np.zeros((2, 2, 4), np.uint8)
        pipeline.mailbox.PublishFrame(frame)
        session.state, session.state_version = "running", 2
        pipeline._ResetStall(10)
        self.assertEqual(pipeline._timing_epoch_version, 0)
        def admitted_frame(pixels):
            self.assertEqual(pipeline._timing_epoch_version, 2)
            self.assertEqual(pipeline._sum_processed, 0)
            self.assertEqual(manager._logic_dts, [])
            self.assertEqual(manager.frame_count, 0)
            self.assertEqual(pipeline.mailbox.ConsumeLiveMetrics(), (0, 0, []))
        with patch.object(manager, "OnFrameArrived", side_effect=admitted_frame):
            session._ProcessFrame(frame, on_admitted=pipeline._OnAdmitted)
        session.Handle(command("pause"))
        self.assertFalse(pipeline.mailbox._record_intervals)
        for _ in range(100):
            pipeline.mailbox.PublishFrame(frame)
        self.assertEqual(pipeline.mailbox._publish_dts, [])
        session.Handle(command("resume"))
        self.assertTrue(pipeline.mailbox._record_intervals)
        pipeline._is_virtual_clock = False
        pipeline._fps_interval = 1
        with patch.object(manager, "EmitFpsIfDue") as emit:
            with session.lock:
                pipeline._OnIdle()
            emit.assert_called_once()
        self.assertEqual(pipeline._timing_epoch_version, session.state_version)
        self.assertEqual(pipeline.mailbox.ConsumeLiveMetrics(), (0, 0, []))
        pipeline.mailbox.CloseAndReleaseOwnedSlots()
        writer.Close()

    def TestFrameComputeExcludesFpsAndResetReanchors(self):
        manager = FrameManager(ctx=make_context())
        wall = iter((1., 1.003, 1.016, 1.020))
        hook = Mock()
        manager.SetLiveFpsHooks(lambda: (0, 0, []), hook, wall_perf_counter=lambda: next(wall))
        with patch.object(manager.sensors, "Sense", return_value=FrameObservation(0)), \
                patch.object(manager, "EmitFpsIfDue") as emit:
            for _ in range(2):
                manager.OnFrameArrived(np.zeros((2, 2, 4), np.uint8))
            self.assertEqual(emit.call_count, 2)
        np.testing.assert_allclose(manager._logic_compute_ms, [3, 4])
        np.testing.assert_allclose(manager._logic_dts, [.017])
        manager.ResetLiveWallTiming()
        self.assertEqual((manager.frame_count, manager._logic_compute_ms, manager._logic_dts), (0, [], []))
        self.assertIsNone(manager._last_logic_wall_t)

    def TestCrossingFrameEpochDiscardsStatsBeforeEmission(self):
        from watcher.protocol.session import SessionController
        from watcher.protocol.mailer import ProtocolWriter
        from test_protocol import RecordingStream, SID, command
        ctx = make_context()
        manager = FrameManager(ctx=ctx)
        writer = ProtocolWriter(SID, RecordingStream(), async_writer=False)
        self.addCleanup(writer.Close)
        session = SessionController(manager, writer)
        session.state, session.state_version = "running", 2
        with patch("watcher.main.time.perf_counter", side_effect=ctx.clock.PerfCounter):
            pipeline = CapturePipeline(SimpleNamespace(), session, capture_worker=Mock())
            self.addCleanup(pipeline.pacer.Close)
            self.addCleanup(pipeline.mailbox.CloseAndReleaseOwnedSlots)
            pipeline._log_info = Mock()
            self.assertFalse(manager._defer_fps_emit)
            frame = np.zeros((2, 2, 4), np.uint8)
            ctx.clock.AdvanceTo(9.98)
            pipeline.mailbox.PublishFrame(frame)
            ctx.clock.AdvanceTo(9.99)
            pipeline.mailbox.PublishFrame(frame)
            manager.prev_log_time, manager.frame_count = 9.0, 10
            manager._last_logic_wall_t = 9.98
            pipeline._OnLiveFpsWindow(9.99, 10, 10, 1, [.02], [.02], [2.])

            def pause_resume(*args):
                self.assertEqual(pipeline._timing_epoch_version, 2)
                self.assertTrue(session.frame_active)
                self.assertTrue(manager._defer_fps_emit)
                session.Handle(command("pause"))
                session.Handle(command("resume"))
                ctx.clock.AdvanceTo(10.02)
                return FrameObservation(9.99)

            with patch.object(manager.sensors, "Sense", side_effect=pause_resume), \
                    patch.object(manager, "EmitFpsIfDue", wraps=manager.EmitFpsIfDue) as emit:
                session._ProcessFrame(frame, on_admitted=pipeline._OnAdmitted,
                                      on_completed=pipeline._OnPacketCompletedLocked)
                self.assertFalse(manager._defer_fps_emit)
                emit.assert_not_called()
            pipeline._log_info.assert_not_called()
            self.assertEqual(pipeline._timing_epoch_version, session.state_version)
            self.assertEqual(pipeline._wall_window_start, 10.02)
            self.assertEqual(pipeline._last_arrival_time, 10.02)
            self.assertFalse(pipeline._stall_warned)
            self.assertEqual((manager.frame_count, manager._logic_dts, manager._logic_compute_ms), (0, [], []))
            self.assertIsNone(manager._last_logic_wall_t)
            self.assertEqual((pipeline._sum_processed, pipeline._sum_published, pipeline._sum_dropped), (0, 0, 0))
            self.assertEqual((pipeline._publish_dts, pipeline._logic_dts, pipeline._logic_compute_ms), ([], [], []))
            self.assertEqual(pipeline.mailbox.ConsumeLiveMetrics(), (0, 0, []))

            session.Handle(command("pause", request_id="pause-idle"))
            session.Handle(command("resume", request_id="resume-idle"))
            pipeline._sum_processed, manager.frame_count = 10, 10
            ctx.clock.AdvanceTo(10.03)
            pipeline._is_virtual_clock = False
            with session.lock:
                pipeline._OnIdle()
            self.assertEqual((pipeline._sum_processed, manager.frame_count), (0, 0))
            self.assertEqual(pipeline._wall_window_start, 10.03)
            pipeline._log_info.assert_not_called()
            ctx.clock.AdvanceTo(20.04)
            with patch.object(manager.sensors, "Sense", return_value=FrameObservation(20.04)):
                session._ProcessFrame(frame, on_admitted=pipeline._OnAdmitted,
                                      on_completed=pipeline._OnPacketCompletedLocked)
            pipeline._log_info.assert_called_once()
            self.assertEqual(pipeline._log_info.call_args.kwargs["info"], "PipelineFps")
            with patch.object(manager.sensors, "Sense", side_effect=RuntimeError("Frame failed")):
                with self.assertRaisesRegex(RuntimeError, "Frame failed"):
                    session._ProcessFrame(frame, on_completed=pipeline._OnPacketCompletedLocked)
            self.assertFalse(manager._defer_fps_emit)

    def TestOfflineLowTailComparisonAndViewer(self):
        stats = timing_stats([.001] * 198 + [.02, .04])
        self.assertAlmostEqual(stats["low_1pct_ms"], 30)
        self.assertAlmostEqual(stats["low_1pct_fps"], 1000 / 30)
        for samples in ([], [0]):
            self.assertIsNone(timing_stats(samples)["low_1pct_fps"])
        base = {"results": [{"id": "x", "timing": {"backend": stats}}]}
        after = {"results": [{"id": "x", "timing": {"backend": timing_stats([.01])}}]}
        metrics = perf_compare(base, after)[0]["metrics"]
        self.assertEqual(metrics["low_1pct_ms"]["delta_ms"], -20)
        self.assertAlmostEqual(metrics["low_1pct_fps"]["delta_fps"], 100 - 1000 / 30)
        viewer = (Path(__file__).parent / "pipeline/templates/viewer.html").read_text(encoding="utf-8")
        for text in ("BUDGET_60_MS = 16.67", "16.7ms (60fps)", "1% Low FPS", "low_1pct_fps", "<60fps %"):
            self.assertIn(text, viewer)


class RecognitionTests(unittest.TestCase):
    def TestFlatSearchSkipsCorrelationAndTieBreak(self):
        template = np.random.default_rng(913).integers(0, 256, (72, 48, 3), dtype=np.uint8)
        for kind in ("action", "char", "char_ingame"):
            prepared = recognition.PreparedTemplate(template, kind)
            self.assertTrue(prepared.nonflat)
            for value in (0, 128, 255):
                search = np.full((80, 56, 3), value, np.uint8)
                cache = {}
                with patch.object(recognition.cv2, "matchTemplate", wraps=recognition.cv2.matchTemplate) as match, \
                        patch.object(recognition.np, "argwhere", side_effect=AssertionError("Unexpected tie break")):
                    aligned, offset, actual = recognition._align_l2(
                        search, template, kind, prepared=prepared, alignment_cache=cache)
                    self.assertIsNone(aligned)
                    self.assertEqual(offset, (0, 0))
                    self.assertIs(actual, prepared)
                    self.assertEqual(match.call_count, 2)
                    for call in match.call_args_list:
                        self.assertIs(call.args[1], prepared.align_weights)
                    match.reset_mock()
                    results = recognition.score_l2_batch(
                        search, [template] * 2, kind, prepared=[prepared] * 2, alignment_cache=cache)
                    self.assertEqual(results, [(-1.0, None, (0, 0))] * 2)
                    match.assert_not_called()

    def TestFloat64NearTieAlignmentRowMajor(self):
        rng = np.random.default_rng(912)
        for kind in ("action", "char", "char_ingame"):
            for low_contrast in (True, False):
                search = rng.integers(220 if low_contrast else 0, 235 if low_contrast else 256,
                                      (80, 56, 3), dtype=np.uint8)
                template = search[4:76, 4:52].copy()
                for mask in (None, recognition.safe_mask(kind).copy()):
                    if mask is not None:
                        mask[20:32, 10:22] = False
                    p = recognition.PreparedTemplate(template, kind, mask)
                    valid = p.align_mask != 0
                    tpl = template[:, :, 0][valid].astype(np.float64)
                    tpl -= tpl.mean()
                    scores = []
                    for y in range(9):
                        for x in range(9):
                            query = search[y:y + 72, x:x + 48, 0][valid].astype(np.float64)
                            query -= query.mean()
                            scores.append(np.dot(query, tpl) / (np.linalg.norm(query) * np.linalg.norm(tpl)))
                    y, x = divmod(int(np.argmax(scores)), 9)
                    result = recognition.score_l2_batch(search, [template], kind, [mask], [p])[0]
                    self.assertEqual(result[2], (x - 4, y - 4))
        # Repeating luminance forces exact ties at multiple shifts.
        search = np.zeros((80, 56, 3), np.uint8)
        search[:, :, 0] = 220 + np.indices((80, 56)).sum(axis=0) % 2 * 10
        search[:, :, 1:] = 128
        result = recognition.score_l2_batch(search, [search[4:76, 4:52].copy()])[0]
        self.assertEqual(result[2], (-4, -4))

    def TestLazyReadersMemoizeAcrossScaledRetry(self):
        image = make_art()
        recognizer = make_recognizer([image, image])
        reader = Mock(return_value=-1)
        seen = []
        def recognize(image, kind, similarities, event, observed_cost, scale=1., cost_reader=None, alignment_cache=None):
            seen.append(cost_reader())
            return recognition.RecognitionResult(-1, 10, 0, {"reason": "margin", "l1": .8, "l2": .8})
        with patch.object(recognizer, "_Recognize", side_effect=recognize):
            recognizer.RecognizeBatch([image], ["action"], cost_readers=[reader])
        self.assertEqual(seen, [None, None])
        reader.assert_called_once()
        reader.reset_mock()
        recognizer.RecognizeBatch([image], ["action"], cost_readers=[reader])
        reader.assert_not_called()

    def TestActiveLayoutLazyToEagerMaterializesCosts(self):
        fixture = ActiveLayoutTests()
        sensor, boxes, _ = fixture.MakeActive(2)
        sensor._active_layout_cache = None
        with patch.object(sensor, "_ReadCost", return_value=3) as read:
            sensor.DetectCenterCards(read_costs=False)
            read.assert_not_called()
            self.assertIsNone(sensor._active_layout_cache[3])
            sensor.ctx.clock.AdvanceTo(.1)
            self.assertEqual(sensor.DetectCenterCards(), (boxes, [3, 3]))
            self.assertEqual(read.call_count, 2)
            self.assertEqual(sensor._active_layout_cache[3], [3, 3])

    def TestCostReaderOnlyOnEligibleClusterMargin(self):
        image = make_art()
        recognizer = make_recognizer([image, image])
        cluster = {"members": [0, 1], "patches": [[0, 0, 48, 72]]}
        recognizer.member_clusters = {0: cluster, 1: cluster}
        recognizer.data["actions"][0]["cost"] = [1]
        recognizer.data["actions"][1]["cost"] = [2]
        aligned = recognition.extract_l2(image)
        reader = Mock(return_value=2)
        with patch.object(recognition, "score_l2_batch", return_value=[(.9, aligned, (0, 0))] * 2), \
                patch.object(recognition, "score_patch", return_value=.9):
            result = recognizer._Recognize(image, "action", np.array([.8, .79]), None, None, cost_reader=reader)
        reader.assert_called_once()
        self.assertEqual(result.card_id, 1)
        reader.reset_mock()
        with patch.object(recognition, "score_l2_batch", return_value=[(.9, aligned, (0, 0))] * 2), \
                patch.object(recognition, "score_patch", side_effect=[.95, .75]):
            recognizer._Recognize(image, "action", np.array([.8, .79]), None, None, cost_reader=reader)
        reader.assert_not_called()

    def TestCrossSensorActionLabsOneBatchAndMasks(self):
        from watcher.sensors import cards
        ctx = make_context()
        recognizer = make_recognizer([make_art()])
        ctx.db.recognizer = recognizer
        pipeline = VisualSensorPipeline(ctx)
        from watcher.enums import ERatioType
        pipeline.OnResize(1920, 1080, ERatioType.E16_9)
        frame = np.zeros((1080, 1920, 4), np.uint8)
        d = SensorDirective(state_name="ActionPhase", need_my_played=True, need_op_played=True,
                            need_center=True)
        obs = FrameObservation(0)
        with patch.object(cards, "extract_l1_labs_batch", wraps=cards.extract_l1_labs_batch) as extract, \
                patch.object(cards.ActionCardHandler, "UpdateBatch", return_value=[(-1, 100, {})] * 2) as update:
            cards.prepare_action_batch(frame, 0, d, obs, (pipeline.my_played, pipeline.op_played), pipeline.center)
            pipeline.center._ActionLabs(pipeline.center._sentinel_boxes)
            pipeline.my_played.Sense(frame, 0, d, obs)
            pipeline.op_played.Sense(frame, 0, d, obs)
        self.assertEqual(extract.call_count, 1)
        self.assertEqual(len(extract.call_args.args[0]), 2 + len(pipeline.center._sentinel_boxes))
        self.assertEqual([entry[0].size for call in update.call_args_list for entry in call.kwargs["precomputed_l1"]], [1044, 1044])
        labs = pipeline.center._ActionLabs(pipeline.center._sentinel_boxes)
        vectors = recognition.vectors_from_labs_batch(labs, recognition.action_center_mask())
        self.assertEqual(vectors.shape[1], 864)


class SchedulingTests(unittest.TestCase):
    def TestPeakSheddingBeforeDueAt6015FpsAndStall(self):
        for times, expected in (([0, 1/60, 2/60, 3/60], [0, 3/60]),
                                ([0, 1/30, 2/30], [0, 2/30]),
                                ([0, 1/15, 2/15], [0, 1/15, 2/15]), ([0, .5], [0, .5]),
                                ([1, .1, .1 + 1/60], [1, .1])):
            pipeline = VisualSensorPipeline(make_context())
            pipeline._sized = True
            executed = []
            for sensor in pipeline._sensors:
                sensor.DirtyRegions = Mock(return_value=())
                sensor.Sense = Mock()
            def center(frame, t, directive, obs):
                obs.center_count = 2
                pipeline.center.last_fresh_l2_count = 2
            pipeline.center.Sense.side_effect = center
            def poll(frame, t, directive, obs):
                pipeline.game_start.Due("poll", t, .1)
                executed.append(t)
            pipeline.game_start.Sense.side_effect = poll
            with patch("watcher.sensors.pipeline.prepare_action_batch"):
                for t in times:
                    previous = dict(pipeline.game_start._timers)
                    pipeline.Sense(np.zeros((2, 2, 4), np.uint8), t, None,
                                   SensorDirective(char_mode="ingame"))
                    if t not in expected:
                        self.assertEqual(pipeline.game_start._timers, previous)
            self.assertEqual(executed, expected)
            self.assertEqual(pipeline.characters.Sense.call_count, len(expected))
            pipeline.Reset()
            self.assertIsNone(pipeline._last_poller_t)
            self.assertEqual(pipeline._shed_streak, 0)

    def TestHeavyFramesAt14FpsConfirmAllCharacterSlots(self):
        from watcher.logic import GameStateMachine
        from watcher.enums import ERatioType
        from watcher.logic.stream_filter import CHAR_IN_GAME_FALLBACK_PROFILE, CHAR_VS_PROFILE
        ctx = make_context()
        pipeline = VisualSensorPipeline(ctx)
        pipeline.OnResize(1920, 1080, ERatioType.E16_9)
        machine = GameStateMachine()
        machine.state_name = "ActionPhase"
        tracker = machine.trackers["Characters"]
        self.assertTrue(all(f.max_dt == CHAR_VS_PROFILE["max_dt"] for f in tracker.char_filters))
        directive = machine._Directive(SensorDirective())
        for sensor in pipeline._sensors:
            sensor.DirtyRegions = Mock(return_value=())
            if sensor is not pipeline.characters:
                sensor.Sense = Mock()

        def center(frame, t, directive, obs):
            obs.center_count = pipeline.center.last_fresh_l2_count = 2

        pipeline.center.Sense.side_effect = center
        quality = 1.0
        pipeline.characters.SenseInGame = Mock(side_effect=lambda indices: {
            pipeline.characters.slots[i]: (i + 1, 0, quality) for i in indices})
        frame = np.zeros((1080, 1920, 4), np.uint8)
        events = []
        with patch("watcher.sensors.pipeline.prepare_action_batch"):
            for index in range(22):
                t = index / 14
                ctx.clock.AdvanceTo(t)
                obs = pipeline.Sense(frame, t, None, directive)
                emitted, directive = machine.Step(obs)
                events.extend(event.event for event in emitted)
                self.assertEqual(pipeline._shed_streak, 0)
                if all(card >= 0 for card in tracker.characters):
                    break
        self.assertEqual(tracker.characters, [1, 2, 3, 4, 5, 6])
        self.assertLess(t, CHAR_IN_GAME_FALLBACK_PROFILE["window_time"])
        self.assertEqual(events, ["MyCharacters", "OpCharacters"])

    def TestPendingPollerDoesNotStarveIdlePeers(self):
        pipeline = VisualSensorPipeline(make_context())
        pipeline._sized = True
        for sensor in pipeline._sensors:
            sensor.DirtyRegions = Mock(return_value=())
            sensor.Sense = Mock()
        def center(frame, t, directive, obs):
            obs.center_count = pipeline.center.last_fresh_l2_count = 3
        pipeline.center.Sense.side_effect = center
        with patch("watcher.sensors.pipeline.prepare_action_batch"):
            for tick in range(5):
                pipeline.Sense(np.zeros((2, 2, 4), np.uint8), tick / 60, None,
                               SensorDirective(idle_flags={"game_start": False}))
        for sensor in pipeline._pollers:
            self.assertEqual(sensor.Sense.call_count, 5)

    def TestCustomSubstateThroughFrameManager(self):
        manager = FrameManager(ctx=make_context())
        class CustomTracker(LogicTracker):
            name = "Extension"

            def Reset(self, scope="match", directive=None):
                self.scope = scope

        class Custom(SubstateBase):
            name = "Custom"
            paused_trackers = ("Tuning", "Extension")
        tracker = CustomTracker()
        manager.logic.RegisterTracker(tracker)
        manager.logic.RegisterSubstate(Custom())
        manager.logic.EnterSubstate("Custom")
        from watcher.logic import EGameState
        self.assertEqual(manager.state.GetState(), EGameState.ActionPhase)
        self.assertEqual(manager.logic.state_name, "Custom")
        self.assertTrue(manager.logic.directive.clear_tuning_state)
        self.assertEqual(tracker.scope, "pause")
        manager.StartNewGame()
        self.assertIsNone(manager.logic._active_substate)


class SurgicalCacheTests(unittest.TestCase):
    def TestDirtyPlansReuseAcrossActiveAndNegativeToggles(self):
        from watcher.sensors.dirty_gate import DirtyGate
        from watcher.cv.feature import CropBox
        owner = object()
        gate = DirtyGate(SimpleNamespace(PerfCounter=lambda: 0))
        frame = np.zeros((100, 160, 4), np.uint8)
        regions = [(owner, "a", CropBox(0, 0, 40, 60)), (owner, "b", CropBox(50, 0, 100, 60))]
        for o, name, box in regions:
            gate.Observe(o, name, box, frame, True)
        gate.Prepare(frame, regions)
        keys, channels = gate._packed_keys, gate._flat_channels
        gate.Prepare(frame, regions[:1])
        with patch("watcher.sensors.dirty_gate.np.cumsum", wraps=np.cumsum) as compile_offsets:
            gate.Prepare(frame, regions)
        compile_offsets.assert_not_called()
        self.assertIs(gate._packed_keys, keys)
        self.assertIs(gate._flat_channels, channels)
        gate.Invalidate(object())
        gate.Prepare(frame, regions)
        self.assertIs(gate._packed_keys, keys)
        for negative in (False, True):
            gate.Observe(*regions[1], frame, negative)
            gate.Prepare(frame, regions)
        self.assertIs(gate._packed_keys, keys)
        snapshots = gate._snapshots
        gate.Observe(*regions[0], frame, True)
        self.assertIs(gate._snapshots, snapshots)
        self.assertEqual(gate._mads[(owner, "a")], 0)
        for width in range(65, 135):
            box = CropBox(0, 0, width, 80)
            gate.Observe(owner, "c", box, frame, True)
            gate.Prepare(frame, [(owner, "c", box)])
        self.assertLessEqual(len(gate._plan_cache), 64)
        gate.Invalidate()
        self.assertEqual(gate._plan_cache, {})

    def TestScaledRetryReusesSearchAndPlanesExactly(self):
        image = make_art()
        recognizer = make_recognizer([image, image])
        seen = []
        original = recognition.score_l2_batch
        vector = recognition.extract_l1(image)
        similarities = vector @ recognizer.templates_l1_T["action"]
        def score(search, *args):
            cache = args[-1]
            result = original(search, *args)
            seen.append((search, cache, cache["search_planes"]))
            return result
        with patch.object(recognition, "extract_search", wraps=recognition.extract_search) as extract, \
                patch.object(recognition, "score_l2_batch", side_effect=score):
            actual = recognizer.RecognizeBatch([image], ["action"], precomputed_l1=[(vector, similarities)])[0]
        self.assertEqual(extract.call_count, 1)
        self.assertEqual(len(seen), 2)
        self.assertIs(seen[0][0], seen[1][0])
        self.assertIs(seen[0][1], seen[1][1])
        self.assertIs(seen[0][2], seen[1][2])
        similarities = recognition.extract_l1(image) @ recognizer.templates_l1_T["action"]
        first = recognizer._Recognize(image, "action", similarities, None, None)
        retry = recognizer._Recognize(image, "action", similarities, None, None, scale=1.20)
        expected = retry if retry.card_id >= 0 or retry.details["l2"] > first.details["l2"] else first
        self.assertEqual(actual, expected)

    def TestPlayedReuseInvalidationAndObserver(self):
        from watcher.sensors.cards import PlayedCardSensor
        from watcher.cv.feature import ActionCardHandler, CropBox
        from watcher.enums import ERatioType
        ctx = make_context()
        ctx.db.recognizer = SimpleNamespace(member_clusters={})
        ctx.observer = Mock()
        sensor = PlayedCardSensor(ctx)
        sensor.OnResize(1920, 1080, ERatioType.E16_9)
        sensor.frame_buffer = np.zeros((1080, 1920, 4), np.uint8)
        vector = np.array([1., 0.], np.float32)
        result = (7, 5., {"l2": .95, "margin": .2})
        def update(handlers, *args, **kwargs):
            handlers[0].quality, handlers[0].details = 1.25, result[2]
            return [result]
        with patch.object(ActionCardHandler, "UpdateBatch", side_effect=update) as recognize:
            sensor.SenseCard(precomputed_l1=(vector, vector))
            ctx.clock.AdvanceTo(.999)
            self.assertEqual(sensor.SenseCard(precomputed_l1=(vector, vector)), result[:2])
            self.assertEqual(recognize.call_count, 1)
            ctx.observer.OnCardUpdated.assert_called_once_with(sensor.card_handler, sensor.frame_buffer, result)
            for cause in ("ttl", "cosine", "cluster", "resize", "reset", "box", "clock", "flag", "standalone"):
                before = recognize.call_count
                entry = (vector, vector)
                if cause == "ttl": ctx.clock.AdvanceTo(1.0)
                if cause == "cosine": entry = (np.array([0., 1.], np.float32), vector)
                if cause == "cluster": ctx.db.recognizer.member_clusters = {7: {}}
                if cause == "resize": sensor.OnResize(1920, 1080, ERatioType.E16_9)
                if cause == "reset": sensor.Reset()
                if cause == "box": sensor.card_handler.crop_box = CropBox(0, 0, 40, 60)
                if cause == "clock": ctx.clock.AdvanceTo(.5)
                if cause == "flag": ctx.cfg.stable_slot_l2_reuse = False
                if cause == "standalone": entry = None
                sensor.SenseCard(precomputed_l1=entry)
                self.assertEqual(recognize.call_count, before + 1, cause)
                ctx.db.recognizer.member_clusters = {}
                ctx.cfg.stable_slot_l2_reuse = True
                sensor.SenseCard(precomputed_l1=(vector, vector))

    def TestDirectiveReuseAndExternalMutation(self):
        from watcher.logic import EGameState
        from watcher.enums import ETurn
        from watcher.logic.base import EGameState as BaseState
        from watcher.logic.state_machine import EGameState as ModuleState
        self.assertIs(EGameState, BaseState)
        self.assertIs(EGameState, ModuleState)
        manager = FrameManager(ctx=make_context())
        manager.sensors.Sense = Mock(side_effect=lambda *args: FrameObservation(0))
        frame = np.zeros((2, 2, 4), np.uint8)
        with patch.object(manager.logic, "_Directive", wraps=manager.logic._Directive) as directive:
            manager.OnFrameArrived(frame)
            manager.OnFrameArrived(frame)
            self.assertEqual(directive.call_count, 2)
            for mutate in (lambda: setattr(manager, "round", 2), lambda: setattr(manager, "turn", ETurn.My),
                           lambda: setattr(manager, "state", EGameState.ActionPhase),
                           lambda: setattr(manager.logic, "state_name", "StartingHand"),
                           manager.StartNewGame):
                count = directive.call_count
                mutate()
                manager.OnFrameArrived(frame)
                self.assertEqual(directive.call_count, count + 2)


class FinalPolishTests(unittest.TestCase):
    def TestOpponentDeckOnlyDuringCenterEpisodes(self):
        from watcher.logic import GameStateMachine
        from watcher.sensors.cards import DeckFlowSensor
        from watcher.cv.feature import CropBox
        machine = GameStateMachine()
        tracker = machine.trackers["CardFlow"]
        for idle, active, pending in ((True, False, False), (False, False, False),
                                      (True, True, False), (True, False, True)):
            tracker._active_info = SimpleNamespace(snapshot_id=None) if active else None
            tracker.signal_queue.clear()
            if pending:
                tracker.signal_queue.append(SimpleNamespace(snapshot_id=None))
            d = SensorDirective()
            with patch.object(tracker.filter, "IsIdle", return_value=idle):
                tracker.FillDirective(machine, d)
            self.assertEqual(d.need_op_deck, not idle or active or pending)
            self.assertTrue(d.need_deck)
            d.ResetContinuous()
            self.assertFalse(d.need_op_deck)
        sensor = DeckFlowSensor(make_context())
        sensor.my_deck_crop = sensor.op_deck_crop = CropBox(0, 0, 2, 2)
        sensor.deck_dst_size = (2, 2)
        sensor.DetectDeckPosition = Mock(return_value=1)
        for enabled in (False, True):
            d = SensorDirective(need_deck=True, need_op_deck=enabled)
            obs = FrameObservation(0)
            sensor.Sense(np.zeros((2, 2, 4), np.uint8), 0, d, obs)
            self.assertEqual(obs.my_deck_x, 1)
            self.assertEqual(obs.op_deck_x, 1 if enabled else None)
            self.assertEqual([name for name, _ in sensor.DirtyRegions(d)],
                             ["my_deck", "op_deck"] if enabled else ["my_deck"])
        self.assertEqual([call.args[0] for call in sensor.DetectDeckPosition.call_args_list], [False, False, True])
        self.assertEqual(sensor.DirtyRegions(SensorDirective(need_op_deck=True)), ())

    def TestRoundIdlePollingAndImmediateWakeup(self):
        from watcher.sensors.controls import RoundTurnSensor
        from watcher.cv.feature import CropBox
        sensor = RoundTurnSensor(make_context())
        sensor.crop_box = CropBox(0, 0, 2, 2)
        sensor.CanSkip = Mock(return_value=False)
        sensor.DetectCurrentRound = Mock(return_value=3)
        d = SensorDirective(need_round=True, need_turn=False)
        frame = np.zeros((2, 2, 4), np.uint8)
        detected = []
        for t, idle in ((.011, True), (.027, True), (.044, True), (.061, True),
                        (.078, True), (.111, True), (.112, False), (.113, False), (.114, True), (.211, True)):
            d.idle_flags["round"] = idle
            obs = FrameObservation(t)
            sensor.Sense(frame, t, d, obs)
            if obs.round_num == 3:
                detected.append(t)
        self.assertEqual(detected, [.011, .111, .112, .113, .211])
        self.assertEqual(sensor.CanSkip.call_count, len(detected))
        self.assertTrue(all(call.kwargs["max_age"] == .40 for call in sensor.CanSkip.call_args_list))
        sensor.CanSkip.return_value = True
        sensor.Sense(frame, .312, d, FrameObservation(.312))
        self.assertEqual(sensor.DetectCurrentRound.call_count, len(detected))

    def TestClearNegativePlayedCacheAndInvalidation(self):
        from watcher.sensors.cards import PlayedCardSensor
        from watcher.cv.feature import ActionCardHandler, CropBox
        ctx = make_context()
        ctx.db.recognizer = SimpleNamespace(member_clusters={})
        ctx.observer = Mock()
        sensor = PlayedCardSensor(ctx)
        sensor.card_handler.OnResize(CropBox(0, 0, 2, 2))
        sensor.frame_buffer = np.zeros((4, 4, 4), np.uint8)
        sensor.CanSkip = Mock(return_value=False)
        sensor.ObserveRegion = Mock()
        vector = np.array([1., 0.], np.float32)
        result = (-1, 45., {"reason": "l2_gate", "l2": .55})
        with patch.object(ActionCardHandler, "UpdateBatch", return_value=[result]) as update:
            sensor.SenseCard(precomputed_l1=(vector, vector))
            ctx.clock.AdvanceTo(.249)
            self.assertEqual(sensor.SenseCard(precomputed_l1=(vector, vector)), result[:2])
            self.assertEqual(update.call_count, 1)
            ctx.observer.OnCardUpdated.assert_called_once_with(sensor.card_handler, sensor.frame_buffer, result)
            self.assertTrue(sensor.ObserveRegion.call_args.args[2])
            ctx.clock.AdvanceTo(.25)
            sensor.SenseCard(precomputed_l1=(vector, vector))
            self.assertEqual(update.call_count, 2)
            sensor.SenseCard(precomputed_l1=(np.array([0., 1.], np.float32), vector))
            self.assertEqual(update.call_count, 3)
            sensor.card_handler.crop_box = CropBox(1, 1, 3, 3)
            sensor.SenseCard(precomputed_l1=(vector, vector))
            self.assertEqual(update.call_count, 4)
            sensor.Reset()
            self.assertIsNone(sensor._l2_cache)
            for details in ({"reason": "margin", "l2": .55}, {"reason": "l2_gate", "l2": .62},
                            {"reason": "l2_gate"}, {"reason": "l2_gate", "l2": float("nan")}):
                update.return_value = [(-1, 45., details)]
                sensor.SenseCard(precomputed_l1=(vector, vector))
                self.assertIsNone(sensor._l2_cache)

    def TestGameStartForcedExitUsesCurrentDirective(self):
        from watcher.logic import GameStateMachine
        class Custom(SubstateBase):
            name = "Custom"

            def OnExit(self, machine, directive, forced=False):
                self.exited = directive, forced
                directive.clear_dice_baseline = True
        for explicit_start in (False, True):
            machine = GameStateMachine()
            substate = Custom()
            machine.RegisterSubstate(substate)
            machine.EnterSubstate("Custom")
            previous = machine.directive
            if explicit_start:
                current = SensorDirective()
                machine.StartNewGame(directive=current)
            else:
                with patch.object(machine.game_start_filter, "Filter", return_value=True):
                    _, current = machine.Step(FrameObservation(1))
            self.assertIs(substate.exited[0], current)
            self.assertTrue(substate.exited[1])
            self.assertTrue(current.clear_dice_baseline)
            self.assertFalse(previous.clear_dice_baseline)
        source = (REPO / "src/LumiTracker.Watcher/watcher/logic/state_machine.py").read_text(encoding="utf-8")
        self.assertLessEqual(len(source.splitlines()), 230)


class HostRegressionTests(unittest.TestCase):
    def TestSubstateEntryAndNormalExitTransitions(self):
        from watcher.logic import GameStateMachine
        class Custom(SubstateBase):
            name = "Custom"
        for name in ("NatureAndWisdom", "Custom"):
            logger = Mock()
            machine = GameStateMachine(logger=logger)
            machine.RegisterSubstate(Custom())
            machine.state_name = "ActionPhase"
            machine.EnterSubstate(name)
            with patch.object(machine.substates[name], "Step", return_value=True):
                machine.Step(FrameObservation(1))
            transitions = [call.kwargs["info"] for call in logger.call_args_list
                           if call.kwargs.get("info", "").startswith("[GameState]")]
            self.assertEqual(transitions, [f"[GameState] ActionPhase ---> {name}",
                                           f"[GameState] {name} ---> ActionPhase"])

    def TestSubstatePreemptionLogsOnlyFinalTarget(self):
        from watcher.logic import GameStateMachine
        for game_start in (False, True):
            logger = Mock()
            machine = GameStateMachine(logger=logger)
            machine.state_name = "ActionPhase"
            machine.EnterSubstate("NatureAndWisdom")
            logger.reset_mock()
            with patch.object(machine.game_start_filter, "Filter", return_value=game_start), \
                    patch.object(machine.game_over_filter, "Filter", return_value="Win"):
                machine.Step(FrameObservation(1))
            transitions = [call.kwargs["info"] for call in logger.call_args_list
                           if call.kwargs.get("info", "").startswith("[GameState]")]
            target = "StartingHand" if game_start else "GameNotStarted"
            self.assertEqual(transitions, [f"[GameState] NatureAndWisdom ---> {target}"])

    def TestSubstateReplacementRollbackAndOptionalDirective(self):
        from watcher.logic import GameStateMachine
        class Custom(SubstateBase):
            name = "Custom"
        logger = Mock()
        machine = GameStateMachine(logger=logger)
        machine.RegisterSubstate(Custom())
        machine.EnterSubstate("NatureAndWisdom")
        logger.reset_mock()
        machine.EnterSubstate("Custom")
        logger.assert_called_once_with(info="[GameState] NatureAndWisdom ---> Custom")
        logger.reset_mock()
        machine._Rollback(SensorDirective())
        logger.assert_called_once_with(info="[GameState] Custom ---> ActionPhase")
        machine.EnterSubstate("Custom")
        epoch = machine.reset_epoch
        machine._ExitSubstate(None)
        self.assertEqual(machine.reset_epoch, epoch + 1)
        self.assertIsNone(machine._active_substate)

    def TestNonNegativeObservationsKeepSnapshotsClean(self):
        from watcher.sensors.dirty_gate import DirtyGate
        from watcher.cv.feature import CropBox
        gate = DirtyGate(SimpleNamespace(PerfCounter=lambda: 0))
        owner = object()
        frame = np.zeros((16, 16, 4), np.uint8)
        regions = [(owner, "negative", CropBox(0, 0, 8, 8)),
                   (owner, "positive", CropBox(8, 8, 16, 16))]
        gate.Observe(*regions[0], frame, True)
        gate.Observe(*regions[1], frame, False)
        gate.Prepare(frame, regions)
        snapshots = gate._snapshots
        for _ in range(60):
            gate.Observe(*regions[1], frame, False)
            self.assertFalse(gate._snapshots_dirty)
            gate.Prepare(frame, regions)
            self.assertIs(gate._snapshots, snapshots)
        gate.Observe(*regions[0], frame, False)
        self.assertTrue(gate._snapshots_dirty)

    def TestPreGameThrottleKeepsDirtyRegionsStable(self):
        from watcher.cv.feature import CropBox
        pipeline = VisualSensorPipeline(make_context())
        pipeline._sized = True
        for sensor in pipeline._sensors:
            sensor.DirtyRegions = Mock(return_value=())
            sensor.Sense = Mock()
        box = CropBox(0, 0, 8, 8)
        pipeline.round_turn.DirtyRegions.side_effect = lambda d: (("main", box),) if d.need_round else ()
        frame = np.zeros((8, 8, 4), np.uint8)
        pipeline.dirty_gate.Observe(pipeline.round_turn, "main", box, frame, True)
        directive = SensorDirective(card_back_pre_game=True, need_round=True, need_turn=True, need_card_back=True)
        with patch("watcher.sensors.pipeline.prepare_action_batch"), \
                patch.object(pipeline.dirty_gate, "_BuildPlan", wraps=pipeline.dirty_gate._BuildPlan) as build:
            for t in (0, 1 / 30, 2 / 30, .1, 4 / 30):
                pipeline.Sense(frame, t, None, directive)
        build.assert_called_once()
        self.assertEqual([call.args[2].need_round for call in pipeline.round_turn.Sense.call_args_list],
                         [True, False, False, True, False])
        self.assertTrue(directive.need_round)


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
