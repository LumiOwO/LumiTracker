"""Inspect the production visual sensor on a supplied frame."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from watcher.test.sensor_debug import inspect_sensor


if __name__ == "__main__":
    inspect_sensor("game_start")
