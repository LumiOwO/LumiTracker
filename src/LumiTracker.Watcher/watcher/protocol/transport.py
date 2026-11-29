"""Bounded byte framing, serialized stderr output and loopback commands."""

import codecs
import copy
import io
import socket
import sys
import threading
import time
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
    def __init__(self, session_id, stream=None, clock=None, async_writer=False,
                 max_reliable=512, max_disposable=256, reliable_timeout=0.5, on_failure=None):
        if max_reliable < 1 or max_disposable < 1 or reliable_timeout < 0:
            raise ValueError("Invalid writer capacity or timeout")
        self.session_id = session_id
        self.stream = getattr(sys.stderr, "buffer", sys.stderr) if stream is None else stream
        self.clock = monotonic_ms if clock is None else clock
        self.lock = threading.RLock()
        self.condition = threading.Condition(self.lock)
        self.async_writer = async_writer
        self.max_reliable = max_reliable
        self.max_disposable = max_disposable
        self.reliable_timeout = reliable_timeout
        self.on_failure = on_failure
        self.state = "OPEN"
        self._error = None
        self._reliable = deque()
        self._disposable = deque()
        self._pending = set()
        self._watermark = 0
        self._terminal = False
        self.seq = 0
        self.last_event_seq = 0
        self.dropped_telemetry = 0
        self.dropped_diagnostics = 0
        self.thread = None
        if async_writer:
            self.thread = threading.Thread(target=self._Drain, name="backend-event-writer", daemon=True)
            self.thread.start()

    def _Encode(self, envelope):
        try:
            line = envelope.Encode()
            raw = line.encode("utf-8")
        except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError) as exc:
            raise ProtocolError("INVALID_FRAME", "Output contains invalid JSON values") from exc
        if len(raw) > MAX_FRAME_BYTES:
            raise ProtocolError("FRAME_TOO_LARGE", "Output frame exceeds byte limit")
        return line, raw

    def _WriteEncoded(self, envelope, encoded):
        line, raw = encoded
        if isinstance(self.stream, io.TextIOBase):
            self.stream.write(line + "\n")
        else:
            self.stream.write(raw + b"\n")
        self.stream.flush()
        with self.condition:
            self.seq = envelope.seq
            if envelope.kind == "event":
                self.last_event_seq = self.seq

    def _Drop(self, kind):
        if kind == "telemetry":
            self.dropped_telemetry += 1
        else:
            self.dropped_diagnostics += 1

    def _SuppressDisposable(self):
        while self._disposable:
            token, envelope = self._disposable.popleft()
            self._Drop(envelope.kind)
            self._pending.discard(token)
        self.condition.notify_all()

    def _Fail(self, error):
        with self.condition:
            if self.state in {"CLOSED", "FAILED"}:
                return
            self.state = "FAILED"
            self._error = error
            self._reliable.clear()
            self._SuppressDisposable()
            self._pending.clear()
            self.condition.notify_all()
            callback = self.on_failure
        if callback is not None:
            try:
                callback(error)
            except Exception:
                pass

    def Write(self, kind, payload, request_id=None, error=None, indent=None, cancel_event=None):
        reliable = kind in {"event", "ack", "lifecycle"}
        with self.condition:
            if self.state != "OPEN":
                if reliable:
                    raise ProtocolError("INVALID_STATE", "Outbound writer is " + self.state)
                self._Drop(kind)
                return None
            if not reliable and self._terminal:
                self._Drop(kind)
                return None
        try:
            envelope = Envelope(self.session_id, kind, self.clock(), copy.deepcopy(payload),
                                request_id=request_id, error=copy.deepcopy(error))
        except (TypeError, ValueError, RecursionError, OverflowError) as exc:
            raise ProtocolError("INVALID_FRAME", "Output cannot be copied") from exc
        if not self.async_writer:
            with self.lock:
                if self.state != "OPEN":
                    if reliable:
                        raise ProtocolError("INVALID_STATE", "Outbound writer is " + self.state)
                    self._Drop(kind)
                    return None
                envelope.seq = self.seq + 1
                self._WriteEncoded(envelope, self._Encode(envelope))
                return envelope
        if reliable:
            envelope.seq = 2**64 - 1
            self._Encode(envelope)
            envelope.seq = None
        deadline = time.monotonic() + self.reliable_timeout
        failure = None
        with self.condition:
            while self.state == "OPEN" and reliable:
                if cancel_event is not None and cancel_event.is_set():
                    raise ProtocolError("INVALID_STATE", "Outbound admission cancelled")
                capacity = self.max_reliable + (16 if kind in {"ack", "lifecycle"} else 0)
                if len(self._reliable) < capacity:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0 or kind in {"ack", "lifecycle"}:
                    failure = ProtocolError("QUEUE_OVERFLOW", "Reliable outbound queue stalled")
                    break
                self.condition.wait(min(remaining, 0.05) if cancel_event is not None else remaining)
            if failure is None:
                if self.state != "OPEN":
                    if reliable:
                        raise ProtocolError("INVALID_STATE", "Outbound writer is " + self.state)
                    self._Drop(kind)
                    return None
                if not reliable and self._terminal:
                    self._Drop(kind)
                    return None
                self._watermark += 1
                token = self._watermark
                self._pending.add(token)
                if reliable:
                    self._reliable.append((token, envelope))
                else:
                    if len(self._disposable) == self.max_disposable:
                        dropped, old = self._disposable.popleft()
                        self._pending.discard(dropped)
                        self._Drop(old.kind)
                    self._disposable.append((token, envelope))
                self.condition.notify_all()
                return None
        self._Fail(failure)
        raise failure

    def _Drain(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.state != "OPEN" or self._reliable or self._disposable)
                if self.state == "FAILED":
                    return
                queue = self._reliable if self._reliable else self._disposable
                if not queue:
                    self.state = "CLOSED"
                    self.condition.notify_all()
                    return
                token, envelope = queue.popleft()
                self.condition.notify_all()
            envelope.seq = self.seq + 1
            try:
                encoded = self._Encode(envelope)
            except ProtocolError as exc:
                if envelope.kind in {"event", "ack", "lifecycle"}:
                    self._Fail(exc)
                    return
                with self.condition:
                    self._Drop(envelope.kind)
                envelope = Envelope(self.session_id, "diagnostic", self.clock(),
                                    {"level": "ERROR", "info": str(exc)}, seq=self.seq + 1, error=exc.ToDict())
                encoded = self._Encode(envelope)
            try:
                self._WriteEncoded(envelope, encoded)
            except Exception as exc:
                self._Fail(exc)
                return
            with self.condition:
                self._pending.discard(token)
                if envelope.kind == "lifecycle" and (envelope.payload.get("event") == "stopped"
                        or (envelope.payload.get("event") == "error" and envelope.payload.get("fatal") is True)):
                    self._terminal = True
                    self._SuppressDisposable()
                self.condition.notify_all()

    def Flush(self, timeout=2.0):
        if not self.async_writer:
            return True
        deadline = time.monotonic() + max(0, timeout)
        with self.condition:
            watermark = self._watermark
            while self.state != "FAILED" and any(token <= watermark for token in self._pending):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.condition.wait(remaining)
            return self.state != "FAILED"

    def Close(self, timeout=0.7):
        deadline = time.monotonic() + max(0, timeout)
        with self.condition:
            if self.state == "OPEN":
                self.state = "CLOSING" if self.async_writer else "CLOSED"
                self._SuppressDisposable()
                self.condition.notify_all()
            if not self.async_writer:
                return self.state == "CLOSED"
        if self.thread is not threading.current_thread():
            self.thread.join(max(0, deadline - time.monotonic()))
        if self.thread.is_alive():
            self._Fail(ProtocolError("QUEUE_OVERFLOW", "Outbound writer shutdown timed out"))
            return False
        return self.state == "CLOSED"

    def EmitEvent(self, event_type, payload):
        from ..enums import EGameEvent
        if (not isinstance(event_type, EGameEvent) or event_type in (EGameEvent.Invalid, EGameEvent.LogFps)
                or "type" in payload):
            raise ValueError("Invalid event type or conflicting type field")
        return self.Write("event", {"type": event_type.name, **payload})

    def EmitTelemetry(self, telemetry_type, payload):
        from ..enums import EGameEvent
        if not isinstance(telemetry_type, EGameEvent) or telemetry_type != EGameEvent.LogFps or "type" in payload:
            raise ValueError("Invalid telemetry type or conflicting type field")
        return self.Write("telemetry", {"type": telemetry_type.name, **payload})

    def EmitDiagnostic(self, level, payload):
        return self.Write("diagnostic", {**payload, "level": level})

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

    def Close(self, timeout=0.3):
        deadline = time.monotonic() + max(0, timeout)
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
                thread.join(timeout=max(0, deadline - time.monotonic()))
