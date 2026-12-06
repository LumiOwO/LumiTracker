"""Deterministic LumiTracker TCG card update pipeline."""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def studio_runtime_dir(repo_root=REPO_ROOT):
    return Path(repo_root).resolve() / "temp/card_studio"


STUDIO_RUNTIME_DIR = studio_runtime_dir()
DEFAULT_UPDATES_ROOT = STUDIO_RUNTIME_DIR / "updates"
DEFAULT_LOGS_DIR = STUDIO_RUNTIME_DIR / "logs"
DEFAULT_INSTANCE_FILE = STUDIO_RUNTIME_DIR / "instance.json"
