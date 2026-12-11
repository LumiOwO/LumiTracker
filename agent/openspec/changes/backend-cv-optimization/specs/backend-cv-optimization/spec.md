# Spec Delta: Backend CV Optimization

## Requirement 1: Deterministic Offline Database Generation

`cicd/card_studio/build_database.py` SHALL generate byte-for-byte SHA-256 reproducible database artifacts for identical source card/control/digit inputs (fixed seed + `n_jobs=1` during Phase 1, and canonical deterministic `templates.npz` serialization with zero `annoy` runtime dependency from Phase 4 onward).

- **WHEN** `build_database.py` executes twice on identical inputs across separate runs
- **THEN** all generated database files in `assets/database/` SHALL have identical SHA-256 checksums.

## Requirement 2: Stage 2 Deterministic Logic Correctness

- **WHEN** Round 1 is detected before `CardBackTask` finishes capturing `my_card_back` / `op_card_back`
- **THEN** the state machine SHALL enter `ActionPhase` without deadlocking, SHALL continue scheduling `CardBackTask` during Round `<= 1` until both card backs are captured, and SHALL suppress premature empty-card-back error logging during that grace window.
- **WHEN** opponent characters finish recognizing before friendly characters during VS
- **THEN** `AllCharactersTask` SHALL record `fm.op_characters` immediately on `op_sum == 3`, SHALL emit `EGameEvent.MyCharacters` once upon `my_sum == 3`, and SHALL emit 6-ID `EGameEvent.OpCharacters` once upon both `my_sum == 3` and `op_sum == 3`.
- **WHEN** transient or sparse noise frames occur in `CardFlowTask` without triggering a signal
- **THEN** unconfirmed votes in `card_recorder` SHALL expire with `filter.window_time` (preventing slow-pulse stale-vote poisoning while preserving active-episode votes for `NatureAndWisdom_Count`), votes SHALL be quality-weighted with weak single-frame outlier rejection, and representative frame quality/distance SHALL be passed to `StreamFilter`.
- **WHEN** `FrameManager` runs in `WeMeet` mode
- **THEN** it SHALL skip premature outer-window card-back resizing, resolve `ratio_type` on `FindContentBox()`, call `task_registry.OnResize(w, h, ratio_type)`, and resize cached card backs once for the effective content rectangle without raising `TypeError`.

## Requirement 3: FPS-Independent Time-Weighted Event Filtering

`StreamFilter` SHALL accumulate candidate evidence and leave cooldowns from `ctx.clock.PerfCounter()` elapsed time rather than raw frame counts, checking for backward clock resets before updating `_prev_t`, clamping per-frame `dt <= max_dt`, requiring `hit_frames >= min_frames (>= 2)`, evicting expired entries cleanly (eliminating sticky `is_strict`), preserving `PrevSignalHasLeft()` and `IsIdle()` contracts, and supporting `allow_preempt_distinct=True` exclusively for `CardPlayedTask` consecutive distinct card plays.

- **WHEN** identical gameplay sequences are replayed at 20 FPS, 30 FPS, and 50 FPS
- **THEN** event confirmation timestamps and cooldown releases SHALL remain consistent within bounded time tolerance without over-triggering at 50 FPS, dropping `CardFlow` correlations at 20 FPS, failing on consecutive distinct fast plays, or triggering on a single-frame lag spike (`dt = 2.0 s`).

## Requirement 4: Region Calibration & C# Compatibility

- All Stage 3 calibrations in `assets/regions.json` SHALL preserve the `ERatioType -> ERegionType -> [x, y, w, h]` 4-float schema consumed by C# `RegionUtils` and `CanvasWindowViewModel`, and SHALL calibrate `CharInGame` and `CharMargin[1]` across all 5 supported aspect ratios (`E16_9`, `E16_10`, `E64_27`, `E43_18`, `E12_5`).
- All 7 localization/control Stage 1A `XFAIL` cases SHALL be resolved without regressing existing passing cases.

## Requirement 5: Zero-Annoy 3-Layer Traditional-CV Recognition & Performance Pipeline

- Card recognition SHALL use pure traditional CV (OpenCV + NumPy, zero ML training, zero new runtime pip dependencies, zero runtime `annoy` import):
  - **Layer 1**: Full inner-art safe-mask decoupled CIE Lab-ZNCC exact matrix search with strided downsampling, zero-energy/NaN rejection before search, and multi-card batch `V @ M.T`, retaining auto-generated `ArcaneLegend * 2` views and requiring zero manual Golden card `extras`.
  - **Layer 2**: Conditional Top-K **masked** shift-aligned (`±3–4 px`, using an alignment mask inset by `shift_radius` so excluded query overlays cannot slide into alignment support at any offset) 4x6 block-trimmed Lab NCC (dropping worst 25% valid blocks, treating flat blocks safely as `0.0`) + Top-1/Top-2 margin check.
  - **Layer 3**: Offline auto-mined discriminative patches in `build_database.py` for canonical Confusable Clusters (`similarity > 0.88`), stored in `db.json` with zero manual per-card crop rules; at runtime, evaluate any missing cluster siblings' Layer 2 alignment/score before patch ranking, apply any near-tie cost tie-breaker before final margin check, and require the final selected winner to pass its own Layer 2 threshold (`s_l2 >= l2_threshold`).
  - **`ctrls` & `digits`**: Exact NumPy binary Hamming matching.
  - **Stage 1A `source_art_check`**: Exact template match for canonical `actions`/`tokens`/`characters`/`controls`/`inline_controls`/`digits`, and recognition-based validation (`ActionCardHandler.Update()` -> expected canonical ID) for retired manual Golden `cards/actions/extras/`.
- Performance optimizations (**Idle-Only** packed vectorized Dirty-ROI gating restricted to negative/idle states with non-pixel state invalidation + `0.25 s` periodic forced refresh, removal of `160x160 LANCZOS4` upscale in `ExtractFeature_Control_Single`, strided deck matching, and idle-only multi-rate scheduling) SHALL preserve `>= 50 FPS` theoretical / `>= 30 FPS` floor under peak multi-card load, dramatically lower steady-state CPU cost, never manufacture positive temporal evidence on sparse blind spots, and satisfy **100% semantic event parity** between `dirty_roi_gating=True` and `dirty_roi_gating=False` on Stage 1A videos.
- Real 7.2 1080p gameplay (`BV19bCgzLEbo`) SHALL achieve zero false-positive `OpPlayed` detections on the empty-board phase-end beam (`t=628.2s`) and high recall on Golden and modern 7.2 cards.

## Requirement 6: Event Aggregation, `CharInGame` Decoupling & Contract Stability

- `CardPlayedTask` SHALL schedule after `RoundTask` in `ActionPhase` and tolerate brief turn-transition timing skew via side-owned trailing candidate completion (`0.45 s` on existing candidates only) and `RoundTask.raw_turn`-gated pending-turn buffering (flowing through `self.filter`, holding confirmed plays up to `0.65 s` TTL until `fm.turn == expected_turn`), with zero raw 1-frame bypasses or cross-side misattribution.
- `AllCharactersTask` SHALL support throttled (`5 Hz`, dedicated `CharInGameFallback` filter profile `max_dt=0.25s, window=1.60s, confirm=0.50s`) `ERegionType.CharInGame` fallback identification for **living (non-defeated)** unknown slots in already-started matches when VS recognition is incomplete, stopping at zero cost once all 6 characters are identified.
- The frozen v1 IPC wire protocol, all 13 `EmitEvent`/`EmitTelemetry` AST payload fixtures (`test_m5_config_events.py`), and `OpCharacters` 6-ID payload contract SHALL remain intact.

## Requirement 7: Control & Digit Preprocessing Efficiency and Determinism

- `ExtractFeature_Digit_Binalized` SHALL replace intermediate `160x160 LANCZOS4` upscaling and `/ 255.0` conversion with compact `32x32` `cv2.INTER_CUBIC` followed by `float32` `AHash(..., mean=np.mean)`, preserving minimum pairwise Hamming separation (`>= 18` bits across the 20 digit templates) and passing all Stage 1A `digit`, `round`, and `center_cards` cases with zero regressions.
- `ExtractFeature_Control_Grayed` SHALL preserve local tight-crop Otsu thresholding and exact `float32` `PHash_D` bit parity (omitting the redundant `/ 255.0` division while keeping 0-bit drift across all 17 controls). `GameOverTask` and `RoundTask` SHALL avoid redundant second `cv2.cvtColor(BGRA2GRAY)` conversions on already-segmented grayscale crops.
- `CardFlowTask` and `CardSelectTask` SHALL reuse pre-allocated `ActionCardHandler` pools instead of instantiating new handlers on every active frame.
- Rebuilt `assets/database/templates.npz` and `db.json` SHALL remain 100% byte-for-byte SHA-256 deterministic across cold runs with `741/741` exact source-art matches.

## Requirement 8: Layout-First Batch-L1 Center Localization & Safe Stable-Slot Reuse

- `CenterCropTask` SHALL localize `N = 1..10` center cards using the precomputed aspect-ratio-invariant layout formula (`LAYOUT_SPAN_H = 4.90`, `pitch(N) = 4.90 * flow_anchor.height / (N + 1)`) paired with a unified overlap-free (`x < 0.75`, derived from canonical `action_l2` with zero `templates.npz` schema change) hierarchical 6-sentinel Batch Layer 1 detector shared by `CardFlowTask` and `CardSelectTask`, with lossless sentinel admission (`0.66 / 0.52 / mean 0.74`), borderline (`mean < 0.84`) top-slot L2 sanity rejection for non-card gameplay frames, and L2-confirmed `N <= 4` geometric-superset veto so incomplete larger layouts never collapse to a smaller subset and overlapping `N = 7..10` rows localize cleanly without full-strip contour scanning. Idle `DirtyGate` sampling SHALL span the full `center_art_crop` (`y = flow_anchor.top..bottom`) so artwork changes are never masked by an unchanged cost strip.
- `CenterCropTask.DetectCenterCards()` SHALL preserve its `(bboxes, costs)` return contract, SHALL hand off precomputed Layer 1 vectors/similarities to `CardRecognizer.RecognizeBatch` without redundant pixel resizing or `BGR2LAB` conversion (using overlap-free L1 for overlapped `N >= 9` slots `0..N-2` and cached-Lab full-mask L1 for unoccluded slots, falling back cleanly to standard 4-arg recognition if `DetectCenterCards` is mocked), and SHALL read each localized card's on-screen top-left cost orb independently with bounded contour merging without fabricating costs from `db.json`, returning `-1` for unreadable/glowing/cost>6 orbs without dropping or invalidating the localized card box.
- `CardFlowTask` SHALL support guarded Stable-Slot Layer 2 Reuse (`cfg.stable_slot_l2_reuse`, default `True`), skipping redundant per-frame Layer 2 ONLY when all 5 invariants hold: exact `N` and slot `CropBox` match, previous winner NOT in any Layer 3 confusable cluster, L1 unit-vector cosine `>= 0.996` vs last fresh Layer 2 evaluation, previous `l2 >= 0.85` and `margin >= 0.10`, and elapsed time `< 0.15 s` (invalidated on `Reset()`, `OnResize()`, `N` change, or backward clock jump, and bypassed cleanly whenever precomputed L1 or recognizer metadata is absent).
- Both `dirty_roi_gating` (ON vs OFF) and `stable_slot_l2_reuse` (ON vs OFF) SHALL maintain **100% identical semantic event timelines (`0.000 s` delta)** across all Stage 1A corpus videos and the full `19,578`-frame `BV19bCgzLEbo` 7.2 match, while maintaining `20 / 30 / 50 Hz` cross-FPS invariance.

## Requirement 9: Remote Video Extension for Offline Test Pipeline (Phase 8 / Stage 1B)
- `watcher/test/pipeline` SHALL support an optional `remote` specification (`url`, optional `clip: {start, end}` defaulting to full download, optional `quality` preset in `{"720p", "1080p", "1440p", "best"}`) on `kind == "video"` test cases while preserving mandatory `source: {root, path}` and leaving `VideoSource`, `BackendSession`, `checks.py`, `viewer.html`, `compare`, and `apply_review` completely unchanged.
- URL validation SHALL enforce `https://` without embedded credentials and restrict hosts to Bilibili (`bilibili.com`, `b23.tv`) and YouTube (`youtube.com`, `youtu.be`) domains/subdomains; pack loading SHALL reject path traversal outside the declared asset root (prior to creating directories or downloading) and conflicting `remote` specs sharing one `source_path`.
- All private acquisition settings (`cookies_file`, `cookies_from_browser`, `proxy`, optional `yt_dlp`/`ffmpeg` overrides, and `local_config.json` path) SHALL reside strictly in gitignored local configuration (`--media-config` > `LUMITRACKER_TEST_CONFIG` > `temp/backend_tests/local_config.json` > env fallbacks), with zero tracked absolute paths/secrets and zero private acquisition paths, cookies, proxies, or raw downloader stdout/stderr leaked to `doctor`, logs, errors, `.remote.json`, `report.json`, or `report.html` (while preserving existing frozen `runner.py`/`backend.py` fields).
- Subprocess invocation of `yt-dlp` SHALL use `shell=False`, `--ignore-config`, captured stdout/stderr (`capture_output=True`), a disposable copy of `cookies_file` inside a per-fetch temporary directory (preserving the original cookie file byte-for-byte), sanitized config/cookie/launch I/O exceptions, rejection of `clip` + `socks*://` proxy combinations, H.264/MP4-prioritized selection with OpenCV `cv2.VideoCapture` first-frame decode validation (and `release()` before replacement on Windows), and bracketed `complete: False -> os.replace -> complete: True` `<target>.remote.json` sidecar updates.
- Main-process pre-flight resolution (`run` and `fetch`) SHALL validate source-optional plans first, deduplicate remote targets by resolved `source_path` before worker dispatch, translate per-target acquisition failures per case through `error_result()`, skip downloading when `source_path` exists (reusing manually placed local files without sidecar, verifying `complete: True` sidecar match when present, and rejecting stale mismatches unless `--refresh-media` is specified), and respect `--offline` without network access.
- `validate` and `suite fast` SHALL remain 100% offline with zero network calls; branch-local `cards/testcases/` SHALL declare `"remote_media": "media/remote"` in `pack.json` and register `BV19bCgzLEbo` (`video-bv-72-match`) in `cases/videos.json`.
