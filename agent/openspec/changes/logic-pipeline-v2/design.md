# Design: Logic Pipeline v2

## 1. Compatibility & Protocol Invariants

To preserve full wire compatibility across `LumiTracker`, `LumiTracker.OB`, `EnumParityTests`, and `assets/regions.json`:

1. **`EGameEvent` Unchanged**: Do NOT add or renumber enum members in `Enums.cs` / `enums.py`. Reuse existing duel-range events (`GameEventFirst .. GameEventLast`):
   - `EGameEvent.MyCreateHand`: `{"type": "MyCreateHand", "cards": [int, ...], "names": [str, ...]}`.
   - `EGameEvent.MyDiscard`: `{"type": "MyDiscard", "cards": [int, ...], "names": [str, ...], "reason": "effect" | "tuned"}`. Missing `"reason"` defaults to `"effect"` in C#.
   - `EGameEvent.MyCreateDeck`: Existing payload `{"type": "MyCreateDeck", "cards": [...], "names": [...]}` plus optional `"from_hand": true` emitted ONLY by `CardSelectTask.Flush()` when cards are returned from hand to deck (e.g., `NatureAndWisdom` selection). Normal token creation into deck omits `"from_hand"`.
2. **`ERegionType` Unchanged**: Keep `assets/regions.json` and `ERegionType` untouched. New auxiliary UI regions (`PreviewCard`, `TuningChevron`, `TuningChevronSearch`, `RightDice`, `BoardLuminance`) are defined in an explicit per-ratio helper `AuxiliaryRegion(ratio_type, name, client_width, client_height)` in `watcher/regions.py`, anchored to the real HUD layout in `assets/regions.json`:
   - `E16_9` canonical normalized boxes `(x, y, w, h)`:
     - `PreviewCard`: `(0.026, 0.095, 0.114, 0.344)` (top-left anchored)
     - `TuningChevron`: `(0.486, 0.752, 0.028, 0.048)` (bottom-center anchored)
     - `TuningChevronSearch`: `(0.476, 0.740, 0.048, 0.072)`
     - `RightDice`: `(0.958, 0.160, 0.030, 0.360)` (top-right anchored below `Settings`)
     - `BoardLuminance`: `(0.660, 0.180, 0.070, 0.145)` (upper-right clean table felt strictly between `CharInGame <= 0.653`, `OpPlayed >= 0.738`, and above `Center >= 0.338`: 0.0% overlap with all card displays and tuning dice sidebar)
   - `E64_27`, `E43_18`, `E12_5` (21:9 series): HUD-anchor-aligned horizontal pillarbox approximation of `E16_9` (`x_scale = (16/9) / aspect`, `x_off = (1.0 - x_scale) / 2.0`, `y_off = 0.0, y_scale = 1.0`).
   - `E16_10`: HUD-anchor-aligned mapping scaling HUD widgets by `y_scale = 0.90` while pinning top-HUD to top edge (`History`/`Settings` `regions.json:31-34`) and bottom-HUD to bottom edge:
     - `PreviewCard`: `(0.026, 0.086, 0.114, 0.310)` (top-pinned, `y` and `h` scaled by `0.90`)
     - `RightDice`: `(0.958, 0.144, 0.030, 0.324)` (top-pinned below `Settings`, `y` and `h` scaled by `0.90`)
     - `TuningChevron`: `(0.486, 0.777, 0.028, 0.043)` (bottom-pinned: `1.0 - (1.0 - 0.800) * 0.90 = 0.820` bottom edge)
     - `TuningChevronSearch`: `(0.476, 0.730, 0.048, 0.105)` (generous vertical search band covering both center-scaled and bottom-pinned offsets)
     - `BoardLuminance`: `(0.660, 0.180, 0.070, 0.130)` (0.0% overlap with `CharInGame`, `OpPlayed`, and `Center`)
3. **`OpPlayed` Side Ownership Preserved**: Per `CHANGELOG.md:85`, spectator mode renders our tuned card inside the right-side `OpPlayed` region. `CardPlayedTask` MUST preserve its existing turn-ownership logic (`normal`, `leading`, and bounded owned `trailing` completion per `card_played.py:68-121` and `test_cv_tasks.py:268`); the `!test0` `OpPlayed` failure is fixed at the root by upgrading `RoundTask.TickTurn()`.

## 2. Pillar 1 — Dedicated Zero-OCR Text, Digit & Turn CV (`watcher/text_cv.py`)

### 2.1 Offline Template Generation (`build_database.py` -> `templates.npz`)
Bump `DESCRIPTOR_VERSION = 2` in `cv_recognition.py`. Retain all 7 existing arrays (`action_l1`, `action_l2`, `char_l1`, `char_ingame_l1`, `char_l2`, `ctrls_bits`, `digits_bits`) so `ExactIndex` diagnostic APIs remain intact, and add 5 compact deterministic arrays (`69,480 bytes ≈ 67.9 KiB` uncompressed, ~25 KiB deflated):

| Array | Shape | Dtype | Construction |
| --- | --- | --- | --- |
| `digits_glyphs` | `(20, 20, 16)` | `float32` | Tight-crop binary glyph (`0..9` solid round, `10..19` outlined cost), aspect-preserving letterbox into `16x20` (1px margin), `3x3` box blur, zero-mean unit-norm. |
| `ctrls_strips` | `(13, 16, 48)` | `float32` | For all `ECtrlType(0..12)`, Otsu binarize -> `cv2.boundingRect` foreground crop -> resize to `(48, 16)` `INTER_AREA` -> `3x3` box blur -> zero-mean unit-norm. |
| `ctrls_meta` | `(13, 2)` | `float32` | Column 0: `log(width / height)` of foreground bbox; Column 1: foreground mean Lab `(b - 128.0)` chroma (distinguishes Gold `Win > 0` vs Blue `Lose < 0`). |
| `turn_lab` | `(2, 16, 16, 3)` | `uint8` | `16x16` CIE Lab templates for `MY_TURN` (index 0) and `OP_TURN` (index 1) from `control_my_turn.png` and `control_op_turn.png`. |
| `tuning_chevron` | `(24, 24)` | `float32` | Zero-mean unit-norm grayscale template resized to `(24, 24)` (`INTER_AREA`) from `cards/controls/control_tuning_chevron.png` when present, else deterministic anti-aliased geometric `>>` polyline fallback (keeps synthetic builder fixtures self-contained). |

**Optional TTF Font Synthesis Hook**: Add optional `--font-path <path>` CLI argument to `build_database.py` using `PIL.ImageFont` when installed to rasterize clean digit/text glyphs; default builds remain 100% Pillow-free and deterministic directly from `cards/digits/` and `cards/controls/`.

### 2.2 Runtime Matchers (`watcher/text_cv.py`)
1. **`MatchDigit(binary, templates, is_cost=False)`**:
   - Tight-crop foreground white pixels; reject empty or degenerate (`w < 2` or `h < 4`) crops.
   - Aspect-preserving letterbox to `16x20` (1px border, `INTER_AREA` if downscaling else `INTER_LINEAR`), `3x3` box blur, zero-mean unit-norm.
   - Dot product against `digits_glyphs[10:20]` (cost) or `digits_glyphs[0:10]` (round).
   - Accept iff `best_score >= 0.68` and `margin >= 0.05` (fallback: accept `best_score >= 0.80` with `margin >= 0.02` for clean `1`/`7` rasterization). Return `(digit, pseudo_dist)` where `pseudo_dist = max(0.0, (1.0 - best_score) * 100.0)` for `StreamFilter` compatibility.
2. **`MatchControlBanner(bgr_crop, gray_crop, templates, allowed_ids, check_chroma=False)`**:
   - Otsu binarize `gray_crop` -> `cv2.boundingRect` of foreground pixels -> reject if `w <= 8` or `h <= 6`.
   - Compute `query_log_ar = math.log(w / h)` and `48x16` Strip-ZNCC vector.
   - Filter `allowed_ids` by `|query_log_ar - ctrls_meta[i, 0]| <= 0.45`.
   - Score `zncc = float(np.dot(query_vec, ctrls_strips[i]))`.
   - For `GameOver` (`check_chroma=True`): compute foreground mean Lab `(b - 128.0)` on `bgr_crop[y:y+h, x:x+w, :3]`; require `Win` candidates to have `lab_b > -2.0` and `Lose` candidates to have `lab_b < +2.0` (empirically `Win = +7.3..+11.2`, `Lose = -11.0..-8.3`).
   - Accept iff `best_zncc >= 0.72` (margin `>= 0.06` against other allowed classes when multiple classes exist; or `>= 0.76` for single-class `GAME_START`).
3. **`MatchTurn(bgr_crop, templates)`**:
   - Resize `bgr_crop[:, :, :3]` to `(16, 16)` `INTER_AREA`, convert to CIE Lab.
   - Compute mean `b_signed = float(lab[:, :, 2].mean()) - 128.0` and mean `L = float(lab[:, :, 0].mean())`.
   - Reject very dark/dimmed frames (`L < 55.0`).
   - Compute normalized Lab cosine similarity (0.60 luminance + 0.40 chroma) against `turn_lab[0]` (`MY_TURN`) and `turn_lab[1]` (`OP_TURN`).
   - `MY_TURN`: `b_signed >= +12.0` and `sim_my >= 0.62` and `sim_my > sim_op`.
   - `OP_TURN`: `b_signed <= +3.0` and `sim_op >= 0.62` and `sim_op > sim_my`.
   - Empirically: Gold My Turn has `b_signed = +51.8`, Blue Op Turn has `b_signed = -26.2..-3.0`. Completely eliminates the `!test0 t=62.15s` 1-bit cliff.

### 2.3 Task Integration
- `RoundTask.TickTurn()` uses `MatchTurn` (fallback to legacy `PHash_D` ONLY when `db.templates` lacks `turn_lab`).
- `RoundTask.DetectCurrentRound()` uses `MatchDigit(..., is_cost=False)` + `MatchControlBanner(..., ROUND_IDS)` (fallback when v2 arrays absent).
- `CenterCropTask._ReadCost()` uses `MatchDigit(..., is_cost=True)` (fallback when `digits_glyphs` absent).
- `GamePhaseTask.DetectGamePhase()` uses `MatchControlBanner(..., PHASE_ACTION_IDS)` (fallback when `ctrls_strips` absent).
- `GameOverTask.DetectGameResult()` uses `MatchControlBanner(..., GAME_OVER_IDS, check_chroma=True)` (fallback when `ctrls_strips` absent).
- `GameStartTask.Tick()` uses `MatchControlBanner(..., [GAME_START])` (fallback when `ctrls_strips` absent).

## 3. Pillar 2 — Agile Confidence-Adaptive `StreamFilter`

Keep `StreamFilter` architecture intact (`EdgeLatch` cooldown, `allow_preempt_distinct`, `min_frames >= 2`, `max_dt`, `HoldConfirmed`, clock rollback reset). Update profiles in `watcher/stream_filter.py`:

| Profile | `window_time` | `confirm_time` | `max_dt` | `min_frames` | `strict_weight` | `leave_time` | `allow_preempt_distinct` | Consumers |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `DEFAULT_PROFILE` | `0.80` | `0.24` | `0.10` | `2` | `1.35` | `0.25` | `False` | `GameStart`, `GameOver`, `CardBack` |
| `CARD_PLAYED_PROFILE` | `0.60` | `0.12` | `0.10` | `2` | `1.35` | `0.15` | `True` | `MyPlayed`, `OpPlayed` |
| `CARD_FLOW_PROFILE` | `0.60` | `0.10` | `0.10` | `2` | `1.35` | `0.12` | `False` | `CardFlow`, `NatureAndWisdom_Count` |
| `PHASE_PROFILE` | `0.50` | `0.12` | `0.10` | `2` | `1.35` | `0.20` | `False` | `GamePhase` |
| `TURN_PROFILE` | `0.50` | `0.12` | `0.10` | `2` | `1.35` | `0.15` | `False` | `RoundTask.turn_filter` |
| `ROUND_PROFILE` | `0.80` | `0.22` | `0.10` | `2` | `1.35` | `0.60` | `False` | `RoundTask.filter` |
| `FAST_PROFILE` | `0.40` | `0.10` | `0.10` | `2` | `1.35` | `0.15` | `False` | `CardSelect` (`StartingHand`, `NatureAndWisdom`) |
| `CHAR_IN_GAME_FALLBACK_PROFILE` | `1.60` | `0.50` | `0.25` | `3` | `1.25` | `0.40` | `False` | `AllCharacters` 5 Hz fallback (unchanged) |

**Exact Guarantees**:
- `min_frames >= 2` guarantees no single spurious frame can ever confirm (even after a long stall), and `max_dt = 0.10` caps any single frame's time credit on all gameplay/lifecycle profiles while preserving `max_dt = 0.25` on the 5 Hz `CHAR_IN_GAME_FALLBACK_PROFILE`.
- `leave_time >= 0.12s` preserves `EdgeLatch` anti-bounce while separating back-to-back `count=1` episodes with `0.24s` 1x gap (`0.12s` at 2x).
- At 2x replay speed, even a `230ms` (`115ms` @ 2x) ordinary-confidence (`weight=1.0`) Center episode confirms cleanly (`0.10s <= 0.115s`), and strict matches confirm in `0.074-0.089s`.

## 4. Pillar 3 — Watermark-Proof `CardBackTask`, `BoardGuard`, and 4-Class `CardFlow` Physics

### 4.1 Watermark-Proof `CardBackTask`
- Keep existing `History` icon detection as immediate primary capture when unoccluded.
- Add **Direct Deck-Pile Self-Calibration Fallback** running **independently BEFORE `History`'s `CanSkip("main", self.history_box)`** so a static watermarked `History` region (cached negative by `DirtyGate` for 250ms) never throttles deck calibration:
  - Active in `ActionPhase` whenever `my_card_back.size == 0 or op_card_back.size == 0` (remove the `self.fm.round <= 1` stop condition in `GameStateActionPhase.CollectTasks()`).
  - When `not board_guard.is_dimmed` and (`fm.round >= 1` or `fm.turn != ETurn.Null`):
    - Sample `my_card_back_box` and `op_card_back_box` grayscale patches (`::2, ::2` strided for stability comparison; full crop saved on capture).
    - Track temporal stability per side independently: if `patch.std() >= 15.0` and frame-to-frame mean abs diff against the candidate reference `< 4.0` continuously for `>= 0.25s` and `>= 3` frames (rejecting black/loading frames and active card-fly animations), store `fm.my_card_back` / `fm.op_card_back`.
    - Once BOTH backs are stored, `CardBackTask` drops out of `CollectTasks()` (`0.000 ms` steady state).

### 4.2 `BoardGuard` (`watcher/engine/board_guard.py`)
A lightweight per-frame visual-state observer attached to `FrameManager` (`< 0.005 ms/frame` at 1080p/1440p/4K):
- Samples a fixed **`8x8` bounded BGR grid** (64 pixels via `np.linspace`, explicitly excluding BGRA alpha `[:, :, :3]`, matching `dirty_gate.py:37`!) inside `AuxiliaryRegion(ratio_type, "BoardLuminance")` so sampling cost is O(1) across all resolutions.
- Maintains `normal_board_ema` starting as **`None` (uncalibrated)** and exposes **`is_calibrated = (normal_board_ema is not None)`**:
  - A frame establishes initial calibration ONLY when `board_v >= 85.0` (verified normal table luminance across all 5 videos is `105-155`; dimmed aiming/tuning/modal overlays are `40-72`). This prevents adopting a dimmed screen as baseline after a mid-tuning resize.
  - While calibrated and `not is_dimmed`, update `normal_board_ema = max(85.0, 0.95 * normal_board_ema + 0.05 * board_v)`.
  - **`is_dimmed = is_calibrated and (board_v < 0.72 * normal_board_ema)`**.
- Resets to uncalibrated on `StartNewGame()` / `Resize()` / clock rollback.
- **Consumer Behavior**:
  - `CardFlowTask` takes `respect_board_guard: bool = True` (`ActionPhase` `CardFlow` uses `True`; `NatureAndWisdom_Count` uses **`False`** because the `NatureAndWisdom` selection overlay itself dims `BOARD_BOX` to `~85`!).
  - When `self.respect_board_guard and self.fm.board_guard.is_dimmed`: return early from `_DetectCards()` WITHOUT feeding `0` to `self.filter` (occlusion is NOT departure evidence, so active latches are not falsely released!). If dimming persists continuously `> 0.35s`, prune unconfirmed `card_recorder` / pending `filter` candidates so stale pre-dim votes cannot leak across a modal popup.
  - `ElementalTuningTask` skips recording normal-board ring-buffer samples while `not board_guard.is_calibrated`, preventing a mid-tuning resize from capturing dimmed frames as normal dice baseline.
  - If non-tuning dimming persists `> 5.0s`, log a one-shot diagnostic warning (`modal_occlusion_long`).

### 4.3 Speed-Invariant 4-Class `CardFlow` Center Physics Engine
Extend `CardFlowTask` (`tasks/card_flow.py`) with two zero-idle-cost physical cues:

1. **Signed Deck Velocity (`vx`) with Clean Burst Segmentation & 1-to-1 Consumption**:
   - In `_DetectDeck()`, replace `np.any(result > 0.80)` with `_, max_val, _, max_loc = cv2.minMaxLoc(result)`.
   - Maintain a structured burst queue (`DeckBurst(t_start, t_end, x_first, x_last, vx, direction, consumed)`):
     - Start a new burst whenever the previous detection had a non-detection gap `>= 0.08s` OR an established nonzero direction reverses (`abs(burst.vx) >= 3` and `((dx >= 4 and burst.vx < 0) or (dx <= -4 and burst.vx > 0))` — never splitting on initial startup motion when `burst.vx == 0`!).
     - Compute `vx = x_last - x_first`: `vx >= +3` -> `"exit"`, `vx <= -3` -> `"enter"`, else `"unknown"`.
   - Once a burst matches an episode in `_DumpDetected()`, mark `burst.consumed = True` so each burst maps to at most one episode (prevents adjacent `create -> draw` / `draw -> create` cross-contamination).

2. **Early-Start Post-Center 4-Class Physics Probe (`0.45s` from FIRST Disappearance, `0.000 ms` Idle)**:
   - When `CardFlow` confirms an episode (`signaled_num_cards > 0`), snapshot:
     - `observed_turn = self.fm.turn` (captured at confirmation time, NOT emission time!).
     - `slot_boxes` and `slot_thumbs` (`24x36` grayscale thumbnails of the recognized Center cards from the highest-confidence frame).
   - **Start probing immediately on the FIRST disappearance tick** (`num_bboxes == 0` while `signaled_num_cards > 0`, stamping `t_disappear`), BEFORE waiting for `StreamFilter.leave_time` (`0.12s`), and continue up to `t_disappear + 0.45s` after `PrevSignalHasLeft()` enqueues `SignalInfo`, counting `probe_frames` actually sampled! This catches 100% of 1x and 2x departure animations from frame 1.
   - **Probe A — `flip_back`** (`~0.12 ms/frame`, when `my_card_back` or `op_card_back` calibrated):
     - Precompute upright-oriented `my_card_back` / `op_card_back` templates (resized to slot size, supporting `{0, 90, 270}` orientation alignment once per calibration) and precompute `self._backs_distinguishable = (zncc(my_back, op_back) < 0.85)` when both backs exist.
     - Match slot 0 crop (strided `::2, ::2`) via `cv2.TM_CCOEFF_NORMED`; track `max_my_flip` and `max_op_flip` (threshold `>= 0.58`).
   - **Probe B — `down_glide`** (`~0.42 ms/frame`, early-exits immediately once `>= 0.65`!):
     - Match `slot_thumbs[0]` via `cv2.TM_CCOEFF_NORMED` in the downward descent corridor directly below slot 0 (`y = [slot_box.bottom - 0.04*H .. min(H, 0.96*H)]`, `x = [max(0, slot_box.left - 0.08*W) .. min(W, slot_box.right + 0.08*W)]`, scaled to match `24x36`). Track `max_down_glide` (threshold `>= 0.58`).

3. **Deterministic 4-Class Decision Tree in `_DumpDetected(info)`** (Aligned Evidence & Finalization Deadlines):
   - Finalization deadline: `deadline = info.t_disappear + (0.90 if (info.max_my_flip >= 0.58 or info.max_op_flip >= 0.58) else 0.45)`.
   - Let `pre_my_exit`: unconsumed `my_deck` burst with `direction == "exit"` (or `"unknown"` with `t_end < info.t_begin`) and `t_start` in `[info.t_begin - 1.2, info.t_begin + 0.05]`.
   - Let `post_my_enter`: unconsumed `my_deck` burst with `direction == "enter"` (or `"unknown"` with `t_start > info.t_disappear`) in `[info.t_begin, deadline]`.
   - Let `post_op_enter`: unconsumed `op_deck` burst with `direction in ("enter", "unknown")` in `[info.t_disappear, deadline]`.
   - **Decision Order**:
     1. If `pre_my_exit` and `info.max_my_flip < 0.58` (and either `pre_my_exit.t_end < info.t_begin` or `now - info.t_disappear >= 0.15`) -> consume `pre_my_exit`, emit **`MyDrawn`**!
     2. If `post_my_enter` -> consume `post_my_enter`, emit **`MyCreateDeck`** immediately!
     3. If `now < deadline`: return `False` (keep probing / waiting until consistent finalization deadline!).
     4. If `post_op_enter` -> consume `post_op_enter`, emit **`OpCreateDeck`**.
     5. If `info.max_my_flip >= 0.58` or `info.max_op_flip >= 0.58` (flip-only with missed deck flyby):
        - Emit **`MyCreateDeck`** if `self._backs_distinguishable and info.max_my_flip >= info.max_op_flip + 0.08`, else **`OpCreateDeck`** if `self._backs_distinguishable and info.max_op_flip >= info.max_my_flip + 0.08`; if backs are identical/indistinguishable and no deck entry occurred, leave unresolved (log debug, do NOT misattribute!).
     6. If `info.max_down_glide >= 0.58`:
        - Safety guard: if `self.fm.my_card_back.size == 0`, skip emitting (log once `card_back_uncalibrated_skip` rather than corrupting deck counts with a guessed `MyDrawn`!).
        - Otherwise -> emit **`MyCreateHand`**!
     7. Otherwise (no deck, no flip-back, no downward glide -> card shattered in center):
        - **Coverage & Ownership Guards**: emit **`MyDiscard` (`reason="effect"`)** ONLY when ALL of:
          (a) `self.fm.my_card_back.size > 0` (card backs are calibrated),
          (b) `info.probe_frames >= 2` (departure was actually observed, not a capture freeze), and
          (c) `info.observed_turn == ETurn.My` (observation-time turn check).
        - Otherwise leave unresolved (log debug; do NOT corrupt hand counts!).

## 5. Pillar 4 — Live Elemental Tuning Detector (`watcher/tasks/elemental_tuning.py`)

Empirically verified on `BV19bCgzLEbo_1080p.mp4` (`01:05-01:08`) and 30,464 frames across 5 full videos (`1/1 TP`, `0 FP`):

### 5.1 Scale-Normalized Chevron Matching
- `templates["tuning_chevron"]` is `(24, 24)` `float32` (zero-mean unit-norm).
- On resize, compute `chev_box = AuxiliaryRegion(ratio_type, "TuningChevron")` and `chev_search = AuxiliaryRegion(ratio_type, "TuningChevronSearch")`.
- At runtime (ONLY while `board_guard.is_dimmed` is True), crop grayscale `chev_search`, scale it by `sx = 24.0 / max(1, chev_box.width)`, `sy = 24.0 / max(1, chev_box.height)` (`dst_w = max(24, round(chev_search.width * sx))`, `dst_h = max(24, round(chev_search.height * sy))`, using `cv2.INTER_AREA` when downscaling else `cv2.INTER_LINEAR`), and run `cv2.matchTemplate(scaled_roi, template, cv2.TM_CCOEFF_NORMED)`.
- Threshold: `>= 0.62` (real `control_tuning_chevron.png` template: `0.793-0.973` positive vs `0.027-0.242` max negative; `>= 0.58` when synthetic fallback flag active).

### 5.2 3-Stage State Machine (Zero-Idle CV Cost & Unified Safeguards)
- **Lifecycle Reset**: `GameStateActionPhase.OnExit()` MUST explicitly call `self.task_registry.ElementalTuning.Reset()`, and `ElementalTuningTask` MUST also reset on `OnResize()` and clock rollback (`now < _last_tick_t`), so active or pending tuning state can never leak across state transitions or resizes.
1. **`IDLE` (`not board_guard.is_dimmed`)**:
   - Throttled at `0.05s` (20 Hz Nyquist rate for fast 0.08-0.10s drags at 1x/2x) while `board_guard.is_calibrated` and `fm.turn == ETurn.My`: append `(now, preview_bgr_96x144, dice_lab_16x96)` into a 36-slot ring buffer (~1.8s depth, `< 0.015 ms` amortized, ZERO card recognition!).
   - If `pending_confirm` is active:
     - **Null & Invalidation Guards (checked BEFORE any subtraction!)**: Immediately clear/abandon `pending_confirm` if `pre_dice_lab is None`, `not board_guard.is_calibrated`, `MyPlayed.card_id_signal >= 0`, `fm.turn != ETurn.My`, or `now < exit_t`.
     - Wait `0.25s` of settled un-dimmed board (`now >= exit_t + 0.25`).
     - Capture `post_dice_lab` (`16x96` CIE Lab `float32`) and compute `dE = norm(post_dice_lab - pre_dice_lab, axis=2)`.
     - **Confirmation Gate**: Confirmed iff `frac(dE > 18.0) >= 0.04` and `mean(dE) >= 3.5`. (Genshin TCG rules forbid tuning into the same element or Omni die, guaranteeing a visible 1-die color shift on Confirm and `0.000` change on Cancel.)
     - **Lazy Card Resolution (runs ONLY on confirmed tuning)**:
       - Walk `frozen_previews` newest-to-oldest within `[enter_t - 0.80s, enter_t]` (measured real drag-to-dim gap `0.27s`; tight recency prevents picking up unrelated stale hovers!).
       - Run `db.RecognizeCards([crop], ["action"])`; pick the **newest** match with `card_id >= 0` and `l2 >= 0.74`. (No `last_my_played` exclusion — `PREVIEW_BOX` barely overlaps `MyPlayed`, so legitimate duplicate play+tune works cleanly!)
       - If no preview matched -> `card_id = -1`.
     - Emit `EGameEvent.MyDiscard` with `cards=[card_id]`, `names=[CardName(card_id, self.db)]`, `reason="tuned"`.
     - Clear `pending_confirm`.
2. **`TUNING_UI` (`board_guard.is_dimmed`)**:
   - If `pending_confirm` is still waiting when the board re-dims BEFORE completing the mandatory `0.25s` un-dimmed settle -> **abandon `pending_confirm` cleanly** (never bypass the `0.25s` settle or invalidation guard!).
   - Evaluate scale-normalized `chev_zncc`. When above threshold and not yet `in_tuning`:
     - Set `in_tuning = True`, `enter_t = now`.
     - Select `pre_dice_lab` from the ring buffer entry closest to `enter_t - 0.40s` (clean normal board BEFORE sidebar slid out; `None` if buffer empty or no entry `<= enter_t - 0.15s` -> safely abandons confirmation!).
     - Snapshot `frozen_previews` from the ring buffer.
3. **Exit Transition (`in_tuning` and `not board_guard.is_dimmed`)**:
   - Transition `in_tuning = False` and set `pending_confirm = (now, enter_t, pre_dice_lab, frozen_previews)`.

## 6. Pillar 5 — `NatureAndWisdom` Self-Healing Supervisor

Upgrade `GameStateNatureAndWisdom` (`states/nature_and_wisdom.py`):
1. **Tasks collected**: Keep `GameStart`, `GameOver`, `GamePhase`, plus `Round` (enabling `Round` increment and `Turn` hourglass observation during `Count`/`Select`). Deliberately do **NOT** collect `MyPlayed`/`OpPlayed` inside `NatureAndWisdom` — `GamePhase` (`0.12s`), `Round` advance, and `Turn` hourglass reappearance (`0.25s`) already exit `NatureAndWisdom` immediately upon UI close (well before a player can play a card), guaranteeing `NatureAndWisdom_Select.Flush()` always emits `MyDrawn`/`MyCreateDeck` BEFORE any subsequent `MyPlayed`! `NatureAndWisdom_Count` uses `respect_board_guard=False`.
2. **Event-driven `Draw -> Count`**: Replace hardcoded `WAIT_TIME = 1.2s` with `POST_CLEAR_SETTLE = 0.15s` after `task.filters[0].PrevSignalHasLeft()` (center count == 0), working identically at 1x and 2x.
3. **Deadlock-Free `Count -> Select`**: Remove the hard `if self.drawn_card not in cards: return` blocker. Advance immediately when `self.drawn_card in cards`, or after `0.25s` of stable valid `Count` cards with a warning log if `drawn_card` was misread.
4. **4-Way Exit Guardrails & Safe Recovery**:
   - Normal exits (`_forced_exit = False`, flush confirmed selection):
     - Exit 1: `GamePhase.phase_signal == EGamePhase.Action` (`0.12s` agile).
     - Exit 2: `fm.round > self._enter_round`.
     - Exit 3: `Round.raw_turn != ETurn.Null` sustained `>= 0.25s` during `Select`.
   - Forced recovery exit (`_forced_exit = True`, **DO NOT FLUSH**):
     - Exit 4: Inactivity watchdog (`now - self._last_progress_t >= 25.0`) -> set `_forced_exit = True`, log warning, return to `ActionPhase`, and in `OnExit()` call `NatureAndWisdom_Select.Reset()` (discard unconfirmed delta; NEVER fabricate a hand-to-deck return!).
   - **`CardSelectTask.Flush()` Cardinality & Partial-Read Safety**:
     - When `self.is_starting_hand` is True: preserve `-1` placeholders in `drawn` (`cards = list(self.cards)`) so partial starting-hand recognition keeps exact cardinality `5` in both `MyInDeck` and `MyHand` (absorbing later unknown plays via `CardCollection`'s `-1` fallback).
     - When `self.prev_counts` is non-empty (`NatureAndWisdom` delta diff) and any slot is still `-1`: do NOT emit negative `create` diffs for unread slots (only emit `MyCreateDeck(from_hand=True)` when all `n_cards` slots were read cleanly!).

## 7. Pillar 6 — Frontend C# Core & HDT/Firestone-Inspired WPF UI

### 7.1 `MatchSessionState` (`src/LumiTracker.Core/State/MatchSessionState.cs`)
Add three new `CardCollection` properties plus exact unknown-hand reconciliation:
- `public CardCollection MyHand { get; } = new(ECardSortType.Default);` (uses `DeckCoreUtils.ActionCardCompare`, consistent with `MyInDeck`)
- `public CardCollection MyTuned { get; } = new(ECardSortType.TimestampDescending);`
- `public CardCollection MyDiscarded { get; } = new(ECardSortType.TimestampDescending);`
- `public int UnknownHandConsumed { get; private set; }`
- `public int MyHandCount => Math.Max(0, MyHand.Count - UnknownHandConsumed);`

Exact event transitions in `Apply(GameEventMessage)`:
- `Reset(started)`: Clear `MyHand`, `MyTuned`, `MyDiscarded`, `UnknownHandConsumed = 0`.
- Helper `ConsumeFromHand(IEnumerable<int> cards)`:
  - For each `card` in `cards`:
    - If `card >= 0`: `MyHand.Remove(card)`.
    - Else (`card == -1`, unknown card consumed e.g. blind tuning):
      - If `MyHand[-1] > 0`: `MyHand.Remove(-1)`.
      - Else if `MyHand.Count == 1` and `UnknownHandConsumed == 0`: remove that single known card directly!
      - Else if `MyHandCount > 0`: `UnknownHandConsumed++`; `TrackingIncomplete = true`.
  - Reconcile: if `UnknownHandConsumed > 0 && MyHand.Count <= UnknownHandConsumed`, clear `MyHand.Reset()` and `UnknownHandConsumed = 0` (all remaining known cards were the ones previously consumed as unknown!).
- `MyDrawn`: `MyInDeck.Remove(drawn)`, `TrackedCards.Remove(...)`, `MyHand.Add(drawn)`.
- `MyCreateHand`: `MyHand.Add(created)` (does NOT touch `MyInDeck` or `deckChanges`).
- `MyCreateDeck`: `MyInDeck.Add(created)`, `TrackedCards.Add(...)`; if `message.Data.TryGetValue("from_hand", out var fh) && fh.Value<bool>()` -> `ConsumeFromHand(created)`.
- `MyPlayed`: `MyPlayed.Add(card_id)`, `ConsumeFromHand([card_id])`.
- `MyDiscard`:
  - `var cards = Cards();`
  - `string reason = message.Data.TryGetValue("reason", out var r) ? (r.Value<string>() ?? "effect") : "effect";`
  - `ConsumeFromHand(cards);`
  - If `string.Equals(reason, "tuned", StringComparison.OrdinalIgnoreCase)` -> `MyTuned.Add(cards)`; else -> `MyDiscarded.Add(cards)`.

### 7.2 `GameEventHook` (`src/LumiTracker.Watcher/GameEventHook.cs`)
Add typed delegates & events (`MyCardsDiscarded(int[] card_ids, string reason)`, `MyCardsCreateHand(int[] card_ids)`), wire `HookTo`/`UnhookFrom`, and handle `EGameEvent.MyDiscard` and `EGameEvent.MyCreateHand` in `ParseGameEventMessage`.

### 7.3 Pure Water-Filling Layout Helper (`src/LumiTracker.Core/Layout/ExpandableListLayout.cs`)
To respect `ResourceUriAuditTests.TestsRemainNonWpf` (`LumiTracker.Tests` has `UseWPF=false` and cannot reference `LumiTracker.UI`), place the pure water-filling allocation math in `LumiTracker.Core`:
- `public static double[] AllocateMaxHeights(double remainHeight, double cardItemHeight, ReadOnlySpan<bool> isExpanded, ReadOnlySpan<int> itemCounts)`:
  - Collapsed lists get `0.0`.
  - Iteratively compute `fairShare = remainingPool / activeIndices.Count`; assign any active list whose `needed = itemCounts[i] * cardItemHeight` is `<= fairShare` its exact `needed` height (releasing unused surplus back to `remainingPool`); remaining taller lists split the remaining pool evenly.
  - Unit-tested thoroughly in `tests/LumiTracker.Tests/`.

### 7.4 HDT/Firestone-Inspired WPF Deck Window (`LumiTracker.UI` & `LumiTracker.Config`)
1. **`DeckWindowViewModel` Named Zones & Order** (works identically in Main `DeckWindow` and OB `OBDuelPage`):
   - Expose named properties `MyHandList`, `MyInDeckList`, `MyPlayedList`, `MyTunedList`, `MyDiscardedList` AND populate `_myCards` in HDT/Firestone priority order:
     - `[0]` **In Hand (`SubTab_InHand`)**: Teal `#ff2dd4bf`, `DefaultIsExpanded = true`, `Count` bound via `EffectiveCount` (`presentationState.MyHandCount`).
     - `[1]` **In Deck (`SubTab_InDeck`)**: Sky `#ff38bdf8`, `DefaultIsExpanded = true`.
     - `[2]` **Played (`SubTab_Played`)**: Indigo `#ff818cf8`, `DefaultIsExpanded = true`.
     - `[3]` **Tuned (`SubTab_Tuned`)**: Amber `#fff59e0b`, `DefaultIsExpanded = false`, `AutoExpandOnNonEmpty = true`.
     - `[4]` **Discarded (`SubTab_Discarded`)**: Rose `#fff43f5e`, `DefaultIsExpanded = false`, `AutoExpandOnNonEmpty = true`.
   - `RefreshAll()` calls `list.ResetExpansion()` (restoring `DefaultIsExpanded` and clearing the one-shot auto-expand latch per match, instead of forcing `IsExpanded = true` on every zone!).
   - `Apply(message)` refreshes named lists cleanly on `MyDrawn`, `MyCreateHand`, `MyCreateDeck`, `MyPlayed`, `MyDiscard`, `InitialDeck`, `GameStart`, `GameOver`.
   - Migrate `LumiTracker.UI/ResourceSmoke.cs` from positional `MyCards[0]`/`MyCards[1]` to named properties and add assertions for all 5 zones, auto-expand, and empty->nonempty `DeckWindowCardListTab` arranged height refresh!
2. **`CardList`, `DeckWindowExpandableHeader`, & `DeckWindowCardListTab` Refresh Wiring**:
   - Add `AccentBrush`, `DefaultIsExpanded`, `AutoExpandOnNonEmpty`, `ResetExpansion()`, and optional `countOverride` to `CardList`.
   - Upgrade `DeckWindowExpandableHeader.xaml` with a 3px rounded left semantic accent bar (`AccentBrush`) and a right-aligned HDT/Firestone count pill badge.
   - **Critical Layout Refresh Fix**: In `DeckWindowCardListTab.xaml.cs`, subscribe to BOTH `PropertyChanged` (`Count`, `IsExpanded`) AND `((INotifyCollectionChanged)list.View).CollectionChanged` on every `CardList` in `CardLists` (detaching cleanly on `CardLists` replacement / `Unloaded`) and bump `NumberToTouch` so `ExpandableCardListMaxHeightConverter` re-runs immediately on empty->nonempty transitions AND same-total-count row changes (like `InitialDeck` replacing `[-1]*30` with 15 known rows) without requiring a window resize or expander click!
3. **3-Language Localization (`Lang.resx`, `Lang.zh-HANS.resx`, `Lang.ja-JP.resx`, `Lang.Designer.cs`)**:
   - `SubTab_InHand`: `In Hand` / `当前手牌` / `手札`
   - `SubTab_Tuned`: `Tuned` / `已调和` / `元素調和`
   - `SubTab_Discarded`: `Discarded` / `已弃置` / `破棄済み`

## 8. v2.1 Top-Level Stability Hardening (Zero Performance Regression)

Empirically driven by full forensic tracing across 11 PC-only clips (`!test0..3` + 7 newly curated PC clips spanning `en-US`, `ja-JP`, `zh-HANS`, `1280x720`, `1728x1080` `16:10`, `1920x1080`, live PvP, in-game replay, and full-screen spectator mode at both 1x and 2x speed):

### 8.1 Color-Aware `CardFlow` Flip Probe & Distinguishable Backs (`match_state.py`, `frame_manager.py`, `card_back.py`, `card_flow.py`)
- Add optional 3-channel BGR card-back arrays `my_card_back_bgr` and `op_card_back_bgr` (default empty `np.zeros((0,))`) and `mid_match_join: bool = False` to `MatchState`, and forward `my_card_back_bgr` / `op_card_back_bgr` properties on `FrameManager` (cleared in `StartNewGame()` and resized in `_ResizeCardBacks()`, covering both normal `Resize()` and WeMeet content-box resize paths).
- Populate both grayscale (`my_card_back`/`op_card_back`, preserved for `_DetectDeck` and unit-test compatibility) and BGR (`my_card_back_bgr`/`op_card_back_bgr`, `crop[:, :, :3].copy()`) in `CardBackTask` (both `History` path and `_CalibrateDecks` path).
- In `CardFlowTask._PrepareFlipTemplates(box)` and `_ProbeDeparture(info)`:
  - For each side (`"my"`, `"op"`), choose BGR card back (`*_card_back_bgr`) when `.size > 0`, else fallback to grayscale `*_card_back` (keeps synthetic grayscale-only unit tests 100% compatible). Store `(is_bgr, templates)` per side so mixed availability (one side BGR, one side grayscale) works cleanly.
  - **Cache Invalidation Key**: Key `self._flip_ids` on `(id(my_gray), id(op_gray), id(my_bgr), id(op_bgr), my_bgr.size > 0, op_bgr.size > 0, box.width, box.height)` so populating, replacing, or clearing either grayscale or BGR backs always rebuilds `_flip_cache` and recomputes `_backs_distinguishable`.
  - **Downsampled BGR Probe & Identical-Back Deduplication (Zero Perf Regression)**: Downscale the flip probe patch once per active departure frame to width `pw = min(48, max(1, box.width // 2))`, height `ph = max(1, round(box.height * (pw / max(1, box.width))))` via `cv2.INTER_AREA`, and precompute `_flip_cache` templates at `(round(pw * scale), round(ph * scale))` (stored alongside `self._flip_patch_size = (pw, ph)`). When `not self._backs_distinguishable` and both `"my"` and `"op"` are cached with the same representation (`is_bgr`), evaluate only `"my"`'s templates once and mirror the score to both `max_my_flip` and `max_op_flip` (eliminating 50% redundant matching on identical-back games like `!test0` and `clip_pc_720p`).
  - Compute `self._backs_distinguishable` on `(32, 32, 3)` BGR crops when BOTH BGR backs are non-empty (`zncc < 0.85`), falling back to `(32, 32)` grayscale when both grayscale backs are non-empty.
  - **Empirical separation & speed**: Across all tested videos, non-flip scores drop from `0.57-0.68` (grayscale FP) to `0.29-0.54` (BGR `pw48`), while all true flips rise to `0.675-0.94` (`0.000 ms` idle cost; active `!test0` mean & p95 become ~4% faster than v2.0 grayscale baseline).

### 8.2 `CardFlow` Teleport Burst Splitting, Anti-Burst-Theft & Wide-Hand `down_glide` (`card_flow.py`)
1. **Teleport-Jump Burst Splitting**: In `_RecordDeckBurst()`, compute `max_step = max(45, round(0.30 * self.deck_dst_size[0]))` when `self.deck_dst_size` is set (else `45`). Start a new `DeckBurst` whenever `abs(dx) >= max_step` (in addition to `reversal`, `now - burst.t_end >= 0.40`, or `absent_since` gap `>= 0.08s`). Real single-card deck motion is `10..31 px/frame`; rapid multi-card draws at 15 FPS/2x jump `66..112 px` when Card #2 appears at the left edge after Card #1 exits right, so teleport splitting prevents false `"enter"` aliasing (`clip_en_pvp @ 51.13s`).
2. **Strict Unknown-Burst Flip Requirement**: In `_DumpDetected()`, `my_enter` and `op_enter` accept `b.direction == "enter"` unconditionally, OR `b.direction == "unknown"` ONLY when **`flip` is True** (`max(info.max_my_flip, info.max_op_flip) >= 0.58`). Unflipped center popups (e.g., Genshin 5.x/6.x Elemental Boon triggers with `flip < 0.58`) can NEVER steal a 1-frame `"unknown"` draw-exit burst belonging to the subsequent `MyDrawn` (`clip_1610_replay @ 32.47s`, `clip_up_pvp @ 30.53s`). (Existing `TestFlowFourClassesAndCoverageOwnershipGuards` must use a real 2-sample `"enter"` burst for the unflipped `OpCreateDeck` subcase, plus a dedicated test covering `"unknown"` rejection without flip and acceptance with flip.)
3. **Multi-Card Draw Pre-Onset Burst Consumption**: Record `info.t_onset` on `SignalInfo` (earliest recorded vote timestamp across `card_recorder[num_cards]` when `SignalInfo` is created; defaults to `t_begin` in `SignalInfo.__init__` for direct constructor compatibility). When `MyDrawn` matches `pre_exit` and `info.num_cards >= 2`, walk `my_deck_queue` chronologically and consume `pre_exit` plus up to `info.num_cards - 1` additional unconsumed bursts (`total <= info.num_cards`, counting `pre_exit`) satisfying `b.t_start >= pre_exit.t_start`, `b.t_start <= pre_exit.t_start + 0.60`, and `b.t_end < info.t_onset` (all directions eligible because 15-FPS wagon-wheel aliasing produces negative `dx` strictly before center onset).
4. **Wide-Hand Horizontal `down_glide` Corridor & Threshold**: Widen `_ProbeDeparture`'s corridor horizontally from `±0.08 * width` to `±0.14 * width` while keeping `top = max(0, box.bottom - round(0.04 * height))` unchanged, and lower `_DumpDetected()`'s `down_glide` threshold from `0.58` to `0.55` (keeping `_ProbeDeparture`'s `0.65` early-exit intact). Empirically lifts diagonal wide-hand `MyCreateHand` (`clip_jp_pvp` `亡草蔽日(438)`) to `0.571-0.635` (cleanly `>= 0.55` across both 1x and 2x without straddling a 1-frame PTS knife-edge) while keeping `MyDiscard` strictly below threshold (`0.400-0.461`, `>= 0.09` safety margin).

### 8.3 2x / 15-FPS Agile Confirmation Parity (`stream_filter.py`)
- Update two gameplay confirmation thresholds while keeping `min_frames = 2`, `max_dt = 0.10`, `strict_weight = 1.35`, and `EdgeLatch` cooldowns unchanged:
  - `CARD_FLOW_PROFILE["confirm_time"]`: `0.10 -> 0.075` (on a warm in-match filter where `_prev_t` is already tracked from preceding idle ticks, 2 strict 30 Hz frames at 2x speed accumulate `2 * 0.0333 * 1.35 = 0.090s >= 0.075s`, recovering `clip_1610_replay @ 66.1s` `MyCreateHand` `0.078s` and `clip_zh_replay @ 134.7s` `MyDiscard` `0.090s`; note that an immediately reset cold-start filter credits the first frame with `nominal_dt = 0.020s`, requiring 3 frames `(0.020 + 0.0333) * 1.35 = 0.072s < 0.075s`).
  - `CARD_PLAYED_PROFILE["confirm_time"]`: `0.12 -> 0.10` (3 frames at 30 Hz during 2x speed yield `0.108s >= 0.10s`, recovering `clip_en_pvp @ 84.4s` `OpPlayed`).

### 8.4 Mid-Match Join Recovery, PvE Exit & Spectator Starting-Hand Guard (`game_not_started.py`, `starting_hand.py`, `round.py`, `card_back.py`, `frame_manager.py`, `MatchSessionState.cs`)
1. **Mid-Match Join in `GameStateGameNotStarted`**:
   - **Constructor & Rollback Hygiene**: Initialize `self._ignore_mid_match_until = float("-inf")`, `self._last_recovery_poll_t = float("-inf")`, and `self._last_t = None` in `GameStateGameNotStarted.__init__` (initial `GameNotStarted` does not receive `OnEnter()`). Whenever clock rollback occurs (`self._last_t is not None and now < self._last_t`), explicitly clear `_ignore_mid_match_until = float("-inf")`, `_last_recovery_poll_t = float("-inf")`, AND invalidate stale `fm.round`, `fm.turn`, `fm.first_turn`, `fm.my_card_back*`, `fm.op_card_back*`, `Round.Reset()`, and `CardBack.Reset()`.
   - **Cooldown-Gated & True 10 Hz Adaptive Task Collection (inside `GameStateGameNotStarted.CollectTasks()`)**:
     - Do **NOT** call `TaskBase.CanThrottle()` on `CardBack`/`Round` (since `CardBackTask` has no `crop_box` and `DirtyGate` negative caches are not wall-clock polling timers).
     - Instead, inside `GameStateGameNotStarted.CollectTasks()`:
       - Always include `self.task_registry.GameStart`.
       - During the post-`GameOver` cooldown (`now < self._ignore_mid_match_until`), return ONLY `[self.task_registry.GameStart]` so stale victory/defeat frames CANNOT accumulate `Round` or `CardBack` evidence during the cooldown.
       - Once `now >= self._ignore_mid_match_until`, include `self.task_registry.Round` and `self.task_registry.CardBack` ONLY when `now - self._last_recovery_poll_t >= 0.10 - 1e-9` (true 10 Hz idle polling) **OR** any recovery evidence is actively pending (`Round.filter.HasPendingCandidate()`, `Round.turn_filter.HasPendingCandidate()`, `CardBack.filter.HasPendingCandidate()`, or `bool(CardBack._calibration)`). When polled, stamp `self._last_recovery_poll_t = now`. This delivers exact ~10 Hz idle polling in Overworld/Lobby with full frame-rate confirmation the instant a live match frame appears.
   - **Pre-Game `Round` & `CardBack` Safety Guards**:
     - In `RoundTask.TickRound()`: gate `EGameEvent.Round` emission on `self.fm.state.GetState() != EGameState.GameNotStarted` (NOT `self.fm.game_started`!). If `VS` (`GameStartTask`) and `RoundTask` ever match on the exact same tick in `GameNotStarted`, `RoundTask` suppresses emission, and `StartingHand.OnEnter()` cleanly resets `fm.round = 0` so Python and C# stay 100% synchronized.
     - In `CardBackTask.Tick()`: when `self.fm.state.GetState() == EGameState.GameNotStarted`, gate the `History` capture path on `not board_guard.is_dimmed`, `(self.fm.round >= 1 or self.fm.turn != ETurn.Null)`, and real visual texture on `my_card_back` (`my_patch.std() >= 15.0`); only store `op_card_back`/`op_card_back_bgr` when `op_patch.std() >= 15.0`. This prevents non-game/black frames (including `TestInterleavedFrameManagersAreIsolated` synthetic zero-hash frames) or pre-start false `History` hits from poisoning deck calibration or triggering false mid-match joins.
   - **Post-`GameOver` Reset in `GameStateGameNotStarted.OnEnter(from_state)`**:
     - When returning from an active game state (`from_state != EGameState.GameNotStarted`), clear `fm.round = 0`, `fm.turn = ETurn.Null`, `fm.first_turn = ETurn.Null`, `fm.match_state.mid_match_join = False`, `fm.my_card_back* = np.zeros((0,))`, `fm.op_card_back* = np.zeros((0,))`, reset `Round` and `CardBack`, set `self._ignore_mid_match_until = now + 2.0`, and reset `self._last_recovery_poll_t = float("-inf")`.
   - **High-Precision Mid-Match Trigger in `GameStateGameNotStarted.Next()`**:
     - If `self.fm.game_started`: return `EGameState.StartingHand` (unchanged normal `VS` path).
     - Else if `now >= self._ignore_mid_match_until` AND (`self.fm.round >= 1` OR (`self.fm.turn != ETurn.Null` AND `self.fm.my_card_back.size > 0`)): return `EGameState.ActionPhase` (direct mid-match join, bypassing `StartingHand`!).
   - **Atomic Ordered Emission & Honest Partial-Match Semantics in `GameStateGameNotStarted.OnExit(to_state)`**:
     - When `to_state == EGameState.ActionPhase` and `not self.fm.game_started`:
       1. Snapshot live mid-match observations `(round, turn, my_card_back, op_card_back, my_card_back_bgr, op_card_back_bgr)` — deliberately do **NOT** restore `first_turn`!
       2. Call `self.task_registry.Reset()` and `self.fm.StartNewGame()`, set `self.fm.game_started = True` and `self.fm.match_state.mid_match_join = True`, and restore the snapshotted live observations onto `self.fm` (keeping `self.fm.first_turn = ETurn.Null`).
       3. In `FrameManager.SetTurn()`, only populate `self.first_turn = turn` when `self.first_turn == ETurn.Null and not self.match_state.mid_match_join`, so mid-match recovered sessions never fabricate `starts_first` in `GameOver`.
       4. Emit `EGameEvent.GameStart` FIRST with optional `"mid_match": True` (`info="Mid-match join detected"`). In C# `MatchSessionState.Apply()` (`GameStart` case), if `"mid_match"` is boolean `true`, set `TrackingIncomplete = true` so recovered sessions honestly report partial-match tracking using the existing integrity flag (zero new protocol enums).
       5. If `self.fm.round > 0`: emit `EGameEvent.Round` SECOND (`info="Found Round Text"`, `round=self.fm.round`).
2. **PvE Exit & Mid-Match Spectator Guard in `GameStateStartingHand`**:
   - In `StartingHand.Next()`: allow exit to `ActionPhase` when `(self.fm.round > 0) or (self.fm.my_card_back.size > 0 and (self.fm.op_card_back.size > 0 or self.fm.turn != ETurn.Null))` (supports PC PvE battles where NPC opponents have no deck pile even if Round 1 banner is missed).
   - In `StartingHand.OnExit(to_state)`: when `to_state == EGameState.ActionPhase`, if `self.fm.round > 1` and `all(card == -1 for card in self.task_registry.StartingHand.cards)` (mid-match spectator join jumping straight to Round > 1), call `self.task_registry.StartingHand.Reset()` instead of `Flush()` so no bogus `MyDrawn [-1,-1,-1,-1,-1]` corrupts `MyHand`/`MyInDeck`. Normal Round 0/1 partial starting hands continue to preserve `-1` placeholders via `Flush()`.

### 8.5 `ElementalTuning` Post-Play Preview & Dice-Baseline Epoch Guard (`elemental_tuning.py`)
- Maintain three scalar epoch timestamps (all initialized/reset to `float("-inf")` in `Reset()`, covering resize, `ActionPhase.OnExit`, and clock rollback):
  - `self._preview_valid_after`: updated to `now` whenever `MyPlayed.card_id_signal >= 0` while preserving both the existing `self._last_sample_t = now` sampler reanchoring (`TestTuningIdleDoesNoRecognitionAndIsThrottled`) and existing `self.samples` tuple identities.
  - `self._entry_valid_after`: frozen from `self._preview_valid_after` on tuning entry (`score >= self.chevron_threshold and not self.in_tuning`). Also require `pre_dice_lab` baseline candidates to satisfy **`self._preview_valid_after < sample[0] <= now - 0.15`** so a `MyPlayed -> fast tuning-cancel` sequence cannot compare pre-play dice against post-play dice and fabricate a false `MyDiscard([-1], reason="tuned")`.
  - `self._pending_valid_after`: transferred from `self._entry_valid_after` on dimmed->un-dimmed exit (`if self.in_tuning:`) alongside the existing **4-field** `self.pending_confirm = (now, self.enter_t, self.pre_dice_lab, self.frozen_previews)` tuple (keeping 100% compatibility with 4-field `pending_confirm` test fixtures).
- On confirmation (`now >= exit_t + 0.25`): **snapshot `valid_after = self._pending_valid_after` into a local variable BEFORE clearing `self.pending_confirm = None` and `self._pending_valid_after = float("-inf")`**, and pass that local `valid_after` snapshot into `_ResolvePreview(enter_t, previews, valid_after=float("-inf"))`, skipping samples with `timestamp <= valid_after`. Reset `_pending_valid_after = float("-inf")` on every invalidation branch (`played`, turn change, re-dim, uncalibrated, null baseline). Prevents both pre-play Card A preview cross-attribution and `play -> tuning-cancel` dice-delta false discards while preserving duplicate-card play+tune accuracy.
