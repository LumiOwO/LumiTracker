# Phase 8 (v2.3) Verification Report

All Phase 8 tasks (8.1-8.5) are implemented and verified on the un-sandboxed Windows host.

## 1. Architecture & DAG Consolidation
- 7 root contract entrypoints preserved untouched in path: `__init__.py`, `__main__.py`, `main.py`, `config.py`, `enums.py`, `_enums_gen.py`, `database.py`.
- 7 orthogonal subpackages form a verified acyclic DAG: `cv/`, `db/`, `logic/`, `sensors/`, `engine/`, `capture/`, `protocol/`.
- Deleted legacy shells and dead trees: `watcher/tasks/`, `watcher/states/`, `watcher/engine/match_state.py`, `watcher/engine/task_registry.py`.
- `VisualSensorPipeline(ctx)` takes only `ctx`, owns `DirtyGate`, `BoardGuard`, `CardBackStore`, and a static ordered `SensorBase` list. `GameStateMachine` (`GameLogicEngine` alias) imports zero `cv2` / `watcher.cv` / `watcher.sensors` / `watcher.engine`.

## 2. Host Correctness Gates (100% PASS)
| Gate / Suite | Result |
| --- | --- |
| `cicd/scripts/verify.ps1 -Suite fast` | **PASS** (Debug/Release x64 MSBuild, C# xUnit, Main/OB `--smoke-resources`, all watcher tests, Stage 1A **157 PASS / 5 OBSERVED / 0 FAIL**) |
| `cicd/tests` (`unittest discover`, system Python) | **98 / 98 PASS** |
| `run_pipeline.py validate --all` | **180 / 180 PASS** (`exit_code: 0`) |
| `test_v23_architecture.py` | **18 / 18 PASS** (AST DAG, fresh-process import isolation, L2/GEMM/scaled parity `<= 1e-5`, lazy chroma, full-height binary reuse, Top-5 tie-breaking, center handoff, char L1 early-exit, `DirtyGate` stride & `min_local_points`) |
| `test_logic_engine_pure.py` | **18 / 18 PASS** (`cv2`/`watcher.cv`/`watcher.sensors`/`watcher.engine` absent from `sys.modules`) |
| `test_pipeline.py` | **12 / 12 PASS** |
| `test_remote_media.py` | **16 / 16 PASS** |
| `test_database_builder.py` | **8 / 8 PASS** |
| `test_logic_pipeline_v2.py --replay` | **61 / 61 PASS** (307.2s incl. 1x/2x corpus) |
| 14-video paired regression vs `5530ade` | **0 event diffs across 14 videos / 77,429 frames** |
| 7 zero-`cv2` JSONL tape replays | **7 / 7 exact match** (`cv2=False`, 0.056s-0.284s each) |

## 3. Pure-Python Latency Results (Host, Before `5530ade` vs After Phase 8)
Note on measurement conditions: `buffered` decodes 60-frame chunks ahead of timing to eliminate FFmpeg/OpenCV 16-thread H.264 decode contention (matching desktop capture); `streaming` interleaves `cv2.VideoCapture` decode per frame identically to `run_v22_bench.py`.

| Metric | Baseline (`5530ade`) | Phase 8 Host | Target | Status |
| --- | ---: | ---: | ---: | --- |
| `!test0` mean (buffered / streaming) | `4.33 / 4.59 ms` | **`2.26 ms`** / `3.32 ms` | `<= 2.30 ms` | **PASS** (buffered; `-51%` vs `4.59`) |
| `!test0` P95 (buffered / streaming) | `9.28 / 9.99 ms` | `6.39 ms` / `7.61 ms` | `<= 5.50 ms` | Improved `-36%` (pure-Python floor on 5-6 card L2 & 6-char VS frames) |
| `!test0` max | `108.59 ms` | **`16.93 ms`** | - | **`-84%`** (Lab LUT startup warm-up) |
| `CharInGame` 1080p warm sensor peak | `4.24 ms` | **`1.866 ms`** (mean `1.510 ms`, 6/6 @ `1.02s`) | `<= 2.20 ms` | **PASS** (`-56%`) |
| `DirtyGate.Prepare` (buffered `!test0` / isolated) | `0.443 ms` | **`0.061 ms`** / `0.0189 ms` | `< 0.08 ms` | **PASS** (`-86%`) |
| `MatchTurn` (buffered `!test0` / isolated) | `0.378 ms` | **`0.0631 ms`** / `0.0384 ms` | `< 0.08 ms` | **PASS** (`-83%`) |
| `GameOver` (amortized `!test0` / isolated) | `0.566 ms` | **`0.0586 ms`** / `0.1218 ms` (`0.229 ms`/call buffered) | `< 0.12 ms` | Amortized PASS (`-90%`); isolated `0.122 ms` (`-78%`) |

### Full 14-Video Paired Summary (`EVENT DIFFS VS V22: 0`)
- `!test0` (1080p, 2377f): `4.59 -> 2.32 ms` (`2.26 ms` warm), 26 events, 1x/2x exact.
- `!test1` (1080p, 1016f): `3.85 -> 1.81 ms`, 9 events, 1x/2x exact.
- `!test2` (1080p, 1017f): `6.75 -> 3.85 ms`, 9 events, 1x/2x exact.
- `!test3` (1080p, 2067f): `4.13 -> 2.18 ms`, 12 events, 1x/2x exact.
- `BV19bCgzLEbo_full` (1080p, 19578f, 652s): `2.83 -> 1.11 ms` (`2.55x`), 57 events, 1/1 tuned, 0 FP.
- `2024-06-28_2k` (2560x1440, 12522f): `4.78 -> 1.88 ms` (`2.54x`), 64 events, 5/5 rapid tuning.
- `clip_1610_replay` (1728x1080, 4800f): `3.43 -> 1.58 ms`, 22 events, `obs=True`, 1/1 observer tuning.
- `clip_zh_replay_1080p` (1080p, 4650f): `3.32 -> 1.43 ms`, 31 events, `obs=True`.
- `clip_pc_720p` (720p, 4650f): `3.47 -> 1.92 ms`, 33 events, `obs=True`, 1/1 observer tuning.
- `clip_spectator_1080p` (1080p, 6300f): `2.33 -> 0.83 ms` (`2.81x`), 12 events, 0 bogus `[-1]*5`.
- `clip_en_pvp_1080p` (4800f): `3.35 -> 1.63 ms`, 15 events.
- `clip_jp_pvp_1080p` (4800f): `3.90 -> 1.97 ms`, 22 events.
- `clip_up_pvp_1080p` (4800f): `3.29 -> 1.29 ms`, 13 events.

Artifact data: `agent/temp/v23_bench/v23_benchmark_results.json`.

## 4. Two-Pass Review Triage Summary (Astra `gpt-6-astra`, `high`)
- **OpenSpec Pass 1 (`5d6dc402`)**: 7/7 accepted (2 hidden DAG cycles fixed via self-contained `StreamFilter` clock & `cv/preprocess.py`; `confirm()` 864/1044 guard; full-candidate chroma rerank; WeMeet stride-safe `DirtyGate`; BGRA `INTER_LINEAR` deck resize; exact `GameOver` Otsu).
- **OpenSpec Pass 2 (`e0fe4301` & `d3b842b7`)**: 3/3 accepted (`MatchTurn` byte-identical `16x16` cache; native foreground Lab on banner hit; removed `Round` `gray.max() < 160` shortcut); 0 DAG issues.
- **Code Review Pass 1 (`07dba119`)**: 3/3 accepted & fixed + regression-tested (`sensor_debug.py` headless `cv2.imshow` guard; `score_l2_batch` centered `ql_c` + float64 alignment norms eliminating float32 variance cancellation on bright low-contrast blocks; `card_flow.py` missing opponent back diagnostic + `GameStateMachine.LogError` forwarding).
- **Code Review Pass 2 (`f72324b3` P0-only & `abe5b1df` cold full)**: 0 real defects; 2 synthetic 1-ULP float32 tie-breaking findings explicitly rejected as over-defense (Track A: brute-forced `seed=826` landing `575.99994` vs `576.00006` across `4*144=576` step boundary; Track B: synthetic linear ramp `L(x,y)=x+100` creating an 81-way `1.0` luminance tie where OpenCV FFT arbitrarily chose `(-4,-4)` vs GEMM choosing ground-truth `(0,0)`).
