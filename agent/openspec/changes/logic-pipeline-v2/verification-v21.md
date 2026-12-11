# Logic Pipeline v2.1 (Phase 6) Final Verification

## Scope

Final uncontended acceptance after completing Phase 6 (tasks 6.1-6.6), the `pw<=48` BGR flip-probe downsampling + identical-back deduplication speedup, the `down_glide = 0.55` wide-hand threshold update, and the Stage 1 Staged Code Review P0 fix (`card_flow.py` wholly occluded departure protection).

## Unit & Replay Gates

- `python -E -B src/LumiTracker.Watcher/watcher/test/test_logic_pipeline_v2.py`: **47 tests ran, 46 passed, 1 opt-in replay skipped (`OK`, 2.491s)**.
- `python -E -B src/LumiTracker.Watcher/watcher/test/test_logic_pipeline_v2.py --replay`: **100% 1x/2x parity across all 5 core corpus clips (`!test0..3`, `BV19bCgzLEbo` interval `[44]`)**.
- Non-WPF xUnit (`LumiTracker.Tests` with `-p:LumiTestBuild=true`): **195/195 passed**.
- Full host fast verification (`cicd/scripts/verify.ps1 -Suite fast`): re-run as final host gate after Stage 2 parallel staged code review.

## Uncontended BEFORE (v2.0) vs AFTER (v2.1 Final) Benchmarks

Run via `python -E -B agent/temp/run_v21_full_acceptance.py` on uncontended CPU (machine-readable artifacts: `agent/temp/v21_before_baseline.json`, `agent/temp/v21_after_baseline.json`, `agent/temp/v21_full_acceptance.json`).

### 1. Idle Microbenchmark (`BoardGuard` + `ElementalTuning`, `< 0.015 ms` target)

| Resolution | BEFORE Total (ms) | AFTER `BoardGuard` (ms) | AFTER `Tuning` (ms) | AFTER Total (ms) | Delta | Status |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `1280x720` | `0.01271` | `0.00365` | `0.00860` | `0.01225` | `-3.6%` | PASS |
| `1920x1080` | `0.01288` | `0.00377` | `0.00869` | `0.01246` | `-3.3%` | PASS |
| `1728x1080` (`16:10`) | `0.01287` | `0.00376` | `0.00867` | `0.01243` | `-3.4%` | PASS |
| `2560x1440` | `0.01302` | `0.00382` | `0.00907` | `0.01289` | `-1.0%` | PASS |
| `3840x2160` | `0.01349` | `0.00378` | `0.00891` | `0.01269` | `-5.9%` | PASS |

### 2. All 11 PC Clips — Accuracy, Parity & Frame Timing (1x, Full-Frame 2x, 30 Hz Virtual-Time 2x)

| Clip | 1x Events | Full-Frame 2x (`step=1`) | 30 Hz VT 2x (`step=2`) | BEFORE Mean (ms) | AFTER Mean (ms) | Mean Delta | BEFORE P95 (ms) | AFTER P95 (ms) | AFTER Max FPS | Errors |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `!test0.mp4` | 26 | 26 (`PASS`) | 26 (`PASS`) | `3.868` | `3.521` | `-9.0%` | `8.69` | `8.07` | `284.0` | 0 |
| `!test1.mp4` | 9 | 9 (`PASS`) | 9 (`PASS`) | `2.565` | `2.391` | `-6.8%` | `6.90` | `6.50` | `418.2` | 0 |
| `!test2.mp4` | 9 | 9 (`PASS`) | 9 (`PASS`) | `5.099` | `4.809` | `-5.7%` | `14.76` | `14.04` | `207.9` | 0 |
| `!test3.mp4` | 12 | 12 (`PASS`) | 11 (`step=2` 1-frame flip drop) | `3.963` | `3.689` | `-6.9%` | `9.54` | `8.98` | `271.1` | 0 |
| `clip_en_pvp_1080p.mp4` | 15 | 14 (`OpPlayed 61` 0.095s<0.10s) | 15 (`PASS`) | `3.162` | `3.039` | `-3.9%` | `9.85` | `9.64` | `329.0` | 0 |
| `clip_jp_pvp_1080p.mp4` | 22 | 21 (`[411]` 3-frame flash) | 21 (`[411]` 1-frame @ `step=2`; `[438]` PASS) | `3.826` | `3.614` | `-5.5%` | `8.92` | `8.59` | `276.7` | 0 |
| `clip_1610_replay_1728x1080.mp4` | 21 | 22 (`[432]` boon split) | 21 (`PASS`) | `3.204` | `3.014` | `-5.9%` | `6.54` | `6.33` | `331.7` | 0 |
| `clip_zh_replay_1080p.mp4` | 31 | 30 (`[165,414]` 2-frame flash) | 30 (`[165,414]` 1-frame @ `step=2`; `MyDiscard` PASS) | `3.135` | `2.959` | `-5.6%` | `6.74` | `6.60` | `337.9` | 0 |
| `clip_up_pvp_1080p.mp4` | 13 | 13 (`PASS`) | 13 (`PASS`) | `3.286` | `2.930` | `-10.9%` | `6.81` | `5.98` | `341.3` | 0 |
| `clip_pc_720p.mp4` | 32 | 32 (`PASS`) | 32 (`PASS`) | `0.569` (locked 0 ev) | `2.966` (active 32 ev) | recovered | `0.79` | `5.73` | `337.1` | 0 |
| `clip_spectator_1080p.mp4` | 13 | 13 (`PASS`) | 13 (`PASS`) | `2.105` | `1.989` | `-5.5%` | `5.09` | `4.77` | `502.7` | 0 |

### 3. Full 652s `BV19bCgzLEbo_1080p.mp4` Live Tuning Audit

- `19,578` frames processed at `2.501 ms/frame` (`399.8 FPS`), `57` events, **`0` errors**, **`1/1` live tuning confirmed (`[44]` `神性之陨` @ `t=68.533s`, `reason="tuned"`)**, **`0` false positives**.

### Key Stability Improvements Verified

1. **10/10 already-active clips AND 5/5 idle resolutions are faster than BEFORE** (`-3.9%` to `-10.9%` lower mean frame time, lower P95 on every active clip).
2. **`clip_pc_720p.mp4` recovered from 0/32 events (`GameNotStarted` lockup) to 32/32 identical events** across 1x, full-frame 2x, and 30 Hz VT 2x (`337.1 FPS`).
3. **All real-world 1x `CardFlow` misclassifications eliminated**: `clip_jp_pvp` `[494]` & `[438]` corrected from false `OpCreateDeck` to `MyCreateHand`; `clip_up_pvp` spurious `MyCreateDeck([480])` removed and `[443]` corrected from `MyCreateDeck` to `MyDrawn`; `clip_spectator` bogus Round-11 `MyDrawn([-1]*5)` removed.
4. **Curated 30 Hz VT 2x parity jumped from `2/7` (BEFORE) to `5/7` (AFTER)**, with the only 2 omitted flashes (`clip_jp_pvp [411]` 3f, `clip_zh_replay [165,414]` 2f) intentionally protected by the mandatory `min_frames = 2` single-frame noise-immunity floor.
