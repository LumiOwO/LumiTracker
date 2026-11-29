"""Version 1 envelopes and launch configuration, without transport dependencies."""

import json
import math
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

PROTOCOL_VERSION = 1
MAX_FRAME_BYTES = 65536
KINDS = {"command", "ack", "event", "telemetry", "diagnostic", "lifecycle"}
COMMANDS = ["CaptureTest", "start", "pause", "step", "resume", "status", "stop"]
ERROR_CODES = {"INVALID_FRAME", "FRAME_TOO_LARGE", "INVALID_UTF8", "UNSUPPORTED_VERSION",
               "STALE_SESSION", "SEQ_GAP", "UNKNOWN_COMMAND", "INVALID_STATE", "QUEUE_OVERFLOW", "INTERNAL_ERROR"}


class ProtocolError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code

    def ToDict(self):
        return {"code": self.code, "message": str(self)}


def monotonic_ms():
    return int(time.perf_counter() * 1000)


def json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def parse_json(line):
    try:
        value = json.loads(line, parse_constant=lambda value: _invalid_constant(value))
    except (ValueError, RecursionError) as exc:
        raise ProtocolError("INVALID_FRAME", "Malformed JSON") from exc
    if not isinstance(value, dict):
        raise ProtocolError("INVALID_FRAME", "Frame must contain an object")
    return value


def _invalid_constant(value):
    raise ValueError("Invalid JSON number: " + value)


@dataclass
class Envelope:
    session_id: str
    kind: str
    ts_ms: int
    payload: dict = field(default_factory=dict)
    protocol_version: int = PROTOCOL_VERSION
    seq: Optional[int] = None
    request_id: Optional[str] = None
    error: Optional[dict] = None

    def ToDict(self):
        result = {"protocol_version": self.protocol_version, "session_id": self.session_id, "kind": self.kind}
        if self.seq is not None:
            result["seq"] = self.seq
        if self.request_id is not None:
            result["request_id"] = self.request_id
        result.update(ts_ms=self.ts_ms, payload=self.payload)
        if self.error is not None:
            result["error"] = self.error
        return result

    def Encode(self):
        return json_text(self.ToDict())

    @classmethod
    def Decode(cls, value, session_id=None, allow_legacy=False):
        if isinstance(value, (str, bytes)):
            value = parse_json(value)
        if not isinstance(value, dict):
            raise ProtocolError("INVALID_FRAME", "Envelope must be an object")
        if allow_legacy and "protocol_version" not in value and value.get("input_type") == "CaptureTest":
            value = cls(session_id or str(uuid.uuid4()), "command", monotonic_ms(),
                        {"name": "CaptureTest", "args": {}}, request_id=str(uuid.uuid4())).ToDict()
        try:
            json_text(value).encode("utf-8")
        except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
            raise ProtocolError("INVALID_FRAME", "Envelope contains invalid JSON values") from exc
        if type(value.get("protocol_version")) is not int:
            raise ProtocolError("INVALID_FRAME", "Missing integer protocol_version")
        if value["protocol_version"] != PROTOCOL_VERSION:
            raise ProtocolError("UNSUPPORTED_VERSION", "Unsupported protocol version")
        sid = value.get("session_id")
        if not isinstance(sid, str) or not sid.strip():
            raise ProtocolError("INVALID_FRAME", "Missing session_id")
        try:
            uuid.UUID(sid)
        except ValueError as exc:
            raise ProtocolError("INVALID_FRAME", "Invalid session_id UUID") from exc
        if session_id is not None and sid != session_id:
            raise ProtocolError("STALE_SESSION", "Session does not match active session")
        kind = value.get("kind")
        if not isinstance(kind, str) or kind not in KINDS:
            raise ProtocolError("INVALID_FRAME", "Invalid envelope kind")
        timestamp = value.get("ts_ms")
        if type(timestamp) is not int or not 0 <= timestamp <= 2**63 - 1:
            raise ProtocolError("INVALID_FRAME", "Invalid ts_ms")
        seq = value.get("seq")
        if seq is not None and (type(seq) is not int or not 0 <= seq <= 2**64 - 1):
            raise ProtocolError("INVALID_FRAME", "Invalid seq")
        if kind != "command" and (seq is None or seq < 1):
            raise ProtocolError("INVALID_FRAME", "Channel A requires a positive seq")
        request_id = value.get("request_id")
        if kind in {"command", "ack"} and (not isinstance(request_id, str) or not request_id.strip()):
            raise ProtocolError("INVALID_FRAME", "Missing request_id")
        if request_id is not None and not isinstance(request_id, str):
            raise ProtocolError("INVALID_FRAME", "Invalid request_id")
        payload = value.get("payload")
        if not isinstance(payload, dict):
            raise ProtocolError("INVALID_FRAME", "Payload must be an object")
        error = value.get("error")
        if error is not None and (not isinstance(error, dict) or not isinstance(error.get("code"), str) or error.get("code") not in ERROR_CODES
                                  or not isinstance(error.get("message"), str)):
            raise ProtocolError("INVALID_FRAME", "Invalid error object")
        if kind == "command" and (not isinstance(payload.get("name"), str)
                                  or not isinstance(payload.get("args", {}), dict)):
            raise ProtocolError("INVALID_FRAME", "Invalid command payload")
        return cls(sid, kind, timestamp, payload, seq=seq, request_id=request_id, error=error)


class SequenceTracker:
    def __init__(self, session_id):
        self.session_id = session_id
        self.expected_seq = 1
        self.stale_session_count = 0
        self.seq_gap_count = 0

    def Accept(self, envelope):
        if envelope.session_id != self.session_id:
            self.stale_session_count += 1
            raise ProtocolError("STALE_SESSION", "Session does not match active session")
        expected = self.expected_seq
        if envelope.seq >= expected:
            self.expected_seq = envelope.seq + 1
        if envelope.seq != expected:
            self.seq_gap_count += 1
            raise ProtocolError("SEQ_GAP", "Expected seq {}, received {}".format(expected, envelope.seq))
        return envelope


@dataclass
class InitConfig:
    hwnd: int
    client_type: str
    capture_type: str
    can_hide_border: int = 0
    port: int = 0
    log_dir: str = ""
    test_on_resize: int = 0
    user_config_path: str = ""
    session_mode: str = "live"
    session_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    protocol_version: int = PROTOCOL_VERSION

    log_interval: Optional[float] = None

    @classmethod
    def Load(cls, path):
        with open(path, encoding="utf-8") as stream:
            values = parse_json(stream.read())
        try:
            result = cls(**{key: value for key, value in values.items() if key in cls.__dataclass_fields__})
        except TypeError as exc:
            raise ProtocolError("INVALID_FRAME", "Missing launch fields") from exc
        if result.log_interval is not None:
            try:
                if (type(result.log_interval) not in (int, float) or not math.isfinite(result.log_interval)
                        or not 0.1 <= result.log_interval <= 3600):
                    raise ValueError()
                result.log_interval = float(result.log_interval)
            except (ValueError, OverflowError, TypeError) as exc:
                raise ProtocolError("INVALID_FRAME", "Invalid log_interval") from exc
        if type(result.protocol_version) is not int or result.protocol_version != PROTOCOL_VERSION:
            raise ProtocolError("UNSUPPORTED_VERSION", "Unsupported protocol version")
        if not isinstance(result.session_mode, str) or result.session_mode not in {"live", "replay"}:
            raise ProtocolError("INVALID_FRAME", "Invalid session_mode")
        if not isinstance(result.capture_type, str) or result.capture_type not in {"BitBlt", "WindowsCapture", "Synthetic"}:
            raise ProtocolError("INVALID_FRAME", "Invalid capture_type")
        if type(result.hwnd) is not int or not -(2**63) <= result.hwnd < 2**63:
            raise ProtocolError("INVALID_FRAME", "Invalid hwnd")
        if result.hwnd == 0 and result.capture_type != "Synthetic" and result.session_mode != "replay":
            raise ProtocolError("INVALID_FRAME", "Live capture requires hwnd")
        if type(result.port) is not int or not 0 <= result.port <= 65535:
            raise ProtocolError("INVALID_FRAME", "Invalid port")
        if any(type(value) is not int or value not in (0, 1) for value in (result.can_hide_border, result.test_on_resize)):
            raise ProtocolError("INVALID_FRAME", "Invalid launch flag")
        for name in ("session_id", "client_type", "log_dir", "user_config_path"):
            if not isinstance(getattr(result, name), str):
                raise ProtocolError("INVALID_FRAME", "Invalid " + name)
        if not result.session_id.strip() or not result.client_type.strip():
            raise ProtocolError("INVALID_FRAME", "Empty session or client type")
        try:
            uuid.UUID(result.session_id)
        except ValueError as exc:
            raise ProtocolError("INVALID_FRAME", "Invalid session_id UUID") from exc
        return result
