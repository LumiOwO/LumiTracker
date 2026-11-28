"""Bounded byte framing, serialized stderr output and loopback commands."""

import codecs
import io
import socket
import sys
import threading
from collections import deque

from .schema import Envelope, MAX_FRAME_BYTES, ProtocolError, monotonic_ms, parse_json


class FramedNdjsonReader:
    def __init__(self, on_error=None, max_frame_bytes=MAX_FRAME_BYTES):
        self.on_error = on_error
        self.max_frame_bytes = max_frame_bytes
        self._Reset()

    def _Reset(self):
        self.decoder = codecs.getincrementaldecoder("utf-8")("strict")
        self.parts = []
        self.byte_count = 0
        self.discarding = False

    def _Reject(self, code):
        self.parts.clear()
        self.decoder.reset()
        self.discarding = True
        if self.on_error is not None:
            self.on_error(ProtocolError(code, "Rejected NDJSON record"))

    def Feed(self, chunk):
        lines = []
        start = 0
        while start < len(chunk):
            end = chunk.find(b"\n", start)
            stop = len(chunk) if end < 0 else end
            if not self.discarding:
                length = stop - start
                # Check raw bytes before slicing, decoding or accumulating.
                if self.byte_count + length > self.max_frame_bytes:
                    self._Reject("FRAME_TOO_LARGE")
                else:
                    self.byte_count += length
                    try:
                        self.parts.append(self.decoder.decode(chunk[start:stop], final=end >= 0))
                    except UnicodeDecodeError:
                        self._Reject("INVALID_UTF8")
            if end < 0:
                break
            if not self.discarding:
                line = "".join(self.parts)
                lines.append(line[:-1] if line.endswith("\r") else line)
            self._Reset()
            start = end + 1
        return lines

    def Finish(self):
        if self.byte_count and not self.discarding:
            try:
                self.decoder.decode(b"", final=True)
            except UnicodeDecodeError:
                self._Reject("INVALID_UTF8")
            else:
                self._Reject("INVALID_FRAME")
        self._Reset()


class ProtocolWriter:
    def __init__(self, session_id, stream=None, clock=None):
        self.session_id = session_id
        self.stream = getattr(sys.stderr, "buffer", sys.stderr) if stream is None else stream
        self.clock = monotonic_ms if clock is None else clock
        self.lock = threading.Lock()
        self.seq = 0
        self.last_event_seq = 0
        self.dropped_telemetry = 0
        self.dropped_diagnostics = 0

    def Write(self, kind, payload, request_id=None, error=None, indent=None):
        with self.lock:
            envelope = Envelope(self.session_id, kind, self.clock(), payload,
                                seq=self.seq + 1, request_id=request_id, error=error)
            line = envelope.Encode()
            raw = line.encode("utf-8")
            if len(raw) > MAX_FRAME_BYTES:
                raise ProtocolError("FRAME_TOO_LARGE", "Output frame exceeds byte limit")
            self.seq += 1
            if kind == "event":
                self.last_event_seq = self.seq
            if isinstance(self.stream, io.TextIOBase):
                self.stream.write(line + "\n")
            else:
                self.stream.write(raw + b"\n")
            self.stream.flush()
            return envelope

    def Receive(self, level, payload):
        from ..enums import EGameEvent
        event_type = payload.get("type")
        if event_type == "LogFps":
            kind, data = "telemetry", payload
        elif event_type in EGameEvent.__members__:
            kind, data = "event", payload
        else:
            kind, data = "diagnostic", {**payload, "level": level}
        try:
            self.Write(kind, data)
        except ProtocolError as exc:
            if kind not in {"telemetry", "diagnostic"}:
                raise
            if kind == "telemetry":
                self.dropped_telemetry += 1
            else:
                self.dropped_diagnostics += 1
            self.Write("diagnostic", {"level": "ERROR", "info": str(exc)}, error=exc.ToDict())


class BoundedCommandQueue:
    def __init__(self, max_items=256, max_bytes=1024 * 1024):
        self.max_items, self.max_bytes = max_items, max_bytes
        self.items = deque()
        self.byte_count = 0
        self.condition = threading.Condition()
        self.closed = False

    def Put(self, envelope, size):
        with self.condition:
            if self.closed or len(self.items) >= self.max_items or self.byte_count + size > self.max_bytes:
                return False
            self.items.append((envelope, size))
            self.byte_count += size
            self.condition.notify()
            return True

    def Get(self):
        with self.condition:
            self.condition.wait_for(lambda: self.closed or self.items)
            if not self.items:
                return None
            envelope, size = self.items.popleft()
            self.byte_count -= size
            return envelope

    def Depth(self):
        with self.condition:
            return len(self.items)

    def Close(self):
        with self.condition:
            self.closed = True
            self.items.clear()
            self.byte_count = 0
            self.condition.notify_all()


class CommandServer:
    def __init__(self, session_id, writer, dispatch, port=0, reject=None, command_queue=None):
        self.session_id, self.writer, self.dispatch = session_id, writer, dispatch
        self.reject = reject
        self.queue = BoundedCommandQueue() if command_queue is None else command_queue
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.conn = None
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.socket.bind(("127.0.0.1", port))
            self.port = self.socket.getsockname()[1]
            self.socket.listen(1)
            self.socket.settimeout(0.1)
        except Exception:
            self.socket.close()
            raise
        self.reader_thread = None
        self.dispatch_thread = None

    def Start(self):
        if self.reader_thread is not None:
            return
        self.dispatch_thread = threading.Thread(target=self._Dispatch, name="backend-commands", daemon=True)
        self.reader_thread = threading.Thread(target=self._Read, name="backend-command-reader", daemon=True)
        self.dispatch_thread.start()
        self.reader_thread.start()

    def _Error(self, error):
        self.writer.Write("diagnostic", {"level": "ERROR", "info": str(error)}, error=error.ToDict())

    def _Reject(self, envelope, error):
        if self.reject is not None:
            self.reject(envelope, error)
        else:
            self.writer.Write("ack", {"command": envelope.payload["name"], "stage": "rejected", "ok": False,
                                      "state": "idle", "mode": "live", "last_frame": 0, "duplicate": False},
                              request_id=envelope.request_id, error=error.ToDict())

    def Enqueue(self, envelope, size):
        if self.queue.Put(envelope, size):
            return True
        error = ProtocolError("QUEUE_OVERFLOW", "Command queue capacity exceeded")
        self._Reject(envelope, error)
        return False

    def _Read(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with self.lock:
                if self.stop.is_set():
                    conn.close()
                    return
                self.conn = conn
            conn.settimeout(0.1)
            reader = FramedNdjsonReader(self._Error)
            try:
                while not self.stop.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        reader.Finish()
                        break
                    for line in reader.Feed(chunk):
                        try:
                            envelope = Envelope.Decode(parse_json(line), self.session_id, allow_legacy=True)
                            if envelope.kind != "command":
                                raise ProtocolError("INVALID_FRAME", "Expected command envelope")
                            self.Enqueue(envelope, len(line.encode("utf-8")))
                        except ProtocolError as exc:
                            self._Error(exc)
            except OSError:
                pass
            finally:
                with self.lock:
                    self.conn = None
                conn.close()

    def _Dispatch(self):
        while not self.stop.is_set():
            envelope = self.queue.Get()
            if envelope is None:
                return
            try:
                self.dispatch(envelope)
            except Exception as exc:
                error = ProtocolError("INTERNAL_ERROR", str(exc))
                try:
                    self._Reject(envelope, error)
                except ProtocolError as rejected:
                    self._Error(rejected)

    def Close(self):
        self.stop.set()
        self.queue.Close()
        with self.lock:
            if self.conn is not None:
                try:
                    self.conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self.conn.close()
        self.socket.close()
        for thread in (self.reader_thread, self.dispatch_thread):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=2.0)
