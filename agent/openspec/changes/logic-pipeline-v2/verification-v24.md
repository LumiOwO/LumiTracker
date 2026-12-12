# Phase 9 (v2.4) Host Acceptance & Verification Report

Date: 2026-12-12. Branch: `feat/logic-pipeline-v2`. Baseline: `c532d6e`.

## Status

**PASS — All Phase 9 (v2.4) implementation, host build/test gates, 14-video regression, 7-tape zero-`cv2` replay, 4-generation bare-metal performance targets, and 2-pass staged Astra code review gates passed.**

Edits remain confined to the `logic-pipeline-v2` worktree. No `develop`, `backend-cv-optimization`, `_shared`, `cards/`, C# UI, or native launcher files were modified.

## Host Verification Gates (Post-Review Final Code)

| Gate | Command / Scope | Result |
| --- | --- | --- |
| Full Fast Suite | `cicd/scripts/verify.ps1 -Suite fast` (Debug/Release x64 MSBuild, C# xUnit, Main/OB `--smoke-resources`, wired Python suites incl. `test_v24_phase9.py` 34/34, Stage 1A) | **PASS** (Stage 1A: **157 PASS / 0 FAIL / 5 OBSERVED**) |
| Packaging Suite | `cicd/tests/test_packaging.py` (tooling Python with `py7zr`) | **14 / 14 PASS** |
| Database Builder | `watcher/test/test_database_builder.py` | **8 / 8 PASS** |
| Test Pipeline | `watcher/test/pipeline/test_pipeline.py` (incl. `TestSyntheticAuditAndSourceArt`) | **12 / 12 PASS** |
| Remote Media | `watcher/test/pipeline/test_remote_media.py` | **16 / 16 PASS** |
| Manifest Validate | `watcher/test/run_pipeline.py validate --all` | **180 / 180 PASS** |
| Deterministic 1x/2x Replay | `watcher/test/test_logic_pipeline_v2.py --replay` | **61 / 61 PASS** |
| Zero-`cv2` Tape Replay | 7 JSONL tapes (`sys.modules["cv2"] = None`, 18,328 frames) | **7 / 7 EXACT MATCH** in **1.21 s** |
| Architecture & Hygiene | `test_v23_architecture.py` (DAG, zero `from ..`, zero `cv2` in `logic/`), `git diff --check`, `state_machine.py` = **227 lines** | **PASS** |

## Apples-to-Apples 4-Generation Bare-Metal Benchmark

Same host, same bundled `python/python.exe`, single reused BGRA `slot` (matching production `FrameMailbox`), zero profiling/observer overhead, full native FPS (60fps sources unskipped). `v1.3.14` (`994491a`) was benchmarked from a read-only `git archive` against read-only `develop/assets/database`; `v2.1` (`f830f87`) and `v2.2` (`5530ade`) from read-only `git archive`.

| Video | Gen | Frames | Mean ms | P95 ms | P99 ms | Max ms | Mean FPS | 1% Low FPS | vs v2.4 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `!test0` (1080p 60fps) | `v1.3.14` | 4,754 | 4.145 | 6.72 | 7.64 | 25.03 | 241.3 | 112.7 | 2.32x slower |
| `!test0` (1080p 60fps) | `v2.1` | 4,754 | 2.961 | 7.36 | 12.11 | 44.32 | 337.7 | 61.2 | 1.65x slower |
| `!test0` (1080p 60fps) | `v2.2` | 4,754 | 2.874 | 7.05 | 12.40 | 32.04 | 347.9 | 61.6 | 1.61x slower |
| **`!test0` (1080p 60fps)** | **`v2.4 Final`** | **4,754** | **1.790** | **5.04** | **7.73** | **21.41** | **558.7** | **95.7** | **1.00x (PASS)** |
| `2024-06-28_2k` (2K 30fps) | `v1.3.14` | 12,522 | 4.730 | 7.32 | 7.98 | 26.86 | 211.4 | 113.8 | 2.65x slower |
| `2024-06-28_2k` (2K 30fps) | `v2.1` | 12,522 | 3.077 | 7.93 | 12.50 | 45.28 | 325.0 | 67.5 | 1.72x slower |
| `2024-06-28_2k` (2K 30fps) | `v2.2` | 12,522 | 3.193 | 8.21 | 12.83 | 47.20 | 313.2 | 64.1 | 1.79x slower |
| **`2024-06-28_2k` (2K 30fps)** | **`v2.4 Final`** | **12,522** | **1.788** | **5.76** | **7.86** | **19.74** | **559.3** | **108.9** | **1.00x (PASS)** |
| `!test1` (1080p 60fps) | `v2.4 Final` | 2,032 | 1.194 | 3.43 | 6.13 | 10.49 | 837.5 | 139.7 | 3.04x vs v1.3.14 |
| `!test2` (1080p 60fps) | `v2.4 Final` | 2,033 | 2.642 | 7.41 | 10.48 | 18.69 | 378.5 | 81.7 | 2.15x vs v1.3.14 |
| `!test3` (1080p 30fps) | `v2.4 Final` | 2,067 | 1.927 | 5.23 | 9.52 | 15.99 | 518.9 | 92.7 | 2.23x vs v1.3.14 |

## 14-Video Regression Summary (`v2.4 Final` vs `v2.2 5530ade`, 84,657 Native Frames)

- **Exact Event Parity**: **14 / 14 videos (`ev_eq = True`, 0 semantic event diffs)**.
- **Semantic Audit**:
  - `2024-06-28_2k`: **5 / 5** rapid elemental tunings (`MyDiscard(reason="tuned")`).
  - `BV19bCgzLEbo_full` (652s / 19,578 frames): **1 / 1** tuning (`card 44`) and **0** false positives (`1.204 ms` mean, `95.2` 1% Low FPS).
  - `clip_1610_replay`, `clip_zh_replay_1080p`, `clip_pc_720p`: **3 / 3** observer/replay latch, **2 / 2** observer tunings (`[0]`, `[278]`).
  - `clip_spectator_1080p`: **0** bogus `[-1]*5` flushes (`0.905 ms` mean, `144.6` 1% Low FPS).
  - All 14 videos exceed **73+ 1% Low FPS** (`73.0–144.6 FPS`).

## Two-Pass Staged Astra Review & Host Catch Triage

- **Host Leader Catches (Fixed)**:
  1. `_align_l2` flat-frame `-1.0` tie-break bug (`29 ms` spikes on `clip_jp_pvp_1080p` / `BV19bCgzLEbo` fade-ins) -> early return on zero norms & moving `scores[y, x] <= -1.0` above tie-breaking lifted `clip_jp_pvp_1080p` 1% Low FPS from `32.2 -> 115.9 FPS`.
  2. `_EnterSubstate` / `_ExitSubstate` missing `[GameState] old ---> new` debug logs -> restored without double-logging on preemption (`--replay` 61/61 PASS).
  3. `DirtyGate.Observe` spurious `_snapshots_dirty` invalidation on repeated non-negative observations + pre-game throttle plan thrash (`742 -> 62` rebuilds).
- **Staged Code Review Pass 1 (`01a26997-c2c3-70f2-95af-53588c7174d1`) — 0 P0, 3 P1**:
  - P1 #1 (Low-FPS `<= 15 FPS` peak shedding starving 6-slot `CharInGame`): **Accepted** — fixed via projected poll gap `(t - _last_poller_t) + frame_dt <= 0.08` + 14 FPS regression test.
  - P1 #2 (Idle Round polling suppressing changed ROIs on synthetic 217 ms banner): **Rejected (over-defense)** — real banners last 1.5–2.0s (0.75–1.0s at 2x); bypassing `Due()` on animated center boards regresses 2K latency by ~0.25 ms/f.
  - P1 #3 (In-flight frame emitting stale crossing-epoch telemetry): **Accepted** — scoped `_defer_fps_emit` inside `SessionController._ProcessFrame` with `finally` restoration so live sessions emit under `session.lock` in `_OnPacketCompletedLocked` while direct `OnFrameArrived()` callers remain unaffected.
- **Staged Code Review Pass 2A (resumed P0) & Pass 2B (cold full, `01a269a5-e9b4-75e0-8500-8866def8e41d`)**:
  - Pass 2A: **ZERO P0 ISSUES**.
  - Pass 2B: **ZERO P0 / P1 blockers**, 1 P2 doc mismatch (`spec.md:114` `0.067s -> 0.10s`) -> **Accepted** and reconciled.

Interactive report: `agent/temp/logic-v24-phase9-acceptance-report.html`.
