# Implementation Tasks: `backend-threading-config` (M5)

Branch: `refactor/m5-backend-threading-config` (stacked on `refactor/m4-features-tools`; merged into `develop`).
Status: M5 implemented; live-capture scheduling and inbound messaging were later upgraded by Milestones A (`d34c283`) and B (`dd00524`).
Operating Roles: Lead Architect / Integrator / Final Gatekeeper + delegated implementation and independent read-only adversarial review in the M5 worktree.

## 5.0 OpenSpec Review Checkpoint
- [x] Create sibling worktree `refactor-m5-backend-threading-config` off `refactor/m4-features-tools` and initialize shared junctions via `cicd/worktree_init.ps1`.
- [x] Author initial `.openspec.yaml`, `proposal.md`, `design.md`, `tasks.md`, and `specs/backend-threading-config/spec.md` under `agent/openspec/changes/backend-threading-config/`.
- [x] Run Round 1 deep read-only OpenSpec audit via independent reviewer and incorporate all 19 verified architectural refinements.
- [x] **CHECKPOINT:** Run Round 2 OpenSpec review (1 cold-start + 1 warm-start P0 audit via independent reviewer), apply the 7 finalized refinements/simplifications, and obtain maintainer sign-off before code edits.

## 5.1 3-Spot Config Separation, `init.json` `log_interval` & Host FPS Fix
- [x] Move Python runtime-internal defaults (`INTERNAL_DEFAULTS`: `frame_limit`, `feature_crop_box0/1/2`, `feature_image_size`, `database_dir`, `db_filename`, `hash_size`, `threshold`, `strict_threshold`, `ann_metric`, `LOG_INTERVAL`, plus dev defaults `DEBUG`, `DEBUG_SAVE`, `debug_dir`, `cards_dir`) into `src/LumiTracker.Watcher/watcher/config.py`, preserving exact IEEE 754 float values.
- [x] Update `LoadConfig(user_config_path=None, overrides=None, base_config_path=None)`, switch module-level `cfg = LoadConfig()`, remove `_public_config_path()`, validate effective numeric bounds (`0.1 <= LOG_INTERVAL <= 3600`, `1 <= frame_limit <= 1000`, catching `OverflowError`) after all overlays, and migrate positional `LoadConfig` test callers (`test_runtime.py`).
- [x] Move offline-only `DEFAULT_ANN_N_TREES = 20` and default `assets_dir` ownership into `agent/scripts/build_database.py`, switch `DatabaseBuilder` to `LoadConfig()`, and update `ann.build(self.ann_n_trees)`.
- [x] Remove the 13 Python-only and offline-only keys from `assets/config.json` (leaving the 19 frontend/app default keys).
- [x] Add optional `log_interval` (`float? LogInterval`) to C# `InitConfig` (`src/LumiTracker.Core/Protocol/ProtocolModels.cs`), forward validated `0.1..3600` `LOG_INTERVAL` from `ProcessWatcher` / `PythonBackend.Init`, and add validated `log_interval` (`Optional[float] = None`, finite `0.1..3600`, non-bool, catching `OverflowError`) in Python `InitConfig` (`watcher/protocol/schema.py`) + `WindowWatcher.Run`.
- [x] Update `src/LumiTracker.Watcher/ProcessWatcher.cs` to resolve one validated `LOG_INTERVAL` snapshot per session (removing `static readonly`), reset `_last_fps_time`/`_fps_sum`/`_fps_count` per session, and average `OnLogFPS` by sample count (`_fps_sum / _fps_count`).
- [x] Update `agent/README.md` (Fresh-Clone Setup / config ownership) and add a concise additive v1 note in `agent/openspec/changes/code-structure-refactor/protocol-contract.md` (without mutating frozen `protocol_vectors.json`).

## 5.2 Unified Capture Thread, Atomic `FrameMailbox`, Self-Owned `MainLoop`, and Shutdown Semantics
- [x] Create `src/LumiTracker.Watcher/watcher/capture/mailbox.py` implementing atomic `FramePacket(frame, width, height, generation)` and thread-safe 1-slot `FrameMailbox` (`PublishFrame`, `Pop(min_generation, stop_event, timeout)`, `Close`, `generation`, `dropped_frames`).
- [x] Add `FramePacer` (`winmm.timeBeginPeriod(1)` / balanced `timeEndPeriod(1)` with `stop_event`-interruptible `WaitRemaining`) in `watcher/capture/base.py` (preserving existing `CaptureBase` timer cleanup behavior).
- [x] Create `src/LumiTracker.Watcher/watcher/capture/pipeline.py` orchestrating `backend-capture` producer thread -> `FrameMailbox` -> permit-aware `MainLoop` calling `session.OnPacketArrived(packet)` and paced at `frame_limit`, using one shared shutdown deadline (`1.2s`), bounded producer join (never freeing live `BitBlt` GDI handles if join times out), and error propagation.
- [x] Update `watcher/capture/windows_capture.py`: deduplicate pinned 1.2.0 wheel padded-row double callbacks (`frame is self._last_wgc_frame`), take an owned copy (`np.array(..., copy=True)`), remove `WaitForFrameRateLimit` / timer lease from WGC callbacks, capture callback exceptions into `_callback_error`, and clean up capture control cleanly.
- [x] Update `watcher/capture/bit_blt.py` to pace GDI polling cleanly on `backend-capture` with a balanced `FramePacer` lease and `stop_event`, skipping minimized windows and releasing GDI handles only on the owning thread (or confirmed join).
- [x] Harden `SessionController` (`watcher/protocol/session.py`) as single terminal-state owner: atomic `OnPacketArrived(packet)` (rechecking state, `packet.generation > step_min_generation`, and `(packet.width, packet.height) != _applied_size` under `self.lock` with zero mutation on reject), advisory `WaitConsumePermit(stop_event)`, internal `_stopping` vs quiesced `stopped`, mutating-command rejection during `_stopping`, failure-safe `_EmitControl` using non-blocking control headroom, queued concurrent `stop` requests, stop-reason precedence (`frame_error > capture_error > writer_error > command > source_closed > closed`), exactly-once `ReportFatal`, and explicit replay-capability check (`Pause`/`Resume`/`Step`).
- [x] Wire `WindowWatcher.Run` (`watcher/window_watcher.py`) to run live capture sources via `CapturePipeline` while preserving synchronous zero-drop `SyntheticFrameSource` / `replay` execution, and prevent double `lifecycle:error` in `window_watcher.main()`.

## 5.3 Dedicated Async Outbound Message Mailer (`ProtocolWriter`) & C# Fault Handling
- [x] Extend `ProtocolWriter` (`watcher/protocol/transport.py`) with `async_writer: bool = False`, `daemon=True` `backend-event-writer`, bounded 2-lane queues (`max_reliable=512` + 16 non-blocking control-headroom slots; `max_disposable=256` `DropOldest`), `OPEN -> CLOSING -> CLOSED / FAILED` state machine, pre-enqueue validation for Lane 1, consistent `ProtocolError` on reliable writes in non-open states, bounded reliable admission timeout + cancellation wakeup, non-recursive stream/encoding error handling + `on_failure` callback, `Flush(timeout)`, and `Close(timeout)`.
- [x] Ensure `seq` (`1, 2, 3, ...`) and `last_event_seq` are assigned ONLY inside `backend-event-writer` at wire-write time (after Lane 2 eviction), use brief non-locked `writer.Flush(timeout=0.1)` in `Handle("status")` before snapshotting/caching counters, and suppress post-`stopped` Lane 2 records during `Close()`.
- [x] Wire `WindowWatcher.Run` and `window_watcher.main()` to run `ProtocolWriter(..., async_writer=True)`, detach `ResetLogListener()` before closing writer, respect self-created vs caller-injected writer ownership, drain terminal `lifecycle:stopped` / fatal `lifecycle:error` within the shared `1.2s` shutdown deadline, and exit non-zero (`1`) if `writer.Close()` returns `False`.
- [x] Update C# `SessionProtocolTracker.cs`, `PythonBackend.cs`, `GameEventHook.cs`, `ProcessWatcher.cs`, and `MainMatchService.cs`: bump `StopAsync()` graceful timeout to `2.0s`, await worker drain before `Kill()` on graceful exit, and invalidate host tracking (`TrackingIncomplete` + `Coordinator.MarkTrackingIncomplete()`) on post-ready fatal `lifecycle:error`.

## 5.4 Typed Internal Event & Telemetry API Migration
- [x] Add `EmitEvent(event_type, **payload)` and `EmitTelemetry(telemetry_type, **payload)` to `RuntimeContext` (`watcher/context.py`) validating `EGameEvent` and rejecting caller-supplied `"type"` keys, with backward-compatible callable/sink dispatch.
- [x] Add `EmitEvent`, `EmitTelemetry`, and `EmitDiagnostic` to `ProtocolWriter` (`watcher/protocol/transport.py`), isolating `ctx.Log*` strictly to `"diagnostic"` while keeping `Receive` for legacy/listener compatibility.
- [x] Separate `RegionTable` diagnostic vs event sinks (`watcher/regions.py`) and remove both explicit `sink=self.ctx.Emit` overrides in `watcher/engine/frame_manager.py:73` and `watcher/tasks/characters.py:99`.
- [x] Migrate all 13 event and telemetry call sites across `frame_manager.py`, `regions.py`, and `tasks/{card_flow,card_played,card_select,characters,game_over,game_start,round}.py`, preserving every auxiliary field (`info`, `name`, `names`, etc.) with full JSON-object equivalence.

## 5.5 Automated Tests, `verify.ps1` Registration & Adversarial Review
- [x] Add/update Python unit & integration tests (registering any new test file explicitly in `cicd/verify.ps1`):
  - **Config:** assert `assets/config.json` contains zero removed keys; fresh-process import with `assets/config.json` denied; `init.json` `log_interval` validation & precedence (including non-finite, bool, subnormal `5e-324`, overflow `10**400`, out-of-range, and user-overlay corruption); Stage 1A isolation; `build_database.py` without reading `assets/config.json`.
  - **Threading / Mailbox / Shutdown:** atomic `FramePacket` + `OnPacketArrived` (`A -> rejected B -> A` geometry regression, post-`Pop` `pause+step` barrier rejecting pre-step frame), `WindowsCapture` padded-row duplicate-frame dedupe + owned buffer copy safety + callback exception propagation, permit-aware pause (~0% `MainLoop` spin), honest FPS (WGC 24 FPS vs 60+ FPS capped at `frame_limit` vs silence on pause/minimized; `BitBlt` polling & minimized behavior), balanced `timeBeginPeriod(1)` / `timeEndPeriod(1)` counts, and shutdown race matrix (duplicate `stop`, mutating command during `_stopping`, frame error during `stop`, source closure, startup failure, writer failure with active step).
  - **Async `ProtocolWriter`:** run `SessionController` tests in both `async_writer=False` and `async_writer=True`; Lane 1 full + stalled/broken pipe liveness (no deadlock, explicit `FAILED` & wakeup, reliable writes in non-open states raise `ProtocolError`), Lane 2 `DropOldest` with contiguous `seq` (`1..N`, zero `SEQ_GAP`), cached-consistent `status` `last_event_seq` via non-locked `Flush(timeout=0.1)` (including duplicate `status` retries), post-`stopped` Lane 2 suppression, `Close() -> False` non-zero exit path, and a real subprocess integration test exercising `CapturePipeline` + async `ProtocolWriter` with a controlled fake live capture source.
  - **Typed Events:** invalid enum & conflicting `type=` rejection, diagnostic with `"type": "GameStart"` routed strictly to `"diagnostic"`, `UnsupportedRatio` via both `FrameManager.Resize()` and `characters.py`, and full unstripped JSON-object payload parity fixtures for all 13 call sites.
- [x] Add C# xUnit tests (`tests/LumiTracker.Tests`): `InitConfig.LogInterval` serialization/forwarding/omission/out-of-range/non-finite handling, `ProcessWatcher` shared per-session `LOG_INTERVAL` + accumulator reset + `OnLogFPS` sample-count averaging under non-default interval / dropped samples, `PythonBackend.StopAsync()` draining buffered terminal records before `Kill()`, and post-ready fatal `lifecycle:error` setting `TrackingIncomplete` end-to-end through `PythonBackend` / `ProcessWatcher` / `MainMatchService`.
- [x] Delegate independent read-only adversarial code review in the M5 worktree, resolve validated findings, and re-verify.

## 5.6 Final Verification Gate & Commit
- [x] Run MSBuild `Debug|x64` and `Release|x64` (0 errors, 0 warnings), `dotnet test` (all xUnit tests), `--smoke-resources` (Main + OB), and all Python + `cicd` test suites via `cicd/verify.ps1`.
- [x] Run `v1.3.14` Upgrade Artifact & Extract Gate (confirming `Package-Python` ID and `Package-Assets` ID remain unchanged and extracted Main/OB binaries pass `--smoke-resources`).
- [x] Run `cicd/verify.ps1 -Suite all -Benchmark -Repeat 3` and `cicd/compare_runs.py` against the pre-refactor Step 0 baseline (171/171 exact semantic parity verified; note: latency numbers recorded while `YuanShen.exe` was running at ~50% CPU and may be re-measured on an idle host).
- [x] Commit cleanly on `refactor/m5-backend-threading-config` (Windows & WSL `git status` clean, `develop` and `refactor/m1..m4` untouched).


## Live-capture follow-up (2026-11-29)

- [x] Preserve the borrowed-reference capture/mailbox/MainLoop pipeline and record observed 2K game and player behavior in the spec.
- [x] Allow explicit BitBlt for Video, default Video to WindowsCapture, and isolate its saved preference from game capture settings.
- [x] Keep capture changes separate from client changes, including hidden Video mode; retain log diagnostics without adding UI hint text.
- [ ] After the maintainer builds: verify Video default/override persistence, Video-to-game/cloud switching, one restart per change, effective-source logs and Capture Test output.
- [x] Resolved (2026-12-02, commit `b4edf81`): isolated the PotPlayer/WGC 2K slowdown to the legacy debug/1-buffer wheel plus PotPlayer's forced `madVR` renderer override (see spec).

## Final review corrections (2026-11-30)

- [x] Implement committed-version hotfix activation, legacy package-identity idempotence and predecessor regression coverage.
- [x] Separate orderly exit forwarding from client retirement; add bounded OB drain and Main composition/loopback regression sources.
- [x] Defer production startup diagnostics until ready; cover configuration/DPI warnings, fatal initialization and close/failure paths.
- [x] Record accepted real-Genshin/UI evidence and correct release documentation without changing capture topology or UI wording.
- [ ] Maintainer: compile Debug/Release and run focused regressions plus the complete gate with an explicit verified develop baseline.
- [ ] Revalidate final match persistence, final OB receipt, switching and capture lifecycle scenarios after these fixes.
- [ ] Complete isolated package/extraction/resource checks, actual installer compilation and previous-version/hotfix/rollback acceptance.

## MainLoop scheduling follow-up (2026-11-30)

- [x] Move normal-frame pacing and its timer lease into MainLoop; retain adapter no-frame backoff.
- [x] Block cleanly in `FrameMailbox.Pop()` when idle (no 100 ms polling, stale-frame recognition, or synthetic FPS ticks).
- [x] Preserve one borrowed frame, cancellation and independent command/message workers.
- [x] Run focused Python threading and protocol checks; review the full unstaged source diff.
- [ ] Maintainer: verify live frame age, useful FPS, pause/step/stop and resize/minimize behavior after rebuilding.
