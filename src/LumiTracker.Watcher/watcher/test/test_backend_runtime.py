"""Hermetic lifecycle, pacing, lossless replay and video runtime regression tests."""

import ctypes
import io
import json
import math
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
import zlib
from contextlib import redirect_stderr
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)

import cv2
import numpy as np
from watcher.engine import clock as clock
from watcher import config
from watcher.capture import win32_gdi
from watcher.capture.bit_blt import BitBlt
from watcher.capture.synthetic import SyntheticFrameSource
from watcher.capture.video_file import OpenVideoCapture, VideoFileCapture
from watcher.capture.windows_capture import WindowsCapture
from watcher.engine.clock import VirtualClock
from watcher.engine.context import RuntimeContext
from watcher.engine.frame_manager import FrameManager
from watcher.engine.mailbox import FrameMailbox, FramePacket
from watcher.main import CapturePipeline
from watcher.engine.pacer import FramePacer, IPacer, NoOpPacer
from watcher.protocol.command_server import CommandServer
from watcher.protocol.mailer import ProtocolWriter
from watcher.protocol.schema import InitConfig, ProtocolError, json_text
from watcher.protocol.session import SessionController
from watcher.main import BackendRuntime
from watcher.engine.threading_utils import BackendThreadHost, BackendThreadSlot
from pipeline.test_pipeline import fake_database, workspace
from test_m5_threading import ControlledSource
from test_protocol import FakeManager, RecordingStream, SID, command


def wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for runtime state")
        time.sleep(.001)


class RecordingManager:
    def __init__(self, *args, ctx=None):
        self.ctx = ctx
        self.frames = []
        self.sizes = []
        self.threads = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.block_first = False

    def Resize(self, width, height):
        self.sizes.append((width, height))

    def OnFrameArrived(self, frame):
        self.threads.append(threading.current_thread().name)
        if self.block_first and not self.frames:
            self.entered.set()
            if not self.release.wait(2):
                raise TimeoutError("Recognition release timeout")
        self.frames.append(int(frame[0, 0, 0]))


class UnifiedRuntimeTests(unittest.TestCase):
    def RunRuntime(self, mode, source, exercise, block_first=False):
        stream = RecordingStream()
        writer = ProtocolWriter(SID, stream, async_writer=True, auto_start=False)
        runtime = BackendRuntime()
        errors, results, managers = [], [], []
        database = fake_database()
        database.Load = lambda: None
        database.Close = lambda: None
        context_type = RuntimeContext
        def context(**kwargs):
            return context_type(db=database, **kwargs)
        def manager(*args, **kwargs):
            result = RecordingManager(*args, **kwargs)
            result.block_first = block_first
            managers.append(result)
            return result
        def run():
            try:
                results.append(runtime.Run(InitConfig(0, "YuanShen", "Synthetic", session_id=SID,
                                                      session_mode=mode), capture=source))
            except Exception as exc:
                errors.append(exc)
        with patch("watcher.main.ProtocolWriter", return_value=writer), \
                patch("watcher.engine.context.RuntimeContext", side_effect=context), \
                patch("watcher.engine.frame_manager.FrameManager", side_effect=manager):
            runner = threading.Thread(target=run)
            runner.start()
            try:
                wait_for(lambda: runtime.session is not None and runtime.session.ready.is_set())
                self.assertTrue(source.started.wait(2))
                self.assertTrue(writer.Flush())
                self.assertEqual(writer.thread.name, "message-out")
                self.assertEqual(runtime.session.server.thread.name, "message-in")
                self.assertEqual(runtime.pipeline.thread.name, "capture")
                self.assertIsInstance(runtime.pipeline._capture_worker, BackendThreadSlot)
                self.assertIsInstance(runtime.pipeline.pacer, NoOpPacer)
                exercise(runtime, managers[0], stream)
            finally:
                if managers:
                    managers[0].release.set()
                if runtime.session is not None:
                    runtime.session.Stop("command")
                runner.join(3)
            self.assertFalse(runner.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results, [True])
        self.assertFalse(writer.thread.is_alive())
        self.assertFalse(runtime.pipeline.thread.is_alive())
        self.assertFalse(runtime.session.server.thread.is_alive())
        self.assertIsNone(config._log_listener)
        return runtime, managers[0], stream

    def TestSyntheticLiveAndReplayZeroFrameControlUsesAllFourWorkers(self):
        for mode in ("live", "replay"):
            with self.subTest(mode=mode):
                source = SyntheticFrameSource(timer_lease=False)
                def exercise(runtime, manager, stream):
                    for name in ("pause", "status", "resume", "stop"):
                        runtime.session.Handle(command(name))
                runtime, manager, stream = self.RunRuntime(mode, source, exercise)
                self.assertEqual(manager.frames, [])
                self.assertEqual(runtime.last_frame, 0)
                self.assertTrue(any(item["payload"].get("command") == "stop"
                                    and item["payload"].get("stage") == "completed" for item in stream.messages))

    def TestReplayRetainsQueuedResizeAndBlockedCommitWithExactStepPermits(self):
        for resize in (False, True):
            with self.subTest(resize=resize):
                frames = [np.full((6 if resize and index >= 2 else 4, 8, 4), index, np.uint8)
                          for index in range(10)]
                source = SyntheticFrameSource(frames, timer_lease=False)
                def exercise(runtime, manager, stream):
                    session = runtime.session
                    session.Handle(command("resume"))
                    self.assertTrue(manager.entered.wait(2))
                    wait_for(lambda: source.GetProduced() == 3)
                    session.Handle(command("pause"))
                    manager.release.set()
                    wait_for(lambda: session.last_frame == 1 and runtime.pipeline._active_slot is not None)
                    session.Handle(command("step", request_id="step-buffered", count=2))
                    wait_for(lambda: session.step_request is None and session.last_frame == 3)
                    self.assertEqual(source.GetProduced(), 3)
                    self.assertEqual(manager.frames, [0, 1, 2])
                    self.assertEqual(session.admitted_frames, 3)
                    self.assertEqual(session.step_min_generation, 0)
                    session.Handle(command("step", request_id="step-new", count=2))
                    wait_for(lambda: session.step_request is None and session.last_frame == 5)
                    self.assertEqual(source.GetProduced(), 5)
                    session.Handle(command("resume", request_id="resume-final"))
                    self.assertTrue(session.stopped.wait(2))
                runtime, manager, stream = self.RunRuntime("replay", source, exercise, block_first=True)
                self.assertEqual(manager.frames, list(range(10)))
                self.assertEqual(manager.threads, ["logic"] * 10)
                self.assertEqual(runtime.last_frame, 10)
                self.assertEqual(runtime.session.stop_reason, "source_closed")
                published, dropped = runtime.pipeline.mailbox.ConsumeMetrics()
                self.assertLessEqual(published, 10)
                self.assertEqual(dropped, 0)
                self.assertEqual(runtime.pipeline.mailbox.generation, 10)
                terminals = [item["payload"] for item in stream.messages
                             if item["payload"].get("event") in {"stopping", "stopped"}]
                self.assertEqual([item["reason"] for item in terminals], ["source_closed", "source_closed"])

    def TestSyntheticLivePauseStepAndResumeUseMailboxAdmission(self):
        source = SyntheticFrameSource(timer_lease=False)
        def exercise(runtime, manager, stream):
            session = runtime.session
            self.assertTrue(source.Push(np.full((4, 8, 4), 0, np.uint8)))
            wait_for(lambda: session.last_frame == 1)
            session.Handle(command("pause"))
            self.assertTrue(source.Push(np.full((4, 8, 4), 1, np.uint8)))
            wait_for(lambda: not runtime.pipeline.mailbox._has_new_frame)
            session.Handle(command("step", count=1))
            self.assertTrue(source.Push(np.full((6, 8, 4), 2, np.uint8)))
            wait_for(lambda: session.step_request is None and session.last_frame == 2)
            self.assertEqual(manager.frames, [0, 2])
            session.Handle(command("resume"))
            self.assertTrue(source.Push(np.full((6, 8, 4), 3, np.uint8)))
            wait_for(lambda: session.last_frame == 3)
            session.Handle(command("stop"))
        runtime, manager, _ = self.RunRuntime("live", source, exercise)
        self.assertEqual(manager.frames, [0, 2, 3])
        self.assertEqual(manager.sizes, [(8, 4), (8, 6)])
        self.assertEqual(manager.threads, ["logic"] * 3)
        self.assertFalse(runtime.pipeline.mailbox._lossless)

    def TestMessageInFatalRoutesToSessionWithoutDaemonTraceback(self):
        stream = RecordingStream()
        writer = ProtocolWriter(SID, stream, async_writer=True)
        session = SessionController(FakeManager(), writer)
        stderr = io.StringIO()
        try:
            with redirect_stderr(stderr), patch.object(CommandServer, "_ServeLoop", side_effect=ValueError("Command failed")):
                session.Start()
                self.assertTrue(session.stopped.wait(2))
                session.server.thread.join(1)
            self.assertEqual(stderr.getvalue(), "")
            self.assertEqual(session.stop_reason, "command_error")
            self.assertTrue(writer.Flush())
            fatal = [item for item in stream.messages if item["payload"].get("event") == "error"]
            self.assertEqual(len(fatal), 1)
            self.assertEqual(fatal[0]["error"]["message"], "Command failed")
        finally:
            session.Close()
            writer.Close()

    def TestReplayStepWithoutProducedCounterAndFailedStepLeavesNoPendingRequest(self):
        for fail_step in (False, True):
            with self.subTest(fail_step=fail_step):
                steps = []
                source = SimpleNamespace(Pause=lambda: None, Resume=lambda: None,
                                         RequestStop=lambda: None)
                def step(count):
                    self.assertIsNone(session.step_request)
                    self.assertEqual(session.steps_remaining, 0)
                    if fail_step:
                        raise ValueError("step failure")
                    steps.append(count)
                source.Step = step
                writer = ProtocolWriter(SID, RecordingStream())
                session = SessionController(FakeManager(), writer, mode="replay", source=source)
                session.mailbox = FrameMailbox(lossless=True)
                try:
                    session.Handle(command("pause"))
                    if fail_step:
                        with self.assertRaisesRegex(ValueError, "step failure"):
                            session.Handle(command("step", count=2))
                        self.assertIsNone(session.step_request)
                        self.assertEqual(session.steps_remaining, 0)
                    else:
                        session.Handle(command("step", count=2))
                        self.assertEqual(steps, [2])
                        self.assertEqual(session.steps_remaining, 2)
                        self.assertEqual(session.step_request.request_id, "step")
                finally:
                    session.Close()
                    writer.Close()

    def TestVirtualClockAdvancesOnlyAfterAdmissionBeforeResizeAndRecognition(self):
        ctx = RuntimeContext(clock=VirtualClock(), db=fake_database())
        manager = RecordingManager(ctx=ctx)
        observations = []
        manager.Resize = lambda *size: observations.append(("resize", ctx.clock.PerfCounter()))
        manager.OnFrameArrived = lambda frame: observations.append(("frame", ctx.clock.PerfCounter()))
        writer = ProtocolWriter(SID, RecordingStream())
        session = SessionController(manager, writer)
        self.addCleanup(writer.Close)
        packet = FramePacket(np.zeros((4, 8, 4), np.uint8), 8, 4, 1, 12.5)
        session.Handle(command("pause"))
        self.assertFalse(session.OnPacketArrived(packet))
        self.assertEqual(ctx.clock.PerfCounter(), 0)
        self.assertEqual(session.admitted_frames, 0)
        session.Handle(command("resume"))
        self.assertTrue(session.OnPacketArrived(packet))
        self.assertEqual(observations, [("resize", 12.5), ("frame", 12.5)])
        self.assertEqual(session.admitted_frames, 1)

    def TestFrozenVirtualPtsUsesWallIdleWindowsWithoutSpinOrFpsEmission(self):
        messages = []
        ctx = RuntimeContext(cfg=config.LoadConfig(overrides={"LOG_INTERVAL": 1}), clock=VirtualClock(),
                             db=fake_database(), event_sink=lambda level, data: messages.append(data))
        manager = FrameManager(ctx=ctx)
        writer = ProtocolWriter(SID, RecordingStream())
        session = SessionController(manager, writer)
        source = ControlledSource()
        source.playback = "fast_forward"
        now = [10000.0]
        waits = []
        with patch("watcher.main.time.perf_counter", side_effect=lambda: now[0]):
            pipeline = CapturePipeline(source, session)
            def pop(previous_slot=None, timeout=None):
                waits.append(timeout)
                now[0] += timeout
                if len(waits) == 60:
                    pipeline.mailbox.Close()
                return None
            with patch.object(pipeline.mailbox, "CompleteAndPop", side_effect=pop), \
                    patch.object(manager, "EmitFpsIfDue") as emit:
                pipeline.MainLoop()
            pipeline.Close()
        writer.Close()
        self.assertEqual(waits, [.1] * 60)
        emit.assert_not_called()
        self.assertEqual(ctx.clock.PerfCounter(), 0)
        self.assertEqual(len([data for data in messages if data.get("info", "").startswith("Capture stream idle")]), 1)


class ThreadProbe:
    def __init__(self, fail_loop=False, fail_exit=False, fail_error=False, wait=False):
        self.fail_loop = fail_loop
        self.fail_exit = fail_exit
        self.fail_error = fail_error
        self.wait = wait
        self.entered = threading.Event()
        self.stop = threading.Event()
        self.errors = []
        self.observed = []
        self.stops = 0
        self.exits = 0

    def Loop(self):
        self.observed.extend((threading.current_thread(), threading.current_thread().name))
        self.entered.set()
        if self.fail_loop:
            raise ValueError("loop failure")
        if self.wait:
            self.stop.wait(2)

    def OnStop(self):
        self.stops += 1
        self.stop.set()

    def OnError(self, exc):
        self.errors.append(exc)
        if self.fail_error:
            raise RuntimeError("error hook failure")

    def OnExit(self):
        self.exits += 1
        if self.fail_exit:
            raise LookupError("exit failure")

    def Mount(self, slot):
        slot.Mount(self.Loop, on_stop=self.OnStop, on_error=self.OnError, on_exit=self.OnExit)


class BackendThreadLifecycleTests(unittest.TestCase):
    def TestBoundMainThreadNamesNestedInlineOnlyOnce(self):
        original_name = threading.current_thread().name
        host = BackendThreadHost()
        observed = []

        def get_description(handle, description):
            description._obj.value = "native caller"
            return 0

        with patch("watcher.engine.threading_utils._kernel32") as native:
            native.GetCurrentThread.return_value = 123
            native.GetThreadDescription.side_effect = get_description
            with host.BindMainThread():
                BackendThreadHost.RunInline("logic", lambda: observed.append(threading.current_thread().name))
                self.assertEqual(threading.current_thread().name, "logic")
                self.assertEqual(native.GetThreadDescription.call_count, 1)
                self.assertEqual(native.SetThreadDescription.call_count, 1)
            self.assertEqual([call.args for call in native.SetThreadDescription.call_args_list],
                             [(123, "logic"), (123, "native caller")])
        self.assertEqual(observed, ["logic"])
        self.assertEqual(threading.current_thread().name, original_name)

    def TestSpawnParksUntilOneShotMountAndExposesNativeThread(self):
        worker = BackendThreadSlot("backend-probe")
        probe = ThreadProbe(wait=True)
        self.assertIsNone(worker.thread)
        self.assertFalse(worker.os_started)
        worker.Spawn()
        thread = worker.thread
        self.addCleanup(worker.StopAndJoin, 1)
        worker.Spawn()
        self.assertIs(worker.thread, thread)
        self.assertIsInstance(thread, threading.Thread)
        self.assertTrue(worker.os_started)
        self.assertFalse(worker.mounted)
        self.assertFalse(worker.is_task_alive)
        self.assertFalse(probe.entered.wait(.03))
        probe.Mount(worker)
        self.assertTrue(probe.entered.wait(1))
        self.assertIs(probe.observed[0], thread)
        self.assertEqual(probe.observed[1], "backend-probe")
        self.assertTrue(worker.is_task_alive)
        with self.assertRaises(RuntimeError):
            probe.Mount(worker)
        self.assertTrue(worker.StopAndJoin(1))
        self.assertTrue(worker.StopAndJoin(1))
        self.assertEqual((probe.stops, probe.exits), (1, 1))
        self.assertTrue(worker.loop_succeeded)
        self.assertTrue(worker.finished)
        self.assertFalse(worker.is_task_alive)
        with self.assertRaises(RuntimeError):
            probe.Mount(worker)

    def TestInlineRestoresCallerNameAndReraisesFirstError(self):
        original_name = threading.current_thread().name
        probe = ThreadProbe(fail_loop=True, fail_exit=True, fail_error=True)
        with self.assertRaisesRegex(ValueError, "loop failure") as caught:
            BackendThreadHost.RunInline("backend-probe", probe.Loop,
                                        on_error=probe.OnError, on_exit=probe.OnExit)
        self.assertEqual(threading.current_thread().name, original_name)
        self.assertIs(probe.observed[0], threading.current_thread())
        self.assertEqual(probe.observed[1], "backend-probe")
        self.assertIs(caught.exception, probe.errors[0])
        self.assertEqual([type(exc) for exc in probe.errors], [ValueError, LookupError])
        self.assertEqual(probe.exits, 1)

    def TestInlineExitOnlyFailureStillRunsSuccessfulLoop(self):
        probe = ThreadProbe(fail_exit=True)
        with self.assertRaisesRegex(LookupError, "exit failure"):
            BackendThreadHost.RunInline("backend-probe", probe.Loop,
                                        on_error=probe.OnError, on_exit=probe.OnExit)
        self.assertTrue(probe.entered.is_set())
        self.assertEqual([type(exc) for exc in probe.errors], [LookupError])

    def TestDaemonContainsLoopErrorAndBrokenErrorAndExitHooks(self):
        output = io.StringIO()
        worker = BackendThreadSlot("backend-probe")
        probe = ThreadProbe(fail_loop=True, fail_exit=True, fail_error=True)
        with redirect_stderr(output), patch.object(threading, "excepthook") as uncaught:
            probe.Mount(worker)
            self.assertTrue(worker.Join(1))
        uncaught.assert_not_called()
        self.assertEqual(output.getvalue(), "")
        self.assertIsInstance(worker.error, ValueError)
        self.assertEqual(len(probe.errors), 2)
        self.assertEqual(probe.exits, 1)
        self.assertFalse(worker.loop_succeeded)

    def TestNativeStartFailureRollsBackAndAllowsRetry(self):
        worker = BackendThreadSlot("backend-probe")
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("spawn failure")):
            with self.assertRaisesRegex(RuntimeError, "spawn failure"):
                worker.Spawn()
        self.assertFalse(worker.os_started)
        self.assertFalse(worker.mounted)
        self.assertIsNone(worker.thread)
        self.assertTrue(worker.Join())
        ThreadProbe().Mount(worker)
        self.assertTrue(worker.Join(1))
        self.assertTrue(worker.loop_succeeded)

    def TestStopHookRunsOutsideSlotLockAndSelfJoinIsSafe(self):
        worker = BackendThreadSlot("backend-probe")
        probe = ThreadProbe(wait=True)
        hooks = []
        def stop():
            acquired = worker._cond.acquire(blocking=False)
            hooks.append(acquired)
            if acquired:
                worker._cond.release()
            probe.OnStop()
        worker.Mount(lambda: (self.assertTrue(worker.Join(1)), probe.Loop()), on_stop=stop)
        self.assertTrue(probe.entered.wait(1))
        self.assertTrue(worker.StopAndJoin(1))
        worker.RequestStop()
        self.assertEqual(hooks, [True])
        self.assertEqual(probe.stops, 1)

    def TestHostPrecreatesIdleSlotsAndShutsDownOnlyUnmountedSlots(self):
        host = BackendThreadHost()
        host.SpawnAll()
        probe = ThreadProbe(wait=True)
        worker = host.Mount("capture", probe.Loop, on_stop=probe.OnStop)
        self.addCleanup(worker.StopAndJoin, 1)
        self.assertTrue(probe.entered.wait(1))
        host.ShutdownUnmounted(timeout=1)
        self.assertTrue(worker.is_task_alive)
        for name in ("message-out", "message-in"):
            slot = host.Get(name)
            self.assertTrue(slot.os_started)
            self.assertFalse(slot.mounted)
            self.assertTrue(slot.finished)
            self.assertFalse(slot.thread.is_alive())
            with self.assertRaises(RuntimeError):
                slot.Mount(lambda: None)

    def TestHostPartialSpawnFailureRollsBackEarlierIdleThreads(self):
        host = BackendThreadHost()
        with patch.object(host.Get("capture"), "Spawn", side_effect=RuntimeError("spawn failure")):
            with self.assertRaisesRegex(RuntimeError, "spawn failure"):
                host.SpawnAll()
        for name in ("message-out", "message-in"):
            slot = host.Get(name)
            self.assertTrue(slot.finished)
            self.assertFalse(slot.thread.is_alive())
        self.assertIsNone(host.Get("capture").thread)

    def TestTaskStaysAliveUntilErrorAndExitHooksComplete(self):
        for fail_loop in (False, True):
            with self.subTest(fail_loop=fail_loop):
                worker = BackendThreadSlot("backend-probe")
                probe = ThreadProbe(fail_loop=fail_loop)
                entered, release = threading.Event(), threading.Event()
                def exit_hook():
                    entered.set()
                    release.wait(2)
                worker.Mount(probe.Loop, on_error=probe.OnError, on_exit=exit_hook)
                try:
                    self.assertTrue(entered.wait(1))
                    self.assertFalse(worker.Join(.01))
                    self.assertTrue(worker.is_task_alive)
                    self.assertFalse(worker.finished)
                    self.assertEqual(worker.loop_succeeded, not fail_loop)
                finally:
                    release.set()
                    self.assertTrue(worker.Join(1))
                self.assertFalse(worker.is_task_alive)
                self.assertTrue(worker.finished)

    def TestMessageOutRoutesFailureAndCanCloseBeforeStart(self):
        errors = []
        writer = ProtocolWriter("runtime-test", io.BytesIO(), async_writer=True,
                                auto_start=False, on_failure=errors.append)
        self.assertIsNone(writer.thread)
        failure = OSError("output failure")
        with patch.object(writer, "_DrainLoop", side_effect=failure), \
                patch.object(threading, "excepthook") as uncaught:
            writer.Start()
            self.assertTrue(writer._worker.Join(1))
        self.assertEqual(writer.state, "FAILED")
        self.assertIs(writer._worker.error, failure)
        self.assertEqual(errors, [failure])
        self.assertFalse(writer.Close())
        uncaught.assert_not_called()
        unstarted = ProtocolWriter("runtime-test", io.BytesIO(), async_writer=True, auto_start=False)
        self.assertTrue(unstarted.Close())
        self.assertIsNone(unstarted.thread)

    def TestMessageInRoutesFailureAndNativeStartRollback(self):
        errors = []
        writer = ProtocolWriter("runtime-test", io.BytesIO())
        server = CommandServer("runtime-test", writer, lambda envelope: None, on_error=errors.append)
        self.addCleanup(writer.Close)
        self.addCleanup(server.Close)
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("spawn failure")):
            with self.assertRaises(RuntimeError):
                server.Start()
        self.assertIsNone(server.thread)
        failure = RuntimeError("input failure")
        with patch.object(server, "_ServeLoop", side_effect=failure), \
                patch.object(threading, "excepthook") as uncaught:
            server.Start()
            self.assertTrue(server._worker.Join(1))
        self.assertIsInstance(server.thread, threading.Thread)
        self.assertEqual(errors, [failure])
        self.assertIs(server._worker.error, failure)
        uncaught.assert_not_called()


class LosslessMailboxTests(unittest.TestCase):
    def TestPacketFourArgumentsAndTimestampRoundTrip(self):
        frame = np.zeros((2, 4, 4), dtype=np.uint8)
        self.assertIsNone(FramePacket(frame, 4, 2, 1).timestamp)
        mailbox = FrameMailbox(lossless=True)
        self.addCleanup(mailbox.CloseAndReleaseOwnedSlots)
        self.assertTrue(mailbox.PublishFrame(frame, timestamp=0.125))
        slot = mailbox.Pop(0)
        self.assertEqual(slot.timestamp, 0.125)
        mailbox.Complete(slot)
        self.assertTrue(mailbox.PublishFrame(frame))
        slot = mailbox.Pop(0)
        self.assertIsNone(slot.timestamp)
        mailbox.Complete(slot)

    def TestCommitAndResizeBackpressurePreserveEveryFrame(self):
        for resized in (False, True):
            with self.subTest(resized=resized):
                mailbox = FrameMailbox(lossless=True)
                self.addCleanup(mailbox.CloseAndReleaseOwnedSlots)
                first = np.full((2, 4, 4), 1, dtype=np.uint8)
                second = np.full((4, 6, 4) if resized else first.shape, 2, dtype=np.uint8)
                mailbox.PublishFrame(first, timestamp=0.0)
                entered, done = threading.Event(), threading.Event()
                outcomes = []
                def publish():
                    entered.set()
                    outcomes.append(mailbox.PublishFrame(second, timestamp=0.1))
                    done.set()
                producer = threading.Thread(target=publish)
                producer.start()
                try:
                    self.assertTrue(entered.wait(1))
                    self.assertFalse(done.wait(0.03))
                    active = mailbox.Pop(0)
                    self.assertEqual(active.timestamp, 0.0)
                    np.testing.assert_array_equal(active.frame, first)
                    self.assertTrue(done.wait(1))
                    np.testing.assert_array_equal(active.frame, first)
                    following = mailbox.CompleteAndPop(active, timeout=1)
                    self.assertEqual(following.timestamp, 0.1)
                    np.testing.assert_array_equal(following.frame, second)
                    mailbox.Complete(following)
                    self.assertEqual(mailbox.ConsumeMetrics(), (2, 0))
                    self.assertEqual(outcomes, [True])
                finally:
                    mailbox.Close()
                    producer.join(1)
                self.assertFalse(producer.is_alive())

    def TestCloseImmediatelyUnblocksCommitResizeAndFinish(self):
        for operation in ("commit", "resize", "finish"):
            with self.subTest(operation=operation):
                mailbox = FrameMailbox(lossless=True)
                self.addCleanup(mailbox.CloseAndReleaseOwnedSlots)
                mailbox.PublishFrame(np.zeros((2, 4, 4), dtype=np.uint8))
                entered, done = threading.Event(), threading.Event()
                outcomes = []
                def block():
                    entered.set()
                    if operation == "finish":
                        outcomes.append(mailbox.Finish())
                    else:
                        shape = (4, 6, 4) if operation == "resize" else (2, 4, 4)
                        outcomes.append(mailbox.PublishFrame(np.ones(shape, dtype=np.uint8)))
                    done.set()
                producer = threading.Thread(target=block)
                producer.start()
                try:
                    self.assertTrue(entered.wait(1))
                    self.assertFalse(done.wait(0.03))
                    mailbox.Close()
                    self.assertTrue(done.wait(0.5))
                    self.assertEqual(outcomes, ["aborted" if operation == "finish" else False])
                finally:
                    mailbox.Close()
                    producer.join(1)
                self.assertFalse(producer.is_alive())

    def TestFinishWaitsForFinalCompletionAndEndsWithoutWaitingAgain(self):
        mailbox = FrameMailbox(lossless=True)
        self.addCleanup(mailbox.CloseAndReleaseOwnedSlots)
        mailbox.PublishFrame(np.ones((2, 4, 4), dtype=np.uint8), timestamp=3.0)
        self.assertEqual(mailbox.Finish(timeout=0), "timed_out")
        self.assertTrue(mailbox.eof)
        self.assertFalse(mailbox.ended)
        slot = mailbox.Pop(0)
        self.assertEqual(slot.timestamp, 3.0)
        self.assertEqual(mailbox.Finish(timeout=0), "timed_out")
        done = threading.Event()
        outcomes = []
        def finish():
            outcomes.append(mailbox.Finish())
            done.set()
        producer = threading.Thread(target=finish)
        producer.start()
        try:
            self.assertFalse(done.wait(0.03))
            self.assertIsNone(mailbox.CompleteAndPop(slot, timeout=None))
            self.assertTrue(done.wait(1))
            self.assertEqual(outcomes, ["drained"])
            self.assertTrue(mailbox.ended)
            with patch.object(mailbox._cond, "wait", side_effect=AssertionError("EOF wait")):
                self.assertIsNone(mailbox.Pop(timeout=None))
            self.assertIsNone(mailbox.AcquireWriteSlot((2, 4, 4)))
            self.assertEqual(mailbox.Finish(timeout=0), "drained")
        finally:
            mailbox.Close()
            producer.join(1)

    def TestLosslessResizeRetiresActiveReaderUntilCompletion(self):
        released = []
        mailbox = FrameMailbox(slot_releaser=released.append, lossless=True)
        self.addCleanup(mailbox.CloseAndReleaseOwnedSlots)
        mailbox.PublishFrame(np.ones((2, 4, 4), dtype=np.uint8))
        first = mailbox.Pop(0)
        mailbox.PublishFrame(np.full((4, 6, 4), 2, dtype=np.uint8))
        self.assertTrue(first._retired)
        self.assertNotIn(first, released)
        second = mailbox.CompleteAndPop(first, timeout=0)
        mailbox.Complete(second)
        mailbox.PublishFrame(np.full((4, 6, 4), 3, dtype=np.uint8))
        self.assertIn(first, released)
        last = mailbox.Pop(0)
        mailbox.Complete(last)
        self.assertEqual(mailbox.ConsumeMetrics(), (3, 0))


class PipelineWorkerLifecycleTests(unittest.TestCase):
    def TestMessageOutSpawnFailureEmitsFramedFatalWithoutStartingOtherWorkers(self):
        stream = RecordingStream()
        writers = []
        def writer_factory(session_id, **kwargs):
            kwargs["stream"] = stream
            writer = ProtocolWriter(session_id, **kwargs)
            writers.append(writer)
            return writer
        source = SyntheticFrameSource(timer_lease=False)
        runtime = BackendRuntime()
        params = InitConfig(0, "YuanShen", "Synthetic", session_id=SID)
        with patch("watcher.main.ProtocolWriter", side_effect=writer_factory), \
                patch.object(threading.Thread, "start", side_effect=RuntimeError("spawn failure")) as start, \
                patch.object(source, "Close", wraps=source.Close) as close:
            with self.assertRaisesRegex(RuntimeError, "spawn failure"):
                runtime.Run(params, capture=source)
        self.assertEqual(start.call_count, 1)
        close.assert_called_once()
        self.assertTrue(runtime.fatal_reported)
        self.assertIsNone(runtime.session)
        self.assertTrue(all(writer.thread is None for writer in writers))
        self.assertEqual(len(stream.messages), 1)
        self.assertEqual(stream.messages[0]["kind"], "lifecycle")
        self.assertEqual(stream.messages[0]["payload"]["event"], "error")
        self.assertTrue(stream.messages[0]["payload"]["fatal"])
        self.assertEqual(stream.messages[0]["session_id"], SID)

    def Create(self):
        source = SyntheticFrameSource(timer_lease=False)
        stream = RecordingStream()
        writer = ProtocolWriter(SID, stream)
        session = SessionController(FakeManager(), writer, source=source)
        pipeline = CapturePipeline(source, session)
        self.addCleanup(writer.Close)
        self.addCleanup(session.Close)
        self.addCleanup(pipeline.Close)
        return pipeline, stream

    def AssertFatalBeforeStopped(self, pipeline, stream, reason):
        payloads = [item["payload"] for item in stream.messages if item["kind"] == "lifecycle"]
        events = [payload["event"] for payload in payloads]
        self.assertEqual(events.count("error"), 1)
        self.assertLess(events.index("error"), events.index("stopped"))
        self.assertEqual(payloads[-1]["reason"], reason)
        self.assertTrue(pipeline.session.stopped.is_set())
        self.assertFalse(pipeline.session.capture_pending)

    def TestCaptureSpawnFailureReportsFatalBeforeUnstartedCleanup(self):
        pipeline, stream = self.Create()
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("spawn failure")), \
                patch.object(pipeline.source, "Close", wraps=pipeline.source.Close) as close:
            with self.assertRaisesRegex(RuntimeError, "spawn failure"):
                pipeline.Run()
        self.assertFalse(pipeline._capture_worker.mounted)
        self.assertIsNone(pipeline.thread)
        close.assert_called_once()
        self.AssertFatalBeforeStopped(pipeline, stream, "capture_error")

    def TestCaptureLoopFailureAndExitFailureRouteBeforeStopped(self):
        for failure_site in ("loop", "exit"):
            with self.subTest(failure_site=failure_site):
                pipeline, stream = self.Create()
                failure = RuntimeError(failure_site + " failure")
                if failure_site == "loop":
                    patches = (patch.object(pipeline.source, "MainLoop", side_effect=failure),
                               patch.object(pipeline.source, "OnClosed"))
                else:
                    patches = (patch.object(pipeline.source, "MainLoop"),
                               patch.object(pipeline.source, "OnClosed", side_effect=failure))
                with patches[0], patches[1], patch.object(threading, "excepthook") as uncaught:
                    with self.assertRaisesRegex(RuntimeError, failure_site + " failure"):
                        pipeline.Run()
                uncaught.assert_not_called()
                self.assertIs(pipeline._capture_worker.error, failure)
                self.assertEqual(pipeline._capture_worker.loop_succeeded, failure_site == "exit")
                self.AssertFatalBeforeStopped(pipeline, stream, "capture_error")

    def TestLogicWorkerRoutesInlineFailureAndReleasesActiveSlot(self):
        pipeline, stream = self.Create()
        pipeline.mailbox.PublishFrame(np.zeros((2, 4, 4), dtype=np.uint8))
        slot = pipeline.mailbox.Pop(0)
        pipeline._active_slot = slot
        failure = RuntimeError("logic failure")
        with patch.object(pipeline, "RunLogicLoop", side_effect=failure):
            with self.assertRaisesRegex(RuntimeError, "logic failure"):
                pipeline.MainLoop()
        self.assertIsNone(pipeline._active_slot)
        self.assertFalse(pipeline.mailbox._in_flight)
        pipeline.Close()
        self.AssertFatalBeforeStopped(pipeline, stream, "frame_error")

    def TestCaptureJoinReservesTerminalDrainBudget(self):
        pipeline, stream = self.Create()
        with patch.object(type(pipeline._capture_worker), "mounted", new_callable=unittest.mock.PropertyMock,
                          return_value=True), \
                patch.object(type(pipeline._capture_worker), "thread", new_callable=unittest.mock.PropertyMock) as thread, \
                patch.object(pipeline._capture_worker, "Join") as join, \
                patch("watcher.main.time.monotonic", return_value=100.0):
            thread.return_value.is_alive.return_value = False
            pipeline.Close()
        self.assertAlmostEqual(join.call_args.args[0], 0.9)
        self.assertTrue(pipeline.session.stopped.is_set())


class PacingClockTests(unittest.TestCase):
    def TestPacerInterfacesAndBalancedTimerLease(self):
        with patch("watcher.engine.pacer.winmm.timeBeginPeriod", return_value=0) as begin, \
                patch("watcher.engine.pacer.winmm.timeEndPeriod", return_value=0) as end:
            pacer = FramePacer(50)
            self.assertIsInstance(pacer, IPacer)
            self.assertEqual(pacer.frame_interval, .02)
            pacer.Close()
            pacer.Close()
            pacer.__del__()
            begin.assert_called_once_with(1)
            end.assert_called_once_with(1)
        with patch("watcher.engine.pacer.winmm.timeBeginPeriod", return_value=1), \
                patch("watcher.engine.pacer.winmm.timeEndPeriod") as end:
            pacer = FramePacer(50)
            pacer.Close()
            end.assert_not_called()

    def TestNoOpPacerHasNoTimerLeaseOrClockAccess(self):
        with patch("watcher.engine.pacer.winmm.timeBeginPeriod") as begin, \
                patch("watcher.engine.pacer.winmm.timeEndPeriod") as end, \
                patch("watcher.engine.pacer.time.perf_counter", side_effect=AssertionError("Clock access")):
            pacer = NoOpPacer()
            self.assertIsInstance(pacer, IPacer)
            self.assertEqual(pacer.frame_interval, 0)
            pacer.Pace()
            pacer.WaitUntil(42)
            pacer.Reset(anchor_now=True)
            pacer.Close()
            begin.assert_not_called()
            end.assert_not_called()

    def TestPacerFirstFrameResetAndSmallJitterAbsorption(self):
        now = [10.0]
        waits = []
        def wait(deadline, stop_event=None):
            waits.append(deadline - now[0])
            now[0] = deadline + .0007
        with patch("watcher.engine.pacer.time.perf_counter", side_effect=lambda: now[0]), \
                patch("watcher.engine.pacer.winmm.timeBeginPeriod", return_value=1):
            pacer = FramePacer(50)
            pacer.WaitUntil = wait
            pacer.Pace()
            self.assertEqual(waits, [])
            self.assertAlmostEqual(pacer._next_frame, 10.02)
            now[0] += .007
            pacer.Pace()
            self.assertAlmostEqual(waits[-1], .013)
            self.assertAlmostEqual(pacer._next_frame, 10.04)
            now[0] += .007
            pacer.Pace()
            self.assertAlmostEqual(waits[-1], .0123)
            pacer.Reset()
            self.assertEqual(pacer._next_frame, 0)
            pacer.Reset(anchor_now=True)
            self.assertAlmostEqual(pacer._next_frame, now[0] + .02)
            pacer.Close()

    def TestPacerOversleepAndSlowFrameReanchorWithoutCatchup(self):
        now = [10.0]
        def oversleep(deadline, stop_event=None):
            now[0] = deadline + .08
        with patch("watcher.engine.pacer.time.perf_counter", side_effect=lambda: now[0]), \
                patch("watcher.engine.pacer.winmm.timeBeginPeriod", return_value=1):
            pacer = FramePacer(50)
            pacer.Pace()
            now[0] += .006
            pacer.WaitUntil = oversleep
            pacer.Pace()
            self.assertAlmostEqual(now[0], 10.1)
            self.assertAlmostEqual(pacer._next_frame, 10.12)
            now[0] += .05
            with patch.object(pacer, "WaitUntil") as wait:
                pacer.Pace()
                wait.assert_not_called()
            self.assertAlmostEqual(pacer._next_frame, 10.17)
            pacer.Close()

    def TestWgcCadenceIncludesSourceRefreshAndCallbackGap(self):
        for bound in (False, True):
            for source_fps, gap, expected, waits_expected in (
                    (60, .006, 50, True), (144, .006, 50, True),
                    (60, .03, 1 / .031, False), (24, .006, 24, False)):
                with self.subTest(bound=bound, source_fps=source_fps, gap=gap):
                    now, waits, published, slots = [100.0], [], [], []
                    source = WindowsCapture(False)
                    source.frame_interval = .02
                    source.GetClientRect = lambda: ((0, 0, 4, 2), (0, 0))
                    source.on_frame = lambda frame: published.append(now[0])
                    def wait(timeout):
                        waits.append(timeout)
                        now[0] += timeout + .0007
                        return False
                    with patch("watcher.engine.pacer.time.perf_counter", side_effect=lambda: now[0]), \
                            patch("watcher.engine.pacer.winmm.timeBeginPeriod", return_value=1), \
                            patch.object(source._stop, "wait", side_effect=wait):
                        if bound:
                            source._pacer = FramePacer(50)
                        period, tick = 1 / source_fps, 100.0
                        for index in range(500):
                            if index:
                                now[0] = max(tick, now[0] + gap)
                            while tick <= now[0]:
                                tick += period
                            frame = FakeNativeFrame(slots, value=0, width=4, height=2)
                            orig_copy = frame.copy_to_slot
                            def copy_to_slot(*args, orig=orig_copy):
                                now[0] += .001
                                return orig(*args)
                            frame.copy_to_slot = copy_to_slot
                            source.on_frame_arrived(frame, SimpleNamespace(stop=lambda: None))
                        fps = (len(published) - 1) / (published[-1] - published[0])
                        self.assertAlmostEqual(fps, expected, delta=.15)
                        self.assertEqual(bool(waits), waits_expected)
                        self.assertIsNone(source._callback_error)
                        if source._pacer is not None:
                            source._pacer.Close()
                        source.Close()

    def TestBitBltPullCadencePacesSuccessAndMinimized(self):
        for bound in (False, True):
            for status in (BitBlt.SUCCESS, BitBlt.MINIMIZED):
                with self.subTest(bound=bound, status=status):
                    now, captured, waits = [100.0], [], []
                    source = BitBlt()
                    source.frame_interval = .02
                    pixels = np.zeros((2, 4, 4), np.uint8)
                    def capture():
                        if len(captured) == 500:
                            return None, BitBlt.FAILED
                        captured.append(now[0])
                        now[0] += .001
                        return pixels, status
                    def wait(timeout):
                        waits.append(timeout)
                        now[0] += timeout + .0007
                        return False
                    with patch("watcher.engine.pacer.time.perf_counter", side_effect=lambda: now[0]), \
                            patch("watcher.engine.pacer.winmm.timeBeginPeriod", return_value=1), \
                            patch.object(source._stop, "wait", side_effect=wait), \
                            patch.object(source, "CaptureWindow", side_effect=capture), \
                            patch.object(source, "OnFrameArrived") as publish:
                        if bound:
                            source._pacer = FramePacer(50)
                        source.MainLoop()
                        self.assertEqual(len(waits), 500)
                        self.assertAlmostEqual(500 / (now[0] - 100), 50, delta=.01)
                        self.assertEqual(publish.call_count, 500 if status == BitBlt.SUCCESS else 0)
                        if source._pacer is not None:
                            source._pacer.Close()
                        source.Close()

    def TestClockClassesAndModuleCompatibility(self):
        virtual = clock.VirtualClock(1.25)
        self.assertEqual(virtual.PerfCounter(), 1.25)
        self.assertEqual(virtual.Now(), datetime(2000, 1, 1, 0, 0, 1, 250000))
        virtual.AdvanceTo(2.5)
        self.assertEqual(virtual.PerfCounter(), 2.5)
        self.assertEqual(virtual.Now(), datetime(2000, 1, 1, 0, 0, 2, 500000))
        custom = clock.VirtualClock(epoch="2020-02-03T04:05:06")
        self.assertEqual(custom.Now(), datetime(2020, 2, 3, 4, 5, 6))
        clock.SetClock(virtual.PerfCounter, virtual.Now)
        try:
            self.assertEqual(clock.PerfCounter(), 2.5)
            self.assertEqual(clock.Now(), virtual.Now())
        finally:
            clock.ResetClock()
        with patch("watcher.engine.clock.time.perf_counter", return_value=17):
            self.assertEqual(clock.RealClock().PerfCounter(), 17)
        self.assertIsInstance(clock.RealClock().Now(), datetime)


class BudgetCountingLock:
    def __init__(self, reentrant=False):
        self._lock = threading.RLock() if reentrant else threading.Lock()
        self.by_thread = {}
        if reentrant:
            self._release_save = self._lock._release_save
            self._acquire_restore = self._lock._acquire_restore
            self._is_owned = self._lock._is_owned

    def acquire(self, *args, **kwargs):
        acquired = self._lock.acquire(*args, **kwargs)
        if acquired:
            ident = threading.get_ident()
            self.by_thread[ident] = self.by_thread.get(ident, 0) + 1
        return acquired

    def release(self):
        return self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *args):
        self.release()

    def Count(self, ident=None):
        return sum(self.by_thread.values()) if ident is None else self.by_thread.get(ident, 0)


class FakeNativeStagingSlot:
    def __init__(self, width, height):
        self.width, self.height = width, height
        self.buffers = []
        self.released_by = []
        self.Remap(width * 4 + 8)

    def Remap(self, row_pitch):
        pixels = (ctypes.c_uint8 * (self.height * row_pitch))()
        self.buffers.append(pixels)
        self.ptr, self.row_pitch = ctypes.addressof(pixels), row_pitch

    def release(self):
        self.released_by.append(threading.current_thread().name)


class FakeNativeFrame:
    def __init__(self, slots, value=7, width=6, height=4, remap=None):
        self.width, self.height = width, height
        self.slots, self.value, self.remap = slots, value, remap
        self.copies = []
        self.close_count = 0

    def create_staging_slot(self, width, height):
        slot = FakeNativeStagingSlot(width, height)
        self.slots.append(slot)
        return slot

    def copy_to_slot(self, slot, left, top, right, bottom):
        if self.remap is not None:
            slot.Remap(slot.row_pitch + self.remap)
        if (right - left, bottom - top) != (slot.width, slot.height):
            raise AssertionError("Native copy geometry mismatch")
        if slot.released_by:
            raise AssertionError("Native copy used a released slot")
        ctypes.memset(slot.ptr, self.value, slot.height * slot.row_pitch)
        self.copies.append((slot, left, top, right, bottom))
        return slot.ptr, slot.row_pitch

    def close(self):
        self.close_count += 1


class WgcDirectStagingTests(unittest.TestCase):
    def Create(self, bound=True):
        source = WindowsCapture(False)
        source.GetClientRect = lambda: ((0, 0, 4, 2), (1, 1))
        source._pacer = NoOpPacer()
        mailbox = FrameMailbox(source.AllocateSlot, source.ReleaseSlot) if bound else None
        if bound:
            source.BindPipeline(mailbox, source._pacer)
        self.addCleanup(source.Close)
        return source, mailbox, []

    def Deliver(self, source, slots, **kwargs):
        frame = FakeNativeFrame(slots, **kwargs)
        source.on_frame_arrived(frame, SimpleNamespace(stop=lambda: None))
        self.assertIsNone(source._callback_error)
        return frame

    def TestThreeNativeSlotsReuseViewsWithOneMailboxLockPerCapture(self):
        source, mailbox, slots = self.Create()
        mailbox._cond = threading.Condition(lock := BudgetCountingLock())
        active = None
        try:
            for _ in range(3):
                self.Deliver(source, slots)
                active = mailbox.CompleteAndPop(active, 0)
            self.assertEqual(len(slots), 3)
            views = {id(slot): slot.frame for slot in
                     (mailbox._write_slot, mailbox._ready_slot, mailbox._read_slot)}
            lock.by_thread.clear()
            with patch.object(source, "AllocateSlot", side_effect=AssertionError("Native allocation")), \
                    patch.object(mailbox, "_slot_allocator", side_effect=AssertionError("Slot allocation")), \
                    patch.object(source, "_WrapStagingView", side_effect=AssertionError("View rebuild")), \
                    patch.object(np, "copyto", side_effect=AssertionError("CPU frame copy")):
                for index in range(30):
                    reader_value = int(active.frame[0, 0, 0])
                    frame = self.Deliver(source, slots, value=index)
                    self.assertTrue(np.all(active.frame == reader_value))
                    self.assertEqual(lock.Count(), 2 * index + 1)
                    active = mailbox.CompleteAndPop(active, 0)
                    self.assertEqual(lock.Count(), 2 * index + 2)
                    self.assertIs(active.frame, views[id(active)])
                    self.assertEqual(active.frame.strides, (24, 4, 1))
                    self.assertFalse(active.frame.flags.writeable)
                    self.assertTrue(np.all(active.frame == index))
                    self.assertEqual(frame.copies[0][1:], (1, 1, 5, 3))
                    self.assertEqual(frame.close_count, 1)
        finally:
            if active is not None:
                mailbox.Complete(active)
            source.Close()
        self.assertEqual([slot.released_by for slot in slots],
                         [[threading.current_thread().name]] * 3)

    def TestPointerAndPitchChangesRefreshOnlyTheAffectedReadOnlyView(self):
        source, _, slots = self.Create(bound=False)
        frames = []
        source.on_frame = frames.append
        self.Deliver(source, slots)
        with patch.object(source, "_WrapStagingView", wraps=source._WrapStagingView) as wrap, \
                patch.object(np, "copyto", side_effect=AssertionError("CPU frame copy")):
            for remap in (0, 8):
                previous = frames[-1]
                frame = self.Deliver(source, slots, remap=remap, value=19)
                self.assertIsNot(frames[-1], previous)
                self.assertEqual(frames[-1].ctypes.data, slots[0].ptr)
                self.assertEqual(frames[-1].strides, (slots[0].row_pitch, 4, 1))
                self.assertFalse(frames[-1].flags.writeable)
                self.assertTrue(np.all(frames[-1] == 19))
                self.assertEqual(len(frame.copies), 1)
            self.assertEqual(wrap.call_count, 2)
            previous = frames[-1]
            self.Deliver(source, slots)
            self.assertIs(frames[-1], previous)
            self.assertEqual(wrap.call_count, 2)
        self.assertEqual(len(slots), 1)
        source.Close()
        self.assertEqual(slots[0].released_by, [threading.current_thread().name])

    def TestRepeatedDirectFrameAndRejectedCropRemainPaced(self):
        source, _, slots = self.Create(bound=False)
        frames = []
        closed_before_pace = []
        source.on_frame = frames.append
        rects = iter([((0, 0, 0, 0), (0, 0)), ((0, 0, 4, 2), (1, 1))])
        source.GetClientRect = lambda: next(rects)
        frame = FakeNativeFrame(slots)
        control = SimpleNamespace(stop=lambda: None)
        with patch.object(source, "Pace", side_effect=lambda: closed_before_pace.append(frame.close_count)) as pace:
            source.on_frame_arrived(frame, control)
            self.assertEqual(slots, [])
            self.assertEqual(source.window_size, (0, 0))
            source.on_frame_arrived(frame, control)
            source.on_frame_arrived(frame, control)
        self.assertIsNone(source._callback_error)
        self.assertEqual(pace.call_count, 3)
        self.assertEqual(closed_before_pace, [1, 2, 3])
        self.assertEqual(len(slots), 1)
        self.assertEqual(len(frames), 2)
        self.assertEqual(len(frame.copies), 2)

    def TestInvalidNativeMappingReleasesAllocationAndStopsCapture(self):
        for field, value in (("ptr", 0), ("row_pitch", 1)):
            with self.subTest(field=field):
                source, _, slots = self.Create()
                frame = FakeNativeFrame(slots)
                create = frame.create_staging_slot
                def invalid_slot(width, height):
                    slot = create(width, height)
                    setattr(slot, field, value)
                    return slot
                frame.create_staging_slot = invalid_slot
                stopped = threading.Event()
                source.on_frame_arrived(frame, SimpleNamespace(stop=stopped.set))
                self.assertIsInstance(source._callback_error, ValueError)
                self.assertTrue(stopped.is_set())
                self.assertIsNone(source._active_native_frame)
                source.Close()
                self.assertEqual([slot.released_by for slot in slots],
                                 [[threading.current_thread().name]])

    def TestResizeRetiresNativeReaderUntilProducerReclaimsIt(self):
        source, mailbox, slots = self.Create()
        self.Deliver(source, slots)
        active = mailbox.Pop(0)
        held_native = active.resource.slot
        source.GetClientRect = lambda: ((0, 0, 6, 4), (1, 1))
        self.Deliver(source, slots, width=8, height=6)
        self.assertEqual(len(slots), 6)
        self.assertEqual(held_native.released_by, [])
        self.assertEqual(sum(bool(slot.released_by) for slot in slots), 2)
        mailbox.Complete(active)
        self.assertEqual(held_native.released_by, [])
        self.Deliver(source, slots, width=8, height=6)
        self.assertEqual(held_native.released_by, [threading.current_thread().name])
        source.Close()
        self.assertEqual([slot.released_by for slot in slots],
                         [[threading.current_thread().name]] * 6)

    def TestForeignCloseOnlyRequestsStopUntilCaptureOwnerCleansSlots(self):
        source, _, slots = self.Create()
        ready, finish = threading.Event(), threading.Event()
        errors = []
        capture = SimpleNamespace(event=lambda handler: None, stop=lambda: None)
        def run():
            try:
                source.OnStart(42)
                self.Deliver(source, slots)
                ready.set()
                if not finish.wait(2):
                    raise TimeoutError("Capture cleanup release timeout")
                source.Close()
            except Exception as exc:
                errors.append(exc)
                ready.set()
        with patch("watcher.capture.windows_capture.windows_capture.WindowsCapture", return_value=capture):
            owner = threading.Thread(target=run, name="capture")
            owner.start()
            try:
                self.assertTrue(ready.wait(1))
                self.assertEqual(errors, [])
                source.Close()
                self.assertTrue(source._stop.is_set())
                self.assertFalse(source._closed)
                self.assertTrue(all(not slot.released_by for slot in slots))
            finally:
                finish.set()
                owner.join(2)
        self.assertFalse(owner.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual([slot.released_by for slot in slots], [["capture"]] * 3)


class ProductionBudgetTests(unittest.TestCase):
    def TestMountedHostSteadyLoopsTakeNoSlotLocks(self):
        host = BackendThreadHost()
        proceed, stop = threading.Event(), threading.Event()
        entered = [threading.Event() for _ in host.DEFAULT_ROLES]
        done = [threading.Event() for _ in host.DEFAULT_ROLES]
        locks = []
        totals = [0] * len(host.DEFAULT_ROLES)
        for name in host.DEFAULT_ROLES:
            lock = BudgetCountingLock()
            host.Get(name)._cond = threading.Condition(lock)
            locks.append(lock)
        host.SpawnAll()
        def loop(index):
            entered[index].set()
            if proceed.wait(2):
                for frame in range(1000):
                    totals[index] += frame
            done[index].set()
            stop.wait(2)
        try:
            for index, name in enumerate(host.DEFAULT_ROLES):
                host.Mount(name, lambda index=index: loop(index), on_stop=stop.set)
            self.assertTrue(all(event.wait(1) for event in entered))
            for lock in locks:
                lock.by_thread.clear()
            proceed.set()
            self.assertTrue(all(event.wait(1) for event in done))
            self.assertEqual(totals, [499500] * len(host.DEFAULT_ROLES))
            self.assertEqual([lock.Count() for lock in locks], [0, 0, 0])
        finally:
            proceed.set()
            stop.set()
            for name in host.DEFAULT_ROLES:
                self.assertTrue(host.Get(name).StopAndJoin(1))

    def WaitWriterIdle(self, writer):
        deadline = time.monotonic() + 1
        while writer._pending or not writer.condition._waiters:
            if time.monotonic() >= deadline:
                self.fail("Message-out did not return to its idle wait")
            time.sleep(.001)

    def TestProductionFrameManagerOrdinaryAndFpsBoundaryBudgets(self):
        for native in (False, True):
            with self.subTest(source="BitBlt" if native else "WindowsCapture"):
                now = [100.0]
                stream = RecordingStream()
                writer = ProtocolWriter(SID, stream, async_writer=True, auto_start=False)
                writer.lock = writer_lock = BudgetCountingLock(reentrant=True)
                writer.condition = threading.Condition(writer_lock)
                writer.Start()
                ctx = RuntimeContext(cfg=config.LoadConfig(overrides={"LOG_INTERVAL": 10}),
                                     clock=SimpleNamespace(PerfCounter=lambda: now[0],
                                                           Now=lambda: datetime(2020, 1, 1)),
                                     event_sink=writer, db=fake_database())
                manager = FrameManager(ctx=ctx)
                state = SimpleNamespace(GetState=lambda: 0)
                manager.state = state
                source = BitBlt(ctx=ctx) if native else WindowsCapture(False, ctx=ctx)
                source.GetClientRect = lambda: ((0, 0, 64, 36), (0, 0))
                original, old_bitmap = None, None
                if native:
                    source.hdc = win32_gdi.CreateCompatibleDC(0)
                    source.memdc = win32_gdi.CreateCompatibleDC(0)
                    original = source.AllocateSlot((36, 64, 4), np.uint8)
                    original.frame[:] = 7
                    old_bitmap = win32_gdi.SelectObject(source.hdc, original.resource)
                slots = []
                session = SessionController(manager, writer, source=source)
                session.lock = session_lock = BudgetCountingLock(reentrant=True)
                session._replay_condition = threading.Condition(session_lock)
                session.frame_lock = frame_lock = BudgetCountingLock()
                pipeline = CapturePipeline(source, session)
                pipeline.pacer.Close()
                pipeline.pacer = source._pacer = NoOpPacer()
                mailbox = pipeline.mailbox
                mailbox._cond = threading.Condition(mailbox_lock := BudgetCountingLock())
                port = session.Start()
                session.server.lock = command_lock = BudgetCountingLock()
                client = socket.create_connection(("127.0.0.1", port), timeout=1)
                self.assertTrue(session.server.listener_closed.wait(1))
                active = None
                def capture():
                    if native:
                        self.assertEqual(source.CaptureOneFrame(), BitBlt.SUCCESS)
                    else:
                        frame = FakeNativeFrame(slots, value=7, width=64, height=36)
                        source.on_frame_arrived(frame, SimpleNamespace(stop=lambda: None))
                        self.assertIsNone(source._callback_error)
                try:
                    capture()
                    active = mailbox.CompleteAndPop(None, timeout=0)
                    self.assertTrue(session.OnPacketArrived(active, pipeline._OnPacketCompletedLocked, on_admitted=pipeline._OnAdmitted))
                    self.WaitWriterIdle(writer)
                    locks = (mailbox_lock, session_lock, frame_lock, writer_lock, command_lock)
                    for lock in locks:
                        lock.by_thread.clear()
                    with patch.object(mailbox, "_slot_allocator", side_effect=AssertionError("Frame allocation")), \
                            patch.object(mailbox, "_slot_releaser", side_effect=AssertionError("Frame release")), \
                            patch("watcher.engine.mailbox.FrameSlot", side_effect=AssertionError("Slot allocation")), \
                            patch.object(np, "empty", side_effect=AssertionError("Pixel allocation")), \
                            patch.object(np, "copyto", wraps=np.copyto) as copies, \
                            patch.object(win32_gdi, "CreateDIBSection", side_effect=AssertionError("DIB allocation")), \
                            patch.object(win32_gdi, "DeleteObject", side_effect=AssertionError("DIB release")):
                        for index in range(30):
                            capture()
                            self.assertEqual(mailbox_lock.Count(), 2 * index + 1)
                            active = mailbox.CompleteAndPop(active, timeout=0)
                            self.assertTrue(session.OnPacketArrived(active, pipeline._OnPacketCompletedLocked, on_admitted=pipeline._OnAdmitted))
                            self.assertEqual(mailbox_lock.Count(), 2 * index + 2)
                            self.assertEqual(session_lock.Count(), 2 * index + 2)
                            self.assertEqual(frame_lock.Count(), 0)
                            self.assertEqual(writer_lock.Count(), 0)
                            self.assertEqual(command_lock.Count(), 0)
                        self.assertEqual(copies.call_count, 0)
                        np.testing.assert_array_equal(active.frame, 7)
                        time.sleep(.12)
                        self.assertEqual(writer_lock.Count(), 0)
                        self.assertEqual(command_lock.Count(), 0)
                        for boundary in (1, 10):
                            now[0] = 100 + boundary
                            for lock in locks:
                                lock.by_thread.clear()
                            capture()
                            active = mailbox.CompleteAndPop(active, timeout=0)
                            self.assertTrue(session.OnPacketArrived(active, pipeline._OnPacketCompletedLocked, on_admitted=pipeline._OnAdmitted))
                            self.WaitWriterIdle(writer)
                            messages = 1 if boundary == 1 else 2
                            self.assertEqual(mailbox_lock.Count(), 3)
                            self.assertEqual(session_lock.Count(), 2)
                            self.assertEqual(frame_lock.Count(), 0)
                            self.assertEqual(writer_lock.Count(threading.get_ident()), messages)
                            self.assertEqual(writer_lock.Count(writer.thread.ident), 2 * messages)
                            self.assertEqual(command_lock.Count(), 0)
                    fps = [message for message in stream.messages if message["payload"].get("type") == "LogFps"]
                    summaries = [message for message in stream.messages if message["payload"].get("info") == "PipelineFps"]
                    self.assertEqual((len(fps), len(summaries)), (2, 1))
                    self.assertEqual(session.last_frame, 33)
                finally:
                    if active is not None:
                        mailbox.Complete(active)
                    if original is not None:
                        win32_gdi.SelectObject(source.hdc, old_bitmap)
                        source.ReleaseSlot(original)
                        win32_gdi.DeleteDC(source.hdc)
                        source.hdc = None
                    pipeline.Close()
                    session.Close()
                    client.close()
                    writer.Close()


def create_video_fixture(root, count=12, fps=12, suffix=".avi"):
    path = root / ("clip" + suffix)
    codec = "mp4v" if suffix == ".mp4" else "MJPG"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*codec), fps, (160, 90))
    if not writer.isOpened():
        raise AssertionError("Video fixture codec is unavailable: " + codec)
    try:
        for index in range(count):
            writer.write(np.full((90, 160, 3), index * 10, dtype=np.uint8))
    finally:
        writer.release()
    return path


def video_init(root, video, **overrides):
    values = {"hwnd": 0, "client_type": "YuanShen", "capture_type": "VideoFile",
              "session_id": SID, "video": video, **overrides}
    path = root / "init.json"
    path.write_text(json_text(values), encoding="utf-8")
    return path


class VideoSchemaTests(unittest.TestCase):
    def TestDefaultsResolutionPresetsAndSortedSchedules(self):
        with workspace() as directory:
            root = Path(directory)
            for resolution, expected in ((None, None), ("720p", (1280, 720)),
                                         ("1080p", (1920, 1080)), ("2k", (2560, 1440)),
                                         ("4k", (3840, 2160)), ("160x90", (160, 90)), ([4, 2], (4, 2))):
                with self.subTest(resolution=resolution):
                    params = InitConfig.Load(video_init(root, {"path": "clip.mp4", "resolution": resolution,
                        "resize_at": [{"at_s": 2, "resolution": None}, {"at_s": 1, "resolution": [4, 2]}]}))
                    self.assertEqual(params.video["resolution"], expected)
                    self.assertEqual([item["at_s"] for item in params.video["resize_at"]], [1, 2])
                    self.assertEqual(params.video["playback"], "realtime")
                    self.assertEqual(params.video["delivery_mode"], "pull")
                    self.assertEqual(params.video["preload_frames"], 0)

    def TestInvalidMatrixUnknownKeysAndScalarTypes(self):
        invalid = [({"scale": 0.5}, {}), ({"unknown": 1}, {}), ({}, {"session_mode": "replay"}),
                   ({}, {"capture_type": "Synthetic"}), ({"playback": "fast_forward", "callback_gap_ms": 1}, {}),
                   ({"playback": "fast_forward", "stall_at": [{"at_s": 0, "duration_s": 1}]}, {}),
                   ({"source_fps": True}, {}), ({"preload_frames": True}, {}), ({"preload_frames": 601}, {}),
                   ({"duration_s": 0}, {}), ({"source_fps": 0}, {}), ({"source_fps": 1001}, {}),
                   ({"callback_gap_ms": -1}, {}), ({"callback_gap_ms": 5001}, {}), ({"loop": 1}, {}),
                   ({"playback": []}, {}), ({"delivery_mode": "replay"}, {}), ({"path": " "}, {}),
                   ({"resolution": [True, 2]}, {}), ({"resolution": [3, 2]}, {}), ({"resolution": "1x2"}, {}),
                   ({"resolution": [0, 2]}, {}), ({"resolution": "720"}, {}),
                   ({"resize_at": [{"at_s": 0, "resolution": [2, 2], "scale": 1}]}, {}),
                   ({"stall_at": [{"at_s": 0, "duration_s": 0}]}, {})]
        with workspace() as directory:
            root = Path(directory)
            for video, top in invalid:
                with self.subTest(video=video, top=top), self.assertRaises(ProtocolError) as caught:
                    InitConfig.Load(video_init(root, {"path": "clip.avi", **video}, **top))
                self.assertEqual(caught.exception.code, "INVALID_FRAME")
            with self.assertRaises(ProtocolError):
                InitConfig.Load(video_init(root, None))

    def TestEveryTimingFieldRejectsNonfiniteAndBoolean(self):
        cases = [("log_interval", None), ("source_fps", None), ("callback_gap_ms", None),
                 ("duration_s", None), ("resize_at", "at_s"), ("stall_at", "at_s"),
                 ("stall_at", "duration_s")]
        with workspace() as directory:
            root = Path(directory)
            for field, nested in cases:
                for bad in ("NONFINITE", True):
                    video = {"path": "clip.avi"}
                    top = {}
                    if nested is not None:
                        entry = {"at_s": 0, "resolution": [2, 2]} if field == "resize_at" else {"at_s": 0, "duration_s": 1}
                        entry[nested] = bad
                        video[field] = [entry]
                    elif field == "log_interval":
                        top[field] = bad
                    else:
                        video[field] = bad
                    path = video_init(root, video, **top)
                    path.write_text(path.read_text().replace('"NONFINITE"', '1e309'), encoding="utf-8")
                    with self.subTest(field=field, nested=nested, bad=bad), self.assertRaises(ProtocolError) as caught:
                        InitConfig.Load(path)
                    self.assertEqual(caught.exception.code, "INVALID_FRAME")

    def TestMalformedVideoFieldTypesReturnProtocolError(self):
        with workspace() as directory:
            root = Path(directory)
            for field in ("path", "playback", "delivery_mode", "resolution", "source_fps",
                          "callback_gap_ms", "preload_frames", "duration_s", "loop"):
                for value in ([], {}):
                    with self.subTest(field=field, value=value), self.assertRaises(ProtocolError) as caught:
                        InitConfig.Load(video_init(root, {"path": "clip.avi", field: value}))
                    self.assertEqual(caught.exception.code, "INVALID_FRAME")
            for field in ("resize_at", "stall_at"):
                for value in ({}, [None], [[]], [{}]):
                    with self.subTest(field=field, value=value), self.assertRaises(ProtocolError) as caught:
                        InitConfig.Load(video_init(root, {"path": "clip.avi", field: value}))
                    self.assertEqual(caught.exception.code, "INVALID_FRAME")
            for value in ([], "clip.avi", False, 1):
                with self.subTest(video=value), self.assertRaises(ProtocolError) as caught:
                    InitConfig.Load(video_init(root, value))
                self.assertEqual(caught.exception.code, "INVALID_FRAME")


class VideoTestClock:
    def __init__(self):
        self.now = 1000.0
        self.waits = []
        self.stopped = False

    def PerfCounter(self):
        return self.now

    def Wait(self, seconds):
        if seconds > 0:
            self.waits.append(seconds)
            self.now += seconds
        return self.stopped

    def Set(self):
        self.stopped = True


class RecordingVideoCapture(VideoFileCapture):
    def __init__(self, video, frame_limit=50):
        super().__init__(video, ctx=SimpleNamespace(cfg=SimpleNamespace(frame_limit=frame_limit)))
        self.recorded = []

    def _PublishFrameCopy(self, frame, timestamp=None):
        self.recorded.append((time.perf_counter(), timestamp, frame.shape, int(frame[0, 0, 0])))
        return True


class IndexedVideoDecoder:
    def __init__(self, count, fps=12, nominal=0):
        self.count = count
        self.fps = fps
        self.nominal = nominal
        self.index = 0
        self.seeks = []
        self.grabs = 0
        self.on_grab = None
        self.closed = False

    def isOpened(self):
        return True

    def get(self, prop):
        return self.fps if prop == cv2.CAP_PROP_FPS else self.nominal

    def set(self, prop, index):
        self.seeks.append(index)
        self.index = index
        return True

    def grab(self):
        self.grabs += 1
        if self.on_grab is not None:
            self.on_grab()
        if self.index >= self.count:
            return False
        self.index += 1
        return True

    def read(self):
        if self.index >= self.count:
            return False, None
        frame = np.full((2, 4, 3), self.index % 256, np.uint8)
        self.index += 1
        return True, frame

    def release(self):
        self.closed = True


class VideoCaptureTests(unittest.TestCase):
    def RunIndexedVideo(self, decoder, options, frame_limit=50, clock=None):
        source = RecordingVideoCapture({"path": "fixture", **options}, frame_limit)
        clock = clock if clock is not None else VideoTestClock()
        source._stop = SimpleNamespace(wait=clock.Wait, is_set=lambda: clock.stopped, set=clock.Set)
        with patch("watcher.capture.video_file.cv2.VideoCapture", return_value=decoder), \
                patch("time.perf_counter", side_effect=clock.PerfCounter):
            source.Start()
        self.assertTrue(decoder.closed)
        return source, clock

    def TestRealtimeLoopDiscoversUnknownOrOverstatedCountAcrossGrabHops(self):
        for nominal in (0, 999):
            with self.subTest(nominal=nominal):
                decoder = IndexedVideoDecoder(5, nominal=nominal)
                source, _ = self.RunIndexedVideo(decoder, {"loop": True, "duration_s": 1.4}, frame_limit=5)
                self.assertEqual(source._frame_count, 5)
                self.assertEqual(source._verified_count, 5)
                self.assertGreater(decoder.grabs, 0)
                self.assertGreater(len(source.recorded), 5)
                for wall, _, _, color in source.recorded:
                    self.assertEqual(color, math.floor((wall - 1000) * 12) % 5)

    def TestInitialStallPastEofDiscoversExactCountAndKeepsCumulativeSchedules(self):
        for nominal in (0, 999):
            with self.subTest(nominal=nominal):
                decoder = IndexedVideoDecoder(3, nominal=nominal)
                source, clock = self.RunIndexedVideo(decoder, {"loop": True, "duration_s": 1.3,
                    "stall_at": [{"at_s": 0, "duration_s": 1}],
                    "resize_at": [{"at_s": .5, "resolution": [8, 4]}]}, frame_limit=12)
                self.assertEqual(source._frame_count, 3)
                self.assertEqual(decoder.seeks[:2], [12, 0])
                self.assertTrue(source.recorded)
                for wall, _, shape, color in source.recorded:
                    self.assertEqual(shape, (4, 8, 4))
                    self.assertGreaterEqual(wall, 1001)
                    self.assertLess(wall, 1001.3)
                    self.assertEqual(color, math.floor((wall - 1000) * 12) % 3)
                self.assertAlmostEqual(clock.now, 1001.3)

    def TestEmptyRealtimeLoopEndsWithoutFrames(self):
        for nominal in (0, 999):
            for initial_stall in (False, True):
                with self.subTest(nominal=nominal, initial_stall=initial_stall):
                    decoder = IndexedVideoDecoder(0, nominal=nominal)
                    options = {"loop": True, "duration_s": 2}
                    if initial_stall:
                        options["stall_at"] = [{"at_s": 0, "duration_s": 1}]
                    source, _ = self.RunIndexedVideo(decoder, options)
                    self.assertEqual(source._frame_count, 0)
                    self.assertEqual(source.recorded, [])
                    self.assertLessEqual(decoder.grabs, 1)

    def TestFrameCountDiscoveryStopsOrExpiresWithoutCachingPartialCount(self):
        for nominal in (0, 999):
            for cancellation in ("stop", "deadline"):
                with self.subTest(nominal=nominal, cancellation=cancellation):
                    decoder = IndexedVideoDecoder(50, nominal=nominal)
                    clock = VideoTestClock()
                    def on_grab():
                        if decoder.grabs == 3:
                            if cancellation == "stop":
                                clock.Set()
                            else:
                                clock.now = 1011
                    decoder.on_grab = on_grab
                    source, _ = self.RunIndexedVideo(decoder, {"loop": True, "duration_s": 11,
                        "stall_at": [{"at_s": 0, "duration_s": 10}]}, clock=clock)
                    self.assertEqual(decoder.seeks, [120, 0])
                    self.assertEqual(decoder.grabs, 3)
                    self.assertEqual(source._verified_count, 3)
                    self.assertEqual(source._frame_count, nominal)
                    self.assertEqual(source.recorded, [])

    def TestFractionalPullGridHasExactIntegerRatiosAcrossEofLoopsAndDuration(self):
        for native_fps, effective_fps, numerator, denominator in (
                (29.97, 59.94, 1, 2), (30000 / 1001, 60, 500, 1001)):
            for loop, duration in ((False, None), (True, 3.0), (False, .0501), (True, .0501)):
                with self.subTest(native_fps=native_fps, loop=loop, duration=duration):
                    decoder = IndexedVideoDecoder(40, fps=native_fps, nominal=40)
                    options = {"source_fps": effective_fps, "loop": loop}
                    if duration is not None:
                        options["duration_s"] = duration
                    source, clock = self.RunIndexedVideo(decoder, options, frame_limit=effective_fps)
                    self.assertEqual((source._pull_ratio_num, source._pull_ratio_den), (numerator, denominator))
                    self.assertTrue(source.recorded)
                    for wall, _, _, color in source.recorded:
                        tick = math.floor((wall - 1000) * effective_fps)
                        expected = (tick * numerator) // denominator
                        self.assertEqual(color, expected % 40 if loop else expected)
                        if duration is not None:
                            self.assertLess(wall - 1000, duration)
                    if duration is not None:
                        self.assertAlmostEqual(clock.now, 1000 + duration)
                    else:
                        self.assertEqual(source.recorded[-1][3], 39)

    def TestFractionalPullLateTicksNeverRoundBelowExactFrameBoundary(self):
        for native_fps, effective_fps, tick, expected in (
                (29.97, 59.94, 122, 61), (30000 / 1001, 60, 23023, 11500)):
            for loop in (False, True):
                with self.subTest(native_fps=native_fps, loop=loop):
                    stall = (tick + .25) / effective_fps
                    count = 17 if loop else expected + 1
                    decoder = IndexedVideoDecoder(count, fps=native_fps, nominal=count)
                    source, clock = self.RunIndexedVideo(decoder, {
                        "source_fps": effective_fps, "loop": loop, "duration_s": stall + .001,
                        "stall_at": [{"at_s": 0, "duration_s": stall}]}, frame_limit=effective_fps)
                    self.assertTrue(source.recorded)
                    self.assertEqual([record[3] for record in source.recorded],
                                     [(expected % count) % 256] * len(source.recorded))
                    self.assertAlmostEqual(clock.now, 1000 + stall + .001)

    def RunTimedVideo(self, root, options, frame_limit=50, count=12, fps=12):
        path = create_video_fixture(root, count=count, fps=fps)
        video = InitConfig.Load(video_init(root, {"path": str(path), **options})).video
        source = RecordingVideoCapture(video, frame_limit)
        clock = VideoTestClock()
        source._stop = SimpleNamespace(wait=clock.Wait, is_set=lambda: clock.stopped, set=clock.Set)
        with patch("time.perf_counter", side_effect=clock.PerfCounter):
            source.Start()
        return source, clock

    def TestFastForwardSequentialLosslessLoopPtsResizeAndPreload(self):
        with workspace() as directory:
            root = Path(directory)
            with patch("watcher.capture.video_file.cv2.cvtColor", wraps=cv2.cvtColor) as convert:
                source, _ = self.RunTimedVideo(root, {"playback": "fast_forward", "source_fps": 5,
                    "preload_frames": 600, "duration_s": 1.01, "loop": True,
                    "resize_at": [{"at_s": 0.4, "resolution": [80, 46]}]}, count=3)
            records = source.recorded
            self.assertEqual(len(records), 6)
            self.assertEqual(convert.call_count, 3)
            np.testing.assert_allclose([item[1] for item in records], [0, .2, .4, .6, .8, 1])
            self.assertTrue(all(right[1] > left[1] for left, right in zip(records, records[1:])))
            self.assertEqual([item[3] for item in records], [0, 10, 20, 0, 10, 20])
            self.assertEqual([item[2] for item in records], [(90, 160, 4)] * 2 + [(46, 80, 4)] * 4)
            self.assertFalse(source._timer_period_active)

    def TestNativeSizeSkipsResizeAndBgraAlphaIsOpaque(self):
        with workspace() as directory:
            root = Path(directory)
            path = create_video_fixture(root, count=3, suffix=".mp4")
            video = InitConfig.Load(video_init(root, {"path": str(path), "playback": "fast_forward",
                                                       "resolution": [160, 90]})).video
            source = VideoFileCapture(video)
            frames = []
            with patch("watcher.capture.video_file.cv2.resize", wraps=cv2.resize) as resize:
                source.Start(on_frame=lambda frame: frames.append(frame.copy()))
            self.assertEqual(len(frames), 3)
            self.assertEqual(resize.call_count, 0)
            self.assertTrue(all(np.all(frame[:, :, 3] == 255) for frame in frames))

    def TestReadFrameCachesRepeatedFrameAndUsesGrabForSmallForwardHops(self):
        with workspace() as directory:
            root = Path(directory)
            path = create_video_fixture(root, count=6, fps=30, suffix=".mp4")
            video = InitConfig.Load(video_init(root, {"path": str(path), "playback": "realtime"})).video
            source = VideoFileCapture(video)
            source.OnStart(0)
            try:
                seeks, grabs = [], []
                real_cap = source._capture

                class SpyCapture:
                    def set(self, prop, val):
                        seeks.append(val)
                        return real_cap.set(prop, val)

                    def grab(self):
                        grabs.append(1)
                        return real_cap.grab()

                    def read(self):
                        return real_cap.read()

                    def release(self):
                        return real_cap.release()

                source._capture = SpyCapture()
                with patch("watcher.capture.video_file.cv2.cvtColor", wraps=cv2.cvtColor) as convert:
                    first = source._ReadFrame(0)
                    repeated = source._ReadFrame(0)
                    skipped = source._ReadFrame(3)
                self.assertIs(first, repeated)
                self.assertIsNotNone(skipped)
                self.assertEqual(seeks, [])
                self.assertEqual(len(grabs), 2)
                self.assertEqual(convert.call_count, 2)
            finally:
                source.Close()

    def TestDiscoverFrameCountRecoversFromStickyEofOnMp4(self):
        with workspace() as directory:
            root = Path(directory)
            path = create_video_fixture(root, count=6, fps=12, suffix=".mp4")
            for read_first in (False, True):
                with self.subTest(read_first=read_first):
                    video = InitConfig.Load(video_init(root, {"path": str(path), "playback": "realtime"})).video
                    source = VideoFileCapture(video)
                    source.OnStart(0)
                    try:
                        if read_first:
                            self.assertIsNotNone(source._ReadFrame(0))
                        self.assertIsNone(source._ReadFrame(20))
                        self.assertEqual(source._DiscoverFrameCount(None), 6)
                        self.assertIsNotNone(source._ReadFrame(0))
                    finally:
                        source.Close()

    def TestRealtimePullUsesSourceRefreshGridAndWallTimeSelection(self):
        with workspace() as directory:
            source, _ = self.RunTimedVideo(Path(directory), {"source_fps": 2, "duration_s": .91,
                "preload_frames": 600}, frame_limit=10, count=24, fps=24)
            for wall, _, _, color in source.recorded:
                self.assertEqual(color, 0 if wall - 1000 < .5 else 120)
            self.assertGreater(len(source.recorded), 5)

    def TestRealtimePushCadenceUsesPhysicalSourceTicksAndExitGap(self):
        with workspace() as directory:
            for source_fps, gap, expected in ((60, 6, 50), (144, 6, 50), (144, 30, 1000 / 30), (24, 6, 24)):
                with self.subTest(source_fps=source_fps, gap=gap):
                    source, _ = self.RunTimedVideo(Path(directory), {"delivery_mode": "push",
                        "source_fps": source_fps, "callback_gap_ms": gap, "duration_s": 2,
                        "loop": True, "preload_frames": 600})
                    self.assertEqual(source.recorded[0][0], 1000)
                    elapsed = source.recorded[-1][0] - source.recorded[0][0]
                    self.assertAlmostEqual((len(source.recorded) - 1) / elapsed, expected, delta=1.5)
                    for wall, _, _, color in source.recorded:
                        self.assertEqual(color, int((wall - 1000) * 12) % 12 * 10)

    def TestDurationClipsSourceGapAndStallWaits(self):
        with workspace() as directory:
            for options in ({"delivery_mode": "push", "source_fps": .1},
                            {"delivery_mode": "push", "callback_gap_ms": 5000},
                            {"stall_at": [{"at_s": 0, "duration_s": 100}]},
                            {"stall_at": [{"at_s": .02, "duration_s": 100}]}):
                with self.subTest(options=options):
                    _, clock = self.RunTimedVideo(Path(directory), {"duration_s": .05, **options})
                    self.assertAlmostEqual(clock.now, 1000.05)
                    self.assertTrue(all(wait <= .05 for wait in clock.waits))

    def TestDurationClipsFinalPacerDeadlineForPullAndPush(self):
        with workspace() as directory:
            root = Path(directory)
            path = create_video_fixture(root)
            for delivery in ("pull", "push"):
                for bound_pacer in (False, True):
                    with self.subTest(delivery=delivery, bound_pacer=bound_pacer):
                        video = InitConfig.Load(video_init(root, {"path": str(path), "delivery_mode": delivery,
                            "source_fps": 1000, "duration_s": .05})).video
                        source = RecordingVideoCapture(video, frame_limit=1)
                        clock = VideoTestClock()
                        source._stop = SimpleNamespace(wait=clock.Wait, is_set=lambda: clock.stopped, set=clock.Set)
                        pacer = FramePacer(1) if bound_pacer else None
                        source._pacer = pacer
                        try:
                            with patch("time.perf_counter", side_effect=clock.PerfCounter):
                                source.Start()
                        finally:
                            if pacer is not None:
                                pacer.Close()
                        self.assertAlmostEqual(clock.now, 1000.05)
                        self.assertTrue(all(wait <= .05 for wait in clock.waits))

    def TestRealtimeResizeAndStallUseCumulativeLoopTime(self):
        with workspace() as directory:
            source, _ = self.RunTimedVideo(Path(directory), {"duration_s": .7, "loop": True,
                "resize_at": [{"at_s": .4, "resolution": [80, 46]}],
                "stall_at": [{"at_s": .1, "duration_s": .2}]}, count=3, fps=12)
            self.assertTrue(any(item[0] - 1000 >= .4 and item[2] == (46, 80, 4) for item in source.recorded))
            self.assertTrue(all(not .11 < item[0] - 1000 < .3 for item in source.recorded))

    def TestStopInterruptsLongWaitAndOpenFailureCloses(self):
        source = VideoFileCapture({"path": "unused"})
        results = []
        thread = threading.Thread(target=lambda: results.append(source._WaitInterruptible(30, None)))
        thread.start()
        source.RequestStop()
        thread.join(timeout=1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [False])
        source.Close()
        with workspace() as directory:
            source = VideoFileCapture({"path": str(Path(directory) / "absent.mp4")})
            with self.assertRaises(ValueError):
                source.Start()
            self.assertIsNone(source._capture)


class VideoSubprocessTests(unittest.TestCase):
    def Launch(self, init):
        bootstrap = "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('watcher.main',run_name='__main__')"
        return subprocess.Popen([sys.executable, "-E", "-B", "-c", bootstrap,
                                 str(REPO / "src/LumiTracker.Watcher"), str(init)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def ReadResult(self, process):
        try:
            stdout, stderr = process.communicate(timeout=15)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=3)
        self.assertEqual(stdout, b"")
        messages = [json.loads(line) for line in stderr.decode("utf-8").splitlines()]
        self.assertTrue(messages)
        self.assertEqual([message["seq"] for message in messages], list(range(1, len(messages) + 1)))
        return process.returncode, messages

    def TestInvalidVideoConfigurationsEmitOnlyFramedFatal(self):
        with workspace() as directory:
            root = Path(directory)
            cases = [({"scale": .5}, {}), ({}, {"session_mode": "replay"}),
                     ({"playback": "fast_forward", "stall_at": [{"at_s": 0, "duration_s": 1}]}, {}),
                     ({"resize_at": [{"at_s": "NONFINITE", "resolution": [80, 46]}]}, {})]
            for values, top in cases:
                with self.subTest(values=values, top=top):
                    init = video_init(root, {"path": "unused.avi", **values}, **top)
                    init.write_text(init.read_text().replace('"NONFINITE"', '1e309'), encoding="utf-8")
                    code, messages = self.ReadResult(self.Launch(init))
                    self.assertEqual(code, 1)
                    self.assertEqual(len(messages), 1)
                    self.assertEqual(messages[0]["error"]["code"], "INVALID_FRAME")

    def TestFastForwardDrainsLastFrameAndMultiLoopDuration(self):
        with workspace() as directory:
            root = Path(directory)
            path = create_video_fixture(root, count=3, fps=5, suffix=".mp4")
            for options, expected in (({}, 3), ({"loop": True, "duration_s": 1.01}, 6)):
                with self.subTest(options=options):
                    init = video_init(root, {"path": str(path), "playback": "fast_forward", "source_fps": 5,
                        "resize_at": [{"at_s": .4, "resolution": [320, 180]}], **options})
                    code, messages = self.ReadResult(self.Launch(init))
                    self.assertEqual(code, 0, messages)
                    self.assertEqual(messages[0]["payload"].get("event"), "ready")
                    stopped = next(item["payload"] for item in messages if item["payload"].get("event") == "stopped")
                    self.assertEqual(stopped["last_frame"], expected)
                    self.assertEqual(stopped["reason"], "source_closed")
                    self.assertFalse(any(item.get("error") for item in messages))

    def TestRealtimePushAndPullRunWithResizeStallAndDeadline(self):
        with workspace() as directory:
            root = Path(directory)
            path = create_video_fixture(root, count=12, fps=24)
            for delivery in ("pull", "push"):
                with self.subTest(delivery=delivery):
                    init = video_init(root, {"path": str(path), "delivery_mode": delivery, "source_fps": 60,
                        "callback_gap_ms": 6, "loop": True, "duration_s": .25, "preload_frames": 600,
                        "resize_at": [{"at_s": .06, "resolution": [320, 180]}],
                        "stall_at": [{"at_s": .1, "duration_s": .04}]})
                    code, messages = self.ReadResult(self.Launch(init))
                    self.assertEqual(code, 0, messages)
                    stopped = next(item["payload"] for item in messages if item["payload"].get("event") == "stopped")
                    self.assertGreater(stopped["last_frame"], 0)
                    self.assertEqual(stopped["reason"], "source_closed")
                    self.assertFalse(any(item.get("error") for item in messages))

    def TestFastForwardPauseRejectedAndStopRemainsResponsive(self):
        with workspace() as directory:
            root = Path(directory)
            path = create_video_fixture(root, count=3)
            init = video_init(root, {"path": str(path), "playback": "fast_forward", "loop": True})
            process = self.Launch(init)
            stream = RecordingStream()
            errors = []

            def pump():
                for line in process.stderr:
                    try:
                        stream.write(line.decode("utf-8"))
                    except Exception as exc:
                        errors.append(exc)

            reader = threading.Thread(target=pump, daemon=True)
            reader.start()
            try:
                items = stream.Wait(lambda rows: any(row["payload"].get("event") == "ready" for row in rows), timeout=10)
                ready = next(row for row in items if row["payload"].get("event") == "ready")
                with socket.create_connection(("127.0.0.1", ready["payload"]["port"]), timeout=2) as conn:
                    conn.sendall((command("pause").Encode() + "\n").encode())
                    items = stream.Wait(lambda rows: any(row.get("request_id") == "pause" for row in rows), timeout=3)
                    ack = next(row for row in items if row.get("request_id") == "pause")
                    self.assertEqual(ack["error"]["code"], "INVALID_STATE")
                    for name in ("status", "stop"):
                        conn.sendall((command(name).Encode() + "\n").encode())
                    stream.Wait(lambda rows: any(row.get("request_id") == "stop" and row["payload"].get("stage") == "completed"
                                                 for row in rows), timeout=3)
                self.assertEqual(process.wait(timeout=3), 0)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=3)
                reader.join(timeout=2)
                process.stdout.close()
                process.stderr.close()
            self.assertFalse(reader.is_alive())
            self.assertEqual(errors, [])


class ParityProtocolWriter(ProtocolWriter):
    def __init__(self, stream, async_writer=False):
        super().__init__(SID, stream, async_writer=async_writer, auto_start=False)
        self.emissions = []

    def Write(self, kind, payload, *args, **kwargs):
        if kind in {"event", "telemetry"}:
            self.emissions.append((kind, dict(payload)))
        return super().Write(kind, payload, *args, **kwargs)


class VideoParityTests(unittest.TestCase):
    def SemanticEmissions(self, writer):
        result = []
        for kind, payload in writer.emissions:
            if kind == "telemetry":
                self.assertEqual(payload.get("dropped", 0), 0)
                # Capture FPS depends on producer lookahead at the telemetry boundary.
                payload = {key: value for key, value in payload.items() if key not in {"capture_fps", "dropped"}}
            result.append((kind, payload))
        return result

    def TestProductionFastForwardParityAcrossRunsAndDirectAdmission(self):
        with workspace() as directory:
            root = Path(directory)
            path = create_video_fixture(root, count=12, fps=12, suffix=".mp4")
            init = video_init(root, {"path": str(path), "playback": "fast_forward", "source_fps": 6,
                "duration_s": 3.01, "loop": True, "preload_frames": 3,
                "resize_at": [{"at_s": 1, "resolution": [320, 180]}]}, log_interval=1, test_on_resize=1)
            traces = []
            original = FrameManager.OnFrameArrived

            def record(manager, frame):
                traces.append((manager.ctx.clock.PerfCounter(), manager.ctx.clock.Now().isoformat(),
                               frame.shape, zlib.crc32(frame.tobytes())))
                original(manager, frame)

            runtime_results = []
            for index in range(2):
                params = InitConfig.Load(init)
                log_dir = root / ("runtime-" + str(index))
                log_dir.mkdir()
                params.log_dir = str(log_dir)
                writer = ParityProtocolWriter(RecordingStream(), async_writer=True)
                runtime = BackendRuntime()
                traces.clear()
                with patch("watcher.main.ProtocolWriter", return_value=writer), \
                        patch.object(FrameManager, "OnFrameArrived", record):
                    self.assertTrue(runtime.Run(params))
                self.assertEqual(runtime.last_frame, 19)
                self.assertEqual(runtime.session.admitted_frames, 19)
                self.assertEqual(runtime.pipeline.ctx.clock.PerfCounter(), 3.0)
                self.assertEqual(runtime.pipeline.ctx.clock.Now().isoformat(), "2000-01-01T00:00:03")
                self.assertTrue(all(worker.mounted for worker in
                    (runtime.pipeline._capture_worker, runtime.session.server._worker, writer._worker)))
                self.assertEqual(len(list(log_dir.glob("*.png"))), 2)
                runtime_results.append((list(traces), self.SemanticEmissions(writer)))

            capture = OpenVideoCapture(str(path))
            decoded = []
            try:
                while True:
                    ok, frame = capture.read()
                    if not ok:
                        break
                    decoded.append(cv2.cvtColor(frame, cv2.COLOR_BGR2BGRA))
            finally:
                capture.release()
            self.assertEqual(len(decoded), 12)
            log_dir = root / "direct"
            log_dir.mkdir()
            writer = ParityProtocolWriter(RecordingStream())
            ctx = RuntimeContext(cfg=config.LoadConfig(overrides={"LOG_INTERVAL": 1}),
                                 clock=VirtualClock(), event_sink=writer)
            session = None
            traces.clear()
            try:
                ctx.db.Load()
                manager = FrameManager("YuanShen", str(log_dir), True, ctx=ctx)
                session = SessionController(manager, writer)
                with patch.object(FrameManager, "OnFrameArrived", record):
                    for index in range(19):
                        local_index = index % len(decoded)
                        pts_s = (index // len(decoded)) * 2 + local_index / 6
                        frame = decoded[local_index]
                        if pts_s >= 1:
                            frame = cv2.resize(frame, (320, 180), interpolation=cv2.INTER_LINEAR)
                        packet = FramePacket(frame, frame.shape[1], frame.shape[0], index + 1, timestamp=pts_s)
                        self.assertTrue(session.OnPacketArrived(packet))
                self.assertEqual(session.last_frame, 19)
                self.assertEqual(ctx.clock.PerfCounter(), 3.0)
                baseline = (list(traces), self.SemanticEmissions(writer))
            finally:
                if session is not None:
                    session.Close()
                ctx.db.Close()
                writer.Close()
            self.assertTrue(any(kind == "telemetry" for kind, _ in baseline[1]))
            events = [payload for kind, payload in baseline[1] if kind == "event"]
            self.assertEqual([event["type"] for event in events], ["CaptureTest", "CaptureTest"])
            self.assertEqual([event["filename"] for event in events],
                             ["2000-01-01_00-00-00.png", "2000-01-01_00-00-01.png"])
            self.assertEqual(runtime_results, [baseline, baseline])


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
