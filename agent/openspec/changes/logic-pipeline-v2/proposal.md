# Proposal: Logic Pipeline v2 — Stability, Speed-Invariance, Discard/Tuning/Hand Tracking, and HDT-Style Deck UI

## Summary

Upgrade the LumiTracker logic thread (`src/LumiTracker.Watcher/watcher/`) and deck tracker frontend (`src/LumiTracker.Core/`, `src/LumiTracker.UI/`, `src/LumiTracker.Watcher/`, `src/LumiTracker.Config/`) on top of the deterministic 3-Layer Lab CV baseline (`feat/backend-cv-optimization` @ `375524f`) to achieve high-robustness, replay-speed-invariant match tracking and complete player zone tracking for **My Hand**, **Discarded**, and **Elemental Tuning**.

## Problem Statement

Empirical inspection of real gameplay recordings (`!test0.mp4`, `!test1.mp4`, `!test2.mp4`, `!test3.mp4`, and `BV19bCgzLEbo_1080p.mp4` @ 1x and 2x speed) exposed six systemic failure modes in the logic pipeline:

1. **Squashed Hash CV for Text, Digits, and Turn Indicators**: `10x10 AHash` for digits and `10x11 PHash_D` for banners/turn indicators discard aspect ratio and color polarity. In `!test0` (`t=62.15-63.90s`), `RoundTask.TickTurn()` suffered a 1-bit cliff (`op_d = 20 > strict_threshold = 19`), freezing `fm.turn = ETurn.My` and silently dropping two `OpPlayed` cards (`卯师傅`, `破冰踏雪的回音`) that 3-Layer CV recognized at `L2 = 0.90-0.91`.
2. **Heavy `0.40s-0.45s` `StreamFilter` Windows**: Calibrated for noisy legacy Annoy hashes, these windows miss short 1x events (`MyCreateHand` 0.23s, `MyDiscard` 0.27s, fast `MyPlayed` 0.35s) and drop 5/9 events on `!test1 @ 2x` while deadlocking `!test2 @ 2x` inside `NatureAndWisdom`.
3. **Watermark-Vulnerable `CardBack` Calibration and Fragile Time-Window `CardFlow`**: `CardBackTask` relies strictly on the top-right `History` icon; when covered by a streamer/Bilibili watermark (`BV19bCgzLEbo`), `my_card_back` stays empty and zero draws are detected for the entire match. Meanwhile `CardFlowTask` relies solely on `my_deck_queue` timestamps within `WAIT_TIME = 1.2s`, making it blind to `MyCreateHand` and `MyDiscard` and vulnerable to 2x queue cross-bleed and manual drag-and-cancel aiming interference.
4. **Live Elemental Tuning (`元素调和`)**: In live play (unlike spectator mode), the player drags a card quickly to an arbitrary right-side position and enters an Elemental Tuning confirmation UI; only clicking Confirm (not merely dragging right and cancelling) consumes the card and converts one die. Previously this event was completely untracked, causing `MyHand` desync.
5. **`NatureAndWisdom` Deadlock Risk**: Hardcoded `WAIT_TIME = 1.2s`, strict `drawn_card in cards` gating, and single-exit dependence on `GamePhase` can permanently trap the state machine if a banner or single card read is missed.
6. **Incomplete Frontend Zone Visibility**: `MatchSessionState` and `DeckWindow` currently display only `Played` and `In Deck`, leaving `In Hand`, `Tuned`, and `Discarded` invisible to the player.

## Scope

### In Scope
- **Dedicated Zero-OCR Text, Digit & Turn CV (`watcher/text_cv.py`)**: Aspect-preserving `16x20` Letterbox Box-ZNCC for digits (`0..9` round, `10..19` cost), `48x16` Strip-ZNCC + `log(AR)` gate + Lab `b` chroma for multi-language banners (`zh-HANS`, `en-US`, `ja-JP`), and Lab `b` polarity + `16x16` Lab ZNCC for `Turn` hourglasses. Optional offline TTF font synthesis hook in `build_database.py` with deterministic fallback from `cards/digits/` & `cards/controls/`.
- **Agile Confidence-Adaptive `StreamFilter` Profiles**: Preserve `EdgeLatch` cooldown, `min_frames >= 2`, `max_dt = 0.10s`, and `allow_preempt_distinct`, while shortening confirm windows (`0.12-0.14s` gameplay, `0.22-0.24s` lifecycle) to achieve 1x & 2x replay parity with zero false positives.
- **Watermark-Proof `CardBackTask` Self-Calibration + `BoardGuard` + 4-Class Speed-Invariant `CardFlow` Physics**:
  - Direct deck-pile self-calibration fallback when `History` is occluded.
  - `BoardGuard` dimming detector to pause `CardFlow` during player aiming/drag-cancel and modal popups.
  - Signed horizontal deck velocity (`vx`) + `0.45s` post-center `flip_back` and `down_glide` probes to cleanly classify `MyDrawn`, `MyCreateDeck`, `OpCreateDeck`, `MyCreateHand`, and `MyDiscard (reason="effect")` at `0.000 ms` idle cost.
- **Live Elemental Tuning Detector (`watcher/tasks/elemental_tuning.py`)**:
  - Zero-idle-CV pre-dim ring buffer for top-left card detail preview + right dice strip.
  - Language-independent `>>` double-chevron tuning UI detector (`0.973` positive vs `0.242` max negative across 30,464 frames).
  - Clean pre/post right dice strip Lab delta confirmation gate (guaranteed by Genshin TCG's rule forbidding same-element/Omni tuning) so drag-and-cancel and hover-then-cancel never emit false events.
  - Lazy preview recognition on confirm + graceful `-1` fallback when card preview was not shown.
  - Wire-compatible `EGameEvent.MyDiscard` payload with `"reason": "tuned"`.
- **`NatureAndWisdom` Self-Healing Supervisor**: 5-way exit guardrails, event-driven `Draw -> Count`, and non-deadlocking `Count -> Select`.
- **C# Core & HDT/Firestone-Inspired WPF Deck UI**:
  - Add `MyHand`, `MyTuned`, and `MyDiscarded` `CardCollection` ledgers to `MatchSessionState` (including `from_hand` handling on `MyCreateDeck` from mulligan/NatureAndWisdom).
  - Wire `MyDiscard` and `MyCreateHand` cleanly through `GameEventHook` and `DeckWindowViewModel`.
  - Upgrade `DeckWindowExpandableHeader`, `CardList`, and `ExpandableCardListMaxHeightConverter` (water-filling proportional allocator) with HDT/Firestone-style semantic left accent bars, count pill badges, auto-expand on first Tuned/Discarded card, and full `zh-HANS`/`en-US`/`ja-JP` localization (`Lang*.resx` + `Lang.Designer.cs`). Works cleanly in both `LumiTracker` and `LumiTracker.OB`.
- **Verification & Testcase Integration**: Add `BV19bCgzLEbo_1080p.mp4` interval testcase in the isolated worktree `cards/` copy, comprehensive Python & xUnit unit tests, and full host verification via `cicd/scripts/verify.ps1`.
- **v2.1 Corpus-Driven Stability Hardening (Zero Perf Cost)**:
  - Empirical validation across 7 newly curated PC-only clips (`en-US` PvP, `ja-JP` PvP, `1728x1080` `16:10` replay, `zh-HANS` replay, same-uploader Fontaine PvP, native `1280x720` PC replay, and full-screen spectator mode) exposed 5 real-world stability gaps at 1x and 2x speed:
    1. Grayscale `CardFlow` flip-back probes false-triggered (`0.58-0.68`) on non-flip animations (Elemental Boon popups, wide-hand `MyCreateHand`, and `MyDrawn` @ 2x), misclassifying `MyCreateHand` as `OpCreateDeck` and `MyDrawn` as `MyCreateDeck`.
    2. Narrow `±0.08*W` `down_glide` corridor clipped diagonal `MyCreateHand` glides into 7+ card hands (`0.52 < 0.58`), while 15-FPS/2x multi-card draws suffered deck-ROI teleport aliasing (`dx = -112`) and unflipped popups stole 1-frame `"unknown"` exit bursts of the next draw.
    3. `CARD_FLOW_PROFILE` (`0.10s`) and `CARD_PLAYED_PROFILE` (`0.12s`) missed 2-3 frame 2x-speed animations by `10-22ms` (`0.078-0.108s`).
    4. Mid-match / post-`VS` launch (`clip_pc_720p.mp4`) stayed locked in `GameNotStarted` with 0 events, PvE battles without an opponent deck pile lacked a `StartingHand` exit fallback, and mid-match spectator joins (`Round > 1`) flushed bogus `[-1]*5` starting hands.
    5. `ElementalTuningTask` could theoretically cross-attribute a pre-`MyPlayed` card preview to a subsequent fast-dragged card tuned right after playing.
  - v2.1 fixes all 5 gaps cleanly at zero idle performance regression (preserving/improving runtime FPS and `0.000 ms` idle probe overhead).
- **v2.2 Complete `Detect ↔ Logic` Decoupling, Audit Fixes (A1–A4), Observer Tuning & Peak Flattening (B5–B8), and Remote Video Corpus Unification**:
  - Rebase `feat/logic-pipeline-v2` onto `feat/backend-cv-optimization` (`2f5460d`, remote Bilibili/YouTube acquisition) and unify all 8 curated PC video cases (`BV19bCgzLEbo` + EN / JP / 16:10 / ZH replay / same-UP / 720p mid-match / spectator) under `remote_media` declarative specs in `cards/testcases/cases/videos.json` (`--offline` compatible).
  - Decouple the watcher logic thread cleanly into **Layer 1 (`watcher/sensors/`: Scheduler + Pure Visual Sensors)** emitting JSON-serializable `FrameObservation(t, ...)` and **Layer 2 (`watcher/logic/`: Pure Logic Engine, zero `cv2`/pixel dependency)** returning `(events, SensorDirective)`, with zero duplicate CV kernels and 100% `FrameManager` / Stage 1A / IPC / C# compatibility.
  - Fix 4 logic/robustness defects uncovered in top-down gameplay walkthrough audit (**A1** `NatureAndWisdom` Select long-think watchdog keepalive; **A2** `ElementalTuning` slow-drag preview window `0.80s -> 1.80s`; **A3** `CardBack` Path A `History` anti-dim/texture/stability guard across all states; **A4** `StartingHand` all-`-1` flush skip regardless of round).
  - Deliver 4 architectural & capability upgrades (**B5** state-invariant bottom-right `ReplayControlBar` twin-ring detector + explicit OB/config `observer_mode` enabling clean Observer/Replay tuning on the right `OpPlayed` slot; **B6** `DiceCount` non-shrinking confirmation guard against cancel+immediate-skill race without fragile active-character coupling; **B7** time-sliced round-robin `CharInGame` fallback cutting ~28.6ms cold peak to ~3ms, staggered periodic polling, and `flip >= 0.58` immediate `down_glide` skip; **B8** zero-`cv2` pure-signal simulation tests + JSONL `FrameObservation` tape offline regression tool).
- **v2.3 (Phase 8) Strict DAG Directory Consolidation & Per-Task Pure-Python CV Acceleration**:
  - Eliminate all transitional double-truth baggage (`watcher/tasks/`, `watcher/states/`, `watcher/engine/match_state.py`, `watcher/engine/task_registry.py`) and inverted ownership (`VisualSensorPipeline(manager)`) by organizing `watcher/` into 7 external contract entrypoints (`__init__`, `__main__`, `main`, `config`, `enums`, `_enums_gen`, `database`) + 7 strictly acyclic (DAG) subpackages: `cv/` (stateless CV/geometry primitives), `sensors/` (Layer 1 pure perception owning `DirtyGate`, `BoardGuard`, `CardBackStore`, unified `SensorBase` sensors, and `VisualSensorPipeline(ctx)`), `logic/` (Layer 2 zero-`cv2` `state_machine.py`, `card_flow.py`, `stream_filter.py`, `observation.py`, `tape.py`), `engine/` (runtime host: `frame_manager.py`, `context.py`, `clock.py`, `mailbox.py`, `pacer.py`, `threading_utils.py`), plus `capture/`, `db/`, and `protocol/`.
  - Migrate Stage 1A (`pipeline/backend.py`) and all Python unit tests onto the single real production `sensors/ + logic/ + FrameManager` path with zero dropped coverage.
  - Deliver 8 zero-accuracy-loss pure-Python CV optimizations (without C++/GPU extensions): batched L1 + vectorized K-candidate L2 + `char_ingame` Top-2 cutoff + `confirm()` L2 reuse + cross-task `action` L1 batching; active-only incremental 1D `DirtyGate`; pre-cached + steady-skip `MatchTurn`; optimized `DeckFlowSensor` resize-then-gray; lazy-chroma single-Otsu `GameOver`; `Round` dark-ROI shortcut + 5 Hz in-match `GameStart`; ordered early-exit `DepartureProbeSensor` + cached glide thumbs; `MatchReplayControlBar` `gray * gray` hoist.

### Explicitly Out of Scope
- Deck Top card tracking and Damage Calculation (deferred by user).
- Opponent hand/discard/tuning tracking beyond preserving existing `OpPlayed` and `OpCreateDeck` accuracy.
- Protocol breaking changes (`EGameEvent` enum names/values and `ERegionType` enum values remain unchanged for full OB and config compatibility).
- Native C++ launcher (`src/LumiTracker.Launcher/`) changes.
