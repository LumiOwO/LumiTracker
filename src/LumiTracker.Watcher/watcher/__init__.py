"""LumiTracker visual recognition and game-state watcher package."""

import os

# Small per-frame matrix ops run faster and avoid multi-thread spinlock stalls
# alongside the game when BLAS stays single-threaded.
for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_var, "1")
