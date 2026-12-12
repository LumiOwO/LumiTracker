"""Test drivers that join production sensors and scalar logic explicitly."""

from watcher.enums import ETurn
from watcher.logic import FrameObservation, SensorDirective, StepContext


def flush_events(manager):
    events, manager.logic._events = manager.logic._events, []
    manager.EmitEvents(events)


def played_tick(manager, played, frame, raw_turn=ETurn.Null):
    engine = manager.logic
    t = manager.ctx.clock.PerfCounter()
    obs = FrameObservation(t, turn_raw=raw_turn.name)
    engine.clock.Update(obs)
    sensor = manager.sensors.my_played if played.expected_turn == ETurn.My else manager.sensors.op_played
    field = sensor.side
    directive = SensorDirective(state_name="ActionPhase", need_turn=False,
                                idle_flags={field: played.filter.IsIdle()})
    setattr(directive, "need_" + field, played.Mode(raw_turn) is not None)
    sensor.Sense(frame, t, directive, obs)
    played.Observe(getattr(obs, field), raw_turn)
    flush_events(manager)


def characters_tick(manager, sensor, frame):
    engine = manager.logic
    t = manager.ctx.clock.PerfCounter()
    obs = FrameObservation(t)
    engine.clock.Update(obs)
    directive = SensorDirective(char_mode="ingame" if engine.game_started else "none",
                                unknown_char_slots=tuple(i for i, card in enumerate(engine.trackers["Characters"].characters) if card < 0))
    sensor.Sense(frame, t, directive, obs)
    engine.trackers["Characters"].Step(StepContext(engine, obs, engine.turn, directive))
    flush_events(manager)
