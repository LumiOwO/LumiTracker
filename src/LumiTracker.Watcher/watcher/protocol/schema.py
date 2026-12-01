"""Version 1 envelopes and launch configuration, without transport dependencies."""

import json
import math
import re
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


def _finite_float(value, name, minimum=0.0, maximum=None, exclusive_minimum=False):
    try:
        if type(value) not in (int, float):
            raise ValueError()
        result = float(value)
        if (not math.isfinite(result) or result < minimum
                or (exclusive_minimum and result == minimum)
                or (maximum is not None and result > maximum)):
            raise ValueError()
        return result
    except (ValueError, OverflowError, TypeError) as exc:
        raise ProtocolError("INVALID_FRAME", "Invalid " + name) from exc


def _video_resolution(value):
    if value is None:
        return None
    if isinstance(value, str):
        presets = {"720p": (1280, 720), "1080p": (1920, 1080),
                   "2k": (2560, 1440), "4k": (3840, 2160)}
        if value in presets:
            return presets[value]
        match = re.fullmatch(r"([0-9]+)x([0-9]+)", value)
        if match is None:
            raise ProtocolError("INVALID_FRAME", "Invalid video resolution")
        try:
            value = [int(match.group(1)), int(match.group(2))]
        except ValueError as exc:
            raise ProtocolError("INVALID_FRAME", "Invalid video resolution") from exc
    if (not isinstance(value, list) or len(value) != 2
            or any(type(size) is not int or size < 2 or size % 2 for size in value)):
        raise ProtocolError("INVALID_FRAME", "Invalid video resolution")
    return tuple(value)


def _video_config(value):
    defaults = {"path": "", "playback": "realtime", "delivery_mode": "pull",
                "resolution": None, "resize_at": [], "source_fps": None,
                "callback_gap_ms": 0.0, "stall_at": [], "preload_frames": 0,
                "duration_s": None, "loop": False}
    if not isinstance(value, dict) or any(key not in defaults for key in value):
        raise ProtocolError("INVALID_FRAME", "Invalid video fields")
    result = {**defaults, **value}
    if not isinstance(result["path"], str) or not result["path"].strip():
        raise ProtocolError("INVALID_FRAME", "Video requires a non-empty path")
    for key, choices in (("playback", ("realtime", "fast_forward")),
                         ("delivery_mode", ("pull", "push"))):
        if result[key] not in choices:
            raise ProtocolError("INVALID_FRAME", "Invalid video " + key)
    result["resolution"] = _video_resolution(result["resolution"])
    if result["source_fps"] is not None:
        result["source_fps"] = _finite_float(result["source_fps"], "source_fps", 0.1, 1000)
    result["callback_gap_ms"] = _finite_float(result["callback_gap_ms"], "callback_gap_ms", 0, 5000)
    if result["duration_s"] is not None:
        result["duration_s"] = _finite_float(result["duration_s"], "duration_s", exclusive_minimum=True)
    if type(result["preload_frames"]) is not int or not 0 <= result["preload_frames"] <= 600:
        raise ProtocolError("INVALID_FRAME", "Invalid preload_frames")
    if type(result["loop"]) is not bool:
        raise ProtocolError("INVALID_FRAME", "Invalid video loop")
    for key, field_name in (("resize_at", "resolution"), ("stall_at", "duration_s")):
        if not isinstance(result[key], list):
            raise ProtocolError("INVALID_FRAME", "Invalid " + key)
        entries = []
        for entry in result[key]:
            if not isinstance(entry, dict) or set(entry) != {"at_s", field_name}:
                raise ProtocolError("INVALID_FRAME", "Invalid " + key + " entry")
            at_s = _finite_float(entry["at_s"], key + ".at_s")
            field_value = (_video_resolution(entry[field_name]) if field_name == "resolution" else
                           _finite_float(entry[field_name], key + ".duration_s", exclusive_minimum=True))
            entries.append({"at_s": at_s, field_name: field_value})
        result[key] = sorted(entries, key=lambda entry: entry["at_s"])
    if result["playback"] == "fast_forward" and (result["callback_gap_ms"] > 0 or result["stall_at"]):
        raise ProtocolError("INVALID_FRAME", "Fast-forward playback does not support realtime faults")
    return result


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
    video: Optional[dict] = None

    @classmethod
    def Load(cls, path):
        with open(path, encoding="utf-8") as stream:
            values = parse_json(stream.read())
        try:
            result = cls(**{key: value for key, value in values.items() if key in cls.__dataclass_fields__})
        except TypeError as exc:
            raise ProtocolError("INVALID_FRAME", "Missing launch fields") from exc
        if result.log_interval is not None:
            result.log_interval = _finite_float(result.log_interval, "log_interval", 0.1, 3600)
        if type(result.protocol_version) is not int or result.protocol_version != PROTOCOL_VERSION:
            raise ProtocolError("UNSUPPORTED_VERSION", "Unsupported protocol version")
        if not isinstance(result.session_mode, str) or result.session_mode not in {"live", "replay"}:
            raise ProtocolError("INVALID_FRAME", "Invalid session_mode")
        if (not isinstance(result.capture_type, str)
                or result.capture_type not in {"BitBlt", "WindowsCapture", "Synthetic", "VideoFile"}):
            raise ProtocolError("INVALID_FRAME", "Invalid capture_type")
        if result.capture_type == "VideoFile":
            if result.session_mode != "live":
                raise ProtocolError("INVALID_FRAME", "VideoFile requires live session_mode")
            result.video = _video_config(result.video)
        elif result.video is not None:
            raise ProtocolError("INVALID_FRAME", "video requires VideoFile capture")
        if type(result.hwnd) is not int or not -(2**63) <= result.hwnd < 2**63:
            raise ProtocolError("INVALID_FRAME", "Invalid hwnd")
        if result.hwnd == 0 and result.capture_type not in {"Synthetic", "VideoFile"} and result.session_mode != "replay":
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
