# Tasks: Backend CV Optimization

## Phase 0: Alignment & Environment Prep (Completed)
- [x] Confirm **B-D1**: Keep and fix WeMeet `OnResize(..., ratio_type)` + `_ResizeCardBacks`.
- [x] Confirm **B-D2**: Time-window weighted `StreamFilter` (`Default` / `Round` / `Fast` profiles) + 20/30/50 FPS cross-regression.
- [x] Confirm **B-D3**: Zero-Annoy 3-Layer Lab CV architecture (including exact NumPy Hamming for `ctrls` + `digits`), no hard cost filter, packed vectorized Dirty-ROI gating + multi-rate scheduling + `LANCZOS4` removal.
- [x] Download 1080p 7.2 gameplay reference `BV19bCgzLEbo_1080p.mp4` into `agent/temp/` (preserving `bili_cookies.txt`).
- [x] Replace `cards/` junction with an isolated branch-local copy (`develop/cards` untouched).
- [x] Capture Stage 1A BEFORE baseline (`--suite all --benchmark`) and `BV19bCgzLEbo` baseline event log.

## Phase 1: Deterministic DB Build & Stage 2 Correctness Fixes
- [x] Update `cicd/card_studio/build_database.py` `CreateAndSaveAnn` with fixed seed (`DEFAULT_ANN_SEED`) and `n_jobs=1`; add SHA-256 determinism test in `test_database_builder.py`.
- [x] Fix `StartingHand`/`ActionPhase` `CardBack` continuity (`states/action_phase.py`, `tasks/card_flow.py`).
- [x] Fix `OpCharacters` completion-order drop (`tasks/characters.py`), preserving 6-ID payload and AST event fixtures.
- [x] Fix `CardFlow` idle `card_recorder` leak, quality-weighted voting, weak-outlier rejection, and representative distance forwarding (`tasks/card_flow.py`).
- [x] Fix WeMeet `OnResize(..., ratio_type)` + shared `_ResizeCardBacks` (`engine/frame_manager.py`) and update `test_runtime.py`.
- [x] Add `src/LumiTracker.Watcher/watcher/test/test_stage2_correctness.py` (wired into `cicd/scripts/verify.ps1`).

## Phase 2: FPS-Independent Time-Based Event Filtering
- [x] Implement `ctx.clock.PerfCounter()` rolling time-window weighted `StreamFilter` (`max_dt=0.10s`, `min_frames>=2`, real-second `T_leave`, `PrevSignalHasLeft()`, `IsIdle()`, non-sticky strictness) with `Default` / `Round` / `Fast` profiles across all task callers.
- [x] Add `src/LumiTracker.Watcher/watcher/test/test_stream_filter.py` (wired into `verify.ps1`) verifying 20/30/50/60 FPS invariance, single-frame lag spike rejection, and cooldown accuracy.
- [x] Verify cross-FPS (`20 / 30 / 50 Hz`) semantic event invariance on Stage 1A videos.

## Phase 3: Region & Crop Calibration (Stage 3)
- [x] Calibrate `assets/regions.json` for `16:10` (`Round`, `Phase`), `64:27` & `43:18` (`History`), `12:5` (`Phase`), and resolve `phase-action-zh` & `CenterCropTask` alignment while strictly preserving C# `RegionUtils` 4-float schema.
- [x] Calibrate `CharInGame` and `CharMargin` for `E16_10`, `E64_27`, `E43_18`, and `E12_5` against real gameplay character bounds, retaining `E16_9` geometry and the 4-float schema.
- [x] Promote verified fixed `XFAIL` cases in branch-local `cards/testcases/cases/*.json` and verify zero regressions across all 162 `fast` cases.

### Checkpoint A verification notes

Checkpoint A is **APPROVED by the Leader**. Host verification passed `test_pipeline` (11/11) and `cicd/tests`, confirmed 156 PASS / 1 XFAIL / zero FAIL/ERROR/XPASS, 741/741 source-art matches, and identical 20/30/50 Hz event sequences within 0.067 seconds. The following records the original sandbox run before host approval.

- Database generation used the bundled interpreter without `--images`. Two cold full-dataset builds and the live database match byte-for-byte across all seven artifacts. `audit-runtime` passes with 741 source-art checks and zero mismatches.
- The ten watcher modules ran 240 tests: 238 passed, one interactive-WGC test skipped, and `test_pipeline.TestSyntheticAuditAndSourceArt` errored when `multiprocessing.Pipe` returned Windows access denied. The event compatibility module passes all 13 AST payload fixtures.
- System-Python `cicd/tests` ran 98 tests with three failure entries across two methods: process-tree termination exceeds eight seconds because `taskkill /F /T` is denied; both invalid-Jobs subtests reject correctly but fail their literal text assertion because PowerShell wraps `Jobs` as `Jo\nbs`. These tests were not weakened or bypassed.
- Stage 1A `validate --all`: 171 PASS. `run --suite fast --no-visualization`: 156 PASS, 1 XFAIL, 5 existing OBSERVED, zero FAIL/ERROR/XPASS. Exit code 3 represents the five OBSERVED cases. Only `crop-lotus-flower-crisp` remains XFAIL; all 149 original passing cases remain PASS.
- Full `!test0.mp4` and `!test3.mp4` replays from time zero at 20/30/50 Hz produce identical semantic sequences, respectively 20 and 10 events at every rate. Maximum pairwise timestamp difference is 0.066667 seconds, within the preselected 0.15-second tolerance.
- Replay-driven refinement: during a brief center-card flip, fresh valid geometry can finish pending count confirmation only for the same count, with at least three real votes per winning slot and each latest vote at most `max_dt` (0.10 seconds) old. This adds no identity votes, does not refresh identity timestamps, and stops after confirmation. The exact time profiles remain unchanged; regression tests cover stale, weak, partial, and changed-count rejection.
- Character-card geometry is calibrated for the four non-default aspect ratios, including normal/active positions and inter-card spacing. All 85 region arrays retain exactly four floats. Numeric bounds and annotated crops are under `agent/temp/calibration/`.
- Center-card audit covers all 20 static center fixtures and real 1080p 7.2 initial-hand/replacement/draw frames. `E43_18.FlowAnchor[2]` changes from 0.0780 to 0.0800, correcting a four-pixel narrow crop at 2150x900; other center geometry, threshold 75, and digit offsets remain unchanged. The full fast suite and validation were rerun after this correction.

Exact original results and evidence: `agent/temp/checkpoint-a/results.json`; individual unit logs, deterministic hashes, and replay timelines are in the same directory. The Leader resolved the host-only verification gate and authorized Checkpoint B (Phases 4, 4b, and 5).

## Phase 4: Zero-Annoy 3-Layer CV Upgrade & Performance Pipeline (Stage 4 + 4b)
- [x] Implement deterministic binary template archive (`assets/database/templates.npz` or `.bin` with canonical header/timestamps) storing Layer 1 Lab matrices, Layer 2 inner-ROI Lab templates, and exact `ctrls`/`digits` binary matrices; retire `annoy` runtime import completely.
- [x] Implement Layer 1 (full inner-mask decoupled Lab-ZNCC + strided downsampling + multi-card batch `V @ M.T`, `ArcaneLegend * 2` auto-views, zero manual golden `extras`), Layer 2 (conditional Top-K `±4 px` shift-aligned 4x6 block-trimmed Lab NCC + margin gate), and Layer 3 (offline auto-mined discriminative patches for `> 0.88` Confusable Clusters in `build_database.py` + optional near-tie cost tie-breaker).
- [x] Implement Phase 4b performance optimizations: packed vectorized Dirty-ROI gating (with MAD tolerance, periodic forced refresh, cached raw replay, and `cfg.dirty_roi_gating` toggle), remove `160x160 LANCZOS4` upscale in `ExtractFeature_Control_Single`, strided `CardFlow._DetectDeck`, and multi-rate scheduling (`GameStart`/`GameOver` 10 Hz, `Round` 20 Hz).
- [x] Rebuild `assets/database/` cleanly and verify 2x cold build SHA-256 byte-for-byte determinism.
- [x] Update Stage 1A `database_audit` / `source_art_check` / `test_pipeline.py` / `test_database_builder.py` / `test_runtime.py` for the zero-Annoy template store.
- [x] Calibrate Layer 1/2/3 thresholds against Stage 1A 171 cases + `BV19bCgzLEbo` 1080p 7.2 clips (confirming 0 false positives at `t=628.2s`, Golden card recall without `extras`, and `crop-lotus-flower-crisp` promoted to `PASS`).
- [x] Add `src/LumiTracker.Watcher/watcher/test/test_cv_recognition.py` (wired into `verify.ps1`), including strict Dirty-ROI ON vs OFF A/B event parity verification.

## Phase 5: Turn Buffering, `CharInGame` Decoupling & Final Acceptance
- [x] Implement turn-transition grace buffering in `tasks/card_played.py`.
- [x] Implement `ERegionType.CharInGame` fallback character identification in `tasks/characters.py` (handling `active_deltaY`, HP/equipment/energy safe mask, defeated overlay rejection, throttled 5 Hz when slots unknown, zero cost once all 6 known).
- [x] Run available Python regression, Stage 1A `suite all --benchmark --repeat 3` + `perf-compare`, cross-FPS 20/30/50 Hz audit, Dirty-ROI A/B audit, and `BV19bCgzLEbo` 7.2 clip verification. Exact outcomes and limitations are below.
- [x] Complete host `cicd/scripts/verify.ps1` equivalent acceptance (MSBuild Debug/Release x64, isolated `dotnet test` 187/187 PASS, 4/4 Main/OB `--smoke-resources`, all 11 watcher Python suites 284 PASS / 0 FAIL, Stage 1A `validate --all` 171 PASS, `suite fast` 157 PASS / 0 XFAIL, `suite all --benchmark` + `perf-compare`, and final 1080p/2K latency benchmarks surpassing legacy baseline across every scene).
- [x] Execute two-stage Astra code review (Round 1 + parallel Round 2, `gpt-6-astra` `high` `--no-fast`), resolve all verified findings (`R1`, `R2`, `R3`, `CV-01`), and re-verify.
- [x] Stage all main-repository and branch-local `cards/` changes (`git add`, no commit/push).
- [x] Generate standalone visual HTML acceptance report at `agent/temp/backend-cv-optimization-report.html` for maintainer review.

### Checkpoint B verification notes

Phases 4, 4b, and 5 implementation is complete and reviewed. Checkpoint B is **not fully accepted**: the performance targets remain unmet and the Leader must complete host verification and main-repository staging. No commits or pushes were made.

- Final watcher tests: 281 run, 279 PASS, one interactive-WGC skip, and one unchanged sandbox `multiprocessing.Pipe` access-denied error in `test_pipeline`. The new recognition aggregate passes 39/39, and all 13 event AST payload fixtures pass. System-Python `cicd/tests` ran 98 tests: 96 passing methods and the same two sandbox-sensitive failing methods (three failure entries) described under Checkpoint A.
- Final Stage 1A `validate --all`: 171 PASS. `run --suite fast --no-visualization`: **157 PASS / 5 OBSERVED / 0 FAIL / 0 ERROR / 0 XFAIL / 0 XPASS**. Exit code 3 denotes OBSERVED cases. `audit-runtime` passes with **741/741** source-art matches and zero mismatches. Lotus is promoted in the branch-local crop manifest.
- Two complete cold builds and the live database are byte-identical. `templates.npz` is 7,046,028 bytes, SHA-256 `0c82aa655acb9e5eef96746c3f1395c0219ee10896e56c6cbb998b9cf7aa3f23`. All 554 action IDs and 148 character IDs remain unchanged; only the two retired manual Golden extras are removed. The full canonical action/token plus retired-Golden recognition audit is 556/556 correct. Old Hamming collision counts and new Layer 1/2/3 separation use different measures and are explicitly distinguished in the report.
- All eight corpus videos and the BV match have **identical semantic events and exact timestamps with dirty gating ON/OFF**. All nine final replay artifacts match frozen production-source SHA-256 `f18dc41a0fd1e59fdbb0966c50a31b208f4a34e0d75f93e7ac234ee12839fc71`. `video-test0` and `video-test3` also preserve semantics at 20/30/50 Hz, with maximum timestamp difference **0.066667 seconds**.
- Full BV replay processes **19,578 frames from t=0**, emitting 48 events per mode. During t=620..646, ActionPhase and OpPlayed each execute 765 ticks per mode; actual OpPlayed CV runs 206 times with gating ON and 724 times OFF. Both modes emit zero false OpPlayed events around t=628.2. Ten independently reviewed Golden/7.2 positive samples are emitted correctly in both modes (20/20 checks); this is a sampled recall audit, not an exhaustive match-wide recall denominator.
- Living-character fallback calibration recognizes 30/30 slots across all five aspect ratios, rejects 541 spatially disjoint gameplay background crops, and rejects 60 heavy red-wash probes. All 85 region arrays retain exactly four floats. Synthetic four-color orb evaluation passes 8/8 original/JPEG queries; official variant images were unavailable, so no production catalog additions were made.
- The repeated broad benchmark reports **157 PASS / 11 OBSERVED / 3 ERROR**, with the same three decoder/container EOF-count mismatches as the BEFORE baseline. Strict EOF checks remain unchanged. This benchmark started before the final turn-buffer and local dirty-guard refinements; final unit tests, fast suite, all nine diagnostic replays, and isolated frame benchmarks separately verify the frozen source. `perf-compare` completed successfully.
- Final 1080p/2K steady-state mean CV latency is **0.927/1.078 ms**, versus **4.581/6.716 ms** at Checkpoint A (4.94x/6.23x mean speedup; median speedup 30.84x/40.96x). Active single-play mean is **4.352/4.949 ms**; active center-card mean is **8.698/9.812 ms**, about 29% slower than Checkpoint A. New-engine gating ON/OFF mean speedups are 11.25x/10.68x for steady scenes, 1.49x/1.65x for active plays, and 1.96x/1.97x for active center cards. The **100x target is not achieved**.
- Exact Hamming distance reductions measure **4.139/4.651 microseconds** for controls/digits. Complete stable sorted searches measure **6.567/7.180 microseconds**; the **sub-5-microsecond search target is not achieved**.
- Two-stage Astra review resolved three turn-buffer edge cases: duplicate pending flush after cooldown loss, leading-only evidence incorrectly qualifying for trailing completion, and owned trailing completion lost during a raw-turn bounce. Independent final reproductions pass with gating ON/OFF. The final boundary/style audit is clean, and `git diff --check` passes.
- Branch-local cards manifests are staged. Main-repository `git add` is blocked because its shared worktree index lies outside the writable root. Protected paths and `bili_cookies.txt` are preserved. The HTML report passes eight static checks with four reviewed image sheets embedded; browser preview was blocked by Chrome computer-use approval controls and headless Edge access denial.

Exact measurements and command results: `agent/temp/checkpoint-b/results.json`. Full BV events, diagnostics and latency are in `agent/temp/final_bv_replay.json`. The standalone report is `agent/temp/backend-cv-optimization-report.html`.

### Final Leader Post-Review & Host Acceptance Notes

- **Performance follow-up (`high`, `--no-fast`)**: Added Layer 3 cluster pre-gate, `scale=1.20` retry gate (`l1 >= 0.62 and l2 >= 0.50`), adaptive Layer 2 Top-2 for high-confidence clear cards, `prepared_templates` cache cap `768`, and `action_l1` `0.62` gate. Final idle-host 300-sample micro-benchmarks beat legacy pHash across **every** scene:
  - Steady 1080p/2K mean: **`0.381 / 0.441 ms`** (median `0.134 / 0.140 ms`, **12.0x / 15.2x mean** and **33.8x / 43.3x median** faster than legacy `4.581 / 6.716 ms`; `p95` `3.16 / 3.87 ms`; even gating OFF is `2.64 / 3.34 ms`, 1.74x–2.01x faster).
  - Active Play 1080p/2K mean: **`2.472 / 3.226 ms`** (vs legacy `4.677 / 4.999 ms`, **1.89x / 1.55x faster**).
  - Active Center 1080p/2K mean: **`4.860 / 5.880 ms`** (vs legacy `6.756 / 7.605 ms`, **1.39x / 1.29x faster**; 2K max `9.37 ms` < 50% of 20 ms 50 FPS budget).
- **Two-stage Astra code review (`gpt-6-astra`, `high`, `--no-fast`) on `git diff --cached`**:
  - Round 1 (`01a25bd9-d439-7542-a086-1b3afa038671`): **0 P0, 3 P1 (`R1` ineligible confirmation guard, `R2` dominant trailing candidate preservation, `R3` `AllCharactersTask.SetRegionType` latest `_resize_size` with `GetRatioType`), 0 P2** — all 3 fixed + 3 regression tests verified.
  - Round 2 parallel: Resumed P0 review returned **Zero P0 issues remaining — approved**; Cold-start full review (`b3858803-f545-4bda-884b-c180c14a3a7e`) returned **0 P0, 1 P1 (`CV-01` `CardFlow` 20 Hz short deck-creation animation on `2024-07-14`, fixed via `CARD_FLOW_PROFILE` `confirm_time=0.40s` + verified identical `MyCreateDeck` at 20/30/50 Hz ON/OFF), 0 P2**.
- **Final Host Build, C#/WPF, Python & Stage 1A Acceptance**:
  - MSBuild `Debug` & `Release` x64: **PASS** (full solution incl. C++ launcher).
  - Isolated `dotnet test -p:LumiTestBuild=true`: **187/187 PASS**, 0 junctions in `bin/tests`.
  - Main & OB `--smoke-resources` (Debug + Release): **4/4 PASS**.
  - All 11 Watcher Python test suites: **284 PASS / 0 FAIL / 0 ERROR** (1 interactive-WGC desktop skip). Note: pre-existing `test_card_scripts.py` (untouched Card Studio Chinese error regex) and `test_verify_cli.py` 120-col `Jo\nbs` wrap on longer worktree paths are pre-existing baseline behaviors unrelated to this branch.
  - Stage 1A `validate --all`: **171 PASS**; `suite fast`: **157 PASS / 5 OBSERVED / 0 FAIL / 0 ERROR / 0 XFAIL / 0 XPASS** (`741/741` source-art matched, `556/556` action+golden recognition); `suite all --benchmark` + `perf-compare`: **1.28x–2.27x faster** across all 8 replayable corpus videos (retaining only the 3 pre-existing container EOF-mismatch `ERROR`s from the untouched BEFORE baseline).
  - All changes cleanly staged (`git add -A`), no `git commit` or `git push`, `develop/` and `develop/cards` untouched, `agent/temp/bili_cookies.txt` preserved.
