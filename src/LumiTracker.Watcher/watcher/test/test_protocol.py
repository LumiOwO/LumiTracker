"""Frozen shared wire vectors and synthetic session/transport integration."""

import ctypes
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(REPO / "src/LumiTracker.Watcher"), str(Path(__file__).resolve().parent)]
os.chdir(REPO)

from watcher.protocol.schema import Envelope, InitConfig, ProtocolError, SequenceTracker, MAX_FRAME_BYTES, json_text, parse_json
from watcher.engine import threading_utils as threading_utils
from watcher.protocol.command_server import CommandServer
from watcher.protocol.framing import FramedNdjsonReader
from watcher.protocol.mailer import ProtocolWriter
from watcher.protocol.session import SessionController

VECTORS = json.loads((REPO / "tests/fixtures/protocol_vectors.json").read_text(encoding="utf-8"))
SID = VECTORS["session_id"]


class RecordingStream(io.StringIO):
    def __init__(self):
        super().__init__()
        self.condition = threading.Condition()
        self.messages = []

    def write(self, value):
        with self.condition:
            self.messages.append(json.loads(value))
            self.condition.notify_all()
        return len(value)

    def Wait(self, predicate, timeout=1.0):
        with self.condition:
            if not self.condition.wait_for(lambda: predicate(self.messages), timeout):
                raise AssertionError("Timed out waiting for protocol message")
            return list(self.messages)


def command(name, request_id=None, **args):
    return Envelope(SID, "command", 1, {"name": name, "args": args}, request_id=request_id or name)


class FakeManager:
    def __init__(self):
        self.need_capture = False
        self.frames = []
        self.operations = []

    def Resize(self, width, height):
        self.operations.append(("resize", width, height))

    def OnFrameArrived(self, frame):
        self.frames.append(frame)
        self.operations.append(("frame", frame))


class ProtocolTests(unittest.TestCase):
    async_writer = False

    def SessionWriter(self, stream):
        stream.writer = ProtocolWriter(SID, stream, async_writer=self.async_writer)
        self.addCleanup(stream.writer.Close)
        return stream.writer

    def Messages(self, stream):
        self.assertTrue(stream.writer.Flush())
        return stream.messages

    def TestAllSharedValidEnvelopes(self):
        for vector in VECTORS["valid_envelopes"]:
            with self.subTest(vector=vector["name"]):
                envelope = Envelope.Decode(vector["line"], SID)
                self.assertEqual(envelope.kind, vector["expected_kind"])
                self.assertEqual(json.loads(envelope.Encode()), json.loads(vector["line"]))
                for key in ("seq", "request_id"):
                    if "expected_" + key in vector:
                        self.assertEqual(getattr(envelope, key), vector["expected_" + key])
                if "expected_command" in vector:
                    self.assertEqual(envelope.payload["name"], vector["expected_command"])
                if "expected_event" in vector:
                    self.assertEqual(envelope.payload["type"], vector["expected_event"])

    def TestAllSharedChunkVectors(self):
        for vector in VECTORS["chunk_framing_vectors"]:
            chunks = [bytes.fromhex(chunk) for chunk in vector["chunks_hex"]]
            for one_byte in (False, True):
                errors, lines = [], []
                reader = FramedNdjsonReader(lambda error: errors.append(error.code))
                source = [bytes([byte]) for chunk in chunks for byte in chunk] if one_byte else chunks
                for chunk in source:
                    lines.extend(reader.Feed(chunk))
                    self.assertLessEqual(reader.byte_count, MAX_FRAME_BYTES)
                reader.Finish()
                with self.subTest(vector=vector["name"], one_byte=one_byte):
                    self.assertEqual(lines, vector.get("expected_frames", vector.get("expected_raw_lines")))
                    self.assertEqual(errors, vector.get("expected_errors", []))
                    if "expected_valid_json_count" in vector:
                        valid, failures = 0, 0
                        for line in lines:
                            try:
                                parse_json(line)
                                valid += 1
                            except ProtocolError:
                                failures += 1
                        self.assertEqual(valid, vector["expected_valid_json_count"])
                        self.assertEqual(failures, vector["expected_error_count"])

    def TestSharedOversizeAndExactByteBound(self):
        vector = VECTORS["oversized_frame_vector"]
        errors = []
        reader = FramedNdjsonReader(lambda error: errors.append(error.code))
        size = vector["oversize_payload_bytes"]
        self.assertEqual(reader.Feed(b"x" * size), [])
        self.assertTrue(reader.discarding)
        self.assertEqual(reader.parts, [])
        self.assertLessEqual(reader.byte_count, vector["max_frame_bytes"])
        self.assertEqual(reader.Feed(("\n" + vector["trailing_valid_line"] + "\n").encode()), [vector["trailing_valid_line"]])
        self.assertEqual(errors, [vector["expected_error"]])
        line = "x" * MAX_FRAME_BYTES
        self.assertEqual(reader.Feed(line.encode() + b"\n"), [line])
        self.assertEqual(reader.Feed(line.encode() + b"\r\n{}\n"), ["{}"])
        self.assertEqual(errors, ["FRAME_TOO_LARGE"] * 2)
        reader.Feed(b"\xe7")
        reader.Finish()
        self.assertEqual(errors[-1], "INVALID_UTF8")
        reader.Feed(b"{}")
        reader.Finish()
        self.assertEqual(errors[-1], "INVALID_FRAME")

    def TestSharedSessionAndSequenceVectors(self):
        vectors = VECTORS["sequence_and_session_vectors"]
        tracker = SequenceTracker(SID)
        for key, code in (("stale_session_line", "STALE_SESSION"), ("unsupported_version_line", "UNSUPPORTED_VERSION")):
            with self.assertRaises(ProtocolError) as error:
                Envelope.Decode(vectors[key], SID)
            self.assertEqual(error.exception.code, code)
        with self.assertRaises(ProtocolError):
            tracker.Accept(Envelope.Decode(vectors["stale_session_line"]))
        self.assertEqual((tracker.expected_seq, tracker.stale_session_count), (1, 1))
        first, later = [Envelope.Decode(line) for line in vectors["seq_gap_lines"]]
        tracker.Accept(first)
        self.assertEqual(tracker.expected_seq, vectors["expected_gap"]["expected_seq"])
        with self.assertRaises(ProtocolError) as error:
            tracker.Accept(later)
        self.assertEqual(error.exception.code, "SEQ_GAP")
        self.assertEqual(later.seq, vectors["expected_gap"]["actual_seq"])
        self.assertEqual(tracker.expected_seq, later.seq + 1)
        with self.assertRaises(ProtocolError):
            tracker.Accept(first)
        self.assertEqual(tracker.expected_seq, later.seq + 1)

    def TestSharedObVectors(self):
        vector = VECTORS["ob_handshake_vectors"]
        guid = b"".join(chunk.encode("utf-8") for chunk in vector["guid_chunks_utf8"])
        self.assertEqual(len(guid), 36)
        self.assertEqual(guid.decode(), vector["client_guid"])
        self.assertEqual(bytes.fromhex(vector["accept_byte_hex"]), b"\x01")
        self.assertEqual(bytes.fromhex(vector["reject_byte_hex"]), b"\x00")
        errors, events = [], []
        reader = FramedNdjsonReader(lambda error: errors.append(error.code))
        for chunk in vector["stream_chunks_hex"]:
            for line in reader.Feed(bytes.fromhex(chunk)):
                try:
                    events.append(parse_json(line)["type"])
                except ProtocolError as error:
                    errors.append(error.code)
        self.assertEqual(events, vector["expected_valid_events"])
        self.assertEqual(len(errors), vector["expected_invalid_lines"])

    def TestSchemaRejectionsAndLegacy(self):
        base = command("status").ToDict()
        for changes in ({"protocol_version": True}, {"payload": None}, {"kind": []}, {"seq": -1},
                        {"ts_ms": True}, {"ts_ms": -1}, {"request_id": ""}, {"session_id": ""}, {"session_id": "not-a-uuid"},
                        {"kind": "ack"}, {"payload": {"name": "status", "args": []}}, {"error": {"code": [], "message": "bad"}},
                        {"request_id": "\ud800"}):
            with self.subTest(changes=changes), self.assertRaises(ProtocolError):
                Envelope.Decode({**base, **changes})
        for line in ('[]', '{"x":NaN}', '{'):
            with self.assertRaises(ProtocolError):
                parse_json(line)
        envelope = Envelope.Decode({"input_type": "CaptureTest"}, SID, allow_legacy=True)
        self.assertEqual(envelope.payload, {"name": "CaptureTest", "args": {}})
        self.assertEqual(envelope.session_id, SID)
        self.assertTrue(envelope.request_id)

    def TestWriterIsCompactUtf8AndSerialized(self):
        stream = io.BytesIO()
        writer = ProtocolWriter(SID, stream=stream, clock=lambda: 1)
        payload = {"info": "\u7518\u96e8\n\U0001f0cf", "nested": {"value": 1}}
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: writer.Write("diagnostic", payload, indent=2), range(200)))
        lines = stream.getvalue().splitlines()
        self.assertEqual(len(lines), 200)
        messages = [Envelope.Decode(line.decode()) for line in lines]
        self.assertEqual([value.seq for value in messages], list(range(1, 201)))
        self.assertTrue(all(value.payload == payload for value in messages))
        with self.assertRaises(ProtocolError):
            writer.Write("diagnostic", {"info": "x" * MAX_FRAME_BYTES})
        self.assertEqual(writer.seq, 200)

    def TestSessionIdempotencyLruAndStepModes(self):
        for mode in ("live", "replay"):
            stream, manager = RecordingStream(), FakeManager()
            session = SessionController(manager, self.SessionWriter(stream), mode)
            session.Handle(command("pause"))
            self.assertFalse(session.OnFrameArrived(0))
            session.Handle(command("step", "step", count=2))
            session.Handle(command("step", "step", count=100))
            self.assertEqual(session.steps_remaining, 2)
            session.Resize(640, 360)
            self.assertTrue(session.OnFrameArrived(1))
            self.assertTrue(session.OnFrameArrived(2))
            self.assertFalse(session.OnFrameArrived(3))
            self.assertEqual(manager.operations, [("resize", 640, 360), ("frame", 1), ("frame", 2)])
            terminal = [m for m in self.Messages(stream) if m.get("request_id") == "step" and m["payload"]["stage"] == "completed"]
            self.assertTrue(all(m["payload"]["replay_equivalent"] == (mode == "replay") for m in terminal))
            session.Handle(command("step", "step"))
            self.assertTrue(self.Messages(stream)[-1]["payload"]["duplicate"])
            self.assertEqual(session.last_frame, 2)
            session.Handle(command("resume"))
            session.OnFrameArrived(4)
            session.Handle(command("CaptureTest"))
            self.assertTrue(session.capture_requested)
            self.assertFalse(manager.need_capture)
            session.OnFrameArrived(5)
            self.assertTrue(manager.need_capture)
            manager.need_capture = False
            session.Handle(command("CaptureTest"))
            self.assertFalse(manager.need_capture)
            self.assertFalse(session.capture_requested)
            for index in range(260):
                session.Handle(command("status", "status-" + str(index)))
            self.assertEqual(len(session.cache), 256)
            session.Handle(command("stop"))
            self.assertTrue(session.stopped.is_set())
            self.assertFalse(session.OnFrameArrived(5))
            session.Handle(command("start", "after-stop"))
            self.assertEqual(self.Messages(stream)[-1]["error"]["code"], "INVALID_STATE")
            session.Handle(command("bogus"))
            self.assertEqual(self.Messages(stream)[-1]["error"]["code"], "UNKNOWN_COMMAND")
            session.Close()

    def TestLoopbackZeroFrameControlsAndCleanShutdown(self):
        stream, manager = RecordingStream(), FakeManager()
        session = SessionController(manager, self.SessionWriter(stream))
        port = session.Start(0)
        self.addCleanup(session.Close)
        self.assertGreater(port, 0)
        self.assertEqual(self.Messages(stream)[0]["seq"], 1)
        self.assertEqual(self.Messages(stream)[0]["payload"]["port"], port)
        with socket.create_connection(("127.0.0.1", port), timeout=1) as conn:
            for name in ("pause", "status", "resume", "stop"):
                begin = time.perf_counter()
                conn.sendall((command(name).Encode() + "\n").encode())
                messages = stream.Wait(lambda items: any(m.get("request_id") == name and
                    m["payload"]["stage"] in {"applied", "completed"} for m in items))
                self.assertLess(time.perf_counter() - begin, .2)
                acks = [m for m in messages if m.get("request_id") == name]
                self.assertEqual(acks[0]["payload"]["stage"], "accepted")
                self.assertEqual(acks[-1]["payload"]["last_frame"], 0)
                if name == "status":
                    self.assertEqual(acks[-1]["payload"]["status"]["command_queue_depth"], 0)
        session.Close()
        self.assertFalse(session.server.thread.is_alive())
        self.assertIsNone(session.server.conn)

    def TestStopWaitsForInflightFrameWithoutBlockingStatus(self):
        entered, release = threading.Event(), threading.Event()
        stream = RecordingStream()
        manager = FakeManager()
        def slow_frame(frame):
            entered.set()
            if not release.wait(2):
                raise AssertionError("Fixture release timeout")
            manager.frames.append(frame)
        manager.OnFrameArrived = slow_frame
        session = SessionController(manager, self.SessionWriter(stream))
        worker = threading.Thread(target=session.OnFrameArrived, args=(1,))
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            begin = time.perf_counter()
            session.Handle(command("status"))
            session.Handle(command("pause"))
            session.Handle(command("stop"))
            self.assertLess(time.perf_counter() - begin, .2)
            self.assertFalse(session.stopped.is_set())
            self.assertFalse(any(m["payload"].get("event") == "stopped" for m in self.Messages(stream)))
        finally:
            release.set()
            worker.join(timeout=1)
            session.Close()
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.Messages(stream)[-1]["payload"], {"event": "stopped", "reason": "command", "last_frame": 1})

    def TestInitLoaderAndRealSyntheticEntrypoint(self):
        for debug, extra in ((False, {}), (True, {}), (True, {"frame_limit": -1})):
            with self.subTest(debug=debug, config=extra):
                self.CheckRealSyntheticEntrypoint(debug, extra)

    def CheckRealSyntheticEntrypoint(self, debug, extra):
        from pipeline.test_pipeline import workspace
        with workspace() as root:
            init = root / "init.json"
            user = root / "user.json"
            user.write_text(json_text({"DEBUG": debug, "strict_threshold": 18, **extra}), encoding="utf-8")
            values = dict(hwnd=0, client_type="YuanShen", capture_type="Synthetic", port=0,
                          user_config_path=str(user), session_mode="live", session_id=SID)
            init.write_text(json_text(values), encoding="utf-8")
            params = InitConfig.Load(init)
            self.assertEqual(params.user_config_path, str(user))
            self.assertEqual(params.session_id, SID)
            self.assertEqual(params.port, 0)
            bootstrap = "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('watcher.main',run_name='__main__')"
            process = subprocess.Popen([sys.executable, "-E", "-B", "-c", bootstrap,
                                        str(REPO / "src/LumiTracker.Watcher"), str(init)],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            stream = RecordingStream()
            errors = []
            def pump():
                reader = FramedNdjsonReader(lambda error: errors.append(error.code))
                while True:
                    data = process.stderr.read1(4096)
                    if not data:
                        reader.Finish()
                        return
                    for line in reader.Feed(data):
                        try:
                            stream.write(line)
                        except ValueError:
                            errors.append("INVALID_FRAME")
            reader_thread = threading.Thread(target=pump, daemon=True)
            reader_thread.start()
            try:
                messages = stream.Wait(lambda items: any(m["payload"].get("event") == "ready" for m in items), timeout=5)
                ready = next(m for m in messages if m["payload"].get("event") == "ready")
                self.assertEqual(ready["seq"], 1)
                with socket.create_connection(("127.0.0.1", ready["payload"]["port"]), timeout=1) as conn:
                    for name in ("pause", "status", "resume", "stop"):
                        conn.sendall((command(name).Encode() + "\n").encode())
                        stream.Wait(lambda items: any(m.get("request_id") == name and
                                    m["payload"]["stage"] in {"applied", "completed"} for m in items))
                self.assertEqual(process.wait(timeout=3), 0)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=3)
                reader_thread.join(timeout=1)
                process.stdout.close()
                process.stderr.close()
            self.assertFalse(reader_thread.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual([m["seq"] for m in stream.messages], list(range(1, len(stream.messages) + 1)))
            for changes, code in (({"protocol_version": 2}, "UNSUPPORTED_VERSION"),
                                  ({"capture_type": "BitBlt"}, "INVALID_FRAME"),
                                  ({"port": -1}, "INVALID_FRAME"), ({"session_mode": []}, "INVALID_FRAME")):
                init.write_text(json_text({**values, **changes}), encoding="utf-8")
                with self.assertRaises(ProtocolError) as error:
                    InitConfig.Load(init)
                self.assertEqual(error.exception.code, code)

    def TestMalformedSocketRecovery(self):
        stream = RecordingStream()
        session = SessionController(FakeManager(), self.SessionWriter(stream))
        session.Start()
        self.addCleanup(session.Close)
        with socket.create_connection(("127.0.0.1", session.server.port), timeout=1) as conn:
            conn.sendall(b"{bad\n\xff\n" + b"x" * (MAX_FRAME_BYTES + 1) + b"\n" +
                         (command("status", "good").Encode() + "\n").encode())
            messages = stream.Wait(lambda items: any(m.get("request_id") == "good" and
                                   m["payload"]["stage"] == "completed" for m in items))
            codes = [m["error"]["code"] for m in messages if "error" in m]
            self.assertCountEqual(codes, ["INVALID_FRAME", "INVALID_UTF8", "FRAME_TOO_LARGE"])
        session.Close()
        self.assertFalse(session.server.thread.is_alive())
        self.assertIsNone(session.server.conn)


class CommandServerTests(unittest.TestCase):
    def Server(self, dispatch, **kwargs):
        stream = RecordingStream()
        writer = ProtocolWriter(SID, stream)
        self.addCleanup(writer.Close)
        server = CommandServer(SID, writer, dispatch, **kwargs)
        self.addCleanup(server.Close)
        return server, stream

    def TestUnmountedCloseReleasesBoundListener(self):
        slot = threading_utils.BackendThreadSlot("message-in")
        slot.Spawn()
        self.addCleanup(slot.StopAndJoin, 1)
        server, _ = self.Server(lambda envelope: self.fail("Closed server dispatched"), worker=slot)
        self.assertEqual(server.socket.getsockname()[1], server.port)
        server.Close()
        server.Close()
        self.assertTrue(server.stop.is_set())
        self.assertTrue(server.listener_closed.is_set())
        self.assertEqual(server.socket.fileno(), -1)
        self.assertFalse(slot.mounted)
        self.assertFalse(slot.thread.is_alive())
        server.Start()
        self.assertFalse(slot.mounted)

    def TestConcurrentStartMountsPatchedLoopOnce(self):
        entered, release = threading.Event(), threading.Event()
        calls = []
        slot = threading_utils.BackendThreadSlot("message-in")
        slot.Spawn()
        self.addCleanup(slot.StopAndJoin, 1)
        server, _ = self.Server(lambda envelope: None, worker=slot)
        def serve():
            calls.append(threading.current_thread())
            entered.set()
            release.wait(2)
        try:
            with patch.object(server, "_ServeLoop", side_effect=serve):
                with ThreadPoolExecutor(max_workers=4) as pool:
                    list(pool.map(lambda _: server.Start(), range(8)))
                self.assertTrue(entered.wait(1))
                self.assertEqual(calls, [slot.thread])
                self.assertIs(server.thread, slot.thread)
                self.assertTrue(slot.mounted)
        finally:
            release.set()
            server.Close(timeout=1)

    def TestSingleNativeNamedThreadAndListenerRefusal(self):
        observed = []
        received = threading.Event()
        def dispatch(envelope):
            api = threading_utils._kernel32
            value = ctypes.c_wchar_p()
            self.assertGreaterEqual(api.GetThreadDescription(api.GetCurrentThread(), ctypes.byref(value)), 0)
            try:
                observed.append((threading.current_thread(), value.value))
            finally:
                api.LocalFree(value)
            received.set()
        server, stream = self.Server(dispatch)
        self.assertEqual(server.socket.getsockname()[0], "127.0.0.1")
        server.Start()
        server.Start()
        self.assertFalse(hasattr(server, "dispatch_thread"))
        self.assertFalse(hasattr(server, "reader_thread"))
        self.assertFalse(hasattr(server, "queue"))
        self.assertTrue(server.thread.daemon)
        with socket.create_connection(("127.0.0.1", server.port), timeout=1) as conn:
            self.assertTrue(server.listener_closed.wait(1))
            with self.assertRaises(OSError):
                with socket.create_connection(("127.0.0.1", server.port), timeout=1):
                    self.fail("A second client connected after listener closure")
            conn.sendall((command("status").Encode() + "\n").encode())
            self.assertTrue(received.wait(1))
            self.assertEqual(observed, [(server.thread, "message-in")])
            self.assertEqual(server.thread.name, "message-in")
        server.Close()
        self.assertFalse(server.thread.is_alive())
        self.assertIsNone(server.conn)
        self.assertEqual(stream.messages, [])

    def TestStrictTcpSessionValidationAndRecovery(self):
        stream = RecordingStream()
        writer = ProtocolWriter(SID, stream)
        self.addCleanup(writer.Close)
        session = SessionController(FakeManager(), writer)
        self.addCleanup(session.Close)
        session.Start()
        dispatched = []
        def dispatch(envelope):
            dispatched.append((envelope.kind, envelope.request_id))
            session._Dispatch(envelope)
        session.server.dispatch = dispatch
        missing = command("CaptureTest", "missing").ToDict()
        del missing["session_id"]
        wrong = {**command("CaptureTest", "wrong").ToDict(),
                 "session_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"}
        invalid = {**command("CaptureTest", "invalid").ToDict(), "session_id": "not-a-uuid"}
        with socket.create_connection(("127.0.0.1", session.server.port), timeout=1) as conn:
            for value in ({"input_type": "CaptureTest"}, missing, wrong, invalid,
                          Envelope(SID, "diagnostic", 1, {"info": "not a command"}, seq=1).ToDict()):
                conn.sendall((json_text(value) + "\n").encode())
            conn.sendall((command("status", "valid").Encode() + "\n").encode())
            messages = stream.Wait(lambda items: any(m.get("request_id") == "valid" and
                                   m["payload"]["stage"] == "completed" for m in items))
            self.assertCountEqual([m["error"]["code"] for m in messages if "error" in m],
                                  ["INVALID_FRAME"] * 4 + ["STALE_SESSION"])
            self.assertEqual(dispatched, [("command", "valid")])
            self.assertFalse(session.capture_requested)
            self.assertFalse(any(m.get("request_id") in {"missing", "wrong", "invalid"} for m in messages))
            self.assertEqual(messages[-1]["payload"]["status"]["command_queue_depth"], 0)

    def TestSequentialClientsRequireExplicitOptIn(self):
        received = threading.Event()
        server, _ = self.Server(lambda envelope: received.set(), single_client=False)
        server.Start()
        for _ in range(2):
            received.clear()
            with socket.create_connection(("127.0.0.1", server.port), timeout=1) as conn:
                conn.sendall((command("status").Encode() + "\n").encode())
                self.assertTrue(received.wait(1))
                self.assertFalse(server.listener_closed.is_set())
        server.Close()
        self.assertTrue(server.listener_closed.is_set())
        self.assertFalse(server.thread.is_alive())
        self.assertIsNone(server.conn)

    def TestBareSessionDisconnectAndPostStopReason(self):
        for stop_first in (False, True):
            with self.subTest(stop_first=stop_first):
                stream = RecordingStream()
                writer = ProtocolWriter(SID, stream)
                session = SessionController(FakeManager(), writer)
                try:
                    session.Start()
                    with socket.create_connection(("127.0.0.1", session.server.port), timeout=1) as conn:
                        self.assertTrue(session.server.listener_closed.wait(1))
                        if stop_first:
                            conn.sendall((command("stop").Encode() + "\n").encode())
                            self.assertTrue(session.stopped.wait(1))
                    self.assertTrue(session.stopped.wait(1))
                    session.server.thread.join(1)
                    self.assertFalse(session.server.thread.is_alive())
                    self.assertIsNone(session.server.conn)
                    expected = "command" if stop_first else "closed"
                    self.assertEqual(session.stop_reason, expected)
                    lifecycle = [m["payload"] for m in stream.messages
                                 if m["payload"].get("event") in {"stopping", "stopped"}]
                    self.assertEqual([(m["event"], m["reason"]) for m in lifecycle],
                                     [("stopping", expected), ("stopped", expected)])
                finally:
                    session.Close()
                    writer.Close()

    def TestDispatchErrorsRecoverOnSameSocket(self):
        def dispatch(envelope):
            if envelope.request_id == "protocol":
                raise ProtocolError("INVALID_STATE", "Rejected by handler")
            if envelope.request_id == "internal":
                raise ValueError("Handler failed")
            server.writer.Write("diagnostic", {"info": "recovered"})
        server, stream = self.Server(dispatch)
        server.Start()
        with socket.create_connection(("127.0.0.1", server.port), timeout=1) as conn:
            conn.sendall("".join(command("status", key).Encode() + "\n"
                                 for key in ("protocol", "internal", "good")).encode())
            messages = stream.Wait(lambda items: any(m["payload"].get("info") == "recovered" for m in items))
            self.assertEqual([m["error"]["code"] for m in messages if "error" in m],
                             ["INVALID_STATE", "INTERNAL_ERROR"])
            self.assertEqual(messages[1]["request_id"], "internal")
            self.assertEqual(messages[1]["payload"]["stage"], "rejected")

    def TestCloseDuringSocketSetupAndRecv(self):
        for phase in ("setup", "recv"):
            with self.subTest(phase=phase):
                entered, released, closed = threading.Event(), threading.Event(), threading.Event()
                dispatched, disconnected, failures = [], [], []
                def blocked():
                    entered.set()
                    if not released.wait(2):
                        raise AssertionError("Socket fixture release timeout")
                    if closed.is_set():
                        raise OSError("Socket closed during " + phase)
                    raise AssertionError("Close did not close the accepted socket")
                conn = SimpleNamespace(settimeout=lambda timeout: blocked() if phase == "setup" else None,
                                       recv=lambda size: blocked(), shutdown=lambda how: None, close=closed.set)
                server, _ = self.Server(dispatched.append, on_disconnect=lambda: disconnected.append(True))
                with patch.object(socket.socket, "accept", return_value=(conn, ("127.0.0.1", 1))), \
                        patch.object(threading, "excepthook", side_effect=failures.append):
                    try:
                        server.Start()
                        self.assertTrue(entered.wait(1))
                        self.assertTrue(server.listener_closed.is_set())
                        self.assertIs(server.conn, conn)
                        server.Close(timeout=0)
                        self.assertTrue(closed.is_set())
                    finally:
                        released.set()
                        server.Close(timeout=1)
                    self.assertFalse(server.thread.is_alive())
                    self.assertIsNone(server.conn)
                self.assertEqual((dispatched, disconnected, failures), ([], [], []))

    def TestCloseMidChunkStopsBufferedCommands(self):
        for external in (False, True):
            with self.subTest(external=external):
                entered, released, closed = threading.Event(), threading.Event(), threading.Event()
                dispatched, failures = [], []
                chunk = "".join(command("status", str(index)).Encode() + "\n" for index in range(3)).encode()
                def dispatch(envelope):
                    dispatched.append(envelope.request_id)
                    if external:
                        entered.set()
                        if not released.wait(2):
                            raise AssertionError("Dispatch fixture release timeout")
                    else:
                        server.Close()
                conn = SimpleNamespace(settimeout=lambda timeout: None, recv=lambda size: chunk,
                                       shutdown=lambda how: None, close=closed.set)
                server, _ = self.Server(dispatch)
                with patch.object(socket.socket, "accept", return_value=(conn, ("127.0.0.1", 1))), \
                        patch.object(threading, "excepthook", side_effect=failures.append):
                    try:
                        server.Start()
                        if external:
                            self.assertTrue(entered.wait(1))
                            server.Close(timeout=0)
                            released.set()
                        server.thread.join(1)
                    finally:
                        released.set()
                        server.Close(timeout=1)
                    self.assertFalse(server.thread.is_alive())
                    self.assertIsNone(server.conn)
                    self.assertTrue(closed.is_set())
                self.assertEqual(dispatched, ["0"])
                self.assertEqual(failures, [])


class BackendThreadHostTests(unittest.TestCase):
    def TestPrecreatedThreadParksUntilOneShotMount(self):
        host = threading_utils.BackendThreadHost(("capture",))
        slot = host.Get("capture")
        parked, entered, release = threading.Event(), threading.Event(), threading.Event()
        wait = slot._cond.wait
        def wait_for_mount(timeout=None):
            parked.set()
            return wait(timeout)
        self.assertIsNone(slot.thread)
        self.assertFalse(slot.os_started)
        self.assertFalse(slot.mounted)
        self.assertFalse(slot.finished)
        self.assertTrue(slot.Join())
        try:
            with patch.object(slot._cond, "wait", side_effect=wait_for_mount):
                host.SpawnAll()
                self.assertTrue(parked.wait(1))
            native = slot.thread
            self.assertIsInstance(native, threading.Thread)
            self.assertEqual(native.name, "capture")
            self.assertTrue(native.daemon)
            self.assertTrue(slot.os_started)
            self.assertTrue(native.is_alive())
            self.assertFalse(slot.mounted)
            self.assertFalse(slot.finished)
            self.assertFalse(slot.is_task_alive)
            host.SpawnAll()
            self.assertIs(slot.thread, native)
            def loop():
                entered.set()
                release.wait(2)
            self.assertIs(host.Mount("capture", loop, on_stop=release.set), slot)
            self.assertTrue(entered.wait(1))
            self.assertTrue(slot.is_task_alive)
            with self.assertRaises(RuntimeError):
                slot.Mount(lambda: None)
        finally:
            release.set()
            slot.StopAndJoin(1)
        self.assertTrue(slot.finished)
        self.assertTrue(slot.loop_succeeded)
        self.assertFalse(slot.is_task_alive)
        with self.assertRaises(RuntimeError):
            slot.Mount(lambda: None)

    def TestNativeSpawnFailureRollsBackAndCanRetry(self):
        slot = threading_utils.BackendThreadSlot("capture")
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("Native start failed")):
            with self.assertRaisesRegex(RuntimeError, "Native start failed"):
                slot.Spawn()
        self.assertIsNone(slot.thread)
        self.assertFalse(slot.os_started)
        self.assertFalse(slot.finished)
        slot.Mount(lambda: None)
        self.assertTrue(slot.Join(1))
        self.assertTrue(slot.os_started)
        self.assertTrue(slot.finished)
        self.assertTrue(slot.loop_succeeded)

    def TestSpawnAllPartialFailureJoinsEarlierIdleSlots(self):
        host = threading_utils.BackendThreadHost()
        failure = RuntimeError("Second native start failed")
        with patch.object(host.Get("message-in"), "Spawn", side_effect=failure):
            with self.assertRaises(RuntimeError) as caught:
                host.SpawnAll()
        self.assertIs(caught.exception, failure)
        first = host.Get("message-out")
        self.assertTrue(first.os_started)
        self.assertTrue(first.finished)
        self.assertFalse(first.mounted)
        self.assertFalse(first.thread.is_alive())
        self.assertFalse(host.Get("capture").os_started)

    def TestShutdownUnmountedLeavesMountedTaskRunning(self):
        host = threading_utils.BackendThreadHost()
        entered, release = threading.Event(), threading.Event()
        host.SpawnAll()
        slot = host.Get("capture")
        def loop():
            entered.set()
            release.wait(2)
        try:
            host.Mount("capture", loop, on_stop=release.set)
            self.assertTrue(entered.wait(1))
            host.ShutdownUnmounted(timeout=1)
            self.assertTrue(slot.is_task_alive)
            for name in ("message-out", "message-in"):
                idle = host.Get(name)
                self.assertTrue(idle.finished)
                self.assertFalse(idle.mounted)
                self.assertFalse(idle.thread.is_alive())
                with self.assertRaises(RuntimeError):
                    idle.Mount(lambda: None)
        finally:
            release.set()
            slot.StopAndJoin(1)
            host.ShutdownUnmounted(timeout=1)

    def TestStopHookRunsOnceOutsideSlotLockAndSelfJoinIsSafe(self):
        slot = threading_utils.BackendThreadSlot("capture")
        entered, release = threading.Event(), threading.Event()
        calls, self_joined = [], []
        def loop():
            self_joined.append(slot.Join())
            entered.set()
            release.wait(2)
        def stop():
            acquired = slot._cond.acquire(blocking=False)
            calls.append(acquired)
            if acquired:
                slot._cond.release()
            release.set()
        try:
            slot.Mount(loop, on_stop=stop)
            self.assertTrue(entered.wait(1))
            self.assertTrue(slot.StopAndJoin(1))
            slot.RequestStop()
        finally:
            release.set()
            slot.StopAndJoin(1)
        self.assertEqual(calls, [True])
        self.assertEqual(self_joined, [True])

    def TestTaskStaysAliveThroughErrorAndExitHooks(self):
        slot = threading_utils.BackendThreadSlot("capture")
        error_entered, error_release = threading.Event(), threading.Event()
        exit_entered, exit_release = threading.Event(), threading.Event()
        primary, cleanup = ValueError("Loop failed"), RuntimeError("Exit failed")
        errors, uncaught = [], []
        def loop():
            raise primary
        def on_error(exc):
            errors.append(exc)
            if exc is primary:
                error_entered.set()
                error_release.wait(2)
            raise RuntimeError("Error callback failed")
        def on_exit():
            exit_entered.set()
            exit_release.wait(2)
            raise cleanup
        with patch.object(threading, "excepthook", side_effect=uncaught.append):
            try:
                slot.Mount(loop, on_error=on_error, on_exit=on_exit)
                self.assertTrue(error_entered.wait(1))
                self.assertFalse(slot.Join(0))
                self.assertTrue(slot.is_task_alive)
                self.assertFalse(slot.finished)
                error_release.set()
                self.assertTrue(exit_entered.wait(1))
                self.assertFalse(slot.Join(0))
                self.assertTrue(slot.is_task_alive)
                self.assertFalse(slot.finished)
            finally:
                error_release.set()
                exit_release.set()
                slot.StopAndJoin(1)
        self.assertIs(slot.error, primary)
        self.assertEqual(errors, [primary, cleanup])
        self.assertEqual(uncaught, [])
        self.assertTrue(slot.finished)
        self.assertFalse(slot.is_task_alive)
        self.assertFalse(slot.loop_succeeded)

    def TestInlinePreservesPrimaryErrorAndRestoresThreadName(self):
        original = threading.current_thread().name
        primary, cleanup = ValueError("Loop failed"), RuntimeError("Exit failed")
        observed = []
        def loop():
            observed.append(threading.current_thread().name)
            raise primary
        def on_error(exc):
            observed.append(exc)
            raise RuntimeError("Error callback failed")
        def on_exit():
            observed.append("exit")
            raise cleanup
        with self.assertRaises(ValueError) as caught:
            threading_utils.BackendThreadHost.RunInline("logic", loop, on_error=on_error, on_exit=on_exit)
        self.assertIs(caught.exception, primary)
        self.assertEqual(observed, ["logic", primary, "exit", cleanup])
        self.assertEqual(threading.current_thread().name, original)
        with self.assertRaises(RuntimeError) as caught:
            threading_utils.BackendThreadHost.RunInline("logic", lambda: None, on_exit=on_exit)
        self.assertIs(caught.exception, cleanup)
        self.assertEqual(threading.current_thread().name, original)


class WriterSlotTests(unittest.TestCase):
    def TestConcurrentStartMountsPatchedDrainLoopOnce(self):
        entered = threading.Event()
        slot = threading_utils.BackendThreadSlot("message-out")
        slot.Spawn()
        self.addCleanup(slot.StopAndJoin, 1)
        stream = RecordingStream()
        writer = ProtocolWriter(SID, stream, async_writer=True, auto_start=False, worker=slot)
        self.addCleanup(writer.Close)
        calls = []
        drain = writer._DrainLoop
        def patched_drain():
            calls.append(threading.current_thread())
            entered.set()
            drain()
        with patch.object(writer, "_DrainLoop", side_effect=patched_drain):
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda _: writer.Start(), range(8)))
            self.assertTrue(entered.wait(1))
            writer.Write("lifecycle", {"event": "ready", "port": 1})
            self.assertTrue(writer.Close(timeout=1))
        self.assertEqual(calls, [slot.thread])
        self.assertIs(writer.thread, slot.thread)
        self.assertEqual(len(stream.messages), 1)
        writer.Start()
        self.assertFalse(slot.thread.is_alive())

    def TestUnmountedWriterCloseHandlesEmptyAndReliableQueues(self):
        for reliable in (False, True):
            with self.subTest(reliable=reliable):
                slot = threading_utils.BackendThreadSlot("message-out")
                slot.Spawn()
                writer = ProtocolWriter(SID, RecordingStream(), async_writer=True,
                                        auto_start=False, worker=slot)
                try:
                    if reliable:
                        writer.Write("lifecycle", {"event": "ready", "port": 1})
                    self.assertEqual(writer.Close(), not reliable)
                    self.assertEqual(writer.state, "FAILED" if reliable else "CLOSED")
                    self.assertFalse(slot.mounted)
                    self.assertEqual(writer.Close(), not reliable)
                finally:
                    slot.StopAndJoin(1)
                self.assertFalse(slot.thread.is_alive())


class AsyncSessionTests(unittest.TestCase):
    async_writer = True
    SessionWriter = ProtocolTests.SessionWriter
    Messages = ProtocolTests.Messages
    TestSessionIdempotencyLruAndStepModes = ProtocolTests.TestSessionIdempotencyLruAndStepModes
    TestLoopbackZeroFrameControlsAndCleanShutdown = ProtocolTests.TestLoopbackZeroFrameControlsAndCleanShutdown
    TestStopWaitsForInflightFrameWithoutBlockingStatus = ProtocolTests.TestStopWaitsForInflightFrameWithoutBlockingStatus


if __name__ == "__main__":
    loader = unittest.TestLoader()
    loader.testMethodPrefix = "Test"
    unittest.main(testLoader=loader, verbosity=2)
