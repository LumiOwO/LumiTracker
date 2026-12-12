# Phase 10 (v2.5) Verification Report

- **Branch**: `feat/logic-pipeline-v2` (base `d6435bc`)
- **Worktree**: `logic-pipeline-v2` (`develop`, `backend-cv-optimization`, `_shared` untouched; `cards/` nested repo left uncommitted for human review; commercial font double-gitignored and untracked)
- **Database Schema**: `DESCRIPTOR_VERSION = 3` (11 arrays in `templates.npz`, pure semantic `cv_meta["control_groups"]` + `cv_meta["control_texts"]`, zero `ctrls`/`ctrls_bits`/`digits_bits`/`control_names`/`EAnnType`/`ECtrlType`/`annoy`)

## 1. Host Build, Test & Determinism Gates

| Gate | Command / Scope | Result |
| --- | --- | --- |
| Cold DB v3 Determinism | 2x `python -B cicd/card_studio/build_database.py --cards-dir cards --assets-dir assets --repo-root .` | **PASS** — byte-identical SHA-256 (`db.json`: `35E87867...8603A688`, `templates.npz`: `37D25F19...4AAF8EF91`) |
| Full MSBuild + xUnit + Smoke + Python + Stage 1A | `cicd/scripts/verify.ps1 -Suite fast` (Debug & Release x64, `dotnet test -p:LumiTestBuild=true` incl. `EnumParityTests`, Main/OB `--smoke-resources`, all Python unit suites incl. `test_database_builder.py` on bundled Python & `test_v25_phase10.py` 11/11 on tooling Python, `cicd/tests/*` incl. `test_packaging.py` 14/14, `validate --all` 180/180, Stage 1A `fast`) | **PASS** — Stage 1A **157 PASS / 0 FAIL / 5 OBSERVED**, `audit-runtime` **741/741 matched (0 mismatched)**, `inline_controls` min separation `92.56` (`pair_count=2`, `close_pairs=[]`), `controls` `[1, 3]` marked `same_identity=True` |
| Deterministic 1x/2x Corpus Replay | `.\python\python.exe -B src/LumiTracker.Watcher/watcher/test/test_logic_pipeline_v2.py --replay` | **PASS** — **61/61 OK** |
| Real-Art `1.20x` Enlargement Recall | 489 real action cards resized to `144x216` + `1.20x` warp | **PASS** — **367/489** (exceeds `v2.4` HEAD's `362/489`) |
| Zero-`cv2` JSONL Observation Tapes | 7 recorded JSONL tapes replayed via `watcher.logic.tape.replay_tape` | **PASS** — **7/7 exact event payload match** |
| SVG Reference Fidelity | `test_svg_reference_fidelity` (`history`, `tuning_chevron`, `my_turn`, `op_turn` vs original PNGs) | **PASS** — all 4 `>= 0.973` correlation (`0.9770 / 0.9787 / 0.9850 / 0.9731`) |

## 2. Five Core Four-Generation Bare-Metal Targets (`v1.3.14` vs `v2.4` vs `v2.5`)

Methodology: fresh subprocess per video, full native FPS (60 fps unskipped / 30 fps native), reused BGRA slot, zero profiler, out-of-band GC, `import watcher` single-threaded BLAS defaults. Target: both `1% Low ms` and `Max ms` strictly below `min(v1.3.14, 16.67 ms)` with no mean regression vs `v2.4`.

| Video | v1.3.14 Mean | v2.4 Mean | **v2.5 Mean** | v2.5 1% Low ms | Target 1% Low | v2.5 Max ms | Target Max | Verdict |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| `!test0` (1080p 60fps) | 4.145 ms | 1.790 ms | **1.677 ms** | **8.214 ms** | < 8.872 ms | **9.571 ms** | < 12.548 ms | **PASS** |
| `!test1` (1080p 60fps) | 3.627 ms | 1.194 ms | **1.147 ms** | **6.309 ms** | < 8.165 ms | **7.133 ms** | < 8.310 ms | **PASS** |
| `!test2` (1080p 60fps) | 5.676 ms | 2.642 ms | **2.425 ms** | **7.797 ms** | < 14.123 ms | **9.048 ms** | < 16.670 ms | **PASS** |
| `!test3` (1080p 30fps) | 4.306 ms | 1.927 ms | **1.889 ms** | **8.032 ms** | < 9.116 ms | **9.356 ms** | < 11.149 ms | **PASS** |
| `2024-06-28_2k` (2K 30fps) | 4.730 ms | 1.788 ms | **1.669 ms** | **7.793 ms** | < 8.787 ms | **10.660 ms** | < 10.923 ms | **PASS** |

- **14/14 Real PC Videos Event Parity**: 11/14 exact event sequence match vs `v2.4`, plus 3/14 (`BV19bCgzLEbo_0_80`, `BV19bCgzLEbo_full`, `clip_up_pvp_1080p`) 100% identical event multiset where the new SVG `history_icon` ZNCC matcher accurately detects the true post-mulligan History button under Bilibili's watermark 4–10s earlier than legacy PHash (emitting the exact same 5-card `MyDrawn` before `Round 1` instead of waiting for `Round 1`). Observer mode flags match 14/14; `BV19bCgzLEbo_full` 1/1 tuning zero false positives; `2024-06-28_2k` 5/5 rapid tuning; `clip_spectator_1080p` 0 `[-1]*5` flushes.

## 3. Two-Pass Staged Code Diff Review (`gpt-6.3-astra`, `high`, non-fast)

- **Pass 1** (thread `01a26b75-6e46-7493-849c-8f5220b3dac3`): 12 findings (`R1-1..R1-12`).
  - **Accepted (10)**: `R1-2` (removed buggy `< 0.68` L2 cap in zoom retry), `R1-4` (real `inline_controls` pairwise audit), `R1-5` (strict local `text_specs.json` & `icons/*.svg` requirement), `R1-6` (indistinguishable/tofu-box font rejection), `R1-7` (`digits_glyphs.copy()` in `test_pipeline.py`), `R1-8` (portable self-contained ASCII synthetic fixtures, no hardcoded drive paths, `test_database_builder.py` on bundled Python), `R1-9` (semantic `control_groups` identities in `audit_database` + `cosine_distance` in `viewer.html`), `R1-10` (dropped `annoy`/`.ann` from `agent/README.md` & `agent/card-update.md`), `R1-11` (consolidated `BannerControlSensor` lifecycle), `R1-12` (restored `numpy` fixtures in `test_packaging.py`).
  - **Rejected (2)**: `R1-1` (stateful post-disappearance crop buffer for non-gameplay 100 ms 10-card flashes = over-design), `R1-3` (deferred/truncated superset veto for synthetic occluded-slot fixture = over-defense).
- **Pass 2A** (resumed thread `01a26b75-6e46-7493-849c-8f5220b3dac3`, P0-only) + **Pass 2B** (cold-start thread `01a26b87-a55f-7c51-8c37-c092291f2d2d`, full review): 8 findings (`R2A-1`, `R2B-1..R2B-7`).
  - **Accepted (7)**: `R2A-1`/`R2B-1` (two-stage 5-candidate `scale=1.20` zoom retry preserving rank 3–5 enlarged cards + scaled-mask `@lru_cache`), `R2B-2` (non-starving floor `>= 1` fresh slot when `confirmed_count < 2`), `R2B-4` (added `numpy`/`opencv-python-headless` to tooling verification docs), `R2B-5` (within-group duplicate text deduplication + cross-group duplicate rejection), `R2B-6` (aligned `INLINE_NAMES` IDs `1=HISTORY, 2=MY_TURN, 3=OP_TURN, 4=TUNING_CHEVRON` across detector and audit), `R2B-7` (updated remaining active CLI/README/viewer ANN/Hamming wording).
  - **Rejected (1)**: `R2B-3` (same over-defense as `R1-3`).
