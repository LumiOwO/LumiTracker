"""Serialized stderr output with reliable and disposable lanes."""

import copy
import io
import sys
import threading
import time
from collections import deque

from .schema import Envelope, MAX_FRAME_BYTES, ProtocolError, monotonic_ms
from watcher.engine.threading_utils import BackendThreadSlot


class ProtocolWriter:
    def __init__(self, session_id, stream=None, clock=None, async_writer=False,
                 max_reliable=512, max_disposable=256, reliable_timeout=0.5, on_failure=None,
                 defer_diagnostics_until_ready=False, auto_start=True, worker=None):
        if max_reliable < 1 or max_disposable < 1 or reliable_timeout < 0:
            raise ValueError("Invalid writer capacity or timeout")
        self.session_id = session_id
        self.stream = getattr(sys.stderr, "buffer", sys.stderr) if stream is None else stream
        self.clock = monotonic_ms if clock is None else clock
        self.lock = threading.RLock()
        self.condition = threading.Condition(self.lock)
        self.async_writer = async_writer
        if defer_diagnostics_until_ready and not async_writer:
            raise ValueError("Startup diagnostic deferral requires an asynchronous writer")
        self._ready_serialized = not defer_diagnostics_until_ready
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
        self._worker = (worker if worker is not None else BackendThreadSlot("message-out")) if async_writer else None
        if auto_start:
            self.Start()

    @property
    def thread(self):
        return self._worker.thread if self._worker is not None else None

    def Start(self):
        with self.condition:
            if self._worker is None or self._worker.mounted or self.state != "OPEN":
                return
            self._worker.Mount(self._DrainLoop, on_stop=self._RequestClose, on_error=self._Fail)

    def _RequestClose(self):
        with self.condition:
            if self.state == "OPEN":
                self.state = "CLOSING"
                self._SuppressDisposable()
                self.condition.notify_all()

    def _Encode(self, envelope):
        try:
            line = envelope.Encode()
            raw = line.encode("utf-8")
        except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError) as exc:
            raise ProtocolError("INVALID_FRAME", "Output contains invalid JSON values") from exc
        if len(raw) > MAX_FRAME_BYTES:
            raise ProtocolError("FRAME_TOO_LARGE", "Output frame exceeds byte limit")
        return line, raw

    def _WriteStream(self, encoded):
        line, raw = encoded
        if isinstance(self.stream, io.TextIOBase):
            self.stream.write(line + "\n")
        else:
            self.stream.write(raw + b"\n")
        self.stream.flush()

    def _RecordWrittenLocked(self, envelope):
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
        # Lock-free pre-check skips deepcopy/encoding when already closed or terminal.
        if self.state != "OPEN" or (not reliable and self._terminal):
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
                self._WriteStream(self._Encode(envelope))
                self._RecordWrittenLocked(envelope)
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

    def _DrainLoop(self):
        while True:
            with self.condition:
                while not (self.state != "OPEN" or self._reliable
                           or (self._ready_serialized and self._disposable)):
                    self.condition.wait()
                if self.state == "FAILED":
                    return
                queue = self._reliable if self._reliable else self._disposable
                if not queue:
                    self.state = "CLOSED"
                    self.condition.notify_all()
                    return
                token, envelope = queue.popleft()
                if queue is self._reliable and len(self._reliable) >= self.max_reliable - 1:
                    self.condition.notify_all()
            envelope.seq = self.seq + 1
            try:
                encoded = self._Encode(envelope)
            except ProtocolError as exc:
                if envelope.kind in {"event", "ack", "lifecycle"}:
                    raise
                with self.condition:
                    self._Drop(envelope.kind)
                envelope = Envelope(self.session_id, "diagnostic", self.clock(),
                                    {"level": "ERROR", "info": str(exc)}, seq=self.seq + 1, error=exc.ToDict())
                encoded = self._Encode(envelope)
            self._WriteStream(encoded)
            with self.condition:
                self._RecordWrittenLocked(envelope)
                self._pending.discard(token)
                if envelope.kind == "lifecycle" and envelope.payload.get("event") == "ready":
                    self._ready_serialized = True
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
        self._RequestClose()
        if self._worker is None:
            with self.condition:
                if self.state == "CLOSING":
                    self.state = "CLOSED"
                return self.state == "CLOSED"
        self._worker.RequestStop()
        if not self._worker.mounted:
            with self.condition:
                if self.state == "CLOSING" and not self._reliable:
                    self.state = "CLOSED"
                    self.condition.notify_all()
            if self.state == "CLOSING":
                self._Fail(ProtocolError("INVALID_STATE", "Outbound writer was not started"))
            return self.state == "CLOSED"
        self._worker.Join(max(0, deadline - time.monotonic()))
        if self._worker.is_task_alive:
            self._Fail(ProtocolError("QUEUE_OVERFLOW", "Outbound writer shutdown timed out"))
            return False
        return self.state == "CLOSED"

    def EmitEvent(self, event_type, payload):
        from watcher.enums import EGameEvent
        if (not isinstance(event_type, EGameEvent) or event_type in (EGameEvent.Invalid, EGameEvent.LogFps)
                or "type" in payload):
            raise ValueError("Invalid event type or conflicting type field")
        return self.Write("event", {"type": event_type.name, **payload})

    def EmitTelemetry(self, telemetry_type, payload):
        from watcher.enums import EGameEvent
        if not isinstance(telemetry_type, EGameEvent) or telemetry_type != EGameEvent.LogFps or "type" in payload:
            raise ValueError("Invalid telemetry type or conflicting type field")
        return self.Write("telemetry", {"type": telemetry_type.name, **payload})

    def EmitDiagnostic(self, level, payload):
        return self.Write("diagnostic", {**payload, "level": level})

    def Receive(self, level, payload):
        from watcher.enums import EGameEvent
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
