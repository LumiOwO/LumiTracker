# Backend optimization roadmap

Status: Completed through v2.5 (`1.4.0-beta1` prep), including `updater-closure` (`994491a`), `backend-cv-optimization`, `logic-pipeline-v2` Phases 1–10, and the three-tier test/verification pyramid. All 15 completed/historical change proposals are archived under `changes/archive/`. See [completed and deferred work](#active--deferred-engineering-tracks) for the current architecture. Earlier stages and measurements below describe their original baselines.

Status: Stage 1A test pipeline/corpus/viewer, M1-M4 `code-structure-refactor` (including Stage 2a transport and decoupling), M5 `backend-threading-config`, M6 `m6-ergonomics-polish`, Milestone A `backend-triple-buffer` (`d34c283`), Milestone B `backend-message-streamline` (`dd00524`), the `CaptureBase` & single-lock steady-state cleanup (`4743926`), `backend-runtime-unification` (`8a5ed21`), the WGC native wheel rewrite + direct 3-slot D3D11 staging + main-thread `logic` binding (`b4edf81`), `package-size-optimization` (`6f1ec8a`), `card-update-pipeline-studio` (`265e720`), and `stage3-sync-release-hardening` (`8bb2d06`, covering packaging protocol invariants, staged smoke probes, Updater slow-network/forward-layout hardening, and isolated real-package regression) are implemented and verified on frozen recognition logic.

## Goal

Improve recognition of brief card appearances and visually similar cards while preserving low runtime cost, reliable background rejection, and reference-based card updates without model training.

## Stages and acceptance

The team verified transport and infrastructure parity on frozen recognition logic before changing recognition behavior.

| Order | Change | Goal | Exit evidence |
| --- | --- | --- | --- |
| 1A | [Core backend test pipeline](changes/archive/2026-12-13-backend-test-pipeline/proposal.md) | Make existing behavior reproducible and improvements measurable on local inputs | Four core case kinds (`database_audit`, `card_crop`, `frame_observation`, local `video`), grouped private packs, cached in-process execution with optional persistent workers, deterministic replay, explicit review status, two-tier CI and unchanged recognition logic |
| 2a | [Messaging, lifecycle & frontend control](changes/archive/2026-12-13-backend-message-control/proposal.md) | Establish reliable Python/C#/WPF/OB transport, unified session control, and isolated consumer tests on frozen recognition logic | Measured full-path latency, readiness/framing/UTF-8 fixes, bounded queues, `Configuration.cs` test-root isolation, fixed C# UI/OB defects, compatible consumers, and verified behavioral parity |
| 2 | Backend correctness fixes | Remove reproduced Python state/filter/event defects before broader algorithm changes | Focused regression checks (including `CardBack` skip in `StartingHand`, `OpCharacters` completion-order drop, sticky `is_strict`, WeMeet `OnResize`, and `CardFlow` weak votes) and preserved reviewed behavior; separate small changes |
| 3 | Localization | Reduce crop and pixel-shift errors | Better alignment and downstream recognition across held-out layouts within the runtime budget (preserving C# `RegionUtils` compatibility) |
| 4 | Recognition | Distinguish similar cards without accepting backgrounds | Better identity/event results (validated on current-version Transfiguration & circular talent captures), maintained short-burst recall, and acceptable latency |
| 5 | Event aggregation and update maintenance | Handle brief evidence and future card additions reliably | Time/quality-aware aggregation, turn-transition buffering, VS-window decoupling, sequence/duplicate/peak-load checks, and automated update regression reports |
| 1B *(optional)* | Cached URL video preparation | Acquire remote URL video intervals through a validated cache when local recordings are insufficient | Cache-first offline replay, source/clip timestamp validation, and mocked acquisition checks |

Runtime cost and negative/background cases are acceptance dimensions at every stage. Heavy local features, learned models, a wholesale Python `asyncio` rewrite, and an MCP wrapper are optional later research, not dependencies of this roadmap.

## Why this stage order

- **Stage 1A first:** Eight curated raw recordings and 161 curated images have moved from `temp/` into flat ignored `cards/testcases/media/`, registered by 171 cases in four grouped manifests. Deferring remote URL downloading (`yt-dlp`/`ffmpeg` cache) to optional Stage 1B and removing a throwaway Stage 1 worker-control protocol unlocks Stage 2a and Stage 2 much sooner.
- **Stage 2a right after Stage 1A (on frozen recognition logic):** Hardening IPC, lifecycle, and C#/OB consumers while recognition behavior is unchanged provides clean parity attribution and yields a single unified control protocol instead of maintaining two separate protocols across Stage 1 and Stage 2a.
- **Stages 3-5 remain decoupled from optional Stage 2a extensions:** Localization and recognition experiments run through Stage 1A's offline replay pipeline and never wait for optional MCP or `asyncio` work.

## Scope boundary: release and CI/CD automation

Agent-controlled build, card-update, packaging, and publish CI/CD workflows (see [release.md](../release.md)) are a **separate track** outside this backend optimization roadmap. Keeping release automation independent prevents version-update releases from blocking recognition work and vice versa.

The single integration point between the two tracks is Stage 1A's CLI (`run_pipeline.py`): future release/update automation can consume structured JSON and documented exit codes. Tier 1 uses `run --suite fast` (audit, dynamic source-art checks and curated frames/crops, zero videos; under-five-second target). Tier 2 uses `run --suite videos` or `run --suite all`, plus `--benchmark [--repeat N]`, wherever private media is available. Unreviewed cases remain `OBSERVED` (exit 3), so corpus execution is not yet a blanket correctness gate. These are integration contracts, not an installed hosted CI workflow.

## Replay versus live integration

Stage 1A has one `video` case kind for finite local recorded media. Full recordings and selected intervals are configurations of that type, with independent initialization, processing/warm-up range, and evaluation coverage. A natural full-recording configuration starts from `GameNotStarted` and exercises state transitions through the supplied recording. Neither configuration attaches to a live game window or includes capture, production IPC, or the C# UI. Processing a whole file does not imply fully reviewed coverage, and a recording ending early does not imply a `GameOver` event.

Stage 2a owns production messaging, unified session control (`start/pause/step/resume/status/stop`), frontend/OB synchronization, and isolated consumer integration tests of the actual C# app. Live-window checks use the real capture path and complement deterministic replays; a full autonomous game-playing agent is not a committed deliverable.

## Progressive detail and change structure

- This document records direction, stage order, dependencies, and shared constraints; it is not one large implementation change.
- Each stage uses independently reviewable OpenSpec changes with its own scope, tasks, and acceptance evidence. Split a stage further when its parts can be validated and delivered independently.
- **Current detail status:** All completed infrastructure, capture/messaging, packaging, Card Studio, Updater closure, CV optimization, and logic-pipeline v2 tracks (`backend-test-pipeline`, `backend-message-control`, `code-structure-refactor`, `backend-threading-config`, `m6-ergonomics-polish`, `backend-triple-buffer`, `backend-message-streamline`, `backend-runtime-unification`, WGC `b4edf81`, `package-size-optimization`, `card-update-pipeline-studio`, `stage3-sync-release-hardening`, `studio-app-only-release`, `updater-closure`, `backend-cv-optimization`, and `logic-pipeline-v2`) are merged on `develop` and archived under `changes/archive/`. See [Active & Deferred Engineering Tracks](#active--deferred-engineering-tracks) below for current status and deferred items.
- Use proposed capability deltas under each change. Sync them into the main specifications under `agent/openspec/specs/` only after implementation and acceptance.
- Update this roadmap only at milestone/gate transitions or scope changes, not on routine code commits.

## Review gates

1. Agree on scope and acceptance criteria before implementation.
2. Establish the baseline and review the evidence used to judge the change.
3. Implement only the approved scope and compare against that baseline.
4. Accept, revise, or stop the change before proceeding to dependent work.

Stage 1A establishes test infrastructure; it does not require the current algorithm to become correct on every fixture. Known failures must remain visible, with their observed baseline separated from the reviewed expected behavior.

## Constraints

- Preserve recognition logic, thresholds, default regions, database contents, event contracts and legacy debugging scripts during Stage 1A. Small inner Python testability seams are allowed: `watcher/engine/clock.py`, `SetLogListener`, `ApplyOverride`/`ResetOverrides`, `FrameManager(db=None)` and guarded database debug output/optional fixtures. These seams also support the implemented Stage 2a messaging tests.
- Track pipeline code, executable contract validation, templates, and examples under `src/LumiTracker.Watcher/watcher/test/` in the LumiTracker repository. Keep real cases/configuration out of that repository. Prefer `cards/testcases/` for private packs: version portable text metadata in the independent `cards` repository, ignore new test media and machine-local overrides via the single root `cards/.gitignore`, and keep generated runs under `agent/temp/`. No fixed case filenames or machine paths in the runner.
- Keep case management independent from code changes. Adding or removing private cases must not require editing Python.
- Script all deterministic pipeline rules. Agent judgement is not a runtime dependency or an acceptance oracle.
- Keep only Markdown specs, designs, and documentation in Git under `agent/openspec/`; keep generated HTML reports, run results, and temporary scratch files under `agent/temp/`.

## Evidence informing Stage 1A and later stages

Local exploration demonstrated video-to-Python-event replay without editing production code. Historical VS geometry comes from commit `732d250`; the final corpus uses pre-5.2 geometry for seven recordings and current geometry for `!test3.mp4`. Therefore, layout is fixture metadata, not a global rollback. Repeated replay produced identical event timestamps and state transitions. These findings establish feasibility, not approved event ground truth.

The original audit identified early Round 1 skipping `CardBack` capture during starting-hand detection, unfiltered tracked cards in OB, blocking dialogs on the stderr reader thread, `InitialDeck` send-order races, and static user-data paths. M1-M4 addressed the C#/OB transport, tracking, and configuration issues. Stage 2 addressed Python recognition defects. The original 2024 recordings lacked Transfiguration examples.

The exploratory scripts and reports under `agent/temp/` are not permanent dependencies of the runner. Stage 1A must remain usable when those files are removed.


## Stage 1A implementation baseline

Execution is in-process by default, reusing a cached `Database` with fresh case state;
`--jobs N` adds a persistent process pool. Packs (`schema_version: 1`) use grouped `cases/*.json` with
optional defaults, inline `expect`/`perf_budget`, shift-proof enum-name identities (`EActionCard`,
`ECharacterCard`, semantic `control_groups` names), optional reviewed `expected/*.json` video timelines, CLI
`apply-review`, and honest `xfail`/`XPASS` handling. Canonical card IDs remain append-only without
content-digest bindings. Dynamic `source_art_check` scans relevant source assets in memory:
the local audit matched 737/737 source assets, and the 162-case fast suite (149 PASS, 8 XFAIL,
5 OBSERVED) runs in seconds.

Benchmarking detaches the observer and reports mean/p50/p95/p99/max, maximum estimated FPS,
16.67/20/33.33/50 ms over-budget percentages and per-state backend latency. `perf-compare --base DIR
--target DIR` compares saved runs. Measurements exclude capture, IPC and UI latency.

The single-file offline viewer embeds catalogs and deduplicated search regions. It provides
a 100vh three-pane workbench, sample-and-hold video overlays, unified clickable highlight
controls (Target Regions OFF by default) and per-box inspector, synced state/event timeline and
latency sparkline, filterable chronological feed, multi-event HUD, C#-aligned 30/20 FPS
performance dashboard, and offline Review/Export drafting. Media remains local and ignored;
only clean text manifests are tracked in the private corpus.

## Completed in M2: database runtime / offline-update decoupling

M2 separated read-only runtime loading in `watcher/db/runtime.py` from offline generation. The builder later moved to `cicd/card_studio/build_database.py`, with `python -m watcher.database` retained as a forwarding command. By v2.5 the legacy `.ann` files were retired in favor of `db.json` and `templates.npz` (`DESCRIPTOR_VERSION = 3`).

## Completed in Milestones A & B: capture and messaging

Milestone A (`backend-triple-buffer`, commit `d34c283`) introduced the `FrameMailbox`
3-slot SwapChain: BitBlt `CreateDIBSection` zero-copy slots, WGC hot-slot `np.copyto`,
producer pacing, and event-driven logic with configurable `fps_interval` idle
`LogFps("0.0")`. Milestone B (`backend-message-streamline`, commit `dd00524`) completes
the four Python threads (`capture`, `logic`, `message-in`, `message-out`) with matching
Windows `SetThreadDescription` names, plus WGC's native Rust callback thread. Commit
`4743926` unified `CaptureBase` (`AllocateSlot`/`ReleaseSlot`/`BindPipeline`/
`PaceFrame`/`Close`), made steady-state `AcquireWriteSlot` lock-free, fused consumer
`CompleteAndPop` into one mailbox lock per frame, and folded steady-state FPS/stall
bookkeeping into `SessionController`'s existing exit lock (`on_completed`).

The subsequent `backend-runtime-unification` pass (`8a5ed21`) unified all background OS thread creation
under `BackendThreadSlot` + `BackendThreadHost` (`threading_utils.py`, sole production
`threading.Thread` call site, pre-creating `message-out`/`message-in`/`capture` slots and
running `logic` via `RunInline`), consolidated `window_watcher.py`/`runtime.py`/`main_loop.py`
into `watcher/main.py` + `watcher/__main__.py`, introduced compiled C#
`BackendEntrypoint.PythonModule = "watcher.main"` and Scheme A forward-compatible
`ReleaseInstaller` validation (zero hardcoded business filenames + optional root-file updates),
moved cross-frame pacing into stateful `IPacer` (`FramePacer` + `NoOpPacer`, keeping pure
stdlib `clock.py` separate and resolving the WGC `between_callbacks` 36 FPS regression back
to ~50 FPS), split `CaptureBase` into `PullCaptureBase` and `PushCaptureBase`, added
`lossless` commit/resize backpressure plus `Finish()` EOF drain to `FrameMailbox` paired with
`VirtualClock`, unified `SyntheticFrameSource` onto the full 4-thread framework (removing the
legacy bypass), and added black-box `VideoFileCapture` (rational pull grid + exact EOF
discovery) configured purely via additive `init.json` fields with zero extra CLI arguments.

## Completed: WGC Native Rewrite, Direct Staging Slots & Main-Thread Binding (`b4edf81`)

Commit `b4edf81` (paired with rebuilt release `windows-capture 1.2.0` abi3 wheel from custom fork commit `ffd93a4`) eliminated the remaining native WGC bottlenecks and unified main-thread naming:

- **Rebuilt Release `windows-capture 1.2.0` abi3 Wheel (`410 KB -> 221 KB`, `.pyd` `1.17 MB -> 530 KB`):**
  - Compiled in Rust `--release` profile (replacing the legacy debug-profile wheel).
  - Releases the Python GIL via `py.allow_threads` around blocking `start()`/`start_free_threaded()` and all D3D11 staging allocate/copy/close/release calls.
  - Adds persistent owner-thread-guarded `StagingSlot` (`direct_slot=True`) with `CopySubresourceRegion` cropped GPU-to-staging readback (0 per-frame `CreateTexture2D`/`Release`, 0 CPU `memcpy`/`np.copyto`).
  - Upgrades `Direct3D11CaptureFramePool` from 1 to **2 buffers** and exposes `NativeFrame.close()` so `WindowsCapture` returns the WGC pool buffer before `Pace()` sleeps.
  - Adds `CaptureStopHandle` for idempotent single-`WM_QUIT` external `stop()` (including 0-FPS idle capture), concurrent `start()` rejection (`AlreadyRunning`), reliable `ShutdownQueueAsync` drain, `!Send + !Sync` `FrameBuffer` markers, and 0 Clippy warnings under `-D warnings`.
- **LumiTracker `WindowsCapture` & `BackendThreadHost` (`b4edf81`):**
  - Switches `WindowsCapture` to `direct_slot=True` 3-slot persistent staging with cached read-only `ndarray` views (achieving parity with `BitBlt`: 0 steady-state buffer allocations, 0 `np.copyto`, 1 mailbox lock per capture), early `frame.close()` before `Pace()` and rejected crops, `external_stop_supported = True`, and removal of the unreachable legacy `Frame.crop()` fallback.
  - Adds `BackendThreadHost.MAIN_ROLE = "logic"`, `BindMainThread()`, and re-entrant `ScopedThreadName` deduplication so `BackendRuntime.Run()` binds the entry thread once for its entire lifetime.
- **Resolved PotPlayer 2K Investigation & Release x64 `v1.3.14` vs `b4edf81` Measured Benchmarks** (2560x1440 Windows host, `!test0.mp4` 1080p 60 FPS, Release x64 builds with `DEBUG=true`):
  - **Offline `!test0.mp4` (4,753 frames):** single-threaded CV parity `116.04 -> 116.60 FPS` (21/21 identical events); 4-thread `VideoFileCapture(fast_forward)` reaches **`154.92 FPS` (+33.5%)** with 21/21 identical events.
  - **Live `BitBlt` (PotPlayer Built-in D3D11 renderer, `!test0.mp4`):**
    - 50 FPS cap (`2560x1440`): capture+copy p50 `7.91 -> 2.94 ms` (**2.69x faster**), `tracemalloc` heap peak `28.13 -> 0.42 MB` (**-98.5%**), full-frame memory bandwidth halved (`1,475 -> 737 MB/s`), max GIL gap `5.68 -> 0.48 ms`.
    - Unpaced ceiling: 756p `283.6 -> 1,119.6 FPS` (**3.95x**, 0 drops); 2K `109.9 -> 365.1 FPS` (**3.32x**, 0 drops).
  - **Live `WindowsCapture` (`2560x1440`, 14.75 MB/frame):**
    - 50 FPS cap: `b4edf81` holds `50.00 FPS` (`p50 19.93 ms`, `p95 20.83 ms`, `max 21.25 ms`, `std 0.48 ms`, 0 drops; `v1.3.14` desktop-monitor capture had `p50 20.62 ms` / `p95 23.01 ms`, with idle-desktop pauses skewing mean FPS); active max GIL stall **`145.7 -> 0.51 ms`** (**285x shorter**, GIL share `75.2% -> 97.7%`).
    - Unpaced 2K GPU readback: `b4edf81` `copy_to_slot` p50 **`1.43 ms`** / p95 **`1.62 ms`** (frame interval `p50 5.29 ms` vs `v1.3.14` `p50 7.01 ms`; 0 per-frame `CreateTexture2D`/`Release`, 0 CPU `np.copyto`), active max GIL stall **`301.4 -> 0.56 ms`** (**538x shorter**, GIL share `62.1% -> 100.0%`).
    - Idle/low-FPS WGC: GIL share `18.7% -> 96.8%`, max GIL stall `831.2 -> 0.12 ms` (**6,926x shorter**), external stop unsupported (hang) -> **`16.7~19.4 ms`** clean exit.
    - WDDM GPU memory trade-off (2K): Dedicated VRAM `38.1 -> 53.2~68.2 MB` (+1x 14.75 MB 2-buffer pool), Shared GPU memory `14.9 -> 43.1 MB` (+2x 14.75 MB persistent staging slots), total GPU committed `38.8 -> 82.0 MB` (+43.2 MB, ~0.7% of 6 GB VRAM).
  - **PotPlayer 2K 30 FPS root cause:** confirmed dual cause — pre-fix 1-buffer wheel stalling across `Pace()` plus PotPlayer's external `madVR` renderer override running heavy 2K upscaling shaders; switching PotPlayer to Built-in Direct3D 11 Video Renderer + D3D11 DXVA restores smooth 60 FPS playback.

Form I keeps stderr NDJSON outbound and inline loopback TCP commands inbound.
Strict UUID validation and first-accept listener closure protect the active session;
unexpected disconnect requests cooperative stop, while zero-client Headless use
remains supported. The v1 status field `command_queue_depth` remains zero. Recognition,
Stage 1A replay, C# transport, and the external-termination escape for hung recognition
remain unchanged. Human review and maintainer acceptance remain separate gates.

## Active & Deferred Engineering Tracks

1. **`backend-cv-optimization` and `logic-pipeline-v2` (v2.0–v2.5, Phases 1–10) — COMPLETED**
   - A three-stage Lab card descriptor replaced ORB/PHash/Annoy. The v3 template database includes offline control templates built from one font and 100% scale SVGs.
   - Detection supplies observations to pixel-free logic. Seven subpackages form an acyclic dependency graph (`cv/`, `db/`, `sensors/`, `logic/`, `engine/`, `capture/`, `protocol/`). The slot-based `GameStateMachine` coordinates `trackers/` and `substates/`.
   - Capture defaults to 60 FPS. Capture and logic each report 1% Low FPS. After peak shedding and Layer 2 frame budgeting, [all five core videos](changes/archive/2026-12-13-logic-pipeline-v2/verification-v25.md) recorded both 1% Low and maximum frame times below `min(v1.3.14, 16.67 ms)` for the corresponding metric.
   - Tracking covers `MyHand`, `MyDiscard`, `MyTuned`, `OpCreateDeck`, and observer tuning. Repository cleanup standardized C# style and CRLF via `.clang-format`, `.editorconfig`, and `.gitattributes`, and promoted the 4 elemental `Purr-loined Treasure Flask` token variants (`558` actions / `69` tokens).
   - Maintain the 191-case pack (`162` fast cases, `18` standard videos, `11` multires 2K/4K cases) backed by the three-tier verification pyramid (L1 zero-`cv2` tape replay, L2 parallel `multires`, L3 full video recording). Repeat benchmarks on an idle host for calibration.
2. **`updater-closure` (`994491a`) — COMPLETED**
   - **Completed & verified in `8bb2d06`:** producer-side protocol invariants and dynamic staged smoke probes in `cicd/packaging/package.py`; `UpdateService._client.Timeout = Timeout.InfiniteTimeSpan` + 30 s per-read stall failover; forward-compatible `ReleaseInstaller.ValidateLayout` / `ValidateInstalledLayout` (top-level `*.exe` check without hardcoded `LumiTrackerOB.exe` / `Utils.bat` / `python/`); xUnit transport & lifecycle tests; and isolated real-package regression (`.7z`, Inno `Setup.exe`, `v1.3.14 -> new version`, `Patch1 -> Patch2`, `.update.lock` contention, mirror failover, checksum rejection, and rollback via real `VersionSelector.exe`).
   - Upgrades support optional `Package-Python` and `Assets`, atomic rollback, and protection against concurrent INI changes. Packaging probes a staged Python runtime through `FrameManager` construction and rejects font files and legacy ANN indexes.
   - `Directory.Build.props` is bumped to `1.4.0-beta1` (`VersionNumber=1.4.0`, `BetaNumber=1`) to provide a distinct `InfoName` for clean upgrade from `1.3.x`.
3. **Optional native C# hosting — On hold**
   - Annoy has already been retired. `CSharpEmbedded` and `CSharpDetached` remain reserved for future hosting. Replacing the Python runtime would require fresh parity checks.
4. **Wire Protocol v2 Schema Refinements (Deprioritized / Not Planned):**
   - Previously considered items (`LogFps` numeric float, dedicated typed `event_type` schema, retiring `PythonBackend`'s 15-line legacy `{"level","data"}` compatibility wrapper, and `dropped_frames` telemetry) offer negligible runtime or user value relative to cross-language churn. Keep the v1 wire contract frozen unless a future major IPC expansion or native C# hosting justifies breaking changes.
5. **Decoupled `PreviewCardSensor` for Long-Drag Elemental Tuning (Deferred to post-v1.4.0):**
   - **Motivation:** When a player grabs a hand card to drag, `PreviewCard` flashes for ~100 ms (`6-7` frames at 60 FPS) and disappears during the drag. If the player holds the dragged card for longer than `1.80 s` (e.g., ~6.3 s while hovering over the dice sidebar) before entering the tuning modal, `TuningDiceSensor.tuning_ring` (`maxlen=60` at 30 Hz, ~2.0 s) evicts the preview and `TuningTracker` conservatively emits `MyDiscard [-1] (tuned)` (unknown card). Clicking to think before dragging is already supported because `PreviewCard` stays visible until drag starts.
   - **Proposed architecture:** Split left-side `PreviewCard` monitoring out of `TuningDiceSensor` into a dedicated `PreviewCardSensor` registered in `VisualSensorPipeline`:
     - Gate `PreviewCard` via `DirtyGate` (8x8 packed sampling, `< 0.01 ms/frame` idle) at full capture rate (60 Hz instead of 30 Hz, doubling flash capture frames from `2-3` to `6-7`), and slim `TuningDiceSensor.tuning_ring` to right-side dice data only (net `-2.2` to `-2.5 MB` memory reduction).
     - Record a compact deduplicated preview pulse sequence (`maxlen=8-12` crops with lazy recognition on confirm, `< 3 ms`, zero idle `RecognizeCards` overhead; or real-time recognize on transitions only with static-frame continuation).
     - Query with a two-tier window on tuning confirm: keep the primary `1.80 s` window untouched, and only fall back to a bounded `1.80 s..8-10 s` window when primary misses (where `-1` would otherwise be emitted).
     - Guard against false attribution (e.g., inspecting another hand card or board support card then missing a brief flash) with four barriers: 60 Hz capture, non-action preview barrier (character/summon preview breaks lookback), cancelled-tuning invalidation (`valid_after` advance when tuning modal exits without dice change), plus existing play/tune/turn/phase invalidation.
   - **Deferred rationale:** Current behavior already detects long-drag tuning reliably and degrades safely to unknown card (`-1`) without corrupting deck counts; keep v1.4.0 (7.3) release scope clean and implement with a dedicated long-drag video regression case in the next release cycle.
