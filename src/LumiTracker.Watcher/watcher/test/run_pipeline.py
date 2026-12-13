"""Launch with bundled python.exe -E -B from any working directory."""

import os
import sys
from pathlib import Path


def bootstrap():
    entry = Path(__file__).resolve()
    for index in range(1, len(sys.argv)):
        flag, separator, value = sys.argv[index].partition("=")
        if flag in {"--pack", "--run", "--expectations", "--base", "--target", "--review", "--media-config", "--tape-dir"}:
            position = index if separator else index + 1
            if position < len(sys.argv):
                value = value if separator else sys.argv[position]
                if not value.startswith("--"):
                    sys.argv[position] = (flag + "=" if separator else "") + str(Path(value).absolute().resolve())
    sys.path[:0] = [str(entry.parents[2]), str(entry.parent)]
    for var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ.setdefault(var, "1")
    os.chdir(entry.parents[4])
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


if __name__ == "__main__":
    bootstrap()
    from pipeline.runner import main
    raise SystemExit(main())
