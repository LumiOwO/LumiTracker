"""Lossless observation recording and deterministic replay without visual dependencies."""

import json

from watcher.logic import GameStateMachine
from .observation import FrameObservation


class TapeWriter:
    def __init__(self, path):
        self.stream = open(path, "w", encoding="utf-8")

    def __call__(self, obs):
        self.Write(obs)

    def Write(self, obs):
        self.stream.write(json.dumps(obs.to_dict(), separators=(",", ":"), allow_nan=False) + "\n")

    def Close(self):
        self.stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.Close()


def read_tape(path):
    with open(path, encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield FrameObservation.from_dict(json.loads(line))


def replay_tape(tape_path, observer_mode="auto"):
    engine = GameStateMachine(observer_mode=observer_mode)
    events = []
    for obs in read_tape(tape_path):
        resolved = obs.resolved_tuning_preview
        origin = obs.resolved_entry_origin
        emitted, _ = engine.Step(
            obs,
            resolve_preview=lambda *args, **kwargs: -1 if resolved is None else resolved,
            resolve_entry=(lambda *args, **kwargs: origin) if origin is not None else None,
        )
        events.extend(emitted)
    return events
