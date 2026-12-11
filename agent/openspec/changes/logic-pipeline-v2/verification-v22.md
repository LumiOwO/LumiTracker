# Logic Pipeline v2.2 Verification Summary (Phase 7)

## Scope Verified
- Base commit: rebased cleanly onto `feat/backend-cv-optimization` (`2f5460d`) -> `f830f87`.
- Complete `Detect (watcher/sensors/) <-> Logic (watcher/logic/)` two-layer decoupling with zero `cv2` imports in `watcher/logic/`.
- Audit defect fixes **A1–A4** and architectural/performance enhancements **B5–B8**.
- Unified 8-clip PC remote video manifest in nested `cards/testcases/` (`pack.json`, `cases/videos.json`, local copies + `.remote.json` sidecars in `media/remote/`; originals in `media/videos/` untouched; `cards/` nested repo kept uncommitted for human review).

## Automated Build & Test Gates (Final Post-Review Run)
- `cicd/scripts/verify.ps1 -Suite fast`: **PASS** (`Milestone verification: PASS`)
  - Debug & Release x64 MSBuild (all 8 projects including native C++ `LumiTracker.Launcher`)
  - Isolated C# xUnit (`dotnet test -p:LumiTestBuild=true`)
  - Main (`LumiTrackerApp`) & OB (`LumiTrackerOB`) `--smoke-resources`
  - All Python suites including `test_logic_engine_pure.py` (**18/18 PASS**, `'cv2' not in sys.modules`), `test_logic_pipeline_v2.py` (**60/60 PASS**, 1 skipped without `--replay`), `test_cv_tasks.py`, `test_center_layout.py` (47/47), `test_stage2_correctness.py` (14/14), `test_m5_threading.py` (42/42), `test_triple_buffer.py` (35/35), `test_backend_runtime.py` (69/69)
  - Stage 1A: **157 PASS, 5 OBSERVED, 0 FAIL**
- Host `test_pipeline.py`: **12/12 PASS**; `test_remote_media.py`: **16/16 PASS**
- `run_pipeline.py validate --all`: **180/180 PASS** (`exit 0`)
- `run_pipeline.py fetch --suite videos --offline`: **9 PASS (cached remote)**, 9 local SKIP
- `test_logic_pipeline_v2.py --replay` (5 core videos x 1x/2x full-frame): **59/59 PASS**

## Real-Video Regression & Peak-Flattening Results
- **14 real PC videos** (`!test0..3`, `BV19bCgzLEbo` 0..80s & full 652s, `clip_en_pvp`, `clip_jp_pvp`, `clip_1610_replay`, `clip_zh_replay`, `clip_up_pvp`, `clip_pc_720p`, `clip_spectator`, `2024-06-28` 2K):
  - Core 4 (`!test0..3`) 1x/2x exact bit-for-bit parity (`26/9/9/12` events).
  - `2024-06-28` (2560x1440): **5/5 rapid tunings** (`4.78 ms` mean, `12.66 ms` p95).
  - `BV19bCgzLEbo` full (652s / 19,578 frames): **`2.83 ms` mean, `5.90 ms` p95**, 1 true tuning (`神性之陨`), 0 false positives.
  - Replay observer auto-latch: **3/3 replays latched** (`clip_pc_720p`, `clip_1610_replay`, `clip_zh_replay`), **0/11 false latches** on self-POV/spectator clips.
  - Observer tuning verified: `clip_pc_720p @ 83.63s` (`割舍软弱之心`, id=278, 6/6 chars) and `clip_1610_replay @ 101.37s` (`唯此一心`, id=0), with `clip_zh_replay` 0 false tunings.
  - `clip_spectator_1080p`: **0 bogus `MyDrawn([-1]*5)`** emitted.
  - Post-review single-probe fix (`!test0`): mean `4.59 ms -> 4.33 ms` (`-5.7%`), p95 `9.99 ms -> 9.28 ms` (`-7.1%`).
- **1080p `CharInGame` fallback peak (same frame, same host)**:
  - Before (12-box burst): `15.230 ms` mean / `21.967 ms` peak (cold `~28.6 ms`).
  - After (2-box round-robin time-slice): `2.574 ms` mean / `4.236 ms` peak (**5.92x mean / 5.19x peak reduction**; 6/6 characters complete in `1.02 s`).
- **Zero-`cv2` JSONL `FrameObservation` tape replay**:
  - 100% exact event match with `'cv2' not in sys.modules` across `!test0` (`0.158s`), `!test1` (`0.062s`), `!test2` (`0.058s`), `BV19bCgzLEbo 0..80s` (`0.157s`), `clip_1610_replay` (`0.281s`), `clip_pc_720p` (`0.308s`), `clip_spectator_1080p` (`0.362s`).

## Astra Review Triage Summary
- **OpenSpec Reviews (Pass 1 + Parallel Pass 2)**: All verified architectural & lifecycle refinements incorporated (granular `dirty_invalidate` / `clear_card_backs` / `clear_tuning_state`, `obs.resized` marker, `OpPlayed` cooldown exclusion, same-frame raw-turn exception, lazy historical `DiceCount` badge ring, explicit legacy test migration).
- **Staged Code Reviews (Pass 1 + Parallel Pass 2)**:
  - **Accepted & Fixed (7 total)**: Pass 1 #1–#5 (probe deadline enforcement, History pending-vs-confirmed commit split, removing stale sensor `_best_snapshots`, `freeze_dice_entry_t` baseline anchor, idempotent `_Directive()` eliminating 2x departure probing), Pass 2 Track A P0 (excluding `snapshot_id=None` from `center_best_dists` + rollback bypass), Pass 2 Track B P1 #1 (resetting observer absence timer on single-frame recognition flicker).
  - **Rejected (1 total)**: Pass 2 Track B P1 #2 (multi-candidate observer tuning queue — rejected as over-defense because real Genshin TCG tuning cadence is >=1.40s / >=0.70s at 2x > 0.55s settle window, and overlapping same-slot dice transitions cannot be disambiguated cleanly).
