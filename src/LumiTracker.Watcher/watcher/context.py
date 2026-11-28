"""Dependencies owned by a single recognition engine."""

import copy
import logging

from . import clock as default_clock
from . import config
from .db import CardDatabase
from .regions import RegionTable


class RuntimeContext:
    def __init__(self, cfg=None, regions=None, clock=None, event_sink=None, db=None, observer=None):
        self.cfg = copy.deepcopy(config.cfg) if cfg is None else cfg
        self.clock = default_clock if clock is None else clock
        self.event_sink = event_sink
        self.observer = observer
        self.regions = RegionTable(sink=self.Emit) if regions is None else regions
        if self.regions.sink is None:
            self.regions.sink = self.Emit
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
        self.Emit(level, payload)

    def LogDebug(self, message_dict=None, indent=None, **kwargs):
        self.Log("DEBUG", message_dict, indent, **kwargs)

    def LogInfo(self, message_dict=None, indent=None, **kwargs):
        self.Log("INFO", message_dict, indent, **kwargs)

    def LogWarning(self, message_dict=None, indent=None, **kwargs):
        self.Log("WARNING", message_dict, indent, **kwargs)

    def LogError(self, message_dict=None, indent=None, **kwargs):
        self.Log("ERROR", message_dict, indent, **kwargs)
