"""Dependencies owned by a single recognition engine."""

import copy
import logging

from watcher.engine import clock as default_clock
from watcher import config
from watcher.db import CardDatabase
from watcher.enums import EGameEvent
from watcher.cv.regions import RegionTable


class RuntimeContext:
    def __init__(self, cfg=None, regions=None, clock=None, event_sink=None, db=None, observer=None):
        self.cfg = copy.deepcopy(config.cfg) if cfg is None else cfg
        self.clock = default_clock if clock is None else clock
        self.event_sink = event_sink
        self.observer = observer
        self.regions = RegionTable() if regions is None else regions
        if self.regions.sink is None:
            self.regions.sink = self.LogWarningSink
        if self.regions.event_sink is None:
            self.regions.event_sink = self.EmitEvent
        self.db = CardDatabase(ctx=self) if db is None else db

    def Emit(self, level, payload):
        if self.event_sink is None:
            config._Log(getattr(logging, level.lower()), payload, None)
        elif callable(self.event_sink):
            self.event_sink(level, payload)
        else:
            self.event_sink.Receive(level, payload)

    def Log(self, level, message_dict=None, indent=None, **kwargs):
        if level == "DEBUG" and not self.cfg.DEBUG:
            return
        payload = {} if message_dict is None else dict(message_dict)
        payload.update(kwargs)
        if hasattr(self.event_sink, "EmitDiagnostic"):
            self.event_sink.EmitDiagnostic(level, payload)
        else:
            self.Emit(level, payload)

    def LogWarningSink(self, level, payload):
        self.Log(level, payload)

    def EmitEvent(self, event_type, **payload):
        if (not isinstance(event_type, EGameEvent) or event_type in (EGameEvent.Invalid, EGameEvent.LogFps)
                or "type" in payload):
            raise ValueError("Invalid event type or conflicting type field")
        if hasattr(self.event_sink, "EmitEvent"):
            self.event_sink.EmitEvent(event_type, payload)
        else:
            self.Emit("INFO", {"type": event_type.name, **payload})

    def EmitTelemetry(self, telemetry_type, **payload):
        if not isinstance(telemetry_type, EGameEvent) or telemetry_type != EGameEvent.LogFps or "type" in payload:
            raise ValueError("Invalid telemetry type or conflicting type field")
        if hasattr(self.event_sink, "EmitTelemetry"):
            self.event_sink.EmitTelemetry(telemetry_type, payload)
        else:
            self.Emit("INFO", {"type": telemetry_type.name, **payload})

    def LogDebug(self, message_dict=None, indent=None, **kwargs):
        self.Log("DEBUG", message_dict, indent, **kwargs)

    def LogInfo(self, message_dict=None, indent=None, **kwargs):
        self.Log("INFO", message_dict, indent, **kwargs)

    def LogWarning(self, message_dict=None, indent=None, **kwargs):
        self.Log("WARNING", message_dict, indent, **kwargs)

    def LogError(self, message_dict=None, indent=None, **kwargs):
        self.Log("ERROR", message_dict, indent, **kwargs)
