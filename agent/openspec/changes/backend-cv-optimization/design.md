# Design: Backend CV Recognition, Time-Based Filtering & Correctness Optimization

## 1. Empirical Baseline Measurements (7.2 Dataset + Real 7.2 1080p Gameplay)

All measurements below were verified on this machine (16-core CPU, bundled Python 3.9, OpenCV 4.10.0) against the 7.2 dataset (`554` actions/tokens, `32` legacy extras = `2` golden + `15 * 2` arcane legends, `148` characters, `171` Stage 1A cases) and real 7.2 1080p gameplay (`BV19bCgzLEbo_1080p.mp4`, `1920x1080 @ 30fps`, `19,578` frames, `652.6 s`):

1. **Annoy Determinism (`cicd/card_studio/build_database.py:626-635`)**:
   - Default (`n_jobs=-1`, unseeded) and seeded-only (`set_seed` + `n_jobs=-1`) are both non-deterministic across builds.
   - `ann.set_seed(FIXED_SEED)` + `ann.build(n_trees, n_jobs=1)` is **100% byte-for-byte deterministic** across runs.
2. **Grayscale 3-Strip pHash Collisions & Real 7.2 Failures**:
   - **56 distinct action/token pairs** collide within `min(da, dd) <= 19`; **66 pairs** collide within `max(da, dd) <= 26`:
     - Transfiguration tokens (`祝佑`, IDs `529..549`): e.g. `蒸发祝佑・狂浪` vs `绽放祝佑・甘露` (`a=10, d=6`).
     - Modern circular/star-framed cards (`465..482`): e.g. `宵世幻奏` vs `颂时风若` (`a=16, d=18`, Lab `mean_dChroma = 55.2`).
     - Local-detail twins: `幻戏倒计时：2` vs `幻戏倒计时：1` (`a=18, d=17`, global `mean_dL=2.0`, localized `peak_diff=162.9` at `(0.54, 0.76)`).
     - 4-color `呼噜噜秘藏瓶` (`cards/metadata.json` `obc_triage.deferred_variants`) & 2/3-cost artifacts.
   - **Real 7.2 live false positive (`BV19bCgzLEbo_1080p.mp4`, `t=628.2s`)**: On an empty blue board with a horizontal blue-white phase-end beam, production pHash hallucinated `OpPlayed: 4 (寒天宣命祝词)` even though opponent characters were `菲林斯 / 希诺宁 / 叶洛亚`.
   - **Real 7.2 visual characteristics (`BV19bCgzLEbo`)**:
     - Golden/glowing played cards (`「魔女的课业」`, `幻戏倒计时：3`) show thick warm cream-gold glowing borders + floating sparkles, with **no cost orb** in `MyPlayed`/`OpPlayed`.
     - `CharInGame` cards carry left-edge HP + equipment/talent circles (`x < 0.25, y < 0.65`), right-edge energy diamonds (`x > 0.85`), bottom status badges (`y > 0.85`), and full-card red defeated overlays.
     - Note for `BV19bCgzLEbo` test clips: the uploader's Bilibili watermark sits over the top-right `History` icon, so `BV19bCgzLEbo` clips validate `MyPlayed`/`OpPlayed`/`Center`/`CharVS`/`CharInGame`/`Round`/`Turn`/`GameStart`/`GameOver` and negative rejection, while `CardBack` continuity is validated on watermark-free Stage 1A videos + unit tests.
3. **Current Per-Frame CV Cost Breakdown & Prototype Speedups**:
   - Production `ActionPhase` (no center cards, `My` turn): **`3.76 ms` (1080p) / `8.60 ms` (2K)**:
     - `CardFlow._DetectDeck x2`: `1.19 ms` (1080p) / `1.69 ms` (2K)
     - `CardFlow.DetectCenter`: `0.23 ms` (1080p) / `2.83 ms` (2K)
     - `MyPlayed.Update` (1 card): `0.96 ms` (1080p) / `1.15 ms` (2K)
     - `Round.TickTurn` (`26x43` icon): `0.47 ms` (1080p) / `0.55 ms` (2K) due to `160x160 LANCZOS4` upscale
     - `Round.TickRound` + `GameStart` + `GameOver`: `0.77 ms` (1080p) / `1.29 ms` (2K)
   - Verified speedup micro-benchmarks:
     - Packed 1D vectorized Dirty-ROI check across all 8 ROIs (`8x8` grid/ROI = 512 px): **`0.0122 ms` (12.2 us)** (vs `cv2.norm` on non-contiguous views = `4.19 ms`).
     - Layer 1 strided resize `[::4] + INTER_AREA(16x24)`: **`0.054 ms`** (1080p) / **`0.096 ms`** (2K).
     - Batch BLAS matmul `V @ M.T` (600 templates x 672 dims): 1 card **`0.095 ms`**, 6 cards batched **`0.171 ms`** (`0.029 ms/card`).
     - Removing `160x160 LANCZOS4` from `ExtractFeature_Control_Single`: **`0.464 ms -> 0.014 ms` (33.3x faster)**.
     - Python `ThreadPoolExecutor` / OpenCV threads (`1/4/16` threads gave `4.22/4.28/4.26 ms`): NOT used—ROIs are too small for thread dispatch overhead.

---

## 2. Phase 1: Deterministic DB Build & Stage 2 Correctness Fixes

### 2.1 Annoy Determinism (Transitional Until Phase 4 Retires Annoy)
- In `cicd/card_studio/build_database.py`:
  - Define `DEFAULT_ANN_SEED = 12345`.
  - In `CreateAndSaveAnn`: call `ann.set_seed(self.ann_seed)` and `ann.build(self.ann_n_trees, n_jobs=1)`.
- Add SHA-256 repeatability test across two cold builds in `test_database_builder.py`.

### 2.2 Stage 2 Deterministic Logic Fixes

| Defect | Files | Fix Design |
| --- | --- | --- |
| Early Round 1 skips `CardBack` | `states/action_phase.py`, `tasks/card_flow.py` | Keep `StartingHand.Next()` exiting on `round > 0` (avoids ultrawide `History` deadlock). In `ActionPhase.CollectTasks()`, dynamically include `self.task_registry.CardBack` while `(self.fm.my_card_back.size == 0 or self.fm.op_card_back.size == 0) and self.fm.round <= 1`. In `CardFlow._IsCardBackValid()`, suppress premature `LogError` while `self.fm.round <= 1`; log once if still missing at `round > 1`. |
| `OpCharacters` completion-order drop | `tasks/characters.py` | Track `self.my_emitted = False` and `self.op_emitted = False` (reset in `Reset()`). Set `self.fm.op_characters = cards[3:]` as soon as `op_sum == 3`. Emit `MyCharacters` once when `not self.my_emitted and my_sum == 3`; emit 6-ID `OpCharacters` once when `not self.op_emitted and my_sum == 3 and op_sum == 3`. Preserve exact AST `EmitEvent` payload arguments (`test_m5_config_events.py`). |
| `CardFlow` weak votes & recorder leak | `tasks/card_flow.py` | Store timestamped votes `(t, card_id, weight, dist)` per `(num_bboxes, slot)` in `card_recorder`. While `self.signaled_num_cards == 0`, prune entries older than `now - self.filter.window_time` (preventing slow-pulse stale-vote poisoning even when the filter never goes fully idle); once `signaled_num_cards > 0`, retain that episode's votes until finalization or `NatureAndWisdom_Count` consumption, then clear. Compute per-slot winner by quality-weighted sum (`weight = max(1.0, (threshold - dist) / threshold * 3.0)` or continuous similarity weight); reject isolated 1-frame weak outliers (`hits == 1` and `best_dist > strict_threshold`). Pass representative valid-frame `dist` (median of recognized cards, or `threshold` if none) into `self.filter.Filter(num_cards, dist=frame_dist)` instead of hardcoded `dist=0`. |
| WeMeet `OnResize` missing `ratio_type` (**B-D1**) | `engine/frame_manager.py`, `test_runtime.py` | Extract `_ResizeCardBacks(width, height, ratio_type)` and track `self._last_card_back_size`. In `Resize()`, skip `_ResizeCardBacks` when `self.client_type == EClientType.WeMeet.name` (avoiding double interpolation on outer window resize). On WeMeet `FindContentBox()` resolution, compute `ratio_type = self.ctx.regions.GetRatioType(w, h)`, call `self.task_registry.OnResize(w, h, ratio_type)`, and call `_ResizeCardBacks(w, h, ratio_type)` only when `(w, h) != self._last_card_back_size`. Update `test_runtime.py` to verify valid crop + resize without double-resizing. |

---

## 3. Phase 2: FPS-Independent Time-Weighted Event Filtering (B-D2)

### 3.1 Core `StreamFilter` Time-Window Weighted Accumulator (`watcher/stream_filter.py`)
- Driven exclusively by `self.ctx.clock.PerfCounter()` (works identically under `RealClock`, `MediaClock`, and `VirtualClock`).
- Preserve constructor backward compatibility (accepting `ctx`, `null_val`, explicit time kwargs, and mapping legacy frame-count kwargs cleanly if external callers/tests pass them).
- Per-call `Filter(value, dist=0, quality=None)`:
  1. Read `now = self.clock.PerfCounter()`.
     - **Clock-reset check BEFORE updating `_prev_t`**: if `self._prev_t is not None and now < self._prev_t`, call `self.Reset()` so backward clock jumps never retain future-stamped entries.
     - Compute `dt`: on first call (`self._prev_t is None`), `dt = min(self.nominal_dt, self.max_dt)` (`nominal_dt = 1/50 s`); otherwise `dt = min(now - self._prev_t, self.max_dt)`. Update `self._prev_t = now`.
  2. **Cooldown / Active-Hold State (`self._in_cooldown`)**:
     - If `value == self.value`: reset `self._leave_elapsed = 0.0`, clear any pending replacement window, return `NULL_VAL`.
     - Otherwise: increment `self._leave_elapsed += dt`.
     - **Distinct-value preemption (`allow_preempt_distinct`, default `False`, enabled ONLY for `CardPlayedTask`)**:
       - When `allow_preempt_distinct=True` and `value != NULL_VAL` (so `value` is a distinct card B replacing card A immediately): accumulate B into the rolling window concurrently during A's leave cooldown (suppressing only re-emission of `self.value = A`). If B reaches confirmation (`weighted_time[B] >= confirm_time` and `hit_frames[B] >= min_frames`), immediately transition `self.value = B`, reset `_leave_elapsed = 0.0`, clear window, and emit B! This prevents consecutive distinct fast plays (e.g., 0.50 s) from losing 0.25 s to A's cooldown.
       - When `allow_preempt_distinct=False` (`CardFlow`, `GameStart`, `Round`, etc.), discard inputs until `_leave_elapsed >= leave_time` so partial fade-out counts never emit spuriously.
     - When `self._leave_elapsed >= self.leave_time`: set `self._in_cooldown = False`, `self.value = NULL_VAL`, `self._leave_elapsed = 0.0`; if `not allow_preempt_distinct`, clear window and return `NULL_VAL` (if `allow_preempt_distinct`, preserve any already-accumulated distinct-candidate evidence and fall through to step 3).
     - `PrevSignalHasLeft()` returns `not self._in_cooldown` (100% compatible with `StartingHand`, `CardFlow`, `NatureAndWisdom`, `GameStart`).
  3. **Rolling Time-Window Accumulation**:
     - Append `(now, dt, value, weight)` to deque, where for `value != NULL_VAL`:
       - If `quality is not None`: `weight = quality`;
       - Else (Hamming `dist`): `weight = self.strict_weight if dist <= self.cfg.strict_threshold else 1.0`.
     - Evict head entries with `entry_t < now - self.window_time`, decrementing per-value `weighted_time` and `hit_frames` (deleting keys at `hit_frames == 0`). **Sticky `is_strict` is impossible by construction.**
     - Determine dominant candidate `best_val` maximizing `weighted_time[v]`.
     - Trigger if `weighted_time[best_val] >= self.confirm_time` **AND** `hit_frames[best_val] >= self.min_frames` **AND** `weighted_time[best_val] > 0.5 * total_non_null_weighted_time`.
     - On trigger: set `self.value = best_val`, `self._in_cooldown = True`, `self._leave_elapsed = 0.0`, clear window, and return `best_val`.
  4. Helper predicates:
     - `IsIdle()`: `not self._in_cooldown and not self._records` (zero active candidates in window).
     - `HasPendingCandidate()`: `bool(self._records)` (used by Dirty-ROI gating and `CardPlayedTask` trailing turn grace).

### 3.2 Task Profiles (Initial Values; Tuned Against 8 Stage 1A Videos + 20/30/50 Hz Resampling)

| Profile | Tasks | `window_time` | `confirm_time` | `max_dt` | `strict_weight` | `min_frames` | `leave_time` | `allow_preempt_distinct` |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **Default** | `GameStart`, `GameOver`, `GamePhase`, `CardBack`, `SingleCharacterTask(VS)`, `Round.turn_filter` | `1.00 s` | `0.45 s` (strict `~0.36 s`) | `0.10 s` | `1.25` | `3` | `0.25 s` | `False` |
| **CardFlow** | `CardFlowTask.filter` | `1.00 s` | `0.40 s` (strict `~0.32 s`) | `0.10 s` | `1.25` | `3` | `0.25 s` | `False` |
| **CardPlayed** | `MyPlayed`, `OpPlayed` | `1.00 s` | `0.40 s` (strict `~0.32 s`) | `0.10 s` | `1.25` | `3` | `0.25 s` | `True` |
| **Round** | `RoundTask.filter` | `1.00 s` | `0.45 s` | `0.10 s` | `1.25` | `3` | `0.75 s` | `False` |
| **Fast** | `CardSelectTask.filters`, `AllCharactersTask.my/op_active_filter` | `0.40 s` | `0.16 s` (strict `~0.12 s`) | `0.10 s` | `1.35` | `2` | `0.25 s` | `False` |
| **CharInGameFallback** | `SingleCharacterTask` in `CharInGame` (5 Hz scan) | `1.60 s` | `0.50 s` | `0.25 s` | `1.25` | `3` | `0.40 s` | `False` |

- Note on `CharInGameFallback`: at 5 Hz (`dt ≈ 0.20 s`), `max_dt = 0.25 s` inside `window_time = 1.60 s` lets 4 ordinary-quality (`1.0`) frames (`0.02 + 3 * 0.20 = 0.62 s >= 0.50 s`, ~0.6 s wall time) confirm reliably even with scheduling jitter (`0.201 s`–`0.24 s`).

---

## 4. Phase 3: Region & Crop Calibration (Stage 3)

- **Hard Schema Contract**: Preserve `assets/regions.json` exact schema (`ERatioType -> ERegionType -> [float, float, float, float]`) consumed by C# `RegionUtils` / `CanvasWindowViewModel`.
- **Target the 7 localization/control Stage 1A `XFAIL` cases** (`frames.json`) **plus non-16:9 `CharInGame` geometry**:
  - `16:10` (`1920x1200`): `Round` (`frame-2024-06-24-23-58-54`), `Phase` (`frame-2024-09-21-21-27-38`)
  - `64:27` (`2048x864`): `History` (`frame-2024-08-03-15-29-56`, `frame-2024-08-03-15-33-04`)
  - `43:18` (`2150x900`): `History` (`frame-2024-08-03-15-42-01`)
  - `12:5` (`1920x800`): `Phase` (`frame-2024-09-21-21-42-49`)
  - `phase-action-zh` crop (`crops/save__Action.png`): inspect exact Otsu/bounding-box/control-hash failure cause and fix cleanly without causing false positives on negative frames.
  - **`CharInGame` & `CharMargin[1]` non-16:9 calibration**: previously copy-pasted identically from `E16_9` across `E16_10`, `E64_27`, `E43_18`, and `E12_5`; calibrate all four ratios against existing Stage 1A multi-ratio frame fixtures so Phase 5 `CharInGame` fallback works cleanly across every supported aspect ratio.
- **CenterCropTask precision**: audit `DigitOffsets` & thresholding (`75` fixed vs adaptive/local contrast) against `center-*` cases and `BV19bCgzLEbo` 7.2 center-card frames so card crop boxes stay within `<= 2 px` of ground truth.
- Verify all `149` previously passing cases stay `PASS` (zero regressions), and promote verified fixed `XFAIL` entries in branch-local `cards/testcases/cases/*.json`.

---

## 5. Phase 4: Zero-Annoy 3-Layer Pure Traditional-CV Upgrade & Performance Pipeline (B-D3)

### 5.1 Deterministic Database Format (Zero Runtime `annoy` Dependency)
- Replace the 6 `.ann` files (`actions_a.ann`, `actions_d.ann`, `characters_a.ann`, `characters_d.ann`, `ctrls.ann`, `digits.ann`) with a single deterministic binary archive `assets/database/templates.npz` written via a canonical deterministic ZIP writer (`ZipInfo` fixed timestamp `(1980, 1, 1, 0, 0, 0)`, fixed permissions, sorted keys, `ZIP_DEFLATED` level 6) so two cold builds are **always 100% byte-for-byte SHA-256 identical** across runs and OS timestamps.
- Stored arrays inside `templates.npz`:
  - `action_l1`: `float32[N_act_tpl, D_act]` — Layer 1 unit-normalized decoupled Lab vectors (`N_act_tpl = NumActions + NumArcaneLegends * 2`, `NumExtraGoldens = 0`).
  - `action_l2`: `uint8[N_act_tpl, H2, W2, 3]` — Layer 2 inner-ROI CIE Lab templates (`H2=72, W2=48`).
  - `char_l1`: `float32[N_char, D_char_vs]` — Layer 1 VS character vectors.
  - `char_ingame_l1`: `float32[N_char, D_char_ig]` — Layer 1 `CharInGame` character vectors (tighter overlay-free safe mask).
  - `char_l2`: `uint8[N_char, H2, W2, 3]` — Layer 2 character inner-ROI Lab templates.
  - `ctrls_bits`: `uint8[13, 100]` (or packed `uint64[13, 2]`) — exact 100-bit descriptors for `ECtrlType` (13 items); searched via exact NumPy XOR + popcount (`< 5 us`).
  - `digits_bits`: `uint8[20, 100]` (or packed `uint64[20, 2]`) — exact 100-bit descriptors for `0..19` digits; exact NumPy Hamming (`< 5 us`).
- `db.json` additions (100% backward compatible with C# & Card Studio):
  - Keep existing keys (`actions`, `characters`, `extras` containing `ArcaneLegend * 2`, `ctrls` inline control hex hashes, `share_to_internal`, `talent_to_character`, `artifacts_order`, optional `game_version`).
  - Add `"cv_meta"`: descriptor version, safe-mask boxes, Layer 3 `confusable_clusters` (`{cluster_id: {members: [...], patches: [[x0,y0,x1,y1], ...]}}`).
- Cleanly update `watcher/db/runtime.py`, `cicd/card_studio/build_database.py`, `watcher/test/pipeline/backend.py`, `watcher/test/pipeline/config.py`, `watcher/test/pipeline/test_pipeline.py`, `watcher/test/test_database_builder.py`, and `watcher/test/test_runtime.py` so runtime has **zero `import annoy`**!
- **Stage 1A `source_art_check` contract (post-Golden-extras retirement)**:
  - Canonical `actions`, `tokens`, `characters`, `controls`, `inline_controls`, `digits`: assert exact template agreement (`L1 cosine >= 0.9999` / Hamming `0`) against stored database entries.
  - Retired manual Golden `cards/actions/extras/extra_*.png`: validate via full `ActionCardHandler.Update()` recognition returning the expected canonical action `card_id` (ensuring Golden cards remain actively tested without storing manual extra templates!).

### 5.2 Layer 1 — Full Inner-Mask Decoupled CIE Lab-ZNCC Exact Search
- **Safe inner art masks** (normalized coordinates `[x0, y0, x1, y1]` on canonical card crop, plus corner/overlay exclusions):
  - **Action mask**: inner ROI `x in [0.09, 0.91], y in [0.07, 0.92]` (avoids outer frame & Golden/Diamond border glow), excluding top-left cost orb (`x < 0.30, y < 0.24`) and top-right badge (`x > 0.72, y < 0.22`).
  - **Character mask (VS)**: inner ROI `x in [0.10, 0.90], y in [0.08, 0.90]` excluding top-left HP corner (`x < 0.30, y < 0.25`).
  - **Character mask (InGame, Phase 5)**: tighter safe mask on `char_l2` excluding left-side HP + equipment/talent circles (`x < 0.28, y < 0.68`), right-side energy diamonds (`x > 0.84`), and bottom status bar (`y > 0.84`).
- **Fast feature extraction & zero-energy safety**:
  - 2-step downsampling: strided slice `roi[::sy, ::sx, :3]` (`sy = max(1, h // 48)`, `sx = max(1, w // 32)`) + `cv2.resize(..., (16, 24), interpolation=cv2.INTER_AREA)` -> `~0.05 ms` (1080p) / `~0.09 ms` (2K).
  - Convert `uint8` BGR to CIE Lab first, then cast to `float32`: `lab = cv2.cvtColor(bgr_u8, cv2.COLOR_BGR2LAB).astype(np.float32)` (ensuring OpenCV's byte-encoded `a, b` channels are centered at `128.0` consistently in builder and runtime), and select masked pixels:
    - `L_centered = L - mean(L)`; `L_norm_val = norm(L_centered)`; `L_vec = L_centered / (L_norm_val + 1e-4)` if `L_norm_val > 1e-2` else `0`.
    - `ab_centered = [a - 128.0, b - 128.0]`; `ab_vec = ab_centered / (norm(ab_centered) + c_floor)` (`c_floor = 80.0`).
    - Concatenate `raw_v = [sqrt(w_L) * L_vec, sqrt(w_ab) * ab_vec]` (`w_L = 0.60, w_ab = 0.40`).
    - **Zero-energy / NaN guard**: compute `v_norm = norm(raw_v)`. If `not np.isfinite(v_norm) or v_norm < 1e-3` (e.g., uniform black or flat neutral gray ROI), **immediately reject (`card_id = -1`) before matrix search** so `0/0` NaN can never occur. Otherwise `v = raw_v / v_norm`.
- **Exact search & Multi-Card Batching**:
  - Single card: `sims = M @ v` (`~0.09 ms`).
  - Multi-card (`StartingHand`, `CardFlow`, `AllCharacters`): stack valid queries `V` (`K x D`) and run ONE BLAS call `sims = V @ M.T` (`~0.17 ms` for 6 cards total).
  - **Layer 1 Gate**: Reject immediately if `not np.isfinite(top1_sim) or top1_sim < l1_gate` (e.g., `~0.48–0.52`, calibrated against negative backgrounds and golden transitions).
  - **ArcaneLegend zoom views**: Remap extra template indices (`>= NumActions`) ONLY when `self.event` matches (`MyPlayed` vs `OpPlayed`).

### 5.3 Layer 2 — Conditional Masked Shift-Aligned Block-Trimmed Lab NCC
- Triggered only when Layer 1 passes `l1_gate`.
- Extract inner ROI at `48x72` plus `±4 px` search margin from the source crop (`56x80` search patch vs `48x72` template, clamping safely to crop bounds).
- Take Layer 1 **Top-K distinct canonical candidates** (`K = 5`, retaining best template index per canonical ID).
- **Masked Shift Alignment (overlay-invariant across all shifts)**:
  - Use an eroded/inset valid-art safe mask (`align_mask_u8`, inset by `shift_radius = 4 px` on `48x72` around excluded overlay edges) during `cv2.matchTemplate(search_L, tpl_L, cv2.TM_CCOEFF_NORMED, mask=align_mask_u8)` (mapping nonfinite/constant outputs to `-1.0`), so excluded query overlay pixels (HP, equipment circles, energy diamonds, cost orb) **cannot** slide into the active alignment support at any shift `±4 px`! Keep the full `valid_mask_u8` for final aligned block scoring.
- **4x6 Block-Trimmed Lab Scoring (anti-Golden/Diamond shimmer & sparkle)**:
  - Align query crop by `(dx, dy)` and divide into a `4x6` grid (24 blocks), skipping blocks whose valid-mask coverage is `< 50%`.
  - For each valid block, compute decoupled Lab similarity on valid-mask pixels (`w_L * ZNCC(L) + w_ab * soft_cos(a, b)`).
  - **Flat/constant-block guard**: if either query or template block has `std(L) < 2.0`, set its `ZNCC(L)` contribution to `0.0` (never `1.0` or `NaN`).
  - **Sort valid block scores and drop the worst 25%** — absorbing diagonal golden/diamond shimmer streaks, glowing card edges, floating star sparkles, and minor partial occlusion.
  - Score = mean of remaining 75% valid blocks (`s_l2`).
- **Acceptance & Margin Gates**:
  - Accept candidate only if `np.isfinite(s_l2) and s_l2 >= l2_threshold` AND `(s_l2_top1 - s_l2_top2 >= margin_min OR top1 and top2 share a Layer 3 Confusable Cluster)`.
  - Return `(card_id, pseudo_dist, quality)` where `pseudo_dist = round((1.0 - s_l2) * 100.0, 2)` and `quality = 1.25` when `s_l2 >= l2_strict` and margin is strong, else `1.0`.

### 5.4 Layer 3 — Offline Auto-Mined Discriminative Patches
- During `build_database.py`:
  - Compute full `NumActions x NumActions` pairwise Layer 1 similarity across canonical action/token templates (excluding ArcaneLegend zoom views).
  - Form connected components (**Confusable Clusters**) for pairs with similarity `> 0.88`.
  - For each cluster, stack members' `48x72` Lab inner ROIs, compute pixel-wise weighted Lab variance (`var(L) + 2.0 * (var(a) + var(b))`) masked to valid-art pixels, apply a `10x10` box-filter sum to pick peak patch #1, suppress an exclusion neighborhood, and pick a second non-overlapping peak patch if its variance exceeds 30% of peak #1.
  - Persist `{cluster_id: {"members": [...], "patches": [[x0, y0, x1, y1], ...]}}` in `db.json["cv_meta"]["confusable_clusters"]`.
- At runtime (`~0.1–0.6 ms` when triggered on Confusable Clusters, including missing-sibling alignment):
  - If Layer 2 Top-1 (canonical view) belongs to a Confusable Cluster:
    - **Complete sibling coverage**: compute Layer 2 masked shift alignment `(dx, dy)` and `s_l2` for **any cluster member not already evaluated in Layer 2 Top-K** (so clusters with `> 5` members are scored completely and fairly).
    - Score every cluster member on its aligned crop inside the cluster's auto-mined patches using decoupled Lab ZNCC + mean chroma similarity (`s_patch`).
    - Combine `s_final = 0.35 * s_l2 + 0.65 * s_patch`.
    - **Cost-digit tie-breaker policy**: NEVER hard-filter by `cost`. Only if `observed_cost is not None` AND `|s_final_1 - s_final_2| < 0.015` AND top-2 siblings have distinct canonical base costs, apply a small `+0.02` tie-break bonus to the sibling matching `observed_cost` BEFORE the final margin check.
    - **Absolute Layer 2 gate**: require the final selected winner to satisfy BOTH `s_final_1 - s_final_2 >= cluster_margin` **AND** its own Layer 2 threshold `s_l2_winner >= l2_threshold` (preventing a low-global-similarity sibling from winning via patch score alone).

### 5.5 Phase 4b — Performance Pipeline (100x+ Steady-State Speedup, Zero False Evidence)
1. **Idle-Only Packed Vectorized Dirty-ROI Gating (`watcher/engine/dirty_gate.py`)**:
   - **Core Safety Invariant ("Idle-Only Dirty Skip")**: Dirty-ROI skipping applies **ONLY** when:
     1. The task's cached raw observation is **negative / null** (`raw_val == NULL_VAL` / `raw_found == False`);
     2. The task has **no active unconfirmed positive candidate and is not in cooldown** (`filter.IsIdle()` is `True`);
     3. All non-pixel state dependencies match (`epoch` matches: invalidated automatically on `Task.Reset()`, `OnResize()`, `SetRegionType()`, `GameState` transitions, `fm.turn` changes for `CardPlayed`, and `card_back` availability changes for `CardFlow._DetectDeck`);
     4. Eligibility checks (e.g., turn gate, valid card back) are evaluated BEFORE consulting the cache.
   - Whenever any positive card/control/deck animation is visible, confirming, or departing, **always run fresh CV every frame**! This guarantees:
     - Sparse sampling can **NEVER** manufacture positive temporal evidence (even under Fast `0.12 s` confirmation);
     - Sparse sampling can **NEVER** miss a Layer 3 local-patch difference on a visible card;
     - Deck queue timestamps (`my_deck_queue`/`op_deck_queue`) and `CardFlow` per-slot votes are **NEVER** dropped;
     - Yet `> 95%` of real gameplay frames (idle/empty ROIs) still skip CV in **`~12–25 us`**!
   - Implementation: on geometry change (`OnResize` / `SetRegionType`), build a packed aspect-proportional coordinate table `(ys, xs)` per eligible ROI (`32x4 = 128` pts for the wide `Center` strip, `8x8 = 64` pts for compact card/control/deck ROIs; handling both C-contiguous arrays and non-contiguous WGC `row_pitch` views safely). Gather all active idle-ROI samples in one vectorized NumPy call, compute per-ROI L1 MAD against the last evaluated snapshot; skip CV if `MAD < 2.5` AND `(now - last_eval_t) < 0.25 s` (periodic forced full refresh catches sub-grid or slow-fade appearances), feeding `NULL_VAL` to `StreamFilter` to keep clock progression exact.
   - Controlled via `cfg.dirty_roi_gating = True`. **Hard acceptance gate**: `dirty_roi_gating=True` vs `False` must produce **100% identical semantic event timelines** on all Stage 1A videos.
2. **Remove `160x160 LANCZOS4` Overhead (`ExtractFeature_Control_Single`)**:
   - Replace `cv2.resize(image, (160, 160), interpolation=cv2.INTER_LANCZOS4)` in `ExtractFeature_Control_Single` with direct `ExtractFeature_Control(image)` (or compact `32x32 INTER_AREA`) consistently in both `build_database.py` and runtime -> **`0.464 ms -> 0.014 ms` (33x faster)**; verify all `Turn`/`History`/`Settings` Stage 1A cases pass.
3. **Strided Deck Matching (`CardFlow._DetectDeck`)**:
   - Combine Idle-Only Dirty-ROI gating on `my_deck_crop` / `op_deck_crop` with strided downsampling (`[::2, ::2]`) before `INTER_AREA` resize to `deck_dst_size` -> `~0 ms` when idle, `~3x` faster when active.
4. **Multi-Rate Scheduling in `FrameManager`**:
   - During `ActionPhase`, when `GameStart` / `GameOver` / `Round.TickRound` are idle (`filter.IsIdle()`), throttle evaluation to `10 Hz` (`GameStart`, `GameOver`) and `20 Hz` (`Round.TickRound`), switching immediately back to full rate (`50 Hz`) the moment a positive detection starts! Keep `Round.TickTurn`, `CardFlow`, `MyPlayed`, `OpPlayed`, `CardSelect` at full `50 Hz`.

---

## 6. Phase 5: Event Aggregation, Turn Buffering & `CharInGame` Decoupling

1. **Turn-Transition Grace Buffering (`states/action_phase.py`, `tasks/round.py`, `tasks/card_played.py`, `engine/frame_manager.py`)**:
   - Schedule `self.task_registry.Round` **before** `MyPlayed` and `OpPlayed` in `ActionPhase.CollectTasks()` so `RoundTask.raw_turn` and `fm.turn` are fresh on the same tick.
   - Expose `RoundTask.raw_turn` (unfiltered current-frame turn observation updated every `TickTurn` before `turn_filter`) and `fm.turn_changed_at` (set in `FrameManager.SetTurn` via `ctx.clock.PerfCounter()`).
   - `CardPlayedTask` eligibility & buffering (strictly side-owned, all evidence flows through `self.filter`, zero raw 1-frame bypasses and zero cross-side contamination):
     - **Normal**: `fm.turn == expected_turn` -> run detection, feed `self.filter`, emit confirmed plays immediately (and flush any still-valid pending confirmed play from leading buffer).
     - **Trailing completion grace**: when `fm.turn != expected_turn` AND `(now - fm.turn_changed_at) <= 0.45 s` AND `self.filter.HasPendingCandidate()` -> continue evaluating **only** to finish confirming the already-started candidate on this side (if a different brand-new card appears during trailing grace, feed `-1` instead).
     - **Leading pending-turn buffer**: when `fm.turn != expected_turn` AND `RoundTask.raw_turn == expected_turn` -> run detection and feed `self.filter` normally on this side; if `self.filter` confirms a card before `fm.turn` switches, hold that **already-confirmed** play in a 1-slot side-local pending buffer (`pending_card`, `pending_t`, TTL `0.65 s`, already in `self.filter` cooldown so it cannot double-emit). Emit once if `fm.turn` confirms as `expected_turn` within TTL; otherwise discard cleanly.
2. **`CharInGame` Fallback Character Identification (`tasks/characters.py`)**:
   - **Explicit Scope**: Recovers **living (non-defeated)** unknown character slots in an **already-started match** (`GameStart` already transitioned into `ActionPhase`) when VS screen recognition was incomplete or skipped/brief. (Mid-match attachment without `GameStart` and defeated-card classification are explicit non-goals.)
   - **Execution**:
     - When `self.region == ERegionType.CharInGame`, run fallback ONLY if any `task.card_id < 0` (automatically stops at `0 ms` cost once all 6 characters are known).
     - Throttle scan to `5 Hz` (`0.20 s` interval) using each slot's dedicated `CharInGameFallback` filter profile (`window_time=1.60s, confirm_time=0.50s, max_dt=0.25s, min_frames=3`).
     - For each unknown slot `i`: check both normal position (`crop_box`) and active-elevated position (`crop_box` shifted by `active_deltaY`) using `char_ingame_l1` + masked Layer 2 (`char_ingame_mask`, excluding left HP/equipment circles, right energy diamonds, bottom status); reject defeated red-overlay cards (low Layer 2 score / high red-channel wash). Pick the higher-scoring valid alignment and feed into the slot's fallback filter.
     - Reuse the exact same `my_emitted` / `op_emitted` emission path as `TickVS` (preserving the 6-ID `OpCharacters` contract and all 13 AST `EmitEvent` payload fixtures in `test_m5_config_events.py` — do NOT add extra `EmitEvent` call sites!).
   - Keep `TickInGame` active-index detection disabled (avoiding unrequested `ActiveIndices` churn).
3. **7.2 Test Corpus & `deferred_variants` Evaluation**:
   - Replay `agent/temp/BV19bCgzLEbo_1080p.mp4` **from `t=0`** (natural `GameStart` at `t=1.93s` -> `StartingHand` -> `ActionPhase` -> `GameOver` at `t=645.77s`) so every state and task genuinely executes, explicitly verifying `ActionPhase` + `OpPlayed` execution over the empty-board beam window (`t=620..646s`, asserting 0 false positives at `t=628.2s`), Golden cards (`「魔女的课业」`, `幻戏倒计时：3`), and modern 7.2 cards. Also extract representative single-frame crops into `agent/temp/bv_frames/` for direct adapter inspection and visual HTML report cards.
   - Evaluate 4-color `呼噜噜秘藏瓶` (`cards/metadata.json` `deferred_variants`) via offline/synthetic color-orb cluster verification and document results cleanly without mutating `develop/cards`.

---

## 7. Verification & Acceptance Plan

### Checkpoint B calibration evidence

- The captured Lotus Golden card enlarges its internal artwork by approximately 20%. A bounded `1.20` template-scale retry runs only after ordinary Layer 2 rejection, with the same absolute and margin gates. Transformed template masks intersect the query safe mask before erosion, and Layer 3 patches use the same transform. The measured Lotus score improves from `0.622` to `0.929` with a `0.194` margin; no manual Golden templates are stored.
- For clusters containing several different variations, the second mined patch targets the sibling pair least covered by the first global-variance patch. It remains a non-overlapping `10x10` masked Lab-variance maximum subject to the 30% energy gate. This separates Countdown 3/2 without hardcoded IDs or a weaker margin.
- Character InGame uses a calibrated Layer 2 threshold of `0.62` and a stronger `0.10` margin. This recognizes 30/30 living slots across all five aspect ratios, rejects 541 spatially disjoint gameplay background crops, and rejects all 60 heavy red-wash probes. Action and VS thresholds remain unchanged.
- Dirty gating additionally requires every sampled pixel's mean channel difference to be below `8.0`. This conservative local-change guard catches center-card and deck onsets whose whole-ROI MAD remains below `2.5`; the original idle-only conditions and `0.25` second refresh still apply.
- When a confirmed leading play is flushed after an eligibility gap, `HoldConfirmed()` restores suppression for that identity without adding votes or erasing a distinct pending candidate. This closes the duplicate-event edge case found during Round 1 review.
- Trailing completion records the candidate's confirmed-own-turn epoch. A leading-only candidate cannot become a trailing play after an unrelated turn transition. The eligible trailing identity is captured before filtering clears its candidate window, so a raw-turn bounce cannot divert its confirmation into an expiring leading buffer; a different new card still follows the leading buffer path.

1. **Automated Test Suites**:
   - `cicd/scripts/verify.ps1` (Debug & Release x64 MSBuild, isolated `dotnet test -p:LumiTestBuild=true`, Main/OB `--smoke-resources`, all Python unit tests + `cicd/tests`).
   - New unit test modules wired into `verify.ps1`:
     - `test_stage2_correctness.py` (all 4 Stage 2 fixes, WeMeet single card-back resize, timestamped `CardFlow` vote expiration, DB build SHA-256 determinism)
     - `test_stream_filter.py` (20/30/50/60 FPS invariance, lag spike rejection, backward clock reset, non-sticky strictness, `allow_preempt_distinct` on consecutive fast plays, `CharInGameFallback` 5 Hz jitter confirmation, `PrevSignalHasLeft`)
     - `test_cv_recognition.py` (3-layer Lab search, zero-energy/NaN/flat-block rejection, masked Layer 2 overlay invariance, >5-member Layer 3 cluster evaluation, Golden cards without `extras`, negative background rejection, Idle-Only Dirty-ROI ON/OFF A/B parity + local-patch blind-spot test, `CharInGame` fallback, turn-transition grace buffering including cross-side isolation)
2. **Stage 1A Full Evaluation & Benchmark**:
   - `run_pipeline.py validate --all`
   - `run_pipeline.py run --suite fast` (all 8 `XFAIL` promoted to `PASS` in local `cards/testcases/`, `0 FAIL`, `0 ERROR`, `source_art.mismatched == 0`)
   - `run_pipeline.py run --suite all --benchmark --repeat 3` + `perf-compare` against the BEFORE baseline (`agent/temp/backend-tests/runs/20261209T150344-local-0a6efe90a8/report.json`)
   - Cross-FPS `20 / 30 / 50 Hz` video replay invariance check + Dirty-ROI ON vs OFF A/B event equality check
   - `BV19bCgzLEbo_1080p.mp4` full-match & clipped 7.2 accuracy/false-positive audit (0 hallucinated `OpPlayed` at `t=628.2s`, accurate 7.2 card recall)
3. **Standalone Visual HTML Audit Report**:
   - Generated at `agent/temp/backend-cv-optimization-report.html` summarizing all completed tasks, architecture diagrams, before/after accuracy, DB collision counts, latency/FPS benchmarks, Dirty-ROI A/B parity, `BV19bCgzLEbo` visual frame cards, review triage log, and staged git diff summary.

---

## 8. Phase 6 (Step A): Digit/Control Preprocessing & Allocation Micro-Optimizations

### 8.1 A1 — Compact Two-Step Digit AHash (`watcher/feature.py`)
- **Problem**: `ExtractFeature_Digit_Binalized(binary, ctx=None)` currently upscales every tiny binary digit crop to `(160, 160)` via `cv2.INTER_LANCZOS4` and divides by `255.0` before `AHash` immediately downscales it to `(10, 10)` (`0.145 ms` per call; ~`0.87 ms` for 6 center digits).
- **Design**:
  - Replace the `160x160 LANCZOS4` upscale and `/ 255.0` conversion with compact `32x32` `cv2.INTER_CUBIC` followed by `AHash(binary.astype(np.float32), hash_size=hash_size, mean=np.mean)` (~`0.018 ms` per call — **~8x faster** than `160x160 LANCZOS4`, avoiding non-integer `uint8` `INTER_AREA` thin-stroke aliasing while achieving `157 PASS / 0 FAIL` on Stage 1A fast with zero threshold changes).
  - Keep `AHash(gray_image, hash_size=8, mean=np.median)` unchanged and backward-compatible for any direct caller (digit extraction explicitly uses `np.mean`).
  - Rebuild `assets/database/templates.npz` deterministically via `cicd/card_studio/build_database.py`. Empirical audit on all 20 `cards/digits/*.png` confirms minimum pairwise Hamming separation improves from `18` to **`19` bits**, and all 157 Stage 1A fast cases pass (`0 FAIL`).

### 8.2 A2 — Eliminate Redundant Grayscale & Division Overhead in Control Tasks
- **Problem**:
  - `ExtractFeature_Control_Grayed` divides the full-resolution Otsu `binary` (`float32`) by `255.0` even though `cv2.dct` is strictly linear (scaling by `1/255` cancels identically in `dct[1:] > dct[:-1]`). Meanwhile, resizing as `uint8` before `float32` introduces 1-bit quantization drift on 7 of 17 controls that flips boundary fixture `frame-2024-07-14-22-15-02` (`dist 27 -> 26`, false positive `Null -> Action`).
  - `GameOverTask.CropMainContent` (`tasks/game_over.py`) and `RoundTask.DetectCurrentRound` (`tasks/round.py`) compute `gray = cv2.cvtColor(buffer, cv2.COLOR_BGRA2GRAY)` for bounding-box segmentation, then slice the BGRA `buffer` and call `ExtractFeature_Control`, triggering a **second** `cv2.cvtColor(BGRA2GRAY)` on the cropped text.
- **Design**:
  - In `ExtractFeature_Control_Grayed(gray_image, ctx=None)`: keep local tight-crop Otsu thresholding (`cv2.threshold(gray_image, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)`) and pass `binary.astype(np.float32)` directly to `PHash_D(..., hash_size=hash_size)` without `/ 255.0` (100% bit-identical across all 17 controls with zero boundary regressions!).
  - In `GameOverTask`: keep `CropMainContent(buffer, ctx=None)` returning `(buffer[start:end, :], True)` for any external callers, and compute `gray` once inside `DetectGameResult` so it passes `gray[start:end, :]` directly to `ExtractFeature_Control_Grayed` (preserving `DEBUG_SAVE` on BGRA `buffer[start:end, :]`).
  - In `RoundTask.DetectCurrentRound`: pass `gray[remain_bbox.top:remain_bbox.bottom, remain_bbox.left:remain_bbox.right]` directly to `ExtractFeature_Control_Grayed` instead of calling `ExtractFeature_Control` on the BGRA slice (preserving `DEBUG_SAVE` on BGRA `buffer[...]`).

### 8.3 A3 — Reusable `ActionCardHandler` Pools (`tasks/card_flow.py`, `tasks/card_select.py`)
- Pre-allocate a reusable pool of `MAX_CENTER_CARDS = 10` `ActionCardHandler(ctx=self.ctx)` instances on `CardFlowTask` and `CardSelectTask` (growing lazily only if `n_cards > len(pool)`), calling `handler.OnResize(bbox)` on the slice `pool[:len(bboxes)]` each active frame instead of constructing new handler objects on every tick.

---

## 9. Phase 7 (Step B): Layout-First Batch-L1 Center Localization & Safe Stable-Slot L2 Reuse

### 9.1 Empirical Layout Geometry Model (All 5 Aspect Ratios, `N = 1..10`)
- Surveying all 20 Stage 1A `center_cards` fixtures (`756p`, `810p`, `900p`, `1080p`, `1440p`, and ultrawide `2150x900 E43_18`) plus 9 corpus videos and `BV19bCgzLEbo` (`agent/temp/center_layout_survey.json`) reveals the exact Unity `HorizontalLayoutGroup` placement rule for `N = 1..10` cards:
  - **`LAYOUT_SPAN_H = 4.90`** (container span in units of `flow_anchor.height`, invariant across `CanvasScaler` Match-Height ultrawide `E64_27`/`E43_18`/`E12_5` and Match-Width `E16_10`, achieving **`max_dx <= 2 px`** across all 20 Stage 1A `center_cards` cases including `center-18`/`center-19` at `2150x900`!).
  - For each `N in 1..10`:
    - `pitch(N) = LAYOUT_SPAN_H * flow_anchor.height / (N + 1)`
    - For slot `k in 0..N-1`:
      - `cx_k = client_width / 2.0 + (k - (N - 1) / 2.0) * pitch(N)`
      - `left_k = round(cx_k - flow_anchor.width / 2.0)`
      - `CropBox(left_k, flow_anchor.top, left_k + flow_anchor.width, flow_anchor.top + flow_anchor.height)`
    - Retain only boxes completely inside `(0, 0, client_width, client_height)`.
  - Precompute `self._layout_boxes[N]` for `N = 1..10` and `self.center_art_crop = CropBox(self.center_crop.left, self.flow_anchor.top, self.center_crop.right, self.flow_anchor.bottom)` once in `CenterCropTask.OnResize()` (zero per-frame geometry allocation).

### 9.2 B1 — Unified Overlap-Free 6-Sentinel Batch Layer 1 Detection & Zero-Duplicate L1 Handoff
1. **API, DirtyGate & Mock Compatibility Preservation**:
   - `CenterCropTask.DetectCenterCards(self)` preserves its exact signature and `(bboxes, costs)` return tuple (required by Stage 1A `backend.py` `center_cards` adapter, `observer.OnCenterCards`, and unit tests that mock `DetectCenterCards`).
   - Idle skipping uses `DirtyGate` on `self.center_art_crop` (`y = flow_anchor.top..bottom`, covering both the cost-orb strip and the full card-artwork body examined by L1; width/height > 4 across all 5 aspect ratios so `DirtyGate` keeps the exact same `32x4 = 128`-point packed sample grid at zero extra cost, eliminating the blind spot where artwork appears while the top strip is unchanged).
   - Store the winning frame's precomputed L1 outputs on `self._last_l1_cache = (frame_buffer, box_keys, l1_vectors, l1_sims)` (cleared on `Reset()`, `OnResize()`, or empty detection). When `CardFlowTask` / `CardSelectTask` calls `self._ConsumePrecomputedL1(frame_buffer, bboxes)`, it verifies `frame_buffer is cached_frame` and exact `(left, top, right, bottom)` key match; if a test mocks `DetectCenterCards`, the check cleanly misses and `ActionCardHandler.UpdateBatch` computes L1 normally.
   - Extend `CardRecognizer.RecognizeBatch` / `CardDatabase.RecognizeCards` / `CardHandler.UpdateBatch` with an optional keyword parameter `precomputed_l1=None` (list of `(l1_vector, l1_sims)` or `None` per image) so pixel resizing, `BGR2LAB`, and Layer 1 scoring are **never executed twice** for center cards. `CardHandler.UpdateBatch` forwards `precomputed_l1` to `db.RecognizeCards` ONLY when `precomputed_l1 is not None`, preserving 4-argument compatibility for existing recognition stubs; update `test_pipeline.py`'s `fake_database` fixture to expose lightweight `templates` (`action_l1`, `action_l2`, `digits_bits`), `recognizer`, and optional `precomputed_l1=None`.
   - **Overlap-Free Left-Visible L1 Descriptor (`ov_mask`, ZERO `templates.npz` Schema Change)**:
     - Because center cards stack left-to-right, at `N = 10` (`pitch / card_w ≈ 0.768`) the rightmost `23%` of slots `0..8` (`x >= 0.768`) is covered by card `k + 1`. Define `action_center_mask(L1_SIZE) = safe_mask("action", L1_SIZE) & (xs < 0.75)` (288 valid pixels = 13/16 columns, `864` dims).
     - Precompute canonical `action_center_l1` (`float32[num_actions, 864]`) deterministically ONCE in `CardRecognizer.__init__` by resizing `action_l2[:num_actions]` to `L1_SIZE` via `cv2.INTER_AREA` (`< 4 ms` load time; zero change to `templates.npz` schema; canonical action/token templates only, excluding `MyPlayed`/`OpPlayed` ArcaneLegend zoom views).
     - During localization, batch-extract `16x24` `lab` grids across pending boxes in **one single `cv2.cvtColor(..., cv2.COLOR_BGR2LAB)` call** (`extract_l1_labs_batch`, avoiding OpenCV's ~0.09 ms per-call `cvtColor` overhead — 5x faster than per-box conversion!) and derive `v_ov` (`864` dims) via vectorized row norms (`vectors_from_labs_batch`), caching each box's `16x24` `lab` tile in a per-call dict. Once winning `N` is selected:
       - For overlapped slots (`k < N - 1` when `N >= 9`), hand off `(v_ov_k, sims_ov_k)` directly into `precomputed_l1` (eliminating right-edge neighbor contamination in Layer 1 — empirically raising synthetic `N = 10` recognition from `8/10` to `10/10` and recovering previously missed `center-14`/`center-17` slot 8!).
       - For unoccluded slots (`N <= 8` and slot `N - 1` of `N >= 9`), derive `v_full` (`1044` dims) directly from the cached `16x24` `lab` grid (zero extra resize/cvtColor) and compute `sims_full = V_full @ action_l1[:num_actions].T` (`~0.02 ms`), preserving full-mask discrimination (e.g., `center-2` slot 0).
2. **Unified Exact-Count 6-Sentinel Detection (Shared by `CardFlowTask` and `CardSelectTask`)**:
   - Both `CardFlowTask` and `CardSelectTask` (`StartingHand`, `NatureAndWisdom_Draw`, `NatureAndWisdom_Select`) run the same unified 6-sentinel exact-count detector (eliminating blind subset errors such as `N=2 ⊂ N=5` while preserving `CardSelectTask.Tick()`'s `len(bboxes) == self.n_cards` contract).
   - **Stage 1 (6-Sentinel Batch L1 Probe, `~0.13 ms`)**: Precompute 6 sentinel boxes in `OnResize()`:
     - 1 odd center sentinel: `layout[1][0]` (`cx = 0.500`, shared by all odd `N in {1, 3, 5, 7, 9}`).
     - 5 even right-inner sentinels: `layout[N][N // 2]` for `N in {2, 4, 6, 8, 10}` (each sits at `+pitch(N)/2`).
     - Run ONE single Batch L1 against `action_center_l1` across the 6 sentinel boxes.
     - **Lossless Sentinel Admission (aligned with Stage 3 thresholds `L1_STRONG = 0.66`, `L1_FLOOR = 0.52`)**:
       - Odd sentinel `>= 0.66` admits `{1, 3, 5, 7, 9}`; odd sentinel in `[0.52, 0.66)` admits `{5, 7, 9}`.
       - Even sentinel for `N in {2, 4}` admits `N` when `>= 0.66`; even sentinel for `N in {6, 8, 10}` admits `N` when `>= 0.52`.
       - If no candidate `N` is admitted, return `[], []` immediately.
   - **Stage 2 (Lossless Outer-Edge Pre-Filter + Deduplicated Expansion)**:
     - Before expanding interior slots of admitted candidates `N >= 3`, run a lossless two-step outer-edge filter: first batch-evaluate `layout[N][0]` for admitted `N >= 3` and prune any `N` that already violates Stage 3 (`s[0] < 0.66` for `N <= 4`, or `s[0] < 0.52` or `(sentinel < 0.66) + (s[0] < 0.66) >= 2` for `N >= 5`); then batch-evaluate `layout[N][-1]` for surviving `N >= 3` and prune any `N` where `s[-1] < 0.66` (`N <= 4`) or `s[-1] < 0.52` or `(sentinel < 0.66) + (s[0] < 0.66) + (s[-1] < 0.66) >= 2` (`N >= 5`).
     - Deduplicate and evaluate the remaining interior boxes ONLY for surviving candidates in **one single Batch L1** call against `action_center_l1` (100% mathematically equivalent to full expansion; avoids expanding 40+ boxes when an odd layout overlaps even sentinels or a noisy combat frame triggers 1 sentinel).
   - **Stage 3 (Overlap-Safe Validation, Borderline L2 Sanity Gate & Geometric-Superset Veto)**:
     - Evaluate each admitted candidate `N` (requiring `len(layout[N]) == N`) using its `action_center_l1` max similarities `[s_0, ..., s_{N-1}]`:
       - For `N <= 4`: require **all `N` slots** `>= 0.66` and `mean(s) >= 0.74`.
       - For `N >= 5`: require at least `N - 1` slots `>= 0.66` (surviving 1 dimmed/partially occluded slot such as `center-2` slot 0 at `0.566` while disqualifying `N=2 -> N=5` background expansions like `frame-2024-06-25-21-09-59`), `min(s) >= 0.52`, and `mean(s) >= 0.74`.
     - Select the valid candidate `N` maximizing `score(N) = sum(max(0.0, s_k - 0.64) for s_k in s)` (breaking ties by larger `N`).
     - **Borderline L2 Sanity Gate**: If `mean(s) < 0.84` and `getattr(self.db, "recognizer", None) is not None`, verify the single strongest-L1 slot (`argmax(s)`) with full Layer 2 (`RecognizeCards` on 1 crop); if `card_id < 0`, reject the candidate and return `[], []` (eliminates false positives on busy non-card gameplay frames such as `round-frame-*` / `frame-2024-10-04-*` while keeping 0 ms overhead on normal center hands where `mean >= 0.89`).
     - **Incomplete-Superset Veto (`N <= 4`, with lossless 2-strike short-circuit)**: If the winning `N <= 4`, check every geometric superset `M` (`N < M <= 10`, `(M + 1) % (N + 1) == 0`, `len(layout[M]) == M`). First batch-evaluate at most **one** uncached probe box per superset `M` whose already-evaluated sentinel scored `< 0.66`; if any superset `M` already has `>= 2` slots `< 0.66` (e.g., sentinel `< 0.66` and probe `< 0.66`), `M` mathematically cannot reach `M - 1` strong slots and is skipped immediately without evaluating its remaining boxes. Otherwise evaluate `M`'s remaining boxes; if `sum(s_m >= 0.66 for s_m in ms) >= M - 1`, run Layer 2 on the passing extra slots of `M` not in `layout[N]` (when `recognizer` is available; otherwise treat passing L1 extra slots directly as evidence). If `confirmed_extra + N >= M - 1`, **veto `N` and return `[], []`** (prevents an incomplete larger layout such as `N = 5` missing 1 obscured/flipped card from falsely collapsing to `N = 2` or `N = 1`, while preserving genuine `N = 1` frames like `center-4` where an off-axis `OpPlayed` card fails L2).
     - Empirical read-only verification confirms **112/112 Stage 1A frames** (`20` `center_cards` + `78` `frame_all` + `14` `round`), **0** on `center1` with left or center card obscured, and **400/400** random synthetic `N = 1..10` rows (including the exact 10-card sequence `[210, 30, 241, 181, 253, 422, 72, 148, 81, 157]`).
3. **Post-Localization Per-Card Cost-Orb Reader (Zero Full-Strip Contour Scan, Preserving Contour Merge)**:
   - Once the winning `N` card boxes are localized, read each card's on-screen cost digit **independently inside its small top-left cost-orb crop**:
     - Horizontal window: centered at `cx_orb = bbox.left + self.flow_anchor.left`, half-width `half_w = max(12, round(0.14 * self.flow_anchor.width))`, clamped to `[0, frame_width]`.
     - Vertical band: `[self.center_crop.top, self.center_crop.bottom]`.
     - Inside this tiny ~`56x54 px` crop (30x fewer pixels than the old `1651x54` strip), run local threshold `75` (`THRESH_BINARY_INV`) + `MORPH_CLOSE` + contour height/width filter (`FILTER_H`, `FILTER_W`) + **the exact existing left-to-right intersecting/touching contour-merge loop (`CanMerge`, preserving split-digit fixtures like `center-9`)** + local `cdf 0.20` crop + A1 `ExtractFeature_Digit_Binalized` -> `EAnnType.DIGITS` search (among valid matched digits `0..6`, select the merged box whose horizontal center is closest to `cx_orb`).
     - Return `0..6` when matched cleanly (`10 <= digit <= 19` and `dist <= strict_threshold`, mapped to `0..6`); otherwise return **`-1`** (obscured/glowing/cost>6) **without ever dropping or invalidating the card box**!
   - Never fabricate `costs` from `db.json` (preserving historical balance-patched Stage 1A fixtures `center-11`, `center-14..17`, `center-20`).
   - In `CardRecognizer._Recognize`, normalize `observed_cost` so negative values (`< 0`) are treated as `None` (no tie-break applied).

### 9.3 B2 — Guarded Stable-Slot Layer 2 & Active-Layout Reuse (Shared by `CardFlowTask` and `CardSelectTask`)
- **Motivation**: During active center-card display (`StartingHand` `N = 5` for ~400 frames, `CardFlow` `N = 2..10` for ~30–90 frames), both localization and Layer 2 shift-aligned block scoring run redundantly while the displayed cards barely change across consecutive 30/50 FPS frames.
- **Shared Active-Layout Stability Fast-Track (`CenterCropTask._DetectCenterCards`, gated by `cfg.stable_slot_l2_reuse`)**:
  - After a full 6-sentinel detection succeeds with `N` boxes at timestamp `t_full`, cache `(frame_shape, N, boxes, costs, prev_ov_vecs, prev_l1_vectors, prev_l1_sims, art_snapshot, t_full)` (cleared unconditionally on `Reset()`, `OnResize()`, empty detection, `cfg.stable_slot_l2_reuse == False`, or backward clock jump).
  - On subsequent ticks with `0.0 <= now - t_full < 0.15` and identical `frame_buffer.shape[:2]`:
    - For `N <= 4`, first verify the 128-point packed sample of `self.center_art_crop` has `MAD < 2.5` and `peak < 8.0` against `art_snapshot` (ensuring no extra card appeared in empty flanking space!).
    - Batch-extract ONLY the `N` boxes' `ov_l1` vectors (`~0.08–0.18 ms`): if **every** slot satisfies `float(np.dot(cur_ov_k, prev_ov_k)) >= 0.996`, immediately reuse `(boxes, costs)` and hand off updated `precomputed_l1` (`(cur_ov_k, prev_sims_k)` for overlapped `N >= 9` slots `0..N-2`, and freshly derived `(cur_full_k, prev_sims_k)` from the cached `16x24` Lab grid for unoccluded slots!) — skipping all 6 sentinels, outer-edge probes, superset checks, and cost re-reads! Otherwise fall through cleanly to the full 6-sentinel detector.
- **5 Mandatory Safety Valves for Slot Layer 2 Reuse (`CenterCropTask._RecognizeCenterSlots`, used by both `CardFlowTask` and `CardSelectTask`)** (reuse previous slot `i` recognition result `(card_id, dist, details, quality)` ONLY when **ALL 5** hold simultaneously):
  1. **Exact Geometry Match**: Current `num_bboxes` and slot `i`'s `(left, top, right, bottom)` match the cached entry for slot `i`.
  2. **Confusable-Cluster Exemption**: Cached `card_id >= 0` AND `card_id not in self.db.recognizer.member_clusters` — every card in any of the 14 Layer 3 confusable clusters ALWAYS executes fresh Layer 2 + Layer 3 every frame so local-patch twins (`幻戏倒计时`, `祝佑`, etc.) can never be misclassified by a stale L1 cache.
  3. **Strict L1 Cosine Stability**: Current slot `i` unit L1 vector has `float(np.dot(cur_l1, cached_l1)) >= 0.996` against the L1 vector from the last fresh Layer 2 evaluation (catching any card flip, swap, animation onset, or Golden shimmer jump immediately).
  4. **High-Confidence Prior**: Last fresh Layer 2 evaluation satisfied `l2 >= 0.85` AND `margin >= 0.10`.
  5. **Bounded Time Ceiling**: `0.0 <= now - cached_eval_t < 0.15` seconds (guarantees a fresh Layer 2 audit at least every `0.15 s`; cache is also cleared unconditionally on `Reset()`, `OnResize()`, `num_bboxes` change, or backward clock jump).
- **Observer, Mock Fallback & Filter Contract**:
  - Bypass B2 cache lookup AND cache population completely whenever `precomputed_l1` is absent (`None`, e.g., mocked `DetectCenterCards` in `test_stage2_correctness.py`), `getattr(self.db, "recognizer", None)` is `None`, or `details` is not a dict containing numeric `"l2"` and `"margin"`.
  - Even on a reused slot, feed the exact same vote `(now, card_id, weight, dist)` to `card_recorder[num_bboxes][i]` and `valid_dists`, and invoke `ctx.observer.OnCardUpdated` on the reused `ActionCardHandler` with its restored `(card_id, dist, details)` and `quality` so `StreamFilter`, temporal voting, and diagnostics remain 100% consistent.
  - Controlled by `cfg.stable_slot_l2_reuse` (default `True`), enabling strict ON vs OFF A/B parity testing across all 8 corpus videos + `BV19bCgzLEbo` (hard gate: **0.000 s** semantic event difference).

### 9.4 Phase 6 & 7 Verification Plan
- **Unit Tests** (added to `test_cv_recognition.py` / new `test_center_layout.py`, wired into `verify.ps1`):
  - A1/A2: Digit compact `32x32 INTER_CUBIC -> float32 AHash` 20-template minimum Hamming separation (`>= 18`, empirically `19`), control exact `float32` `PHash_D` bit parity & single-`BGRA2GRAY` parity on `GameOverTask` / `GamePhaseTask` / `RoundTask`, and 2x cold deterministic DB SHA-256 identity.
  - A3: Handler pool reuse in `CardFlowTask` / `CardSelectTask` (same object identities across ticks, clean reset across `N` changes).
  - B1: Synthetic & real layout accuracy for `N = 1..10` (explicitly covering **varied synthetic `N = 7, 8, 9, 10` overlapping cards** including `[210, 30, 241, 181, 253, 422, 72, 148, 81, 157]`!), lossless weak-sentinel admission (weak `0.55` slot at `N=6` right-inner sentinel or `N=5` center sentinel still detected!), incomplete-superset veto (`center1` with left or center card obscured returns `0` instead of `2` or `1`; `N=2` `CardSelectTask` rejects 5-card `center-1`; `frame-2024-06-25-21-09-59` returns `2` instead of `5`; `center-4` returns `1`), borderline L2 non-card rejection (`round-frame-*`, `frame-2024-10-04-20-38-20`), split-contour cost digit merge (`center-9`), glowing/obscured cost-orb fallback returning `cost=-1` while keeping all `N` card boxes and exact card recognition intact, `DirtyGate` artwork-change sensitivity (`center_art_crop`), and `DetectCenterCards` / `fake_database` mock compatibility (`test_stage2_correctness.py`, `test_pipeline.py`).
  - B2: Unit tests verifying each of the 5 safety valves individually (geometry change, confusable-cluster member ALWAYS runs fresh L2, L1 cosine `< 0.996` invalidates, low `l2`/`margin` never caches, `>= 0.15 s` forces refresh, backward clock jump resets cache).
- **Full Host Acceptance**:
  - MSBuild Debug/Release x64, isolated `dotnet test -p:LumiTestBuild=true`, 4/4 Main/OB `--smoke-resources`, all Watcher Python test suites, 2x cold DB SHA-256 + `556/556` + `741/741` audit, Stage 1A `validate --all` (171 PASS) + `suite fast` (157 PASS / 0 FAIL / 0 XFAIL, incl. all 20 `center_cards`, 10 `digit`, 14 `round`), `suite all --benchmark` + `perf-compare`, full `BV19bCgzLEbo` (`19,578` frames) ON/OFF parity for both `dirty_roi_gating` and `stable_slot_l2_reuse`, 20/30/50 Hz cross-FPS invariance, and 300-sample 1080p/2K latency benchmarks vs Legacy BEFORE and Commit 1.

---

## 10. Phase 8 (Stage 1B): Remote Video Acquisition Extension for Offline Test Pipeline

### 10.1 Design Principle: Minimal Extension on Existing `video` Cases (Zero Downstream Fork)
- Rather than inventing a second `source` contract or hash-named cache hierarchy, `remote` is an **optional acquisition recipe** attached to any normal `kind == "video"` case that retains its canonical local `source: { "root": "...", "path": "..." }`.
- When the resolved local `source_path` already exists, the pipeline reuses it directly; when missing, a main-process pre-flight step downloads the video into `source_path` before entering the existing worker/replay path.
- **Zero changes** are needed in `sources.py`, `backend.py`, `checks.py`, `templates/viewer.html`, `apply_review`, `compare`, or `perf-compare`, and manual local file drop-in works offline with zero `yt-dlp` or cookie requirements.

### 10.2 Case Schema & Pack Consistency (`watcher/test/pipeline/config.py`)
- **`remote` field** (optional, allowed ONLY when `case["kind"] == "video"`):
  ```json
  "remote": {
    "url": "https://www.bilibili.com/video/BV19bCgzLEbo",
    "clip": null,
    "quality": "1080p"
  }
  ```
  - Allowed keys: `{"url", "clip", "quality"}` (reject unknown keys to catch typos early).
  - `url`: required non-empty `str`; parsed via `urllib.parse.urlsplit`; MUST use scheme `https`, have no embedded username/password (`parsed.username is None and parsed.password is None`), and have a normalized lowercase hostname strictly equal to or a subdomain of:
    - Bilibili (`provider = "bilibili"`): `bilibili.com`, `b23.tv`
    - YouTube (`provider = "youtube"`): `youtube.com`, `youtu.be`
  - `clip`: optional `None` (default = download full video) or `{"start": <number >= 0>, "end": <number > start>}` (finite `int`/`float` seconds, matching `replay.start` / `replay.end`; allowed keys `{"start", "end"}`). Note: when `clip` is omitted/`None`, `replay.start`/`replay.end` address the full source timeline; when `clip` is set, the cached file contains only that clipped segment starting at relative `0 s`.
  - `quality`: optional `str`, default `"1080p"`, restricted to `{"720p", "1080p", "1440p", "best"}`. Because bundled OpenCV (`cicd/wheels/build_opencv_minimal.ps1`) uses Windows Media Foundation (`WITH_FFMPEG=OFF`), the `yt-dlp` format selector prioritizes H.264 (`avc1`) MP4 `<= max_height` via `-S "vcodec:h264,res:<H>,ext:mp4:m4a"` with `-f "bv*[vcodec^=avc1][height<=<H>]+ba[ext=m4a]/b[vcodec^=avc1][height<=<H>]/bv*[height<=<H>]+ba/b[height<=<H>]"` (or omit `height<=<H>` for `"best"`), `--merge-output-format mp4`, and `--remux-video mp4` (requiring `ffmpeg` when remux/merge/clip is needed), plus a post-download OpenCV `cv2.VideoCapture.isOpened()` readability check before publishing.
- **Containment & Pack-Level Conflict Checks**:
  - In `make_plan(pack, case, require_source=True)`:
    - Resolve `source_path = (pack["roots"][root] / path).resolve()` and require that for `remote` cases, `source_path` remains strictly inside `pack["roots"][root].resolve()` (preventing `..` path traversal on download writes).
    - Default `require_source=True` preserves existing behavior for all callers. `validate` passes `require_source=not bool(case.get("remote"))` so `validate --all` stays 100% offline and fast even before remote videos are downloaded.
  - In `load_pack()`: verify that if multiple cases declare `remote` and resolve to the same `source_path`, their normalized `(provider, url, clip, quality)` specs are identical (fail fast with `ConfigError` on conflicting specs for one file path).
- **Dedicated Remote Asset Root (`cards/testcases/pack.json`)**:
  - Add `"remote_media": "media/remote"` to `asset_roots` in branch-local `cards/testcases/pack.json`. By default remote videos land inside already-gitignored `cards/testcases/media/remote/`; any machine or worktree wanting remote downloads stored elsewhere (e.g., a shared drive or `temp/`) overrides ONLY `"remote_media"` in gitignored `pack.local.json` without affecting `media/frames/` or `media/crops/`.
  - Compatibility note: adding `video-bv-72-match` (`tags: ["video", "remote"]`, `enabled: true`) to `cards/testcases/cases/videos.json` automatically includes it in `suites/videos.json` and `suites/all.json` (while `suites/fast.json` remains 162 cases, zero videos). Existing `all`-suite baselines for `compare_runs.py` should be regenerated after adding the case (`OBSERVED` remains accepted by `verify.ps1`).

### 10.3 Zero-Leak Local Privacy Config (`watcher/test/pipeline/remote_media.py`)
- Modeled directly on Card Studio `cicd/card_studio/credentials.py`: **zero machine-local absolute paths or secrets in tracked files or `.remote.json`**, and **zero private acquisition configuration values** (`cookies_file` path/contents, `cookies_from_browser`, `proxy` URL/credentials, custom tool paths, `local_config.json` path) emitted in `doctor`, logs, errors, `report.json`, or `report.html` (while preserving existing frozen `runner.py`/`backend.py` fields such as `source_path`, `run_dir`, and `doctor.repo` untouched).
- **Config File Resolution Precedence**:
  1. Explicit CLI `--media-config <path>` (resolved before `os.chdir` in `run_pipeline.py`)
  2. Environment variable `LUMITRACKER_TEST_CONFIG`
  3. Default ignored path `temp/backend_tests/local_config.json` (if present; covered by root `.gitignore` `/temp`)
- **Config JSON Schema** (shipped as zero-secret placeholder template `watcher/test/pipeline/local_config.example.json`):
  ```json
  {
    "schema_version": 1,
    "tools": {
      "yt_dlp": "",
      "ffmpeg": ""
    },
    "providers": {
      "bilibili": {
        "cookies_file": "",
        "cookies_from_browser": "",
        "proxy": ""
      },
      "youtube": {
        "cookies_file": "",
        "cookies_from_browser": "",
        "proxy": ""
      }
    }
  }
  ```
- **Per-Field Resolution**:
  - `tools.yt_dlp` / `tools.ffmpeg`: local config value > env (`LUMITRACKER_YT_DLP` / `LUMITRACKER_FFMPEG`) > `shutil.which("yt-dlp")` / `shutil.which("ffmpeg")`.
  - `providers.<p>.cookies_file`: local config value (relative paths resolved against `config_path.parent`, matching `pack.json`) > env (`LUMITRACKER_BILI_COOKIES` / `LUMITRACKER_YT_COOKIES`, relative paths resolved against `REPO`).
  - `providers.<p>.cookies_from_browser`: local config value > env (`LUMITRACKER_BILI_COOKIES_BROWSER` / `LUMITRACKER_YT_COOKIES_BROWSER`). Used only when `cookies_file` is empty.
  - `providers.<p>.proxy`: local config value > env (`LUMITRACKER_BILI_PROXY` / `LUMITRACKER_YT_PROXY`).
- **Zero-Leak Reporting & Subprocess Output Isolation**:
  - `describe_media_config(cfg)` (returned by `doctor`) emits ONLY non-secret booleans/sources (`yt_dlp_available`, `ffmpeg_available`, `config_loaded`, per-provider `cookies_configured`, `cookies_source`, `proxy_configured`) — never cookie contents, cookie/tool/config paths, or proxy URLs.
  - All `yt-dlp` invocations MUST capture both stdout and stderr (`capture_output=True, text=True, encoding="utf-8", errors="replace"`) so downloader output can never contaminate `run_pipeline.py`'s JSON stdout (parsed by `verify.ps1`) and downloader warnings (which can echo malformed cookie lines) are never forwarded; similarly, wrap config-file I/O, cookie-file I/O, and subprocess launch exceptions in sanitized application-owned errors (never interpolating raw `local_config`, `cookies_file`, `proxy`, or tool paths into exception text that `error_result()` or top-level CLI error handling serializes).

### 10.4 Atomic Download, Sidecar Freshness Guard & Runner Integration
- **Sidecar Path**: `Path(str(target_path) + ".remote.json")` storing strictly non-secret metadata: `{"schema_version": 1, "complete": true, "provider", "url", "clip", "quality", "fetched_at"}`.
- **`ensure_remote_video(target_path, remote, media_config, offline=False, refresh=False)`**:
  1. If `target_path.is_file()` and not `refresh`:
     - If sidecar exists: read it; if `complete is True` and `(provider, url, clip, quality)` matches `normalized_remote(remote)` -> return `{"status": "cached"}`. If `complete is not True` (interrupted prior update), refuse to treat as a valid cache hit or manual file (in online mode re-download cleanly; in offline mode raise `FileNotFoundError`). If `complete is True` and metadata mismatches -> raise `ConfigError` instructing `--refresh-media` or a distinct `source.path`.
     - If sidecar does NOT exist: treat as manually provided local video -> return `{"status": "local"}`.
  2. If `offline`: raise `FileNotFoundError` (so `required: false` cases `SKIP` and `required: true` cases `ERROR`).
  3. Create destination directory `target_path.parent.mkdir(parents=True, exist_ok=True)` (after containment validation in `make_plan`).
  4. Reject obvious standalone YouTube playlist URLs (`/playlist` path) during URL validation; reject `clip` combined with a `socks*://` proxy with an actionable sanitized `ConfigError` (since `yt-dlp`'s `FFmpegFD` section downloader does not support SOCKS proxies). Download via `subprocess.run(argv, shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace")` into `tempfile.TemporaryDirectory(dir=target_path.parent, prefix=".fetch_")` using:
     - `--ignore-config` (blocks ambient global/user `yt-dlp` configs from breaking downloads),
     - `--no-playlist`, `--merge-output-format mp4`, `--remux-video mp4`, format/sort flags for `quality`, `-o <tmpdir>/video.%(ext)s`,
     - `--ffmpeg-location <ffmpeg_path>` when `ffmpeg` is configured/available (requiring `ffmpeg` when `clip` is set, and failing cleanly if a selected merge/remux requires `ffmpeg` while missing),
     - `--download-sections *{start}-{end} --force-keyframes-at-cuts` when `clip` is set,
     - **disposable cookie copy**: when `cookies_file` is configured, verify it exists and copy it to `tmpdir / "cookies.txt"` via `shutil.copyfile` (wrapping any `OSError` in a sanitized exception), passing `--cookies <tmpdir>/cookies.txt` so `yt-dlp`'s cookie-jar save-on-close NEVER mutates the user's original cookie file (otherwise `--cookies-from-browser <browser>` if configured),
     - `--proxy <proxy>` if configured, and `-- <url>`.
  5. Verify **exactly one** non-empty output `.mp4` exists inside `tmpdir` AND decodes at least one non-empty frame with `cv2.VideoCapture` (`cap.isOpened()` and `ok, frame = cap.read()` with `ok and frame is not None and frame.size > 0`, always calling `cap.release()` in `finally` before file replacement on Windows), then publish with consistent sidecar bracketing:
     - Write `<target>.remote.json` atomically with `"complete": False` (staging marker so an interruption between replacements can never be misread as either the old recipe or a manual drop-in),
     - Atomically `os.replace(downloaded, target_path)`,
     - Write final `<target>.remote.json` atomically with `"complete": True` and `(provider, url, clip, quality, fetched_at)`.
     - `TemporaryDirectory` cleanup guarantees zero stray `.part`, `.m4s`, or disposable `cookies.txt` files on success or failure.
- **CLI & Runner Lifecycle (`runner.py`, `run_pipeline.py`)**:
  - Add `--media-config PATH` to `doctor`, `validate`, `fetch`, and `run`; add `--offline` and `--refresh-media` to `run`; add `fetch` subcommand (`--pack`, selection flags, `--media-config`, `--refresh-media`).
  - In `run_cases()`:
    1. First build a source-optional plan (`make_plan(pack, case, require_source=False)`) inside the per-case exception boundary so containment, schema, profile, and expectations are validated **before** any directory creation or download;
    2. Next, deduplicate valid enabled remote cases by resolved `source_path` and run `ensure_remote_video(...)` once per unique target in the main process inside a per-target `try/except`, caching any exception in `fetch_errors[source_path]`;
    3. Finally, for every case, translate any `fetch_errors[source_path]` through `error_result(case, pack["pack_id"], exc)` (preserving `SKIP` for `required=False` `FileNotFoundError` and `ERROR` otherwise) or finalize `make_plan(..., require_source=True)` and dispatch to the untouched `execute_case()` -> `VideoSource` pipeline (keeping network I/O outside `ProcessPoolExecutor` and outside `timing.backend`).
  - In `validate`: pass `require_source=not bool(case.get("remote"))` and include `"remote_cached": bool` for remote cases without making network calls.
  - Register `video-bv-72-match` (`https://www.bilibili.com/video/BV19bCgzLEbo`, `quality: "1080p"`, `tags: ["video", "remote"]`, `profile: "current"`, `source: {"root": "remote_media", "path": "BV19bCgzLEbo_1080p.mp4"}`) in branch-local `cards/testcases/cases/videos.json`.

### 10.5 Phase 8 Verification Plan
- **Offline Unit Tests** (mocked `subprocess.run`, zero network, wired into `verify.ps1`):
  - Schema validation: `remote` rejected on non-`video` cases, URL scheme/host/credential whitelist (`bilibili.com`, `b23.tv`, `youtube.com`, `youtu.be` allowed; `http://`, `file://`, embedded creds, unknown hosts rejected), `clip` bounds, `quality` preset, unknown keys, path traversal containment (verified BEFORE any mkdir/download), pack-level conflicting `remote` on shared `source_path`.
  - Privacy & subprocess safety: config precedence (`--media-config` > `LUMITRACKER_TEST_CONFIG` > default `temp/backend_tests/local_config.json` > env > `PATH`), relative path resolution, `describe_media_config()` and download error sanitization never leak cookies/proxy/paths/raw `yt-dlp` stderr, `--ignore-config` passed, `capture_output=True` set, and original `cookies_file` verified byte-for-byte unchanged even when mocked `yt-dlp` rewrites its `--cookies` argument.
  - Acquisition & runner: missing destination parent auto-created after containment check, cache hit (`cached`), manual file without sidecar (`local`), sidecar mismatch raises `ConfigError`, interrupted replacement (`complete: False` between video/sidecar swap) rejected as neither cache hit nor manual drop-in, `--refresh-media` overwrites cleanly, `--offline` yields `SKIP` (`required=False`) / `ERROR` (`required=True`) per case without aborting the batch, missing `ffmpeg` rejected when `clip` set, OpenCV unreadable-video check rejects corrupt output before replacing target, deduplication by resolved `source_path` (1 fetch for two cases sharing one destination; 2 fetches for one URL targeting two distinct destinations/clips), `validate` offline behavior, and `fetch` subcommand output.
- **Host End-to-End Acceptance**:
  - `validate --all` passes offline (`172 PASS`, exit 0); `suite fast` stays 0-video / 0-network (`162 cases`: `157 PASS / 5 OBSERVED / 0 FAIL`).
  - Configure gitignored `temp/backend_tests/local_config.json` pointing to existing gitignored `agent/temp/bili_cookies.txt` and verify: real `doctor` (zero secret paths), `fetch --case video-bv-72-match` (fresh download + `.remote.json` + OpenCV openable + `bili_cookies.txt` SHA-256 unchanged), full replay `run --case video-bv-72-match --visualization` (verifying `VideoSource` exact-EOF `diff=0` and clean `OBSERVED` report/HTML), cached `--offline` hit, and strict privacy scan of `git diff --cached`, `git -C cards diff --cached`, `doctor`, `report.json`, and `report.html`.
