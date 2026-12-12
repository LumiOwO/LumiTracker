"""Deterministic live capture, cancellation and outbound queue regression tests."""

import io
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)

import numpy as np
from watcher import config
from watcher.engine import pacer as pacer_module
from watcher.capture.base import IFrameSource
from watcher.engine.pacer import FramePacer
from watcher.capture.bit_blt import BitBlt
from watcher.main import CapturePipeline
from watcher.engine.mailbox import FrameMailbox, FramePacket
from watcher.capture.synthetic import SyntheticFrameSource
from watcher.capture.windows_capture import WindowsCapture
from watcher.engine.context import RuntimeContext
from watcher.engine.frame_manager import FrameManager
from watcher.protocol.schema import ProtocolError, MAX_FRAME_BYTES
from watcher.protocol.session import SessionController
from watcher.protocol.mailer import ProtocolWriter
from watcher.main import BackendRuntime, main
from pipeline.test_pipeline import fake_database, workspace
from test_protocol import FakeManager as ProtocolFakeManager, RecordingStream, SID, command


class FakeManager(ProtocolFakeManager):
    ResetLiveWallTiming = FrameManager.ResetLiveWallTiming
    SetLiveFpsHooks = FrameManager.SetLiveFpsHooks
    EmitFpsIfDue = FrameManager.EmitFpsIfDue

    def __init__(self):
        super().__init__()
        self.ctx = RuntimeContext(db=fake_database())
        self.prev_log_time = self.ctx.clock.PerfCounter()
        self.fps_interval = 1.0
        self.frame_count = 0
        self._live_metrics_provider = None
        self._on_live_fps_window = None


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
    def TestPopTimeoutLeavesMailboxOpenUntilClosed(self):
        mailbox = FrameMailbox()
        self.assertIsNone(mailbox.Pop(timeout=0))
        self.assertFalse(mailbox.closed)
        mailbox.Close()
        self.assertTrue(mailbox.closed)
        self.assertIsNone(mailbox.Pop(timeout=0))

    def TestCaptureRequestDuringFrameIsAppliedToNextAdmittedFrame(self):
        writer = ProtocolWriter(SID, RecordingStream())
        manager = FakeManager()
        session = SessionController(manager, writer)
        entered, release = threading.Event(), threading.Event()
        samples = []
        def recognize(frame):
            samples.append(manager.need_capture)
            if frame == 1:
                entered.set()
                release.wait(2)
            manager.need_capture = False
        manager.OnFrameArrived = recognize
        worker = threading.Thread(target=lambda: session.OnFrameArrived(1))
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            session.Handle(command("CaptureTest"))
            session.Handle(command("pause"))
            release.set()
            worker.join(1)
            self.assertFalse(worker.is_alive())
            self.assertFalse(session.OnFrameArrived(2))
            self.assertTrue(session.capture_requested)
            session.Handle(command("step", count=1))
            self.assertTrue(session.OnFrameArrived(3))
            self.assertEqual(samples, [False, True])
            self.assertFalse(session.capture_requested)
        finally:
            release.set()
            worker.join(2)
            session.Close()
            writer.Close()

    def TestCopiedFrameAllowsPublisherToReturnBeforeCompletion(self):
        mailbox = FrameMailbox()
        frame = np.zeros((2, 3, 4), np.uint8)
        with self.assertRaises(ValueError):
            mailbox.PublishFrame(frame, 4, 2)
        with self.assertRaises(ValueError):
            mailbox.PublishFrame(np.zeros(3))
        self.assertTrue(mailbox.PublishFrame(frame))
        packet = mailbox.Pop(timeout=0)
        self.assertIsNot(packet.frame, frame)
        self.assertEqual((packet.width, packet.height, packet.generation), (3, 2, 1))
        frame[:] = 99
        self.assertTrue(mailbox.PublishFrame(frame))
        self.assertEqual(int(packet.frame[0, 0, 0]), 0)
        with self.assertRaises(RuntimeError):
            mailbox.Pop(timeout=0)
        mailbox.Close()
        mailbox.Complete(packet)
        self.assertFalse(mailbox.PublishFrame(frame))

    def TestCloseCancelsPendingFrameWithoutAReader(self):
        mailbox = FrameMailbox()
        self.assertTrue(mailbox.PublishFrame(np.zeros((2, 3, 4))))
        mailbox.Close()
        self.assertIsNone(mailbox.Pop(timeout=0))
        self.assertEqual(mailbox.ConsumeMetrics(), (1, 0))

    def TestAtomicGeometryAndPostPopPauseStepBarrierBothWriters(self):
        for asynchronous in (False, True):
            stream, manager = RecordingStream(), FakeManager()
            writer = ProtocolWriter(SID, stream, async_writer=asynchronous)
            session = SessionController(manager, writer)
            mailbox = session.mailbox = FrameMailbox()
            a, b = np.zeros((2, 3, 4)), np.zeros((4, 5, 4))
            def consume(frame, action):
                producer = threading.Thread(target=lambda: mailbox.PublishFrame(frame))
                producer.start()
                packet = mailbox.Pop(timeout=1)
                try:
                    self.assertIsNotNone(packet)
                    action(packet)
                finally:
                    if packet is not None:
                        mailbox.Complete(packet)
                    else:
                        mailbox.Close()
                    producer.join(1)
                self.assertFalse(producer.is_alive())
            try:
                consume(a, lambda packet: self.assertTrue(session.OnPacketArrived(packet)))
                def pause_then_step(packet):
                    session.Handle(command("pause"))
                    self.assertFalse(session.OnPacketArrived(packet))
                    session.Handle(command("step", count=1))
                    self.assertFalse(session.OnPacketArrived(packet))
                    self.assertEqual(session.steps_remaining, 1)
                    self.assertEqual(session._applied_size, (3, 2))
                consume(b, pause_then_step)
                consume(a, lambda packet: self.assertTrue(session.OnPacketArrived(packet)))
                self.assertEqual([op for op in manager.operations if op[0] == "resize"], [("resize", 3, 2)])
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

    def TestIdleMailboxWaitDoesNotSpinAndReplayRequiresCapabilities(self):
        mailbox = FrameMailbox()
        returned = threading.Event()
        worker = threading.Thread(target=lambda: (mailbox.Pop(), returned.set()))
        with patch.object(mailbox._cond, "wait", wraps=mailbox._cond.wait) as waits:
            worker.start()
            try:
                self.assertFalse(returned.wait(.05))
                self.assertLessEqual(waits.call_count, 1)
            finally:
                mailbox.Close()
                worker.join(1)
        self.assertTrue(returned.is_set())
        writer = ProtocolWriter(SID, RecordingStream())
        try:
            with self.assertRaisesRegex(ValueError, "Replay source"):
                SessionController(FakeManager(), writer, mode="replay", source=ControlledSource())
        finally:
            writer.Close()

class AsyncWriterTests(unittest.TestCase):
    def TestStartupDiagnosticsWaitForReadyAndRemainBounded(self):
        stream = RecordingStream()
        writer = ProtocolWriter(SID, stream, async_writer=True, max_disposable=2,
                                defer_diagnostics_until_ready=True)
        try:
            for index in range(10):
                writer.Write("diagnostic", {"level": "WARNING", "info": str(index)})
            self.assertFalse(writer.Flush(.01))
            self.assertEqual(stream.messages, [])
            self.assertEqual(writer.dropped_diagnostics, 8)
            writer.Write("lifecycle", {"event": "ready"})
            self.assertTrue(writer.Flush())
            self.assertEqual([item["seq"] for item in stream.messages], [1, 2, 3])
            self.assertEqual(stream.messages[0]["payload"]["event"], "ready")
            self.assertEqual([item["payload"]["info"] for item in stream.messages[1:]], ["8", "9"])
        finally:
            self.assertTrue(writer.Close())

    def TestStartupFatalOrCloseDoesNotWaitForReady(self):
        for fatal in (False, True):
            with self.subTest(fatal=fatal):
                stream = RecordingStream()
                writer = ProtocolWriter(SID, stream, async_writer=True, defer_diagnostics_until_ready=True)
                writer.Write("diagnostic", {"info": "initializing"})
                if fatal:
                    writer.Write("lifecycle", {"event": "error", "fatal": True},
                                 error={"code": "INTERNAL_ERROR", "message": "database unavailable"})
                self.assertTrue(writer.Close(timeout=1))
                self.assertFalse(writer.thread.is_alive())
                self.assertEqual(len(stream.messages), int(fatal))
                if fatal:
                    self.assertEqual(stream.messages[0]["seq"], 1)
                    self.assertEqual(stream.messages[0]["payload"]["event"], "error")

    def TestStartupWriterFailureReleasesDeferredDiagnostics(self):
        stream = GatedStream(broken=True)
        writer = ProtocolWriter(SID, stream, async_writer=True, defer_diagnostics_until_ready=True)
        try:
            writer.Write("diagnostic", {"info": "initializing"})
            writer.Write("lifecycle", {"event": "ready"})
            self.assertTrue(stream.entered.wait(1))
            stream.release.set()
            self.assertFalse(writer.Flush())
            self.assertEqual(writer.state, "FAILED")
        finally:
            stream.release.set()
            self.assertFalse(writer.Close())
            self.assertFalse(writer.thread.is_alive())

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
    def TestLivePipelineDisconnectMatrix(self):
        for reset in (False, True):
            for stop_first in (False, True):
                for in_flight in (False, True):
                    with self.subTest(reset=reset, stop_first=stop_first, in_flight=in_flight):
                        source, stream, manager = ControlledSource(), RecordingStream(), FakeManager()
                        writer = ProtocolWriter(SID, stream, async_writer=True)
                        session = SessionController(manager, writer, source=source)
                        pipeline = CapturePipeline(source, session)
                        entered, released, disconnected = threading.Event(), threading.Event(), threading.Event()
                        errors = []
                        def recognize(frame):
                            entered.set()
                            if not released.wait(2):
                                raise AssertionError("Recognition fixture release timeout")
                        manager.OnFrameArrived = recognize
                        original_disconnect = session._OnClientDisconnected
                        def disconnect():
                            unlocked = session.server.lock.acquire(blocking=False)
                            if not unlocked:
                                errors.append("Disconnect callback held server.lock")
                                return
                            session.server.lock.release()
                            original_disconnect()
                            disconnected.set()
                        session._OnClientDisconnected = disconnect
                        def run():
                            try:
                                pipeline.Run()
                            except Exception as exc:
                                errors.append(exc)
                        session.Start()
                        worker = threading.Thread(target=run)
                        worker.start()
                        try:
                            self.assertTrue(source.started.wait(1))
                            if in_flight:
                                source.on_frame(np.zeros((2, 3, 4), np.uint8))
                                self.assertTrue(entered.wait(1))
                            with socket.create_connection(("127.0.0.1", session.server.port), timeout=1) as conn:
                                self.assertTrue(session.server.listener_closed.wait(1))
                                if stop_first:
                                    conn.sendall((command("stop").Encode() + "\n").encode())
                                    stream.Wait(lambda items: any(m["payload"].get("event") == "stopping"
                                                                 for m in items))
                                if reset:
                                    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH", 1, 0))
                            self.assertTrue(disconnected.wait(1))
                            self.assertTrue(session.stop_event.is_set())
                            self.assertTrue(pipeline.mailbox.closed)
                            if in_flight:
                                self.assertFalse(session.stopped.is_set())
                            released.set()
                            worker.join(1.5)
                            self.assertFalse(worker.is_alive())
                            self.assertFalse(pipeline.thread.is_alive())
                            self.assertTrue(session.stopped.is_set())
                            self.assertTrue(writer.Flush())
                            lifecycle = [m["payload"] for m in stream.messages
                                         if m["payload"].get("event") in {"stopping", "stopped"}]
                            self.assertEqual([(m["event"], m["reason"]) for m in lifecycle],
                                             [("stopping", "command" if stop_first else "closed"),
                                              ("stopped", "command" if stop_first else "source_closed")])
                            self.assertEqual(session.last_frame, int(in_flight))
                            self.assertEqual(source.closed_thread, "capture")
                            self.assertEqual(errors, [])
                        finally:
                            released.set()
                            session.Close()
                            worker.join(2)
                            self.assertTrue(writer.Close())
                        self.assertFalse(session.server.thread.is_alive())
                        self.assertIsNone(session.server.conn)

    def TestMailboxTransfersRecognitionAndPreservesPauseStepGeometry(self):
        source = ControlledSource()
        writer = ProtocolWriter(SID, RecordingStream(), async_writer=True)
        manager = FakeManager()
        session = SessionController(manager, writer, source=source)
        entered, release, returned = threading.Event(), threading.Event(), threading.Event()
        second_done = threading.Event()
        original = np.full((2, 3, 4), 7, np.uint8)
        samples, threads, errors = [], [], []
        def recognize(frame):
            threads.append(threading.current_thread().name)
            if not samples:
                self.assertIsNot(frame, original)
                entered.set()
                self.assertTrue(release.wait(2))
                self.assertTrue(returned.is_set())
            samples.append(int(frame[0, 0, 0]))
            if len(samples) == 2:
                second_done.set()
        manager.OnFrameArrived = recognize
        def start(hwnd, on_frame, on_resize):
            on_frame(original)
            returned.set()
            self.assertTrue(entered.wait(1))
            original[:] = 99
            self.assertTrue(release.wait(2))
            on_frame(np.full((4, 5, 4), 9, np.uint8))
            self.assertTrue(second_done.wait(2))
            source.stop.wait(2)
        source.Start = start
        pipeline = CapturePipeline(source, session)
        def run():
            try:
                pipeline.Run()
            except Exception as exc:
                errors.append(exc)
        worker = threading.Thread(target=run)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            session.Handle(command("pause"))
            session.Handle(command("step", count=1))
            release.set()
            self.assertTrue(second_done.wait(1))
        finally:
            release.set()
            session.Stop("command")
            worker.join(2)
            session.Close()
            writer.Close()
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(samples, [7, 9])
        self.assertEqual(threads, ["logic", "logic"])
        self.assertEqual(session.last_frame, 2)
        self.assertEqual(session._applied_size, (5, 4))

    @staticmethod
    def _MakeNativeFrame(width=4, height=3, value=1):
        class NativeSlot:
            def __init__(self, slot_width, slot_height):
                self.buffer = np.zeros((slot_height, slot_width, 4), np.uint8)
                self.ptr = self.buffer.ctypes.data
                self.row_pitch = slot_width * 4
                self.released = False
            def release(self):
                self.released = True
        class NativeFrame:
            def __init__(self):
                self.width, self.height, self.closed = width, height, False
            def create_staging_slot(self, slot_width, slot_height):
                return NativeSlot(slot_width, slot_height)
            def copy_to_slot(self, slot, left, top, right, bottom):
                slot.buffer[:] = value
                return slot.ptr, slot.row_pitch
            def close(self):
                self.closed = True
        return NativeFrame()

    def TestWgcPacesPublishedAndRejectedFrames(self):
        source = WindowsCapture(False)
        waits = []
        closed_at_wait = []
        writer = ProtocolWriter(SID, RecordingStream())
        manager = FakeManager()
        session = SessionController(manager, writer)
        session.Handle(command("pause"))
        source.on_frame = lambda frame: session.OnPacketArrived(FramePacket(frame, frame.shape[1], frame.shape[0], 1))
        rects = iter([((0, 0, 0, 0), (0, 0)), ((0, 0, 4, 3), (0, 0))])
        source.GetClientRect = lambda: next(rects)
        control = SimpleNamespace(stop=lambda: None)
        current = []
        def record_wait(timeout):
            closed_at_wait.append(current[-1].closed)
            waits.append(timeout)
        try:
            with patch.object(source._stop, "wait", side_effect=record_wait):
                for index in range(2):
                    frame = self._MakeNativeFrame(4, 3, value=1)
                    current.append(frame)
                    source.on_frame_arrived(frame, control)
                    self.assertTrue(frame.closed)
                    self.assertEqual(len(waits), index)
            self.assertEqual(len(waits), 1)
            self.assertEqual(closed_at_wait, [True])
            self.assertGreater(waits[0], 0)
            self.assertLessEqual(waits[0], source.frame_interval)
            self.assertEqual(manager.frames, [])
            self.assertEqual(session.last_frame, 0)
        finally:
            source.Close()
            session.Close()
            writer.Close()

    def TestStuckRecognitionIsNotTreatedAsIdleNativeCapture(self):
        source = ControlledSource()
        source.external_stop_supported = False
        writer = ProtocolWriter(SID, RecordingStream(), async_writer=True)
        manager = FakeManager()
        session = SessionController(manager, writer, source=source)
        entered, release = threading.Event(), threading.Event()
        def recognize(frame):
            entered.set()
            release.wait(3)
        manager.OnFrameArrived = recognize
        source.Start = lambda hwnd, on_frame, on_resize: (on_frame(np.zeros((2, 3, 4), np.uint8)), release.wait(3))
        pipeline = CapturePipeline(source, session)
        errors = []
        def run():
            try:
                pipeline.Run()
            except Exception as exc:
                errors.append(exc)
        runner = threading.Thread(target=run)
        runner.start()
        try:
            self.assertTrue(entered.wait(1))
            session.Stop("command")
            runner.join(1.5)
            self.assertTrue(runner.is_alive())
            self.assertEqual(errors, [])
            self.assertTrue(session.frame_active)
            self.assertFalse(session.stopped.is_set())
            self.assertIsNone(source.closed_thread)
        finally:
            release.set()
            runner.join(2)
            pipeline.thread.join(2)
            session.Close()
            writer.Close()

    def TestWgcDirectSlotViewAndCallbackFailurePropagation(self):
        with patch.object(pacer_module.winmm, "timeBeginPeriod") as begin:
            source = WindowsCapture(False)
            begin.assert_not_called()
        samples = []
        closed_before_callback = []
        frame = self._MakeNativeFrame(4, 3, value=1)
        def consume(buffer):
            closed_before_callback.append(frame.closed)
            self.assertFalse(buffer.flags.writeable)
            samples.append(int(buffer[0, 0, 0]))
        source.on_frame = consume
        source.GetClientRect = lambda: ((0, 0, 4, 3), (0, 0))
        stopped = threading.Event()
        control = SimpleNamespace(stop=stopped.set, is_finished=stopped.is_set)
        source.on_frame_arrived(frame, control)
        self.assertEqual(samples, [1])
        self.assertEqual(closed_before_callback, [True])
        source.on_frame = lambda buf: (_ for _ in ()).throw(ValueError("Callback failed"))
        source.on_frame_arrived(self._MakeNativeFrame(4, 3, value=2), control)
        self.assertTrue(stopped.is_set())
        self.assertIsInstance(source._callback_error, ValueError)
        source.capture = SimpleNamespace(start=lambda: None, stop=lambda: None)
        with self.assertRaisesRegex(ValueError, "Callback failed"):
            source.MainLoop()
        source.Close()

    def TestWgcUsesHwndStartRecoversCropAndStopsGracefullyWhenIdle(self):
        self.assertTrue(WindowsCapture.external_stop_supported)
        source = WindowsCapture(False)
        with patch("watcher.capture.windows_capture.windows_capture.WindowsCapture") as capture_factory:
            source.OnStart(123)
            capture_factory.assert_called_once_with(cursor_capture=False, draw_border=None,
                                                    hwnd=123, direct_slot=True)
            self.assertEqual(capture_factory.return_value.event.call_count, 2)
            source.Close()

        # Transient zero client rect must reset window_size so the next frame recovers.
        source = WindowsCapture(False)
        frames = []
        source.on_frame = lambda buffer: frames.append(buffer.shape)
        rects = iter([((0, 0, 0, 0), (0, 0)), ((0, 0, 4, 3), (0, 0))])
        source.GetClientRect = lambda: next(rects)
        control = SimpleNamespace(stop=lambda: None)
        first = self._MakeNativeFrame(4, 3, value=1)
        source.on_frame_arrived(first, control)
        self.assertTrue(first.closed)
        self.assertEqual(frames, [])
        self.assertEqual(source.window_size, (0, 0))
        second = self._MakeNativeFrame(4, 3, value=1)
        source.on_frame_arrived(second, control)
        self.assertTrue(second.closed)
        self.assertEqual(frames, [(3, 4, 4)])
        source.Close()

        # Blocking start() stops cleanly when a frame arrives after RequestStop().
        source = WindowsCapture(False)
        stop_called = threading.Event()
        entered = threading.Event()
        def fake_start():
            entered.set()
            source._stop.wait(1)
            source.on_frame_arrived(self._MakeNativeFrame(4, 3, value=1), SimpleNamespace(stop=stop_called.set))
        source.capture = SimpleNamespace(start=fake_start, stop=lambda: None)
        worker = threading.Thread(target=source.MainLoop)
        worker.start()
        self.assertTrue(entered.wait(1))
        source.RequestStop()
        worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertTrue(stop_called.is_set())
        source.Close()

        # External stop wakes idle 0-FPS capture without abandoning its worker.
        source = WindowsCapture(False)
        release = threading.Event()
        entered = threading.Event()
        source.OnStart = lambda hwnd: None
        def idle_start():
            entered.set()
            release.wait(2)
        source.capture = SimpleNamespace(start=idle_start, stop=release.set)
        writer = ProtocolWriter(SID, RecordingStream(), async_writer=True)
        session = SessionController(FakeManager(), writer, source=source)
        pipeline = CapturePipeline(source, session)
        errors = []
        def run_pipeline():
            try:
                pipeline.Run()
            except Exception as exc:
                errors.append(exc)
        runner = threading.Thread(target=run_pipeline)
        runner.start()
        self.assertTrue(entered.wait(1))
        session.Stop("command")
        runner.join(1.5)
        self.assertFalse(runner.is_alive())
        self.assertTrue(release.is_set())
        self.assertFalse(pipeline.thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(session.stop_reason, "command")
        self.assertFalse(session._fatal_reported)
        session.Close()
        self.assertTrue(writer.Close())

        source = WindowsCapture(False)
        with patch.object(source, "capture") as capture:
            capture.stop.side_effect = RuntimeError("Stub stop unavailable")
            source.RequestStop()
            capture.stop.assert_called_once()
            source.MainLoop()
            capture.start.assert_not_called()
        source.Close()

        # Real wheel regression: invalid hwnd must fail immediately rather than capturing the monitor.
        real_source = WindowsCapture(False)
        with self.assertRaises(Exception):
            real_source.Start(hwnd=999999999, on_frame=lambda buf: None)

    @unittest.skipUnless(os.environ.get("LUMITRACKER_TEST_WGC") == "1", "Requires interactive WGC desktop")
    def TestRealWheelReleasesGilAndStopsExternally(self):
        for direct in (False, True):
            with self.subTest(direct_slot=direct):
                child = subprocess.run([sys.executable, "-E", "-B", "-c", WGC_SCRIPT, str(int(direct))],
                                       capture_output=True, text=True, timeout=10, cwd=REPO)
                self.assertEqual(child.returncode, 0, child.stderr)
                result = json.loads(child.stdout)
                self.assertEqual(result["errors"], [])
                self.assertGreater(result["gil_share"], .5)
                self.assertGreater(result["samples"], 0)
                self.assertFalse(result["alive"])
                self.assertLess(result["stop_seconds"], 1)
                self.assertEqual(result["expired"], direct)
                self.assertTrue(result["already_running"])

    def TestPacerBalancedInterruptibleAndBitBltMinimizedOwnership(self):
        with patch.object(pacer_module.winmm, "timeBeginPeriod", return_value=0) as begin, \
                patch.object(pacer_module.winmm, "timeEndPeriod", return_value=0) as end:
            event = threading.Event()
            event.set()
            pacer = FramePacer(1)
            start = time.monotonic()
            pacer.WaitUntil(time.perf_counter() + 1, event)
            self.assertLess(time.monotonic() - start, .1)
            pacer.Close()
            pacer.Close()
            pacer.__del__()
            self.assertEqual((begin.call_count, end.call_count), (1, 1))
        with patch.object(pacer_module.winmm, "timeBeginPeriod", return_value=0) as begin, \
                patch.object(pacer_module.winmm, "timeEndPeriod", return_value=0) as end:
            source = BitBlt()
            frames, polls, closed = [], [], []
            now = [100.0]
            frame = np.zeros((2, 3, 4), np.uint8)
            statuses = iter([(None, BitBlt.MINIMIZED), (frame, BitBlt.SUCCESS), (None, BitBlt.MINIMIZED), (None, BitBlt.FAILED)])
            def capture():
                polls.append(threading.current_thread().name)
                now[0] += .001
                return next(statuses)
            source.CaptureWindow = capture
            def on_start(hwnd):
                source._owner = threading.current_thread()
            source.OnStart = on_start
            source.OnClosed = lambda: closed.append(threading.current_thread().name)
            def paced(timeout):
                now[0] += timeout + .0001
                return False
            with patch.object(source._stop, "wait", side_effect=paced) as wait, \
                    patch("watcher.capture.base.time.perf_counter", side_effect=lambda: now[0]):
                worker = threading.Thread(target=source.Start, args=(0, frames.append, None), name="capture")
                worker.start()
                worker.join(1)
            self.assertEqual(len(frames), 1)
            self.assertEqual(polls, ["capture"] * 4)
            self.assertEqual(closed, ["capture"])
            self.assertEqual(wait.call_count, 3)
            self.assertEqual((begin.call_count, end.call_count), (0, 0))
            self.assertTrue(all(0 < call.args[0] <= source.frame_interval for call in wait.call_args_list))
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

    def TestBitBltPipelineHasOneBalancedLease(self):
        source = BitBlt()
        source.OnStart = lambda hwnd: setattr(source, "_owner", threading.current_thread())
        def capture():
            source._mailbox.PublishFrame(np.zeros((2, 3, 4), np.uint8))
            return None, BitBlt.SUCCESS
        source.CaptureWindow = capture
        writer = ProtocolWriter(SID, RecordingStream(), async_writer=True)
        manager = FakeManager()
        session = SessionController(manager, writer, source=source)
        manager.OnFrameArrived = lambda frame: session.Stop("command")
        with patch.object(pacer_module.winmm, "timeBeginPeriod", return_value=0) as begin, \
                patch.object(pacer_module.winmm, "timeEndPeriod", return_value=0) as end:
            pipeline = CapturePipeline(source, session)
            pipeline.Run()
            self.assertEqual((begin.call_count, end.call_count), (1, 1))
        self.assertEqual(session.last_frame, 1)
        self.assertTrue(writer.Close())

    def TestPipelinePausedStopSourceFailureAndTimedOutOwner(self):
        for outcome in ("command", "source_closed", "capture_error", "timeout"):
            source = ControlledSource()
            writer = ProtocolWriter(SID, RecordingStream(), async_writer=True)
            manager = FakeManager()
            session = SessionController(manager, writer, source=source)
            ctx = RuntimeContext(db=fake_database())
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
            with patch.object(pacer_module.winmm, "timeBeginPeriod", return_value=0) as begin, \
                    patch.object(pacer_module.winmm, "timeEndPeriod", return_value=0) as end:
                pipeline = CapturePipeline(source, session)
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
                worker.join(1.5)
                self.assertFalse(worker.is_alive())
                self.assertEqual((begin.call_count, end.call_count), (1, 1))
            if outcome == "timeout":
                self.assertIsNone(source.closed_thread)
                self.assertIsInstance(errors[0], TimeoutError)
                self.assertEqual(session.stop_reason, "capture_error")
            else:
                self.assertEqual(source.closed_thread, "capture")
                self.assertEqual(session.stop_reason, outcome)
            release.set()
            pipeline.thread.join(1)
            session.Close()
            self.assertTrue(writer.Close())
            self.assertTrue(session.stopped.is_set())

    def TestMainLoopUsesTimedEventsWithoutPacingOrIdleDetectorTicks(self):
        from datetime import datetime
        for rate, recognition_time in ((24, 0), (144, 0), (144, .035), (.5, 0)):
            current = [0.0]
            clock = SimpleNamespace(PerfCounter=lambda: current[0], Now=lambda: datetime(2020, 1, 1))
            payloads = []
            ctx = RuntimeContext(cfg=config.LoadConfig(overrides={"LOG_INTERVAL":1}), clock=clock,
                                 event_sink=lambda level, data: payloads.append(data), db=fake_database())
            manager = FrameManager(ctx=ctx)
            state = SimpleNamespace(GetState=lambda: 0)
            manager.state = state
            writer = ProtocolWriter(SID, RecordingStream())
            session = SessionController(manager, writer)
            pipeline = CapturePipeline(ControlledSource(), session)
            pixels = np.zeros((360, 640, 4), np.uint8)
            deliveries, completions = [], []
            next_delivery = [0.0]
            interval = 1 / min(rate, pipeline.frame_limit)
            def pop(previous_slot=None, timeout=None):
                if previous_slot is not None:
                    complete(previous_slot)
                if current[0] >= 12.0:
                    pipeline.mailbox.Close()
                    return None
                if current[0] + timeout < next_delivery[0]:
                    current[0] += timeout
                    return None
                current[0] = max(current[0], next_delivery[0])
                deliveries.append(current[0])
                next_delivery[0] = current[0] + interval
                return FramePacket(pixels, 640, 360, len(deliveries))
            def complete(packet):
                self.assertIs(packet.frame, pixels)
                completions.append(packet.generation)
            recognize = session.OnPacketArrived
            def process(packet, **kwargs):
                result = recognize(packet, **kwargs)
                current[0] += recognition_time
                return result
            with patch.object(FramePacer, "WaitUntil", side_effect=AssertionError("Logic must not pace")), \
                    patch("watcher.main.time.perf_counter", clock.PerfCounter), \
                    patch.object(pipeline.mailbox, "CompleteAndPop", side_effect=pop), \
                    patch.object(pipeline.mailbox, "Complete", side_effect=complete), \
                    patch.object(session, "OnPacketArrived", side_effect=process):
                pipeline.MainLoop()
            fps = [float(data["fps"]) for data in payloads if data.get("type") == "LogFps"]
            self.assertGreater(len(fps), 10)
            expected = min(rate, 60, 1 / recognition_time if recognition_time else float("inf"))
            self.assertAlmostEqual(len(deliveries) / current[0], expected, delta=max(.1, expected * .05))
            if rate < 1:
                self.assertIn(0.0, fps)
                self.assertTrue(any(value > 0 for value in fps))
            self.assertTrue(all(b - a >= 1 / 60 - 1e-9 for a, b in zip(deliveries, deliveries[1:])))
            self.assertEqual(completions, list(range(1, len(deliveries) + 1)))
            self.assertEqual(session.last_frame, len(deliveries))
            pipeline.Close()
            writer.Close()

    def TestIdleCaptureHandlesCommandsAndReportsZeroFps(self):
        source = ControlledSource()
        stream = RecordingStream()
        writer = ProtocolWriter(SID, stream, async_writer=True)
        manager = FrameManager(ctx=RuntimeContext(cfg=config.LoadConfig(overrides={"LOG_INTERVAL": .1}),
                               event_sink=writer, db=fake_database()))
        session = SessionController(manager, writer, source=source)
        pipeline = CapturePipeline(source, session)
        session.Start()
        errors = []
        def run():
            try:
                pipeline.Run()
            except Exception as exc:
                errors.append(exc)
        worker = threading.Thread(target=run)
        worker.start()
        try:
            self.assertTrue(source.started.wait(1))
            stream.Wait(lambda messages: any(m["kind"] == "telemetry" for m in messages))
            with socket.create_connection(("127.0.0.1", session.server.port), timeout=1) as conn:
                for name in ("status", "pause", "resume", "stop"):
                    conn.sendall((command(name).Encode() + "\n").encode("utf-8"))
                    stream.Wait(lambda messages: any(m["kind"] == "ack" and m["request_id"] == name
                                and m["payload"]["stage"] in {"applied", "completed"} for m in messages))
            worker.join(1.5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(session.last_frame, 0)
            self.assertTrue(all(m["payload"]["fps"] == "0.0" for m in stream.messages if m["kind"] == "telemetry"))
        finally:
            session.Close()
            worker.join(2)
            self.assertTrue(writer.Close())

    def TestProducerWaitIsInterruptibleOnLowFps(self):
        source = BitBlt()
        ctx = RuntimeContext(cfg=config.LoadConfig(overrides={"frame_limit": 1}), db=fake_database())
        source.frame_interval = 1.0
        source.OnStart = lambda hwnd: setattr(source, "_owner", threading.current_thread())
        source.CaptureWindow = lambda: (None, BitBlt.MINIMIZED)
        writer = ProtocolWriter(SID, RecordingStream(), async_writer=True)
        manager = FrameManager(ctx=ctx)
        session = SessionController(manager, writer, source=source)
        pipeline = CapturePipeline(source, session)
        entered = threading.Event()
        original_wait = pipeline.pacer.WaitUntil
        def wait(deadline, stop_event):
            entered.set()
            original_wait(deadline, stop_event)
        with patch.object(pipeline.pacer, "WaitUntil", side_effect=wait):
            worker = threading.Thread(target=pipeline.Run)
            worker.start()
            try:
                self.assertTrue(entered.wait(1))
                started = time.monotonic()
                session.Stop("command")
                worker.join(.5)
                self.assertFalse(worker.is_alive())
                self.assertLess(time.monotonic() - started, .5)
            finally:
                session.Stop("closed")
                worker.join(2)
                writer.Close()


class EntrypointTests(unittest.TestCase):
    def TestHeadlessStandaloneZeroClients(self):
        with workspace() as root:
            script = root / "headless.py"
            script.write_text(LIVE_SCRIPT, encoding="utf-8")
            child = subprocess.Popen([sys.executable, "-E", "-B", str(script), str(REPO), "headless"],
                                     cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                stdout, stderr = child.communicate(timeout=5)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.communicate(timeout=2)
            self.assertEqual(child.returncode, 0, stderr.decode("utf-8", errors="replace"))
            self.assertEqual(stdout, b"")
            messages = [json.loads(line) for line in stderr.splitlines()]
            self.assertEqual([m["seq"] for m in messages], list(range(1, len(messages) + 1)))
            self.assertEqual(messages[0]["payload"]["event"], "ready")
            self.assertFalse(any(m["kind"] == "ack" or "error" in m for m in messages))
            self.assertEqual(len([m for m in messages if m["kind"] == "event"]), 3)
            self.assertTrue(any(m["payload"].get("info") == "Headless source started" for m in messages))
            self.assertEqual(messages[-1]["payload"],
                             {"event": "stopped", "reason": "source_closed", "last_frame": 3})

    def TestRecoverableDpiAndConfigWarningsFollowReady(self):
        from watcher.protocol.schema import InitConfig
        with workspace() as root:
            user = root / "user.json"
            user.write_text('{"DEBUG":true,"frame_limit":-1}', encoding="utf-8")
            params = InitConfig(1, "YuanShen", "BitBlt", session_id=SID, user_config_path=str(user))
            database = fake_database()
            database.Load = lambda: None
            database.Close = lambda: None
            context_type = RuntimeContext
            def context(**kwargs):
                return context_type(db=database, **kwargs)
            def fail_dpi(value):
                raise OSError("DPI setup failed")
            stream = RecordingStream()
            writer = ProtocolWriter(SID, stream, async_writer=True, defer_diagnostics_until_ready=True)
            source = SyntheticFrameSource(frames=[])
            source.OnStart = lambda hwnd: self.assertTrue(writer.Flush())
            try:
                with patch("watcher.engine.context.RuntimeContext", side_effect=context), \
                        patch("ctypes.windll",
                              SimpleNamespace(shcore=SimpleNamespace(SetProcessDpiAwareness=fail_dpi))):
                    self.assertTrue(BackendRuntime().Run(params, source, writer))
                self.assertTrue(writer.Flush())
                self.assertEqual(stream.messages[0]["payload"]["event"], "ready")
                self.assertEqual(stream.messages[0]["seq"], 1)
                diagnostics = [item["payload"].get("info", "") for item in stream.messages if item["kind"] == "diagnostic"]
                self.assertTrue(any("frame_limit" in text for text in diagnostics))
                self.assertTrue(any("DPI setup failed" in text for text in diagnostics))
            finally:
                self.assertTrue(writer.Close())

    def TestStartupFailureExactlyOnceAndCloseFailureExitCode(self):
        with workspace() as root:
            init = root / "init.json"
            init.write_text(json.dumps(dict(hwnd=0, client_type="YuanShen", capture_type="Synthetic", session_id=SID)), encoding="utf-8")
            stream = RecordingStream()
            writer = ProtocolWriter(SID, stream, async_writer=True, defer_diagnostics_until_ready=True)
            with patch("watcher.main.ProtocolWriter", return_value=writer), \
                    patch("watcher.db.CardDatabase.Load", side_effect=ValueError("Missing database")):
                self.assertEqual(main([str(init)]), 1)
            self.assertEqual(len([message for message in stream.messages if message["payload"].get("event") == "error"]), 1)
            self.assertFalse(any(message["payload"].get("event") == "ready" for message in stream.messages))
            self.assertEqual(stream.messages[0]["seq"], 1)
            writer = ProtocolWriter(SID, RecordingStream(), async_writer=True)
            with patch("watcher.main.ProtocolWriter", return_value=writer), \
                    patch.object(CapturePipeline, "Run", return_value=None), patch.object(writer, "Close", return_value=False):
                self.assertEqual(main([str(init)]), 1)
            writer.Close()

    def TestProtectedDependencyFailuresKeepLoadedSessionForBothEntrypoints(self):
        bootstrap = """
import builtins, importlib.util, runpy, sys
sys.path.insert(0, sys.argv.pop(1))
entry = sys.argv.pop(1)
blocked = sys.argv.pop(1)
original_import = builtins.__import__
def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
    package = (globals or {}).get('__package__')
    resolved = importlib.util.resolve_name('.' * level + name, package) if level and package else name
    if resolved == blocked:
        raise ImportError("Unavailable runtime dependency: " + name)
    return original_import(name, globals, locals, fromlist, level)
builtins.__import__ = guarded_import
runpy.run_module(entry, run_name="__main__")
"""
        with workspace() as root:
            init = root / "init.json"
            init.write_text(json.dumps(dict(hwnd=0, client_type="YuanShen",
                                            capture_type="Synthetic", session_id=SID)), encoding="utf-8")
            for entry in ("watcher.main", "watcher"):
                for blocked in ("watcher.config", "watcher.engine.context", "watcher.engine.frame_manager", "watcher.engine.pacer"):
                    with self.subTest(entry=entry, blocked=blocked):
                        child = subprocess.run([sys.executable, "-E", "-B", "-c", bootstrap,
                                                str(REPO / "src/LumiTracker.Watcher"), entry,
                                                blocked, str(init)], cwd=REPO, capture_output=True, timeout=5)
                        self.assertEqual(child.returncode, 1)
                        self.assertEqual(child.stdout, b"")
                        messages = [json.loads(line) for line in child.stderr.splitlines()]
                        self.assertEqual(len(messages), 1)
                        self.assertEqual(messages[0]["session_id"], SID)
                        self.assertEqual(messages[0]["payload"],
                                         {"event": "error", "fatal": True, "last_frame": 0})
                        self.assertIn("Unavailable runtime dependency", messages[0]["error"]["message"])

    def TestHostSpawnAndWriterMountFailuresEmitOneSynchronousFatal(self):
        from watcher.engine.threading_utils import BackendThreadHost
        from watcher.protocol.schema import InitConfig
        params = InitConfig(0, "YuanShen", "Synthetic", session_id=SID)
        original_start = threading.Thread.start
        for site in ("spawn", "mount"):
            with self.subTest(site=site):
                host = BackendThreadHost()
                stream = io.StringIO()
                def start(thread):
                    if thread.name == "message-in":
                        raise OSError("Native thread unavailable")
                    original_start(thread)
                failure = (patch.object(threading.Thread, "start", start) if site == "spawn" else
                           patch("watcher.engine.threading_utils.BackendThreadSlot.Mount",
                                 side_effect=OSError("Mount unavailable")))
                with patch("watcher.main.BackendThreadHost", return_value=host), \
                        patch("watcher.main.InitConfig.Load", return_value=params), \
                        patch("sys.stderr", stream), failure:
                    self.assertEqual(main(["init.json"]), 1)
                messages = [json.loads(line) for line in stream.getvalue().splitlines()]
                self.assertEqual(len(messages), 1)
                self.assertEqual(messages[0]["session_id"], SID)
                self.assertEqual(messages[0]["payload"],
                                 {"event": "error", "fatal": True, "last_frame": 0})
                for role in BackendThreadHost.DEFAULT_ROLES:
                    slot = host.Get(role)
                    self.assertFalse(slot.mounted)
                    self.assertTrue(slot.thread is None or not slot.thread.is_alive())

    def TestEntrypointFallbackKeepsLoadedSessionAndLastFrame(self):
        from watcher.protocol.schema import InitConfig
        params = InitConfig(0, "YuanShen", "Synthetic", session_id=SID)
        runtime = BackendRuntime()
        runtime.session = SimpleNamespace(last_frame=7, _fatal_reported=False)
        stream = io.StringIO()
        with patch("watcher.main.BackendRuntime", return_value=runtime), \
                patch("watcher.main.InitConfig.Load", return_value=params), \
                patch.object(runtime, "Run", side_effect=ImportError("Runtime unavailable")), \
                patch("sys.stderr", stream):
            self.assertEqual(main(["init.json"]), 1)
        messages = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["session_id"], SID)
        self.assertEqual(messages[0]["payload"], {"event": "error", "fatal": True, "last_frame": 7})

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
        watcher = BackendRuntime()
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

    def TestBackendRuntimeForwardsIntervalAndCleansUnstartedPipeline(self):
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
            watcher = BackendRuntime()
            original_name = threading.current_thread().name
            with patch("watcher.engine.context.RuntimeContext", side_effect=context), \
                    patch("watcher.protocol.session.CommandServer", side_effect=OSError("Port unavailable")):
                with self.assertRaisesRegex(OSError, "Port unavailable"):
                    watcher.Run(params, source, writer)
            self.assertEqual(watcher.session.frame_manager.ctx.cfg.LOG_INTERVAL, 7.5)
            self.assertEqual(watcher.session.frame_manager.fps_interval, .75)
            self.assertTrue(watcher.session.stopped.is_set())
            self.assertEqual(source.closed_thread, "logic")
            self.assertEqual(threading.current_thread().name, original_name)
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


WGC_SCRIPT = r"""
import ctypes, json, sys, threading, time
from windows_capture import WindowsCapture

direct = sys.argv[1] == "1"
capture = WindowsCapture(cursor_capture=False, monitor_index=1, direct_slot=direct)
first_frame = threading.Event()
done = threading.Event()
counter = [0]
errors = []
slots, retained, samples = [], [], []

@capture.event
def on_frame_arrived(frame, control):
    if direct:
        if not slots:
            slots.append(frame.create_staging_slot(frame.width, frame.height))
            retained.append(frame)
        ptr, row_pitch = frame.copy_to_slot(slots[0], 0, 0, frame.width, frame.height)
        assert ptr and row_pitch >= frame.width * 4
        frame.close()
        samples.append(ctypes.c_uint8.from_address(ptr).value)
    else:
        assert frame.frame_buffer.shape == (frame.height, frame.width, 4)
        samples.append(int(frame.frame_buffer[0, 0, 0]))
    first_frame.set()

@capture.event
def on_closed():
    pass

def spin():
    while not done.is_set():
        counter[0] += 1

def run():
    try:
        capture.start()
    except Exception as exc:
        errors.append(str(exc))
    finally:
        for slot in slots:
            try:
                slot.release()
            except Exception as exc:
                errors.append(str(exc))

def sample():
    before = counter[0]
    start = time.perf_counter()
    time.sleep(.25)
    return (counter[0] - before) / (time.perf_counter() - start)

spinner = threading.Thread(target=spin, daemon=True)
worker = threading.Thread(target=run, daemon=True)
spinner.start()
already_running = False
try:
    baseline = sample()
    worker.start()
    assert first_frame.wait(3), errors
    assert worker.is_alive(), errors
    try:
        capture.start()
    except Exception:
        already_running = True
    gil_share = sample() / baseline
finally:
    stop_start = time.perf_counter()
    capture.stop()
    worker.join(1)
    stop_seconds = time.perf_counter() - stop_start
    done.set()
    spinner.join(1)
expired = False
if direct and not worker.is_alive():
    try:
        retained[0].create_staging_slot(1, 1)
    except RuntimeError as exc:
        expired = str(exc) == "Native frame expired"
print(json.dumps(dict(gil_share=gil_share, stop_seconds=stop_seconds,
                     alive=worker.is_alive(), errors=errors,
                     samples=len(samples), expired=expired,
                     already_running=already_running)))
"""


LIVE_SCRIPT = r"""
import pathlib, sys, threading, time
sys.path.insert(0, str(pathlib.Path(sys.argv[1]) / 'src/LumiTracker.Watcher'))
import numpy as np
from watcher.config import LoadConfig
from watcher.engine.context import RuntimeContext
from watcher.main import CapturePipeline
from watcher.engine.mailbox import FrameMailbox
from watcher.protocol.session import SessionController
from watcher.protocol.mailer import ProtocolWriter
headless = len(sys.argv) > 2 and sys.argv[2] == 'headless'
consumed = threading.Event()
class Source:
    def __init__(self):
        self.stop = threading.Event()
    def Start(self, hwnd=0, on_frame=None, on_resize=None):
        frame = np.zeros((2, 3, 4), np.uint8)
        if headless:
            writer.Write('diagnostic', {'info':'Headless source started'})
            for _ in range(3):
                consumed.clear()
                on_frame(frame)
                if not consumed.wait(2):
                    raise TimeoutError('Headless recognition timeout')
            return
        while not self.stop.wait(.002):
            on_frame(frame)
    def RequestStop(self):
        self.stop.set()
    def Close(self):
        self.RequestStop()
from watcher.engine.frame_manager import FrameManager
class Manager:
    ResetLiveWallTiming = FrameManager.ResetLiveWallTiming
    SetLiveFpsHooks = FrameManager.SetLiveFpsHooks
    EmitFpsIfDue = FrameManager.EmitFpsIfDue
    def __init__(self):
        self.ctx = ctx
        self.prev_log_time = ctx.clock.PerfCounter()
        self.fps_interval = 1.0
        self.frame_count = 0
    need_capture = False
    def Resize(self, width, height):
        pass
    def OnFrameArrived(self, frame):
        writer.Write('event', {'type':'Round', 'round':1})
        consumed.set()
writer = ProtocolWriter('11111111-2222-4333-8444-555555555555', async_writer=True)
ctx = RuntimeContext(cfg=LoadConfig())
source = Source()
session = SessionController(Manager(), writer, source=source)
session.state = 'running' if headless else 'paused'
pipeline = CapturePipeline(source, session)
session.Start()
if headless:
    def unexpected_disconnect():
        raise AssertionError('Headless session received a disconnect callback')
    session.server.on_disconnect = unexpected_disconnect
try:
    pipeline.Run()
finally:
    session.Close()
    if headless:
        assert not session.server.thread.is_alive()
        assert session.server.conn is None
        assert not pipeline.thread.is_alive()
    sys.exit(0 if writer.Close(max(0, session.shutdown_deadline - time.monotonic())) else 1)
"""


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
