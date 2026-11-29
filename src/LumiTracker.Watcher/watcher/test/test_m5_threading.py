"""Deterministic live capture, cancellation and outbound queue regression tests."""

import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)

import numpy as np
from watcher import config
from watcher import pacer as pacer_module
from watcher.capture.base import IFrameSource
from watcher.pacer import FramePacer
from watcher.capture.bit_blt import BitBlt
from watcher.mailbox import FrameMailbox, FramePacket
from watcher.main_loop import CapturePipeline
from watcher.capture.synthetic import SyntheticFrameSource
from watcher.capture.windows_capture import WindowsCapture
from watcher.context import RuntimeContext
from watcher.engine.frame_manager import FrameManager
from watcher.protocol.schema import ProtocolError, MAX_FRAME_BYTES
from watcher.protocol.session import SessionController
from watcher.protocol.mailer import ProtocolWriter
from watcher.window_watcher import WindowWatcher, main
from pipeline.test_pipeline import fake_database, workspace
from test_protocol import FakeManager, RecordingStream, SID, command


class GatedStream(RecordingStream):
    def __init__(self, broken=False):
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.broken = broken

    def write(self, value):
        self.entered.set()
        if not self.release.wait(5):
            raise TimeoutError("Test stream release timeout")
        if self.broken:
            raise BrokenPipeError("Test pipe closed")
        return super().write(value)


class ControlledSource(IFrameSource):
    def __init__(self):
        self.started = threading.Event()
        self.stop = threading.Event()
        self.closed_thread = None
        self.on_frame = None

    def Start(self, hwnd=0, on_frame=None, on_resize=None):
        self.on_frame = on_frame
        self.started.set()
        self.stop.wait()

    def RequestStop(self):
        self.stop.set()

    def Close(self):
        self.closed_thread = threading.current_thread().name
        self.RequestStop()


class MailboxSessionTests(unittest.TestCase):
    def TestAtomicPacketLatestWinsAndCancellation(self):
        mailbox = FrameMailbox()
        a, b = np.zeros((2, 3, 4)), np.zeros((4, 5, 4))
        with self.assertRaises(ValueError):
            mailbox.PublishFrame(a, 4, 2)
        with self.assertRaises(ValueError):
            mailbox.PublishFrame(np.zeros(3))
        mailbox.PublishFrame(a)
        mailbox.PublishFrame(b)
        self.assertEqual((mailbox.generation, mailbox.dropped_frames), (2, 1))
        packet = mailbox.Pop(timeout=0)
        self.assertEqual((packet.width, packet.height, packet.generation), (5, 4, 2))
        with self.assertRaises(FrozenInstanceError):
            packet.width = 6
        self.assertIsNone(mailbox.Pop(timeout=0))
        mailbox.PublishFrame(a)
        self.assertIsNone(mailbox.Pop(min_generation=3, timeout=0))
        stop = threading.Event()
        returned = threading.Event()
        worker = threading.Thread(target=lambda: (mailbox.Pop(stop_event=stop), returned.set()))
        worker.start()
        stop.set()
        mailbox.Wake()
        self.assertTrue(returned.wait(.3))
        worker.join(1)
        mailbox.Close()
        self.assertTrue(mailbox.closed)
        self.assertFalse(mailbox.PublishFrame(a))

    def TestAtomicGeometryAndPostPopPauseStepBarrierBothWriters(self):
        for asynchronous in (False, True):
            stream, manager = RecordingStream(), FakeManager()
            writer = ProtocolWriter(SID, stream, async_writer=asynchronous)
            session = SessionController(manager, writer)
            mailbox = session.mailbox = FrameMailbox()
            a, b = np.zeros((2, 3, 4)), np.zeros((4, 5, 4))
            try:
                mailbox.PublishFrame(a)
                self.assertTrue(session.OnPacketArrived(mailbox.Pop()))
                mailbox.PublishFrame(b)
                popped = mailbox.Pop()
                session.Handle(command("pause"))
                self.assertFalse(session.OnPacketArrived(popped))
                self.assertEqual(session._applied_size, (3, 2))
                session.Handle(command("step", count=1))
                self.assertFalse(session.OnPacketArrived(popped))
                self.assertEqual(session.steps_remaining, 1)
                self.assertEqual(session._applied_size, (3, 2))
                mailbox.PublishFrame(a)
                self.assertTrue(session.OnPacketArrived(mailbox.Pop()))
                self.assertEqual([entry for entry in manager.operations if entry[0] == "resize"], [("resize", 3, 2)])
                self.assertEqual((session.last_frame, session.steps_remaining), (2, 0))
                self.assertTrue(writer.Flush())
            finally:
                session.Close()
                writer.Close()

    def TestStopRaceMatrixAndFailurePrecedenceBothWriters(self):
        for asynchronous in (False, True):
            for fail_frame in (False, True):
                stream, manager = RecordingStream(), FakeManager()
                writer = ProtocolWriter(SID, stream, async_writer=asynchronous)
                session = SessionController(manager, writer)
                entered, release = threading.Event(), threading.Event()
                errors = []
                def process(frame):
                    entered.set()
                    if not release.wait(2):
                        raise AssertionError("Test frame release timeout")
                    if fail_frame:
                        raise ValueError("Test frame failed")
                manager.OnFrameArrived = process
                def run_frame():
                    try:
                        session.OnFrameArrived(1)
                    except ValueError as exc:
                        errors.append(exc)
                worker = threading.Thread(target=run_frame)
                worker.start()
                try:
                    self.assertTrue(entered.wait(1))
                    session.Handle(command("stop", "first"))
                    session.Handle(command("stop", "second"))
                    session.Handle(command("stop", "first"))
                    for name in ("CaptureTest", "start", "pause", "resume", "step"):
                        session.Handle(command(name, "late-" + name))
                    session.Stop("source_closed")
                    self.assertTrue(writer.Flush())
                    self.assertFalse(session.stopped.is_set())
                    for name in ("first", "second"):
                        self.assertFalse(any(item.get("request_id") == name and item["payload"]["stage"] == "completed" for item in stream.messages))
                    rejected = [item for item in stream.messages if (item.get("request_id") or "").startswith("late-")]
                    self.assertEqual(len(rejected), 5)
                    self.assertTrue(all(item["error"]["code"] == "INVALID_STATE" for item in rejected))
                finally:
                    release.set()
                    worker.join(1)
                    session.Close()
                    writer.Close()
                self.assertFalse(worker.is_alive())
                stopped = [item for item in stream.messages if item["payload"].get("event") == "stopped"]
                fatal = [item for item in stream.messages if item["payload"].get("event") == "error"]
                self.assertEqual(len(stopped), 1)
                self.assertEqual(stopped[0]["payload"], {"event":"stopped", "reason":"frame_error" if fail_frame else "command", "last_frame":0 if fail_frame else 1})
                self.assertEqual(len(fatal), int(fail_frame))
                self.assertEqual(len(errors), int(fail_frame))
                self.assertEqual([item["request_id"] for item in stream.messages if item["kind"] == "ack" and item["payload"]["stage"] == "completed"], ["first", "second"])

    def TestPermitWaitDoesNotSpinAndReplayRequiresCapabilities(self):
        writer = ProtocolWriter(SID, RecordingStream())
        session = SessionController(FakeManager(), writer)
        session.Handle(command("pause"))
        returned = threading.Event()
        result = []
        def wait():
            result.append(session.WaitConsumePermit(session.stop_event))
            returned.set()
        with patch.object(session._permit_cond, "wait", wraps=session._permit_cond.wait) as waits:
            worker = threading.Thread(target=wait)
            worker.start()
            self.assertFalse(returned.wait(.12))
            self.assertLessEqual(waits.call_count, 4)
            session.Stop("command")
            self.assertTrue(returned.wait(.2))
            worker.join(1)
        self.assertEqual(result, [(False, 0)])
        with self.assertRaisesRegex(ValueError, "Replay source"):
            SessionController(FakeManager(), writer, mode="replay", source=ControlledSource())


class AsyncWriterTests(unittest.TestCase):
    def TestDropOldestPriorityContiguousSequencesAndWatermark(self):
        stream = GatedStream()
        writer = ProtocolWriter(SID, stream, async_writer=True, max_disposable=2)
        try:
            writer.Write("event", {"type":"GameStart"})
            self.assertTrue(stream.entered.wait(1))
            writer.Write("telemetry", {"type":"LogFps", "fps":"1"})
            writer.Write("diagnostic", {"info":"old"})
            writer.Write("telemetry", {"type":"LogFps", "fps":"2"})
            writer.Write("diagnostic", {"info":"new"})
            data = {"type":"MyDrawn", "cards":[1]}
            writer.Write("event", data)
            data["cards"].append(2)
            self.assertFalse(writer.Flush(.01))
            stream.release.set()
            self.assertTrue(writer.Flush())
            self.assertEqual([item["seq"] for item in stream.messages], [1, 2, 3, 4])
            self.assertEqual([item["kind"] for item in stream.messages], ["event", "event", "telemetry", "diagnostic"])
            self.assertEqual(stream.messages[1]["payload"]["cards"], [1])
            self.assertEqual((writer.dropped_telemetry, writer.dropped_diagnostics), (1, 1))
            self.assertEqual(writer.last_event_seq, 2)
        finally:
            stream.release.set()
            self.assertTrue(writer.Close())

    def TestReliableValidationAndDisposableEncodingDoNotConsumeSequence(self):
        stream = RecordingStream()
        writer = ProtocolWriter(SID, stream, async_writer=True)
        try:
            for payload in ({"bad":set()}, {"bad":float("nan")}, {"bad":"x" * MAX_FRAME_BYTES}, {"bad":"\ud800"}):
                with self.assertRaises(ProtocolError):
                    writer.Write("event", payload)
            writer.Write("diagnostic", {"bad":set()})
            writer.Write("telemetry", {"bad":"x" * MAX_FRAME_BYTES})
            self.assertTrue(writer.Flush())
            self.assertEqual([item["seq"] for item in stream.messages], [1, 2])
            self.assertEqual([item["error"]["code"] for item in stream.messages], ["INVALID_FRAME", "FRAME_TOO_LARGE"])
            writer.Write("event", {"type":"GameStart"})
            self.assertTrue(writer.Flush())
            self.assertEqual(writer.last_event_seq, 3)
        finally:
            writer.Close()

    def TestReliableStallFailureWakeupAndControlHeadroom(self):
        stream = GatedStream()
        failures = []
        writer = ProtocolWriter(SID, stream, async_writer=True, max_reliable=1, reliable_timeout=.08,
                                on_failure=failures.append)
        errors = []
        try:
            writer.Write("event", {"type":"GameStart"})
            self.assertTrue(stream.entered.wait(1))
            writer.Write("event", {"type":"Round"})
            begin = time.monotonic()
            writer.Write("ack", {"stage":"accepted"}, request_id="stop")
            self.assertLess(time.monotonic() - begin, .1)
            def enqueue():
                try:
                    writer.Write("event", {"type":"Round"})
                except ProtocolError as exc:
                    errors.append(exc)
            workers = [threading.Thread(target=enqueue) for _ in range(3)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(.5)
                self.assertFalse(worker.is_alive())
            self.assertEqual(writer.state, "FAILED")
            self.assertEqual(len(errors), 3)
            self.assertEqual(len(failures), 1)
            self.assertFalse(writer.Flush(.1))
            self.assertFalse(writer.Close(.01))
            for kind in ("ack", "event", "lifecycle"):
                with self.assertRaises(ProtocolError):
                    writer.Write(kind, {})
        finally:
            stream.release.set()
            writer.thread.join(1)

    def TestControlHeadroomExhaustionAndCancellationRemainBounded(self):
        stream = GatedStream()
        writer = ProtocolWriter(SID, stream, async_writer=True, max_reliable=1)
        session = SessionController(FakeManager(), writer)
        try:
            writer.Write("event", {})
            self.assertTrue(stream.entered.wait(1))
            writer.Write("event", {})
            cancelled = threading.Event()
            cancelled.set()
            with self.assertRaises(ProtocolError):
                writer.Write("event", {}, cancel_event=cancelled)
            self.assertEqual(writer.state, "OPEN")
            for index in range(16):
                writer.Write("ack", {}, request_id=str(index))
            begin = time.monotonic()
            session.Handle(command("stop"))
            self.assertLess(time.monotonic() - begin, .2)
            self.assertEqual(writer.state, "FAILED")
            self.assertTrue(session.stopped.is_set())
            self.assertEqual(session.stop_reason, "writer_error")
        finally:
            stream.release.set()
            writer.Close()

    def TestClosingAndFatalSuppressQueuedDisposableRecords(self):
        for terminal in ("stopped", "error", "close"):
            stream = GatedStream()
            writer = ProtocolWriter(SID, stream, async_writer=True)
            try:
                writer.Write("event", {})
                self.assertTrue(stream.entered.wait(1))
                writer.Write("telemetry", {})
                writer.Write("diagnostic", {})
                if terminal != "close":
                    writer.Write("lifecycle", {"event":terminal, "fatal":True})
                closed = []
                closer = None
                if terminal == "close":
                    closer = threading.Thread(target=lambda: closed.append(writer.Close(1)))
                    closer.start()
                    with writer.condition:
                        self.assertTrue(writer.condition.wait_for(lambda: writer.state == "CLOSING", .5))
                stream.release.set()
                if closer is not None:
                    closer.join(1)
                    self.assertEqual(closed, [True])
                else:
                    self.assertTrue(writer.Flush())
                self.assertEqual([message["kind"] for message in stream.messages],
                                 ["event"] if terminal == "close" else ["event", "lifecycle"])
                self.assertEqual((writer.dropped_telemetry, writer.dropped_diagnostics), (1, 1))
            finally:
                stream.release.set()
                writer.Close()

    def TestCloseWakesAdmissionAndAllNonOpenReliableWritesFail(self):
        stream = GatedStream()
        writer = ProtocolWriter(SID, stream, async_writer=True, max_reliable=1, reliable_timeout=2)
        errors, closed = [], []
        try:
            writer.Write("event", {})
            self.assertTrue(stream.entered.wait(1))
            writer.Write("event", {})
            def enqueue():
                try:
                    writer.Write("event", {})
                except ProtocolError as exc:
                    errors.append(exc)
            producer = threading.Thread(target=enqueue)
            producer.start()
            closer = threading.Thread(target=lambda: closed.append(writer.Close(.5)))
            closer.start()
            producer.join(.2)
            self.assertFalse(producer.is_alive())
            self.assertEqual(writer.state, "CLOSING")
            for kind in ("ack", "event", "lifecycle"):
                with self.assertRaises(ProtocolError):
                    writer.Write(kind, {})
            stream.release.set()
            closer.join(1)
            self.assertEqual(closed, [True])
            self.assertEqual(writer.state, "CLOSED")
            self.assertTrue(writer.Close())
            self.assertEqual(len(errors), 1)
            for kind in ("ack", "event", "lifecycle"):
                with self.assertRaises(ProtocolError):
                    writer.Write(kind, {})
        finally:
            stream.release.set()
            writer.Close()

    def TestBrokenPipeCancelsActiveStepWithoutRecursiveFailure(self):
        stream = GatedStream(broken=True)
        writer = ProtocolWriter(SID, stream, async_writer=True)
        source = ControlledSource()
        session = SessionController(FakeManager(), writer, source=source)
        session.Handle(command("pause"))
        session.Handle(command("step", count=2))
        self.assertTrue(stream.entered.wait(1))
        stream.release.set()
        self.assertTrue(session.stopped.wait(1))
        self.assertEqual(session.stop_reason, "writer_error")
        self.assertTrue(session._fatal_reported)
        self.assertIsNone(session.step_request)
        self.assertEqual(session.steps_remaining, 0)
        self.assertTrue(source.stop.is_set())
        self.assertFalse(writer.Close())

    def TestAlreadyFailedWriterAbortsSessionStart(self):
        stream = GatedStream(broken=True)
        writer = ProtocolWriter(SID, stream, async_writer=True)
        writer.Write("diagnostic", {"info": "startup warning"})
        self.assertTrue(stream.entered.wait(1))
        stream.release.set()
        self.assertFalse(writer.Flush(timeout=1))
        self.assertEqual(writer.state, "FAILED")
        source = ControlledSource()
        session = SessionController(FakeManager(), writer, source=source)
        self.assertEqual(session.state, "stopped")
        self.assertEqual(session.stop_reason, "writer_error")
        self.assertTrue(session.stop_event.is_set())
        self.assertTrue(source.stop.is_set())
        with self.assertRaises(ProtocolError):
            session.Start(0)
        self.assertIsNone(session.server)
        self.assertFalse(session.ready.is_set())

    def TestResumeAndPauseDoNotOverwriteStoppedStateOnCancelStepOverflow(self):
        for cmd_name in ("resume", "pause"):
            with self.subTest(cmd_name=cmd_name):
                stream = GatedStream()
                writer = ProtocolWriter(SID, stream, async_writer=True, max_reliable=1, reliable_timeout=0.05)
                source = SyntheticFrameSource([])
                resumed = []
                paused = []
                orig_resume = source.Resume
                orig_pause = source.Pause
                source.Resume = lambda: (resumed.append(True), orig_resume())
                source.Pause = lambda: (paused.append(True), orig_pause())
                session = SessionController(FakeManager(), writer, mode="replay", source=source)
                paused.clear()
                try:
                    session.Handle(command("pause", "p0"))
                    paused.clear()
                    session.Handle(command("step", "s0", count=1))
                    self.assertTrue(stream.entered.wait(1))
                    # Fill reliable queue + control headroom leaving exactly one slot for accepted ack.
                    while len(writer._reliable) < writer.max_reliable + 15:
                        writer.Write("ack", {"command": "status", "stage": "accepted", "ok": True,
                                             "state": "paused", "mode": "replay", "last_frame": 0, "duplicate": False},
                                     request_id="fill-" + str(len(writer._reliable)))
                    session.Handle(command(cmd_name, "trigger"))
                    self.assertEqual(writer.state, "FAILED")
                    self.assertEqual(session.state, "stopped")
                    self.assertTrue(session._stopping)
                    self.assertTrue(session.stopped.is_set())
                    self.assertEqual(resumed, [])
                    self.assertEqual(paused, [])
                finally:
                    stream.release.set()
                    writer.Close()

    def TestStatusWatermarkCachedPayloadAndTerminalSuppression(self):
        stream = GatedStream()
        writer = ProtocolWriter(SID, stream, async_writer=True)
        session = SessionController(FakeManager(), writer)
        try:
            writer.Write("event", {"type":"GameStart"})
            self.assertTrue(stream.entered.wait(1))
            session.Handle(command("status", "first"))
            cached = session.cache["first"][0]["status"]
            self.assertEqual(cached["last_event_seq"], 0)
            stream.release.set()
            self.assertTrue(writer.Flush())
            session.Handle(command("status", "first"))
            session.Handle(command("status", "second"))
            self.assertTrue(writer.Flush())
            first = [item["payload"]["status"] for item in stream.messages if item.get("request_id") == "first" and "status" in item["payload"]]
            self.assertEqual(first, [cached, cached])
            self.assertEqual(session.cache["second"][0]["status"]["last_event_seq"], 1)
            session.Stop("command")
            self.assertTrue(writer.Flush())
            writer.Write("diagnostic", {"info":"after stop"})
            writer.Write("telemetry", {"type":"LogFps", "fps":"0"})
            self.assertTrue(writer.Close())
            self.assertEqual(stream.messages[-1]["payload"]["event"], "stopped")
            self.assertEqual((writer.dropped_diagnostics, writer.dropped_telemetry), (1, 1))
        finally:
            stream.release.set()
            writer.Close()


class CaptureTests(unittest.TestCase):
    def TestWgcDuplicateOwnedCopyAndCallbackFailurePropagation(self):
        class Frame:
            def __init__(self):
                self.width, self.height = 4, 3
                self.frame_buffer = np.ones((3, 4, 4), np.uint8)
            def crop(self, left, top, right, bottom):
                return SimpleNamespace(frame_buffer=self.frame_buffer[top:bottom, left:right])
        with patch.object(pacer_module.winmm, "timeBeginPeriod") as begin:
            source = WindowsCapture(False)
            begin.assert_not_called()
        mailbox = FrameMailbox()
        source.on_frame = mailbox.PublishFrame
        source.GetClientRect = lambda: ((0, 0, 4, 3), (0, 0))
        stopped = threading.Event()
        control = SimpleNamespace(stop=stopped.set, is_finished=stopped.is_set)
        frame = Frame()
        source.on_frame_arrived(frame, control)
        source.on_frame_arrived(frame, control)
        self.assertEqual(mailbox.generation, 1)
        frame.frame_buffer[:] = 99
        packet = mailbox.Pop(timeout=0)
        self.assertTrue(np.all(packet.frame == 1))
        self.assertTrue(packet.frame.flags.owndata)
        source.on_frame = lambda frame: (_ for _ in ()).throw(ValueError("Callback failed"))
        source.on_frame_arrived(Frame(), control)
        self.assertTrue(stopped.is_set())
        self.assertIsInstance(source._callback_error, ValueError)
        source.capture = SimpleNamespace(start_free_threaded=lambda: control)
        with self.assertRaisesRegex(ValueError, "Callback failed"):
            source.MainLoop()
        source.Close()

    def TestWgcWaitsForCaptureStopAndHonorsDeadline(self):
        source = WindowsCapture(False)
        finished = threading.Event()
        stop_called = threading.Event()
        control = SimpleNamespace(stop=stop_called.set, is_finished=finished.is_set)
        source.capture = SimpleNamespace(start_free_threaded=lambda: control)
        worker = threading.Thread(target=source.MainLoop)
        worker.start()
        source.RequestStop()
        self.assertTrue(stop_called.wait(.3))
        self.assertTrue(worker.is_alive())
        finished.set()
        worker.join(.3)
        self.assertFalse(worker.is_alive())
        source.Close()
        source = WindowsCapture(False)
        source.capture = SimpleNamespace(start_free_threaded=lambda: SimpleNamespace(stop=lambda: None, is_finished=lambda: False))
        source.RequestStop()
        source.shutdown_deadline = time.monotonic()
        with self.assertRaises(TimeoutError):
            source.MainLoop()
        source.Close()

    def TestPacerBalancedInterruptibleAndBitBltMinimizedOwnership(self):
        with patch.object(pacer_module.winmm, "timeBeginPeriod", return_value=0) as begin, \
                patch.object(pacer_module.winmm, "timeEndPeriod", return_value=0) as end:
            event = threading.Event()
            event.set()
            pacer = FramePacer(1)
            start = time.monotonic()
            pacer.WaitRemaining(0, event)
            self.assertLess(time.monotonic() - start, .1)
            pacer.Close()
            pacer.Close()
            pacer.__del__()
            self.assertEqual((begin.call_count, end.call_count), (1, 1))
        with patch.object(pacer_module.winmm, "timeBeginPeriod", return_value=0) as begin, \
                patch.object(pacer_module.winmm, "timeEndPeriod", return_value=0) as end:
            source = BitBlt()
            frames, polls, closed = [], [], []
            frame = np.zeros((2, 3, 4), np.uint8)
            statuses = iter([(None, BitBlt.MINIMIZED), (frame, BitBlt.SUCCESS), (None, BitBlt.MINIMIZED), (None, BitBlt.FAILED)])
            def capture():
                polls.append(threading.current_thread().name)
                return next(statuses)
            source.CaptureWindow = capture
            def on_start(hwnd):
                source._owner = threading.current_thread()
            source.OnStart = on_start
            source.OnClosed = lambda: closed.append(threading.current_thread().name)
            with patch.object(FramePacer, "WaitRemaining") as wait:
                worker = threading.Thread(target=source.Start, args=(0, frames.append, None), name="backend-capture")
                worker.start()
                worker.join(1)
            self.assertEqual(len(frames), 1)
            self.assertEqual(polls, ["backend-capture"] * 4)
            self.assertEqual(closed, ["backend-capture"])
            self.assertEqual(wait.call_count, 3)
            self.assertEqual((begin.call_count, end.call_count), (1, 1))
            self.assertTrue(all(call.args[1] is source._stop for call in wait.call_args_list))
        source = BitBlt()
        release, entered = threading.Event(), threading.Event()
        def hold():
            source._owner = threading.current_thread()
            entered.set()
            release.wait(1)
            source.Close()
        with patch.object(source, "OnClosed") as close:
            worker = threading.Thread(target=hold)
            worker.start()
            self.assertTrue(entered.wait(1))
            source.Close()
            close.assert_not_called()
            release.set()
            worker.join(1)
            close.assert_called_once()

    def TestBitBltProducerAndConsumerHaveTwoBalancedLeases(self):
        source = BitBlt()
        source.OnStart = lambda hwnd: setattr(source, "_owner", threading.current_thread())
        source.OnClosed = lambda: None
        source.CaptureWindow = lambda: (np.zeros((2, 3, 4), np.uint8), BitBlt.SUCCESS)
        writer = ProtocolWriter(SID, RecordingStream(), async_writer=True)
        manager = FakeManager()
        session = SessionController(manager, writer, source=source)
        manager.OnFrameArrived = lambda frame: session.Stop("command")
        pipeline = CapturePipeline(source, session, RuntimeContext(db=fake_database()))
        with patch.object(pacer_module.winmm, "timeBeginPeriod", return_value=0) as begin, \
                patch.object(pacer_module.winmm, "timeEndPeriod", return_value=0) as end:
            pipeline.Run()
            self.assertEqual((begin.call_count, end.call_count), (2, 2))
        self.assertEqual(session.last_frame, 1)
        self.assertTrue(writer.Close())

    def TestPipelinePausedStopSourceFailureAndTimedOutOwner(self):
        for outcome in ("command", "source_closed", "capture_error", "timeout"):
            source = ControlledSource()
            writer = ProtocolWriter(SID, RecordingStream(), async_writer=True)
            manager = FakeManager()
            session = SessionController(manager, writer, source=source)
            ctx = RuntimeContext(db=fake_database())
            pipeline = CapturePipeline(source, session, ctx)
            errors, release = [], threading.Event()
            if outcome == "capture_error":
                def start(*args):
                    raise ValueError("Source failed")
                source.Start = start
            elif outcome == "timeout":
                def start(*args):
                    source.started.set()
                    release.wait(2)
                source.Start = start
            session.Handle(command("pause"))
            def run():
                try:
                    pipeline.Run()
                except Exception as exc:
                    errors.append(exc)
            with patch.object(session, "WaitConsumePermit", wraps=session.WaitConsumePermit) as permit, \
                    patch.object(pacer_module.winmm, "timeBeginPeriod", return_value=0) as begin, \
                    patch.object(pacer_module.winmm, "timeEndPeriod", return_value=0) as end:
                worker = threading.Thread(target=run)
                worker.start()
                if outcome != "capture_error":
                    self.assertTrue(source.started.wait(1))
                    if outcome != "timeout":
                        source.on_frame(np.zeros((2, 3, 4), np.uint8))
                    self.assertEqual(manager.frames, [])
                    if outcome == "source_closed":
                        source.RequestStop()
                    else:
                        session.Stop("command")
                worker.join(1)
                self.assertFalse(worker.is_alive())
                self.assertLessEqual(permit.call_count, 1)
                self.assertEqual((begin.call_count, end.call_count), (1, 1))
            if outcome == "timeout":
                self.assertIsNone(source.closed_thread)
                self.assertIsInstance(errors[0], TimeoutError)
                self.assertEqual(session.stop_reason, "capture_error")
            else:
                self.assertEqual(source.closed_thread, "backend-capture")
                self.assertEqual(session.stop_reason, outcome)
            release.set()
            pipeline.thread.join(1)
            session.Close()
            self.assertTrue(writer.Close())
            self.assertTrue(session.stopped.is_set())

    def TestHonestWgcFpsAt24And120Presentations(self):
        from datetime import datetime
        for rate in (24, 120):
            current = [0.0]
            clock = SimpleNamespace(PerfCounter=lambda: current[0], Now=lambda: datetime(2020, 1, 1))
            payloads = []
            ctx = RuntimeContext(cfg=config.LoadConfig(overrides={"LOG_INTERVAL":1}), clock=clock,
                                 event_sink=lambda level, data: payloads.append(data), db=fake_database())
            manager = FrameManager(ctx=ctx)
            state = SimpleNamespace(GetState=lambda: 0, Next=lambda: 0, CollectTasks=lambda: [])
            manager.state = state
            manager.states[0] = state
            manager.tasks = []
            writer = ProtocolWriter(SID, RecordingStream())
            session = SessionController(manager, writer)
            source = WindowsCapture(False, ctx=ctx)
            source.GetClientRect = lambda: ((0, 0, 640, 360), (0, 0))
            source_control = SimpleNamespace(stop=lambda: None)
            pixels = np.zeros((360, 640, 4), np.uint8)
            class ScheduledMailbox(FrameMailbox):
                next_tick = 0
                def Pop(self, min_generation=0, stop_event=None, timeout=None):
                    if current[0] >= 2.0:
                        session.Stop("source_closed")
                        return None
                    current[0] = max(current[0], self.next_tick / rate)
                    while self.next_tick / rate <= current[0] + 1e-9:
                        frame = SimpleNamespace(width=640, height=360,
                            crop=lambda *args: SimpleNamespace(frame_buffer=pixels))
                        source.on_frame_arrived(frame, source_control)
                        source.on_frame_arrived(frame, source_control)
                        self.next_tick += 1
                    return super().Pop(min_generation, stop_event, timeout=0)
            mailbox = ScheduledMailbox()
            source.on_frame = mailbox.PublishFrame
            pipeline = CapturePipeline(source, session, ctx, mailbox)
            def wait(pacer, elapsed, stop_event):
                current[0] += max(0, pacer.frame_interval - elapsed)
            with patch.object(FramePacer, "WaitRemaining", wait):
                pipeline.MainLoop()
            fps = [float(data["fps"]) for data in payloads if data.get("type") == "LogFps"]
            self.assertGreater(len(fps), 10)
            expected = min(rate, 50)
            self.assertAlmostEqual(sum(fps[1:]) / len(fps[1:]), expected, delta=expected * .05)
            if rate == 24:
                self.assertEqual(mailbox.dropped_frames, 0)
            else:
                self.assertGreater(mailbox.dropped_frames, 50)
            before = len(fps)
            current[0] += 5
            self.assertEqual(len([data for data in payloads if data.get("type") == "LogFps"]), before)
            with session.lock:
                session.capture_pending = False
                session._CompleteStop()
            source.Close()
            writer.Close()


class EntrypointTests(unittest.TestCase):
    def TestStartupFailureExactlyOnceAndCloseFailureExitCode(self):
        with workspace() as root:
            init = root / "init.json"
            init.write_text(json.dumps(dict(hwnd=0, client_type="YuanShen", capture_type="Synthetic", session_id=SID)), encoding="utf-8")
            stream = RecordingStream()
            writer = ProtocolWriter(SID, stream, async_writer=True)
            with patch("watcher.window_watcher.ProtocolWriter", return_value=writer), \
                    patch("watcher.db.CardDatabase.Load", side_effect=ValueError("Missing database")):
                self.assertEqual(main([str(init)]), 1)
            self.assertEqual(len([message for message in stream.messages if message["payload"].get("event") == "error"]), 1)
            writer = ProtocolWriter(SID, RecordingStream(), async_writer=True)
            with patch("watcher.window_watcher.ProtocolWriter", return_value=writer), \
                    patch.object(WindowWatcher, "Run", return_value=True), patch.object(writer, "Close", return_value=False):
                self.assertEqual(main([str(init)]), 1)
            writer.Close()

    def TestInjectedWriterOwnershipAndSingleFrameFatal(self):
        from watcher.protocol.schema import InitConfig
        params = InitConfig(0, "YuanShen", "Synthetic", session_id=SID)
        source = ControlledSource()
        def start(hwnd, on_frame, on_resize):
            on_frame(np.zeros((2, 3, 4), np.uint8))
            source.stop.wait()
        source.Start = start
        stream = RecordingStream()
        writer = ProtocolWriter(SID, stream, async_writer=True)
        watcher = WindowWatcher()
        with patch("watcher.engine.frame_manager.FrameManager.OnFrameArrived", side_effect=ValueError("Frame failed")):
            with self.assertRaises(ValueError):
                watcher.Run(params, source, writer)
        self.assertTrue(watcher.fatal_reported)
        self.assertEqual(writer.state, "OPEN")
        self.assertTrue(writer.Flush())
        self.assertEqual(len([item for item in stream.messages if item["payload"].get("event") == "error"]), 1)
        self.assertEqual(stream.messages[-1]["payload"], {"event":"stopped", "reason":"frame_error", "last_frame":0})
        self.assertIsNone(config._log_listener)
        writer.Close()

    def TestWindowWatcherForwardsIntervalAndCleansUnstartedPipeline(self):
        from watcher.protocol.schema import InitConfig
        with workspace() as root:
            user = root / "user.json"
            user.write_text('{"LOG_INTERVAL":false}', encoding="utf-8")
            params = InitConfig(0, "YuanShen", "Synthetic", session_id=SID,
                                user_config_path=str(user), log_interval=7.5)
            database = fake_database()
            database.Load = lambda: None
            database.Close = lambda: None
            context_type = RuntimeContext
            def context(**kwargs):
                return context_type(db=database, **kwargs)
            source = ControlledSource()
            writer = ProtocolWriter(SID, RecordingStream(), async_writer=True)
            watcher = WindowWatcher()
            with patch("watcher.context.RuntimeContext", side_effect=context), \
                    patch("watcher.protocol.session.CommandServer", side_effect=OSError("Port unavailable")):
                with self.assertRaisesRegex(OSError, "Port unavailable"):
                    watcher.Run(params, source, writer)
            self.assertEqual(watcher.session.frame_manager.ctx.cfg.LOG_INTERVAL, 7.5)
            self.assertEqual(watcher.session.frame_manager.fps_interval, .75)
            self.assertTrue(watcher.session.stopped.is_set())
            self.assertEqual(source.closed_thread, threading.current_thread().name)
            self.assertTrue(writer.Close())

    def TestRealSubprocessLivePipelineAsyncWriter(self):
        with workspace() as root:
            script = root / "live.py"
            script.write_text(LIVE_SCRIPT, encoding="utf-8")
            child = subprocess.Popen([sys.executable, "-E", "-B", str(script), str(REPO)], cwd=REPO,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            messages = []
            condition = threading.Condition()
            def read():
                for line in child.stderr:
                    message = json.loads(line)
                    with condition:
                        messages.append(message)
                        condition.notify_all()
            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            def wait(predicate):
                with condition:
                    if not condition.wait_for(lambda: predicate(messages), timeout=4):
                        raise AssertionError("Subprocess protocol timeout")
                    return list(messages)
            try:
                ready = wait(lambda items: any(item["payload"].get("event") == "ready" for item in items))[0]
                with socket.create_connection(("127.0.0.1", ready["payload"]["port"]), timeout=2) as conn:
                    def send(name, request_id=None, **args):
                        request = command(name, request_id, **args)
                        conn.sendall((request.Encode() + "\n").encode("utf-8"))
                        return wait(lambda items: any(item.get("request_id") == request.request_id and
                            item["payload"].get("stage") in {"completed", "applied"} for item in items))
                    send("pause")
                    one = send("step", "one", count=2)
                    step = [item for item in one if item.get("request_id") == "one" and item["payload"]["stage"] == "completed"][-1]
                    self.assertEqual(step["payload"]["last_frame"], 2)
                    send("status")
                    send("resume")
                    send("stop")
                self.assertEqual(child.wait(timeout=3), 0)
                reader.join(1)
                self.assertEqual([item["seq"] for item in messages], list(range(1, len(messages) + 1)))
                self.assertEqual(messages[-1]["payload"]["event"], "stopped")
                self.assertTrue(any(item["kind"] == "event" for item in messages))
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
                reader.join(1)
                child.stderr.close()


LIVE_SCRIPT = r"""
import pathlib, sys, threading, time
sys.path.insert(0, str(pathlib.Path(sys.argv[1]) / 'src/LumiTracker.Watcher'))
import numpy as np
from watcher.config import LoadConfig
from watcher.context import RuntimeContext
from watcher.main_loop import CapturePipeline
from watcher.protocol.session import SessionController
from watcher.protocol.mailer import ProtocolWriter
class Source:
    def __init__(self):
        self.stop = threading.Event()
    def Start(self, hwnd=0, on_frame=None, on_resize=None):
        frame = np.zeros((2, 3, 4), np.uint8)
        while not self.stop.wait(.002):
            on_frame(frame)
    def RequestStop(self):
        self.stop.set()
    def Close(self):
        self.RequestStop()
class Manager:
    need_capture = False
    def Resize(self, width, height):
        pass
    def OnFrameArrived(self, frame):
        writer.Write('event', {'type':'Round', 'round':1})
writer = ProtocolWriter('11111111-2222-4333-8444-555555555555', async_writer=True)
ctx = RuntimeContext(cfg=LoadConfig())
source = Source()
session = SessionController(Manager(), writer, source=source)
session.state = 'paused'
pipeline = CapturePipeline(source, session, ctx)
session.Start()
try:
    pipeline.Run()
finally:
    session.Close()
    sys.exit(0 if writer.Close(max(0, session.shutdown_deadline - time.monotonic())) else 1)
"""


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
