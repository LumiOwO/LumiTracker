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

## Non-Goals

- Modifying `develop`, `updater-closure`, C# Updater, packaging scripts, or Card Studio UI.
- Adding ML/neural-network models, external runtime pip dependencies, or native C# recognition backends.
- Breaking the frozen v1 IPC wire protocol, the 13 `EmitEvent`/`EmitTelemetry` AST payload fixtures (`test_m5_config_events.py`), `OpCharacters` 6-ID payload, or C# `RegionUtils` 4-float schema.
- Executing `git commit` or `git push` without explicit maintainer authorization (changes are staged for code review and final inspection only).
