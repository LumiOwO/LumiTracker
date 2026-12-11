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

## 9. v2.2 Complete `Detect ↔ Logic` Two-Layer Decoupling, Fixes (A1–A4) & Enhancements (B5–B8)

### 9.1 Two-Layer Architecture (`watcher/sensors/` ↔ `watcher/logic/`)
Eliminate implicit task-ordering dependencies and task-level business/CV entanglement without duplicating any CV kernels or breaking `FrameManager` / Stage 1A / IPC / C# contracts:

```text
Frame (BGRA) + timestamp t
   │
   ▼
Layer 1: watcher/sensors/ (VisualSensorPipeline + FrameScheduler)
   - Pure perception & GPU/CPU budget control (NO game-state mutation, NO EmitEvent).
   - Owns DirtyGate, BoardGuard, card-back image storage (gray + BGR), PreviewSensor ring buffer,
     DiceCount reader, ReplayControlBar detector, and single-source visual kernels (reused by
     TaskRegistry single-image adapters so zero CV code is duplicated).
   - Follows SensorDirective from previous Logic step (active sensor mask, time-sliced CharInGame
     slot selection, on-demand departure probes, staggered periodic timers).
   - Emits one JSON-serializable FrameObservation(t=..., ...).
   │
   ▼
Layer 2: watcher/logic/ (GameLogicEngine — ZERO cv2, ZERO numpy image arrays, ZERO resolution logic)
   - Consumes FrameObservation(t, ...) sequentially; internal _ObservationClock tracks obs.t directly
     (100% deterministic under MediaClock, VirtualClock, and pure offline signal simulation).
   - Drives all 4 macro states (GameNotStarted, StartingHand, ActionPhase, NatureAndWisdom),
     all StreamFilter instances, cross-region arbiters (CardFlow, CardPlayed, ElementalTuning,
     ObserverTuning, AllCharacters, CardBack readiness), and watchdogs.
   - Emits (list[EmittedEvent], SensorDirective).
   - Lazy preview callback: Step(obs, resolve_preview=...) invokes resolve_preview(from_t, to_t)
     ONLY on confirmed self-POV tuning (mockable in pure-logic tests; backed by PreviewSensor in live runs).
```

#### Core Data Contracts (`watcher/logic/observation.py`)
All structs are lightweight `@dataclass` objects with `to_dict()` / `from_dict()` JSONL round-trip:
- `FrameObservation`:
  - `t: float`, `now_iso: str | None = None`, `resized: bool = False` (pure lifecycle marker stamped on resize / WeMeet content-box resize — zero pixel dimensions — so live execution and offline JSONL tape replay deterministically clear `CardFlow` episodes and `ElementalTuning` state)
  - `board_calibrated: bool`, `board_dimmed: bool`, `board_v: float`
  - `game_start: bool`, `game_start_dist: float`
  - `game_over: str` (`"Null" | "Win" | "Lose"`), `game_over_dist: float`
  - `game_phase: str` (`"Null" | "Action"`), `game_phase_dist: float`
  - `round_num: int` (`-1` if absent), `turn_raw: str` (`"Null" | "My" | "Op"`), `turn_dist: float`
  - `my_card_back_ready: bool`, `op_card_back_ready: bool`, `backs_distinguishable: bool`
  - `history_detected: bool`, `history_dist: float`
  - `observer_bar_detected: bool` (state-invariant bottom-right replay pill hit)
  - `my_played: tuple[int, float, float | None]` (`card_id, dist, quality`)
  - `op_played: tuple[int, float, float | None]` (`card_id, dist, quality`)
  - `char_vs: list[tuple[int, int, float, float | None]]` (`(slot_idx, card_id, dist, quality)`)
  - `char_ingame: list[tuple[int, int, float, float | None]]` (time-sliced: contains ONLY the slot(s) actually scanned this tick; unsampled slots are omitted, NEVER reported as `-1`)
  - `center_count: int`, `center_slots: list[tuple[int, float, float | None]]`, `center_snapshot_id: int | None` (sensor-owned handle to best-frame `(slot0_box, slot0_thumb_24x36)` — zero pixel arrays in `FrameObservation`!)
  - `my_deck_x: int | None`, `op_deck_x: int | None`, `deck_dst_w: int`
  - `departure_probes: dict[int, DepartureProbeObs]` (`snapshot_id -> (my_flip, op_flip, down_glide)`)
  - `tuning_chevron_score: float`, `tuning_chevron_threshold: float`
  - `dice_visible: bool`, `dice_delta_frac: float | None`, `dice_delta_mean: float | None`, `pre_dice_count: int`, `post_dice_count: int`, `has_pre_dice: bool`
  - `resolved_tuning_preview: int | None = None` (populated post-`Step` before writing to `observation_sink` whenever lazy preview resolution was invoked, so JSONL observation tapes replay named tuning events bit-identically with zero CV!)
- `SensorDirective`:
  - `reset_epoch: int`, `dirty_invalidate: bool`, `clear_card_backs: bool`, `clear_tuning_state: bool` (strictly separated lifecycle flags: `dirty_invalidate` clears dirty/throttle caches on ordinary transitions like `StartingHand -> ActionPhase` and `ActionPhase <-> NatureAndWisdom` while preserving calibrated card backs; `clear_card_backs` is set ONLY on fresh `VS` `StartNewGame`, post-`GameOver` `GameNotStarted.OnEnter`, or pre-game rollback — NEVER on ordinary transitions or mid-match `GameNotStarted -> ActionPhase` recovery, preserving card-back object identity; `clear_tuning_state` clears tuning ring/baselines on `ActionPhase.OnExit` or resize!)
  - `state_name: str`, `need_game_start: bool`, `need_game_over: bool`, `need_game_phase: bool`
  - `need_round: bool`, `need_turn: bool`, `need_card_back: bool`, `card_back_allow_calibrate: bool`, `card_back_pre_game: bool`, `history_capture_armed: bool`
  - `need_my_played: bool`, `need_op_played: bool`, `need_center: bool`, `center_respect_board_guard: bool`, `need_deck: bool`
  - `char_mode: str` (`"none" | "vs" | "ingame"`), `unknown_char_slots: tuple[int, ...]`
  - `need_observer_bar: bool` (True in `"auto"` mode until latched)
  - `need_tuning_ring: bool` (self-POV preview + dice), `need_observer_dice_ring: bool` (observer-only lightweight `16x96` dice ring, zero preview crops!), `need_tuning_chevron: bool`, `freeze_dice_baseline_before_s: float | None` (e.g. `0.40` on tuning/observer-card entry), `eval_dice_change_token: int | None`, `clear_dice_baseline: bool`, `invalidate_preview_before_t: float | None`
  - `active_center_snapshot_id: int | None` (armed WHILE `signaled_num_cards > 0` so the VERY FIRST frame `center_count == 0` immediately runs `flip_back + down_glide` on that same tick with zero lost departure frame!), `departure_probes: list[DepartureDirective]` (`snapshot_id, need_flip, need_glide`)
  - `idle_flags: dict[str, bool]` (per-sensor `StreamFilter.IsIdle()` feedback for `DirtyGate`: `game_start`, `game_over`, `game_phase`, `round`, `history`, `my_played`, `op_played`, `center`)

#### Compatibility Facade, Config & Rollback Semantics (`watcher/engine/frame_manager.py`, `watcher/config.py`, `watcher/main.py`)
- Add `observer_mode: str = "auto"` (`"auto" | "self" | "observer"`, validated strictly on load/construction) to `watcher/config.py` and forward it in `watcher/main.py` when creating `FrameManager(observer_mode=ctx.cfg.observer_mode, ...)`. Neither `ctx.observer` (overlay collector) nor an OB proxy connection implies `observer_mode="observer"`.
- `FrameManager` also accepts optional `observation_sink=None` (callable receiving each finalized `FrameObservation`, AFTER `resolved_tuning_preview` is stamped).
- **Bidirectional Compatibility Properties**: Keep full getter+setter forwarding on `FrameManager` for `state`, `round`, `turn`, `first_turn`, `game_started`, `op_characters`, `starting_hand`, `my_card_back`, `op_card_back`, `my_card_back_bgr`, `op_card_back_bgr`, and `mid_match_join` so existing consumers (`pipeline/backend.py:199` setting `manager.turn`, `test_cv_tasks.py:380` setting `manager.state`, and direct card-back/round mutations in unit tests) stay 100% compatible without breaking any test!
- **Component-Specific Clock Rollback Semantics**: On backward clock jump (`obs.t < prev_t`), preserve `CardSelect` (`StartingHand` / `NatureAndWisdom_Select`) recorded cards & `prev_counts` baseline while resetting filter timestamps (matching `test_center_layout.py:521`), while `CardFlow` clears pending episodes/queues/snapshots, `ElementalTuning`/`BoardGuard` reset cleanly, and `GameNotStarted` clears recovery evidence/cooldown.
- `FrameManager.OnFrameArrived(frame_buffer)` runs:
  1. Optional WeMeet crop + capture test (if `Resize()` occurred since the last frame, stamp `obs.resized = True` on the next `FrameObservation` — or step a synthetic resize observation if invoked directly — so Layer 2 and offline tapes deterministically clear `CardFlow` episodes and `ElementalTuning` state);
  2. `obs = self.sensors.Sense(frame_buffer, self.ctx.clock.PerfCounter(), self.ctx.clock.Now(), self._directive)` — inside `Sense()`, sense `Turn` FIRST on the current frame and allow `MyPlayed`/`OpPlayed` sensing whenever EITHER the previous `directive.need_*_played` is True OR the **current frame's** `turn_raw` matches that side (preserving ineligible-side skipping for `test_cv_tasks.py:241` while never losing frame 1 of a 2-frame `leading` card; arbitration remains 100% inside `GameLogicEngine`);
  3. Define tapped preview callback wrapping `self.sensors.ResolveTuningPreview` so any returned `card_id` is recorded onto `obs.resolved_tuning_preview`;
  4. `events, self._directive = self.logic.Step(obs, resolve_preview=tapped_resolve)`;
  5. If `self.observation_sink`: `self.observation_sink(obs)`;
  6. Sync mirror fields and emit each `EmittedEvent` via `self.ctx.EmitEvent(...)` (preserving `[GameState]` `LogDebug` lines for `LogSink.transitions` parity).
- `TaskRegistry` continues to expose the existing named adapters (`GameStart`, `GameOver`, `GamePhase`, `Round`, `CardBack`, `CardFlow`, `AllCharacters`, `MyPlayed`, `OpPlayed`, `ElementalTuning`, `StartingHand`, `NatureAndWisdom_*`) backed by the exact same single-source sensor kernels so Stage 1A `pipeline/backend.py` (`observe_image`) and all existing unit tests remain 100% green with zero duplicated CV code.

### 9.2 Audit Defect Fixes (A1–A4)
1. **A1 — `NatureAndWisdom` Select Long-Think Protection**:
   - In `Select` stage, refresh `_last_progress_t = obs.t` whenever **any center cards are still visible** (`obs.center_count > 0`, indicating the selection overlay is still open and the player is legitimately thinking for 30–90s!), NOT only when `cards` IDs mutate!
   - When `obs.center_count == 0` in `Select` (selection UI has vanished without emitting `GamePhase == Action`, `Round` advance, or `Turn` reappearance), trigger non-flushing forced watchdog exit after **`10.0s`** of continuous empty-center absence.
   - Keep an automatic-animation timeout of **`15.0s`** for `Draw` and `Count` stages (where the player cannot stall indefinitely).
2. **A2 — Self-POV Tuning Slow-Drag Preview Window (`0.80s -> 1.80s`)**:
   - Expand `PreviewSensor.ResolveTuningPreview(valid_after, enter_t)` search window to **strict `timestamp > valid_after` AND `enter_t - 1.80 <= timestamp <= enter_t`** across the 36-slot (50ms) ring buffer so slow 0.9–1.5s card drags still resolve their exact card name, while strict `timestamp > _preview_valid_after` (updated on every `MyPlayed` and confirmed tuning) blocks cross-attribution to any earlier card.
3. **A3 — `CardBack` Path A (`History`) Anti-Corruption Guard Across All States**:
   - Apply the same safety guards uniformly to `History` button capture across **all** states (`GameNotStarted`, `StartingHand`, `ActionPhase`), not only `pre_game`:
     - Require `not board_guard.is_dimmed`;
     - Require real texture (`my_patch.std() >= 15.0` before writing `my_card_back*`; `op_patch.std() >= 15.0` before writing `op_card_back*`);
     - **Persistent capture arming + temporal stability**: Because `History`'s `StreamFilter` emits a one-shot edge signal and enters cooldown, latch `history_capture_armed = True` when `History` confirms (and also begin sampling the lightweight `::2` deck pile tracker while `History` is pending or armed) until both sides lock (or state resets). Capture each side as soon as `not is_dimmed`, `std >= 15.0`, and `mean_abs_diff < 4.0` across `>= 2` consecutive samples (`>= 0.05s`) so a flying card/particle on the History confirmation frame can neither poison card backs nor permanently drop the capture! Update the single-tick History test (`test_logic_pipeline_v2.py:642`) to supply 2-frame temporal evidence.
     - Keep Path B (`_CalibrateDecks`: `not is_dimmed`, `round >= 1 or turn != Null`, `std >= 15.0`, `>= 0.25s` & `>= 3` frames stable) running independently as fallback until both backs are locked.
4. **A4 — `StartingHand` All-`-1` Flush Skip**:
   - On `StartingHand -> ActionPhase` transition, if `all(card == -1 for card in starting_hand_cards)`, ALWAYS skip emitting `MyDrawn([-1, -1, -1, -1, -1])` and call `Reset()` instead of `Flush()` (removing the fragile `round > 1` prerequisite that leaked `[-1]*5` on `clip_spectator_1080p.mp4 @ t=7.00s` before Round 11 banner appeared). Preserve `-1` placeholders whenever at least 1 of the 5 slots was recognized cleanly (normal partial starting hand).

### 9.3 Architectural & Feature Enhancements (B5–B8)
5. **B5 — State-Invariant Bottom-Right Observer/Replay Mode Detection & Observer Tuning**:
   - Add `AuxiliaryRegion(ratio_type, "ReplayControlBar", w, h)` covering the bottom-right play/pause + speed pill:
     - `E16_9`: `(0.790, 0.840, 0.205, 0.150)` (search area enclosing the pill across 720p/1080p/2K/4K)
     - `E16_10`: `(0.790, 0.855, 0.205, 0.135)` (bottom-pinned `0.90` vertical scale)
     - 21:9 series: standard horizontal pillarbox scaling.
   - **Zero-Overfit Twin-Ring Capsule Detector (`watcher/text_cv.py:MatchReplayControlBar`)**:
     - Downscale crop to `(68, 31)` grayscale and evaluate a masked twin-ring capsule template (`tw=42, th=20`, 4 scales `0.88/0.96/1.04/1.12`) where the **inner icon core (`r < 2.8`) of BOTH circles is masked out ("don't care")** — strictly invariant to user clicks toggling `⏸`↔`▶` or `1×`↔`2×` highlight colors!
     - Require BOTH `masked_zncc >= 0.70` AND `min(left_ring_mean - capsule_bg, right_ring_mean - capsule_bg) >= 45.0` (empirically `0.786–0.808` / `65.4–112.3` on 720p/1080p/16:10 replays vs `<= 0.635` / `<= 26.1` across all 9 self-POV/non-replay clips!).
     - NEVER inspect the bottom-left player avatar (which is present in both self-POV and observer views) and NEVER rely on `⊘` disabled skill buttons (which also appear during opponent turns in self-POV).
     - Polled at low cadence (`0.50s` / 2 Hz) in `"auto"` mode; once confirmed over `>= 2` hits (or `observer_mode == "observer"` explicitly configured), latches `is_observer = True` for the remainder of the match (`0.000 ms` thereafter; resets on `StartNewGame`).
   - **Observer/Replay Elemental Tuning Logic (Mutually Exclusive with `OpPlayed`!)**:
     - When `is_observer` is True:
       - Disable self-POV `ElementalTuning` (`need_tuning_ring = False`, `need_tuning_chevron = False`), and enable lightweight **`need_observer_dice_ring = True`** (10 Hz `16x96` `RightDice` Lab + tiny raw `DiceCount` badge crop ring, zero `PreviewCard` crops and zero idle digit matching!).
       - Keep `OpPlayed` sensor active during `ETurn.My` (in addition to `ETurn.Op`), routed into a dedicated `observer_tune_filter` (`CARD_PLAYED_PROFILE`) inside `GameLogicEngine` ONLY when **`turn == ETurn.My` AND `raw_turn != ETurn.Op` AND `op_played_filter` has no active trailing candidate AND `op_played_filter` is NOT currently holding that same card in post-emit cooldown (`not (not op_played_filter.PrevSignalHasLeft() and card_id == op_played_filter.value)`)** (strictly mutually exclusive across `leading`, `trailing`, AND already-confirmed `OpPlayed` departure frames!).
       - When `observer_tune_filter` confirms a card on the right-side `OpPlayed` slot (verified on `clip_pc_720p @ 83.2s` `割舍软弱之心` and `clip_1610_replay @ 100.8s` `唯此一心`!), arm pending observer tuning by freezing the pre-card `RightDice` baseline (`t_card - 0.40s`, falling back to earliest ring sample if younger) and waiting `0.55s` (or until card leaves + `0.25s`, canceling immediately if `turn` becomes `ETurn.Op` or `OpPlayed` triggers!).
       - **Explicit Visible vs Hidden Dice Policy**:
         - If `obs.dice_visible` is True (right dice column present, not collapsed): REQUIRE `dice_delta_frac >= 0.04 and dice_delta_mean >= 3.5` AND `(pre_dice_count < 0 or post_dice_count < 0 or post_dice_count >= pre_dice_count)`. If visible dice are unchanged (or shrunk), REJECT!
         - If `obs.dice_visible` is False (spectator explicitly collapsed the `<` right dice tray so `pre_dice_count < 0 and post_dice_count < 0` and dice strip is uniform dark felt): emit `MyDiscard(reason="tuned")` iff `turn == ETurn.My` and `raw_turn == ETurn.My` stayed stable through confirmation.
6. **B6 — Tuning Cancel-vs-Spend Race Guard via `DiceCount`**:
   - Add `AuxiliaryRegion(ratio_type, "DiceCount", w, h)` for the circular total-dice badge directly above `RightDice`:
     - `E16_9`: `(0.954, 0.102, 0.036, 0.046)`
     - `E16_10`: `(0.954, 0.095, 0.036, 0.044)`
     - 21:9 series: standard pillarbox scaling.
   - Add `ReadDiceCount(bgr_crop, templates)` in `watcher/text_cv.py`: mask the inner circle (`0.30 * cw/ch`, excluding the outer golden rim!), threshold bright white text (`>= 185`), filter contours (`h >= 0.22 * ch`, `w >= 3`), and classify digits left-to-right via existing `MatchDigit(..., is_cost=False)` (returning `-1` if unreadable/occluded). Zero new template arrays and `0.000 ms` idle cost: store only the tiny raw `DiceCount` badge crop (`~40x40` gray) alongside `(t, ..., dice_lab)` in the self-POV and observer dice rings, and decode `ReadDiceCount()` lazily ONLY on the selected historical baseline sample at freeze time (temporally paired with `pre_dice_lab`!) and on the post-settle frame at confirm time!
   - In `GameLogicEngine` tuning confirmation: require `dice_delta_frac >= 0.04 and dice_delta_mean >= 3.5` **AND** `(pre_dice_count < 0 or post_dice_count < 0 or post_dice_count >= pre_dice_count)`. If both pre and post counts are cleanly read and `post_dice_count < pre_dice_count` (dice spent by a skill/switch right after cancel), reject the tuning event cleanly!
7. **B7 — Single-Frame Peak Flattening & Redundant Probe Elimination**:
   - **Time-Sliced `CharInGame` Fallback**: Instead of scanning up to `6 × 2 = 12` character boxes in a single frame (`18–28.6 ms` peak at 1080p), `SensorPipeline` scans **at most 1 unknown character slot (2 offset boxes: base + `active_deltaY`, `~3 ms`)** per `0.06s` tick in round-robin order across `directive.unknown_char_slots` (giving each unknown slot a `~0.36s` revisit cadence when 6 are unknown and speeding up to `0.06s` as slots lock — cutting single-frame peak by ~8× while completing full 6-character recovery in `0.72–1.02s`!).
   - **CRITICAL Filter Rule**: Update `CHAR_IN_GAME_FALLBACK_PROFILE["max_dt"] = 0.45`, and in `GameLogicEngine`, advance `fallback_filter.Filter(...)` **ONLY for slot indices actually present in `obs.char_ingame`** (NEVER feeding `-1` to unsampled slots!).
   - **Phase-Staggered Periodic Scheduling**: Offset periodic throttled sensor timers (`GameStart` 100ms phase `+0.00s`, `GameOver` 100ms phase `+0.033s`, `CharInGame` 60ms phase `+0.017s`, `ReplayControlBar` 500ms phase `+0.05s`) to reduce same-frame periodic overlap under steady frame cadence.
   - **Immediate `down_glide` Pruning**: In `SensorDirective.departure_probes`, once `max(my_flip, op_flip) >= 0.58`, set `need_glide = False` immediately so `SensorPipeline` skips `down_glide` for all remaining frames of the `0.90s` flip window.
8. **B8 — Pure-Signal Simulation Suite, Observation-Tape Tooling & Unified Remote Video Corpus**:
   - Add `src/LumiTracker.Watcher/watcher/test/test_logic_engine_pure.py` (wired into `cicd/scripts/verify.ps1`): imports ONLY `watcher.logic` (asserting `'cv2' not in sys.modules`!) and exercises pure `FrameObservation` timelines covering:
     - `NatureAndWisdom` 40s Select long-think (stays alive & flushes accurately) vs 10s empty-center watchdog recovery;
     - Self-POV slow-drag `1.4s` tuning preview resolution + strict `timestamp > valid_after` boundary + scalar cancel-then-immediate-skill (`post_dice_count < pre_dice_count` reject vs `-1` fallback) + `obs.resized` episode/tuning reset parity;
     - `CardBack` Path A persistent `history_capture_armed` logic and `clear_card_backs` vs `dirty_invalidate` directive separation;
     - `StartingHand` all-`-1` flush skip at Round 0 & Round 11 vs partial-read preservation;
     - Observer/Replay mode latch + `ETurn.My` right-side tuning emission + visible-unchanged reject + collapsed-dice allow + `OpPlayed` leading/trailing/cooldown exclusion;
     - `CharInGame` round-robin unsampled-slot preservation (confirming 6 slots in `~1.0s`);
     - `CardFlow` 15fps teleport draw + create-deck + create-hand + effect-discard + `active_center_snapshot_id` first-frame probe + `flip >= 0.58` `need_glide=False` directive pruning;
     - 1x vs 2x synthetic timeline parity & lossless JSONL `FrameObservation` tape replay (including `resolved_tuning_preview` named tuning reproduction and `resized` markers)!
   - Separate visual CV tests in `test_logic_pipeline_v2.py` (`ReadDiceCount` on `0`/`10`/occluded/unreadable, `MatchReplayControlBar` including synthetic clicked `⏸`/`▶`/`1×`/`2×` icon flips, `CardBack` Path A visual texture/stability rejection), and explicitly migrate legacy test assertions superseded by A3/A4/B7 (`test_logic_pipeline_v2.py:642` 2-frame History stability, `test_logic_pipeline_v2.py:871` Round 0/1 all-`-1` starting-hand skip while keeping partial-hand preservation, and `test_cv_tasks.py:348,398` time-sliced 2-box/tick `CharInGame` round-robin batches).
   - Add lightweight CLI helper `src/LumiTracker.Watcher/watcher/logic/tape.py` (`record_tape` / `replay_tape`) enabling sub-second offline logic regression across saved `FrameObservation` JSONL tapes.
   - Unify `cards/testcases/pack.json` (add `"remote_media": "media/remote"`) and `cards/testcases/cases/videos.json` (register all 8 curated PC remote videos with exact `remote: {url, clip, quality}` matching local files placed in `cards/testcases/media/remote/` alongside matching `complete: true` `.remote.json` sidecars — never deleting originals in `media/videos/`!), verifying BOTH `run_pipeline.py validate --all` AND `run_pipeline.py fetch --suite videos --offline` / offline replay availability.

## 10. v2.3 (Phase 8) Strict DAG Architecture Consolidation & Pure-Python CV Speedups

### 10.1 Strict Acyclic 7-Entrypoint + 7-Subpackage Architecture
Phase 7 proved functional `Detect ↔ Logic` decoupling (zero-`cv2` Layer 2 + lossless JSONL tapes), but left transitional architectural debt: `VisualSensorPipeline(manager)` inverted ownership (`FrameManager` owned `DirtyGate`/`BoardGuard`/`TaskRegistry` and passed `self` into `VisualSensorPipeline`), `watcher/logic/engine.py` collided in name with `watcher/engine/`, `watcher/tasks/*.Tick()` and `watcher/states/` survived as ~1,500 lines of unused production double-truth tested by legacy unit tests, `engine/match_state.py` became an empty forwarding shell, and 16 loose root files cluttered `watcher/`.

Phase 8 consolidates `src/LumiTracker.Watcher/watcher/` into **7 external contract entrypoints** + **7 orthogonal subpackages** forming a **100% strict DAG (zero package cycles)**:

```text
External Contract Entrypoints (root paths locked by C# / cicd / CLI — UNCHANGED):
  __init__.py, __main__.py, main.py, config.py, enums.py, _enums_gen.py, database.py

Strict Acyclic Dependency Graph:
  config / enums  (leaf; zero cv2)
     ▲        ▲        ▲
     │        │        │
   cv/ ◄─── db/        │
    ▲        ▲         │
    │        │         │
  sensors/ ──┴──► logic/observation.py   ◄── logic/ (STRICT ZERO cv2, ZERO cv/, ZERO sensors/)
    ▲                                          ▲
    └────────── engine/ (Runtime Host) ────────┘
                  ▲        ▲        ▲
              capture/  protocol/  main.py
```

#### Exact Package Ownership & Deletions
1. **`watcher/cv/` (New Stateless Leaf CV & Geometry Package)**:
   - Moves root `regions.py` → `cv/regions.py`, `cv_recognition.py` → `cv/recognition.py`, `text_cv.py` → `cv/text.py`, `feature.py` → `cv/feature.py`, `image_io.py` → `cv/image_io.py`, and moves `capture/preprocess.py` (`WeMeetContentCropper` — pure OpenCV crop detector with zero Win32/capture API dependency!) → `cv/preprocess.py` (breaking the `engine → capture → engine` package cycle cleanly!).
   - Depends ONLY on `config`, `enums`, `cv2`, `numpy` (zero dependency on `db/`, `sensors/`, `logic/`, `capture/`, or `engine/`), eliminating every package cycle cleanly.
   - Updates `watcher/db/runtime.py`, `cicd/card_studio/build_database.py`, `watcher/engine/frame_manager.py`, and test imports cleanly.
2. **`watcher/sensors/` (Layer 1 — Pure Visual Perception & Scheduling, takes `ctx` ONLY)**:
   - **Never receives `FrameManager`**, never mutates business state, never calls `EmitEvent`.
   - `sensors/base.py`: Unified `SensorBase` protocol:
     - `OnResize(width, height, ratio_type)`
     - `Reset(scope: str)` (`"all" | "match" | "tuning" | "card_backs" | "rollback"`)
     - `DirtyRegions(directive) -> tuple[tuple[str, CropBox], ...]` (returns `()` when sensor is inactive under `directive` or not dirty-gated — uniform for `CharacterSensor`, `TuningDiceSensor`, `ReplayBarSensor` with ZERO special cases!)
     - `Sense(frame, t, directive, obs)`
   - `sensors/dirty_gate.py`: Moved from `engine/dirty_gate.py`; owned exclusively by `VisualSensorPipeline`.
   - `sensors/board_guard.py`: Moved from `engine/board_guard.py`; conforms to `SensorBase` (runs first in `self._sensors`).
   - `sensors/card_back_store.py`: Dedicated owner of `my_card_back`, `op_card_back`, `my_card_back_bgr`, `op_card_back_bgr`, scaled deck templates, downsampled flip templates, and `backs_distinguishable` (with resize + cache invalidation).
   - `sensors/controls.py`: `GameStartSensor`, `GameOverSensor` (incl. `EGameResult` & `MainContentBounds`/`CropMainContent`), `GamePhaseSensor`, `RoundTurnSensor`, `ReplayBarSensor`.
   - `sensors/card_back.py`: `CardBackSensor` (History button detection + Path A/B stable deck capture writing to `CardBackStore`).
   - `sensors/cards.py`: `PlayedCardSensor` (`my`/`op`), `CharacterSensor` (`VS` + time-sliced 1-slot/tick `CharInGame`), `CenterLayoutSensor` (`DetectCenterCards` + `_RecognizeCenterSlots` + `confirm()` L2 handoff), `DeckFlowSensor`, `DepartureProbeSensor`.
   - `sensors/tuning.py`: `TuningDiceSensor` (self-POV 20 Hz Preview+Dice+Badge ring, observer 10 Hz Dice+Badge ring with zero preview crops, `>>` chevron matching, lazy `ReadDiceCount`, lazy `ResolveTuningPreview`).
   - `sensors/pipeline.py`: `VisualSensorPipeline(ctx)` instantiates `DirtyGate`, `BoardGuard`, `CardBackStore`, and registers ALL sensors ONCE in static ordered list `self._sensors` inside `__init__`. `Sense(frame, t, now_iso, directive)` applies lifecycle resets/rollback, prepares `DirtyGate` ONLY for sensors returning non-empty `DirtyRegions(directive)` with idle flags passed directly from `directive.idle_flags` (zero `task.sensor_idle` side-channel mutation, zero per-frame `tasks = []` tuple rebuilding!), runs optional same-frame cross-task `action` L1 batch pre-pass (`MyPlayed` + `OpPlayed` + `Center`), and executes `for sensor in self._sensors: sensor.Sense(...)`. Also exposes clean named attributes (`pipeline.game_start`, `pipeline.game_over`, `pipeline.game_phase`, `pipeline.round_turn`, `pipeline.card_back`, `pipeline.my_played`, `pipeline.op_played`, `pipeline.characters`, `pipeline.center`, `pipeline.deck`, `pipeline.departure`, `pipeline.tuning`, `pipeline.replay_bar`) so Stage 1A (`pipeline/backend.py`) and sensor tests access the exact production sensors directly.
3. **`watcher/logic/` (Layer 2 — Strict Zero-`cv2` State Machine & Arbiters)**:
   - Renames `logic/engine.py` → `logic/state_machine.py` defining `EGameState` (eliminating `states/base.py` dependency!) and `GameStateMachine` (exporting `GameLogicEngine = GameStateMachine` alias from `watcher/logic/__init__.py` for compatibility).
   - Moves root `stream_filter.py` → `logic/stream_filter.py` and replaces its top-level `default_clock` import with a self-contained `SimpleNamespace(PerfCounter=time.perf_counter)` default (breaking the `engine → logic → engine` package cycle cleanly!).
   - Keeps `logic/card_flow.py`, `logic/observation.py`, `logic/tape.py`.
   - Hard invariant: importing `watcher.logic` leaves `'cv2' not in sys.modules`, `'watcher.cv' not in sys.modules`, `'watcher.sensors' not in sys.modules`, AND `'watcher.engine' not in sys.modules`!
4. **`watcher/engine/` (Runtime Host & Top-Level Composition Root)**:
   - Moves root `context.py`, `clock.py`, `mailbox.py`, `pacer.py`, `threading_utils.py` into `watcher/engine/`.
   - Keeps `engine/frame_manager.py` as the thin Composition Root assembling `self.sensors = VisualSensorPipeline(self.ctx)` and `self.logic = GameStateMachine(observer_mode=resolved_mode, cfg=self.ctx.cfg, logger=self.ctx.LogDebug)`.
   - Removes `engine/match_state.py` and `engine/task_registry.py`.
   - `FrameManager` exposes clean direct forwarding properties (`dirty_gate` → `self.sensors.dirty_gate`, `board_guard` → `self.sensors.board_guard`, `my_card_back*`/`op_card_back*` → `self.sensors.card_backs.*`, `state`/`round`/`turn`/`first_turn`/`game_started`/`op_characters`/`starting_hand`/`mid_match_join` → `self.logic.*`), plus lightweight `state` wrapper (`GetState() -> EGameState`) preserving compatibility with `test_m5_threading.py`, `test_triple_buffer.py`, and `pipeline/backend.py`.
5. **Complete Removal of Legacy Double-Truth**:
   - Deletes `watcher/tasks/` and `watcher/states/` directories completely.
   - Migrates Stage 1A `watcher/test/pipeline/backend.py` (`observe_image`, geometry validation, `EGameState` import) directly onto `manager.sensors` and `watcher.logic.EGameState` so Stage 1A tests the real production Layer 1 sensors (`157 PASS / 0 FAIL`).
   - Migrates all unit tests (`test_center_layout.py`, `test_cv_tasks.py`, `test_stage2_correctness.py`, `test_logic_pipeline_v2.py`, `test_logic_engine_pure.py`, `test_cv_engine.py`, `test_cv_recognition.py`, `test_runtime.py`, `test_m5_threading.py`, `test_triple_buffer.py`, `test_backend_runtime.py`, `test_stream_filter.py`, `test_database_builder.py`, `test_m5_config_events.py`, `pipeline/test_pipeline.py`) and manual debug scripts (`watcher/test/{card_back,card_flow,game_over,game_phase,game_start,round}.py`) to the new package paths and real production `sensors/` + `logic/` + `FrameManager` APIs while preserving 100% of edge-case coverage.

### 10.2 Per-Task Pure-Python CV Optimizations (Zero Accuracy Loss, No C++/GPU)
Empirical 1080p micro-profiling of commit `5530ade` (`!test0` `4.33 ms` mean / `9.28 ms` p95; 12-crop `CharInGame` `14.86 ms`; 1-slot `CharInGame` `4.24 ms` peak) pinpointed 8 concrete pure-Python optimizations:

1. **`cv/recognition.py` & `CenterLayoutSensor` (52% of `!test0`)**:
   - **Batched L1 Extraction**: In `CardRecognizer.RecognizeBatch()`, replace the per-image `extract_l1(image, kind)` loop with `extract_l1_labs_batch` + `vectors_from_labs_batch` (cutting 12-crop L1 from `1.014 ms` → `0.532 ms`), and precompute contiguous transposed L1 matrices `templates_l1_T` + flat `safe_mask` indices (`np.flatnonzero(mask)`) at init.
   - **Vectorized K-Candidate L2 Block Scoring (`score_l2_batch`)**: Keep `score_l2()` intact for direct callers/tests, and inside `_Recognize()` align all `K` candidates via `cv2.matchTemplate` (`0.058 ms` each) then evaluate all `K` aligned `(48, 72, 3)` patches + pre-cached template block statistics in a single batched `(K, 24, 144, 3)` NumPy tensor pass (eliminating `K` sequential Python loops and ~50 per-card temporary array allocations — must match `score_l2()` to `<= 1e-5`!).
   - **`char_ingame` High-Confidence Top-2 L1 Cutoff**: Extend the existing Top-2 L1 shortcut (`l1 >= 0.85` and `l1 - second_l1 >= 0.12`) to `kind == "char_ingame"` as well as `("action", "char")`, cutting 5 L2 evaluations → 2 on confident character slots (verified 0 accuracy regression across all 14 videos and Stage 1A!).
   - **`confirm()` L2 Result Handoff (Exact-Input Guarded)**: When `CenterLayoutSensor._DetectCenterCards()` calls `confirm(boxes)`, cache the `RecognitionResult` keyed by `(frame_id, box_key, descriptor_size)` and reuse inside `_RecognizeCenterSlots()` **ONLY** when the slot's final descriptor size (`864` vs `1044`) matches AND the recognized `card_id` is NOT in `member_clusters` (so `observed_costs` cluster arbitration and 1044d full-action vs 864d center-mask selection stay 100% exact!).
   - **Same-Frame Cross-Task `action` L1 Batching**: Only batch crops sharing the **exact same descriptor mask** (e.g., `MyPlayed` + `OpPlayed` both using `1044d` full-action mask, or multi-slot `Center` using its matching mask; NEVER mix `864d` center-mask crops with `1044d` full-action crops!).
2. **`sensors/dirty_gate.py` (`0.443 ms/frame` → `< 0.08 ms/frame`)**:
   - **Active-Only Preparation**: `DirtyGate.Prepare(frame, active_regions)` receives ONLY the `(owner, name, box)` tuples returned by sensors whose `DirtyRegions(directive)` is non-empty for the current state/directive (instead of unconditionally preparing all 10 regions on every frame).
   - **In-Place Snapshot Refresh**: In `Observe()`, when `record["negative"]` remains `True` and `record` is already in the active packed plan (`key in self._key_to_span`), write `self._snapshots[span] = sample` in place without setting `_snapshots_dirty = True` or rebuilding `_packed_keys`! Only rebuild the packed plan when the active negative key set or frame geometry actually changes.
   - **Contiguity-Guarded 1D Flat Pixel Indexing**: Precompute `flat_idx = ys * width + xs` per plan; when `frame.flags["C_CONTIGUOUS"]` is True (zero-copy `frame.reshape(-1, channels)`), sample via `np.take(frame.reshape(-1, channels), self._flat_idx, axis=0)[:, :3].astype(np.int16)`, and fall back to stride-safe 2D indexing `frame[ys, xs, :3].astype(np.int16)` on non-contiguous views (such as horizontally cropped WeMeet frames) to avoid any full-frame copy!
3. **`cv/text.py:MatchTurn` & `RoundTurnSensor` (`0.378 ms/frame` → `< 0.08 ms/frame`)**:
   - **Pre-Cached Turn Templates**: Precompute and cache normalized luminance `(2, 256)` and centered chroma `(2, 512)` + chroma norms once per `id(templates["turn_lab"])` instead of calling `normalize()` / `astype(float32) - 128` / `linalg.norm` twice on every frame.
   - **Exact-Input `16×16` Steady-Turn Cache (`RoundTurnSensor`)**: Resize the contiguous BGRA `turn_crop_box` via the exact same `INTER_AREA` `(16, 16)` preprocessing as `MatchTurn` (`0.012 ms`). When `directive.idle_flags.get("turn", True)` is True AND cached result age `< 0.10s` AND `np.array_equal(cur16_bgr, prev16_bgr)` (byte-identical `16×16` input — zero threshold-cliff distortion!), reuse the cached `(turn_raw, turn_dist)` directly; otherwise run `MatchTurn` directly on that already-resized `16×16` BGR crop using the pre-cached turn templates (avoiding a second resize!).
4. **`sensors/cards.py:DeckFlowSensor` (`0.373 ms/frame`, `0.273–0.506 ms/call` → `~0.05 ms/call`)**:
   - Preserve contiguous BGRA (do NOT slice `[:, :, :3]` or `[::2, ::2]`!), resize directly via `cv2.resize(deck_buffer, self.deck_dst_size, interpolation=cv2.INTER_LINEAR)` and then convert the compact `(190, 100)` BGRA crop via `cv2.cvtColor(..., cv2.COLOR_BGRA2GRAY)` (empirically measured `0.045 ms` vs `0.273 ms` existing — **6× faster**!), verifying full 14-video deck burst & event parity!
5. **`cv/text.py:MatchControlBanner` & `GameOverSensor` (`0.566 ms/call` → `< 0.12 ms/call`)**:
   - **Lazy Chroma with Exact Foreground Calculation & Full-Candidate Rerank**: Inside `MatchControlBanner(..., check_chroma=True)`, extract the `(48, 16)` binary/blur strip FIRST (zero Lab conversion!) and score ALL aspect-eligible `allowed_ids` via one vectorized dot product `strips[ids] @ query.ravel()`. If `max(scores) < threshold`, return `(-1, ...)` immediately (`0.000 ms` Lab on 99.9% of gameplay frames!). Otherwise, compute the **exact original native-resolution foreground-pixel Lab `b` chroma** ONCE, filter **ALL** chroma-ineligible Win/Lose candidates BEFORE selecting the winner and computing margin (preserving 100% bit-exact Win/Lose semantics!).
   - Keep `ExtractControlStrip`'s own Otsu threshold on the row-cropped slice (preserving exact pixel equivalence on `GameOverTest.png`!).
6. **`RoundTurnSensor` / `GameStartSensor` / `GamePhaseSensor`**:
   - **Vectorized `MatchControlBanner` Dot Product**: Replace the Python loop over `allowed_ids` with a single matrix-vector dot product over aspect-ratio-eligible IDs (and do NOT add an absolute `gray.max() < 160` brightness cutoff on `Round`, so low-gamma/dimmed round banners retain 100% recall!).
   - **5 Hz In-Match `GameStart` Polling**: Poll `GameStartSensor` at `0.20s` (5 Hz) while `directive.state_name == "ActionPhase"` (a `VS` banner lasts ~10s, so 5 Hz still confirms in `< 0.5s` while halving in-match polls), keeping `0.10s` (10 Hz) in `GameNotStarted` and `StartingHand`.
7. **`sensors/cards.py:DepartureProbeSensor` (`2.65 ms/active` → `< 1.3 ms/active`)**:
   - **Ordered Flip Templates + Safe Early-Exit**: Order the 12 `(k, scale)` flip templates with upright (`k=0, scale=1.0, 0.70, 0.65, 0.60`) first; when `shared_back` is True (identical backs, where only `score >= 0.58` matters, not my-vs-op margin!) break out of the template loop immediately once `score >= 0.70` (far above `0.58`); when backs are distinguishable, keep exact max per side so the `0.08` margin comparison stays 100% exact!
   - **Cached Glide Thumbnails + Early-Exit**: Precompute and cache the 4 scaled `(round(24*s), round(36*s))` grayscale templates per `snapshot_id` (instead of resizing on every probe frame), ordered `(1.0, 0.80, 0.65, 0.50)`, and break immediately once `score >= 0.65`.
8. **`cv/text.py:MatchReplayControlBar`**:
   - Hoist `gray_sq = gray * gray` outside the 4-scale template loop so it is computed once per call instead of 4 times.

### 10.3 Verification & Performance Targets (Pure Python @ 1080p vs `5530ade`)
- **Correctness Redlines (Zero Regression)**:
  - `cicd/scripts/verify.ps1 -Suite fast`: **PASS** (Debug/Release x64 MSBuild, C# xUnit, Main/OB `--smoke-resources`, ALL Python tests including zero-`cv2` pure logic suite, `cicd/tests/test_packaging.py`, `test_database_builder.py`, Stage 1A **157 PASS / 0 FAIL**).
  - `test_pipeline.py`, `test_remote_media.py`, `run_pipeline.py validate --all` (180/180), `test_logic_pipeline_v2.py --replay` (all core 1x/2x): **PASS**.
  - **14 PC real videos**: 0 event regressions across `!test0–3` (1x/2x exact parity), `2024-06-28` 2K (5/5 rapid tuning), `clip_pc_720p` & `clip_1610_replay` (observer latch + tuning), `clip_zh_replay` (observer latch, 0 FP), `BV19bCgzLEbo` full 652s (1 true tuning, 0 FP), `clip_spectator` (0 bogus `[-1]*5`), and 7 zero-`cv2` JSONL tapes (100% exact replay).
- **1080p Pure-Python Performance Targets (vs `5530ade`)**:
  - `!test0` full-frame mean: **`4.33 ms → <= 2.3 ms`**, P95: **`9.28 ms → <= 5.5 ms`**;
  - `CharInGame` 1080p single-frame peak: **`4.24 ms → <= 2.2 ms`** (6/6 characters complete in `<= 1.1s`);
  - `DirtyGate.Prepare`: **`< 0.08 ms`** (vs `0.443 ms`);
  - `GameOver`: **`< 0.12 ms`** (vs `0.566 ms`);
  - `MatchTurn`: **`< 0.08 ms`** (vs `0.378 ms` amortized / `0.134 ms` cold).
