"""Pixel-free slots for temporal arbitration."""

from __future__ import annotations

from enum import IntEnum
from dataclasses import dataclass, field
from datetime import datetime, timedelta


class EGameState(IntEnum):
    GameNotStarted = 0
    StartingHand = 1
    ActionPhase = 2
    NatureAndWisdom = 3


@dataclass
class StepContext:
    machine: object
    obs: object
    raw_turn: object
    directive: object
    resolve_preview: object = None
    signals: dict = field(default_factory=dict)


class LogicTracker:
    name: str = ""
    active_states: tuple[str, ...] | None = None

    def Reset(self, scope="match", directive=None):
        pass

    def OnStateChange(self, old_state, new_state, directive):
        pass

    def Step(self, ctx):
        pass

    def FillDirective(self, machine, directive):
        pass


class SubstateBase:
    name: str = ""
    paused_trackers: tuple[str, ...] = ()

    def ShouldEnter(self, ctx):
        return False

    def OnEnter(self, ctx):
        pass

    def Step(self, ctx):
        return False

    def OnExit(self, machine, directive, forced=False):
        pass

    def Reset(self, scope="match", directive=None):
        pass

    def FillDirective(self, machine, directive):
        pass


class ObservationClock:
    def __init__(self):
        self.t = 0.0
        self.now = datetime(2000, 1, 1)

    def Update(self, obs):
        self.t = obs.t
        self.now = datetime.fromisoformat(obs.now_iso) if obs.now_iso else datetime(2000, 1, 1) + timedelta(seconds=obs.t)

    def PerfCounter(self):
        return self.t

    def Now(self):
        return self.now
