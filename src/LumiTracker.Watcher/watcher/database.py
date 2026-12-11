"""Compatibility imports; database generation is an explicit offline command."""

from .db import CardDatabase as Database
from watcher.cv.image_io import LoadImage, SaveImage

__all__ = ["Database", "LoadImage", "SaveImage"]


if __name__ == "__main__":
    import runpy
    from pathlib import Path

    script = Path(__file__).resolve().parents[3] / "cicd/card_studio/build_database.py"
    if not script.is_file():
        raise FileNotFoundError("Offline database builder requires a source checkout")
    runpy.run_path(str(script), run_name="__main__")
