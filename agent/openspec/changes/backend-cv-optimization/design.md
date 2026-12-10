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
