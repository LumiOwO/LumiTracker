# Proposal: Backend CV Recognition, Time-Based Filtering & Correctness Optimization

## Why

The capture, 3-buffer SwapChain, 4-thread runtime, WGC direct staging, and Stage 1A offline evaluation pipeline are complete and verified (`149 PASS / 8 XFAIL / 5 OBSERVED` on the fast suite). Recognition logic has remained frozen until now, leaving six major quality, correctness, and performance bottlenecks—recently confirmed both by full 7.2 DB audit and real 7.2 1080p gameplay (`BV19bCgzLEbo`):

1. **Non-deterministic index builds**: `cicd/card_studio/build_database.py` builds Annoy indexes without a fixed seed and with default multi-threaded `n_jobs=-1`, causing unchanged `.ann` files to produce spurious binary Git diffs on every card update.
2. **FPS-dependent event triggering**: Capture (`FramePacer`, default 50 FPS) and logic are decoupled via `FrameMailbox`, yet `StreamFilter` (`watcher/stream_filter.py`) still counts raw frames (`window_size=40, valid_count=15, cooldown=10`). At 50 / 30 / 20 FPS, confirmation latency drifts from `0.40–0.50 s` to `1.00–1.25 s`—exceeding `CardFlow.WAIT_TIME = 1.2 s` at lower FPS and over-triggering at high FPS—while `SlidingWindow.Record.is_strict` stays sticky forever until a key's count hits zero.
3. **Reproduced deterministic state/task defects (Stage 2)**:
   - Early Round 1 transition in `states/starting_hand.py` permanently abandons `CardBackTask`, disabling `CardFlow._DetectDeck()` for the rest of the match.
   - `tasks/characters.py` permanently drops `EGameEvent.OpCharacters` (and match history `op`) whenever all 3 opponent characters finish recognizing before the last friendly character.
   - `tasks/card_flow.py` never clears `card_recorder` across idle noise, weights weak `dist=40` frames identically to crisp frames, accepts 1-frame weak outliers, and hardcodes `dist=0` into `StreamFilter`.
   - `engine/frame_manager.py` omits `ratio_type` in WeMeet `OnResize` (100% `TypeError` crash) and skips card-back resizing.
4. **Crop & multi-ratio alignment drift (Stage 3)**: 7 of the 8 existing Stage 1A `XFAIL` cases are direct crop/aspect-ratio/control-threshold alignment misses (`16:10` Round/Phase, `64:27` & `43:18` History, `12:5` Phase, `phase-action-zh`, shifted `LotusFlowerCrisp`).
5. **Grayscale 3-strip pHash accuracy ceiling & live false positives (Stage 4)**:
   - Empirical audit of the full 7.2 DB (`554` actions/tokens + `148` characters) reveals **56 colliding distinct-card pairs** inside `strict_threshold <= 19` and **66 pairs** inside `threshold <= 26` (`祝佑` Transfiguration tokens `d=6`, `宵世幻奏`/`颂时风若` grayscale `d=16` vs Lab `dChroma=55.2`, `幻戏倒计时 2/1` local difference at `(0.54, 0.76)`, 4-color `呼噜噜秘藏瓶` deferred variants).
   - Golden/Diamond cards add brightness/warm tint and animated shimmer/sparkles that break pHash (`璃月港口` `da=32, dd=43`), previously forcing manual `cards/actions/extras/` workarounds.
   - Real 7.2 1080p gameplay (`BV19bCgzLEbo` at `t=628.2s`) confirms grayscale pHash hallucinates `OpPlayed: 寒天宣命祝词` on an **empty blue board** during a horizontal phase-end light beam.
6. **Redundant per-frame CV work (Stage 4b Performance)**:
   - Current `ActionPhase` spends `3.76 ms` (1080p) / `8.60 ms` (2K) per frame even when the board is completely static: `CardFlow._DetectDeck` runs full-ROI resize + `matchTemplate` twice (`1.19–1.69 ms`), `ExtractFeature_Control_Single` upscales tiny `26x43` turn/history icons to `160x160` via `LANCZOS4` only to shrink to `10x11` (`0.47 ms`), and `GameStart`/`GameOver`/`Round` execute at full 50 Hz.

## What Changes (All Open Decisions B-D1 / B-D2 / B-D3 Approved)

1. **Phase 1 — Deterministic Builds & Stage 2 Correctness Fixes**:
   - Fix Annoy determinism in `cicd/card_studio/build_database.py` (`ann.set_seed(FIXED_SEED)` + `ann.build(n_trees, n_jobs=1)`) with SHA-256 repeatability test.
   - Fix all four Stage 2 defects: `StartingHand`/`ActionPhase` `CardBack` continuity, `OpCharacters` completion-order flags, `CardFlow` idle-clear + quality-weighted voting + real distance forwarding, and (**B-D1 approved**) WeMeet `OnResize(..., ratio_type)` + `_ResizeCardBacks`.
2. **Phase 2 — FPS-Independent Time-Weighted Event Filtering (B-D2 approved)**:
   - Upgrade `StreamFilter` to a `ctx.clock.PerfCounter()` rolling time-window weighted accumulator (`dt` clamped to `max_dt = 0.10 s`, `min_frames >= 2`, real-second `T_leave` preserving `PrevSignalHasLeft()`), eliminating sticky `is_strict` by construction.
   - Configure three explicit task profiles (`Default`, `Round`, `Fast`) and validate cross-FPS invariance across `20 / 30 / 50 / 60 FPS` (synthetic + Stage 1A video resampling).
3. **Phase 3 — Region & Crop Calibration (Stage 3)**:
   - Calibrate `assets/regions.json` multi-ratio coordinates (`16:10`, `64:27`, `43:18`, `12:5`) and `CenterCropTask` / `GamePhaseTask` precision while strictly preserving C# `RegionUtils` / `CanvasWindowViewModel` 4-float schema compatibility.
   - Update fixed `XFAIL` cases in the branch-local `cards/testcases/cases/*.json` copy (strictly isolated from `develop/cards`).
4. **Phase 4 — Zero-Annoy 3-Layer Pure Traditional-CV Upgrade & 100x Steady-State Pipeline (B-D3 approved)**:
   - **Layer 1**: Full inner-art safe-mask **CIE Lab decoupled ZNCC** with strided 2-step downsampling + exact `float32` matrix search and **multi-card batch `V @ M.T`** (`StartingHand`, `CardFlow`, `AllCharacters`). Keep auto-generated `ArcaneLegend * 2` zoom views; retire manual Golden `extras` (`NumExtraGoldens = 0`).
   - **Layer 2**: Conditional Top-K (`K=5`) **shift-aligned (±3–4 px) 4x6 Block-Trimmed Lab NCC** (dropping worst 25% blocks to survive Golden/Diamond shimmer, glowing borders, and sparkles) + Top-1/Top-2 margin gate.
   - **Layer 3**: Offline **Auto-Mined Discriminative Patches** in `build_database.py` (clustering pairs with similarity `> 0.88`, extracting 1–2 Lab-variance peak patches into `db.json`—zero hand-coded per-card rules). No hard cost filtering; optional soft tie-breaker only for near-identical artwork with known cost.
   - **Zero-Annoy `ctrls` & `digits`**: Replace `ctrls.ann` (13 items) and `digits.ann` (20 items) with exact NumPy XOR+popcount Hamming search in the deterministic database archive, eliminating the `annoy` runtime dependency completely.
   - **Performance Pipeline**: Packed 1D/2D vectorized **Dirty-ROI gating** (`~12–20 us` for all 8 ROIs, L1 MAD tolerance + periodic forced refresh + cached `(val, dist)` replay to `StreamFilter`, verified by strict ON/OFF A/B event parity), removal of `160x160 LANCZOS4` bloat in `ExtractFeature_Control_Single` (`33x` speedup), strided deck matching, and multi-rate scheduling (`GameStart`/`GameOver` 10 Hz, `Round` 15–20 Hz, fast transient tasks 50 Hz).
   - Calibrate thresholds empirically against Stage 1A 171 cases + real 7.2 1080p gameplay (`BV19bCgzLEbo` clips).
5. **Phase 5 — Turn Buffering, `CharInGame` Decoupling & Full Acceptance**:
   - Add turn-transition grace buffering (`0.35–0.50 s`) in `CardPlayedTask`.
   - Implement `ERegionType.CharInGame` fallback character identification in `tasks/characters.py` when VS screen is missed (handling `active_deltaY`, HP/equipment/energy overlays, and defeated-card red overlays).
   - Complete full `cicd/scripts/verify.ps1`, Stage 1A `all` + `--benchmark --repeat 3` + `perf-compare`, cross-FPS and Dirty-ROI A/B parity audits, and deliver a standalone visual HTML acceptance report.
6. **Phase 6 (Step A) — Digit/Control Preprocessing & Allocation Micro-Optimizations**:
   - **A1**: Replace `160x160 LANCZOS4` upscale and `/ 255.0` conversion in `ExtractFeature_Digit_Binalized` (`watcher/feature.py`) with compact `32x32` `cv2.INTER_CUBIC` followed by `float32` `AHash(..., mean=np.mean)` (~8x speedup, improving 20-template minimum pairwise Hamming separation from `18` to `19` bits with zero Stage 1A regressions) and deterministically rebuilding `assets/database/templates.npz`.
   - **A2**: Eliminate redundant `/ 255.0` division in `ExtractFeature_Control_Grayed` (preserving local tight-crop Otsu and exact `float32` `PHash_D` 0-bit parity across all 17 controls) and remove duplicate `cv2.cvtColor(BGRA2GRAY)` calls in `GameOverTask` and `RoundTask` by slicing the already-computed grayscale image.
   - **A3**: Pre-allocate and reuse a fixed pool of `ActionCardHandler` instances in `CardFlowTask` and `CardSelectTask` instead of instantiating per card per frame.
7. **Phase 7 (Step B) — Layout-First Batch-L1 Center Localization & Safe Stable-Slot L2 Reuse**:
   - **B1**: Replace `CenterCropTask`'s full-strip cost-digit contour search (`1651x54` morphology + contour + per-digit AHash) with the exact Genshin Impact Unity `HorizontalLayoutGroup` layout model (`LAYOUT_SPAN_H = 4.90`, `pitch(N) = 4.90 * flow_anchor.height / (N + 1)`, empirically within `<= 2 px` across all 20 Stage 1A fixtures including ultrawide `E43_18`) paired with a **unified overlap-free (`x < 0.75`) 6-sentinel hierarchical Batch Layer 1 detector** shared by both `CardFlowTask` and `CardSelectTask` (eliminating `N = 9..10` right-edge neighbor overlap contamination, adding a borderline top-slot L2 sanity gate and L2-confirmed `N <= 4` geometric-superset veto, and extending `DirtyGate` over the full center card-art vertical envelope). Eliminate duplicate pixel resizing/L1 work via a zero-duplicate precomputed-L1 handoff into `CardRecognizer.RecognizeBatch` (passing overlap-free L1 for overlapped `N >= 9` slots `0..N-2` and full-mask L1 built from the cached `16x24` Lab grid for unoccluded slots) while preserving the `DetectCenterCards() -> (bboxes, costs)` API and reading per-card top-left cost orbs post-localization with bounded contour merging (`-1` fallback on obscured/glowing digits without ever dropping a card).
   - **B2**: Add a strictly guarded **Stable-Slot Layer 2 Reuse** cache in `CardFlowTask` and `CardSelectTask` (5 mandatory safety valves: identical `N`/box, winner NOT in any Layer 3 confusable cluster, L1 cosine `>= 0.996` vs last fresh L2, previous `l2 >= 0.85` & `margin >= 0.10`, and `< 0.15 s` refresh ceiling) to slash multi-card active center latency while maintaining exact `0.000 s` ON/OFF event parity.
8. **Phase 8 (Stage 1B) — Remote Video Acquisition Extension for Offline Test Pipeline**:
   - Extend `kind: "video"` cases in `watcher/test/pipeline/` with an optional `remote` specification (`url`, optional `clip: {start, end}` defaulting to full download, optional `quality` preset defaulting to `"1080p"`) while keeping `source: {root, path}` completely intact so all downstream replay, evaluation, visualization, `compare`, and `apply-review` paths remain untouched.
   - Add a minimal, privacy-safe local config loader (`watcher/test/pipeline/remote_media.py`, modeled after Card Studio `credentials.py`: CLI `--media-config` > `LUMITRACKER_TEST_CONFIG` > gitignored `temp/backend_tests/local_config.json` > env fallbacks) for per-provider `cookies_file` / `cookies_from_browser` / `proxy` and optional `yt_dlp` / `ffmpeg` paths—zero absolute paths or secrets in tracked files, logs, or reports.
   - Perform main-process deduplicated pre-flight acquisition before `ProcessPoolExecutor` in `runner.py` (atomic temp-dir download + `<target>.remote.json` sidecar freshness guard + manual local drop-in compatibility + `fetch` subcommand + `--offline` / `--refresh-media` flags + offline `validate`).
   - Register `BV19bCgzLEbo` (`video-bv-72-match`) in branch-local `cards/testcases/` (`pack.json` `"remote_media": "media/remote"` + `cases/videos.json`) and verify end-to-end acquisition and replay on host.

## Non-Goals

- Modifying `develop`, `updater-closure`, C# Updater, packaging scripts, or Card Studio UI.
- Adding ML/neural-network models, external runtime pip dependencies, or native C# recognition backends.
- Breaking the frozen v1 IPC wire protocol, the 13 `EmitEvent`/`EmitTelemetry` AST payload fixtures (`test_m5_config_events.py`), `OpCharacters` 6-ID payload, or C# `RegionUtils` 4-float schema.
- Supporting extreme `> 10` cards simultaneously displayed in the center overlay (standard hand size `N = 1..10` is the supported domain).
- Executing `git commit` or `git push` without explicit maintainer authorization (Phase 8 changes on top of Commit 2 `375524f` remain staged for final code review and maintainer inspection).
