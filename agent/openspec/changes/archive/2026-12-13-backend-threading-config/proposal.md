# Proposal: Backend Threading Model, Async Message Mailer, Typed Event API, and Internal Config Separation (M5)

Status: Implemented (`6d96358`, merged into `develop`). The temporary 1-slot borrowed-frame scheduling follow-ups recorded below were subsequently superseded by **Milestone A ([`backend-triple-buffer`](../backend-triple-buffer/proposal.md), `d34c283`)** (3-slot SwapChain, unified `CaptureBase`, zero-copy `BitBlt`, producer pacing, event-driven `CompleteAndPop`, idle `LogFps("0.0")`) and **Milestone B ([`backend-message-streamline`](../backend-message-streamline/proposal.md), `dd00524`)** (4-thread `capture`/`logic`/`message-in`/`message-out` model).

## Why

Milestones 1 through 4 (`agent/openspec/changes/code-structure-refactor/`) established clean project boundaries, a read-only runtime database, a frozen v1 IPC contract, and a decoupled Python runtime (`RuntimeContext`, `TaskRegistry`, `SessionController`). During maintainer architectural review of M1-M4, four remaining structural couplings in the Python backend and configuration layout were identified:

1. **Internal backend parameters still leak into `assets/config.json`:** `assets/config.json` ships 11 Python runtime-internal computer-vision/database parameters (`frame_limit`, `feature_crop_box0/1/2`, `feature_image_size`, `database_dir`, `db_filename`, `hash_size`, `threshold`, `strict_threshold`, `ann_metric`) and 2 offline database-build parameters (`assets_dir`, `ann_n_trees`) alongside user-facing frontend settings. Only a single setting (`LOG_INTERVAL`) is shared between the C# frontend and the Python backend at runtime.
2. **Capture and recognition still share one call stack and lack a unified self-owned main loop:** Both `BitBlt` and `WindowsCapture` invoke `SessionController.OnFrameArrived` synchronously from the capture thread/callback, and `WindowsCapture.on_frame_arrived` executes OpenCV/Annoy recognition and `WaitForFrameRateLimit` sleep directly inside the Rust `windows-capture` WGC callback thread. Decoupling a unified capture producer from a self-owned `Main` loop enables independent pacing, non-blocking capture, cleaner extensibility for future capture modes, and true concurrency with native C/C++/Rust calls that release the Python GIL.
3. **Outbound Python -> C# IPC writes synchronously on caller threads:** `ProtocolWriter.Write` currently serializes JSON and calls `stderr.write` + `stderr.flush` synchronously under a lock inside `Main` and `CommandServer` threads. If the parent pipe stalls momentarily or diagnostic logs burst, recognition stalls directly.
4. **Gameplay events are still piggybacked onto `ctx.LogInfo(type=...)`:** Tasks and `FrameManager` emit structured gameplay events and FPS telemetry through logging calls (`ctx.LogInfo(type=EGameEvent.X.name, ...)`), relying on `ProtocolWriter.Receive` to sniff `payload.get("type")` against `EGameEvent.__members__` to distinguish real game events from diagnostics.

## What Changes

This change (`backend-threading-config`, Milestone 5, stacked on `refactor/m4-features-tools`) introduces four cleanly bounded architectural upgrades while keeping all recognition algorithms, v1 NDJSON wire schemas, and upgrade packages 100% compatible:

1. **Clean 3-Spot Config Separation:**
   - `assets/config.json` becomes strictly **Frontend/App defaults** (19 keys; removes the 13 Python-only and offline-only keys).
   - `InitConfig` (`init-<session>.json`) adds an optional backward-compatible `log_interval` finite positive float forwarded by C# (`Configuration.Get<float>("LOG_INTERVAL")`) so runtime Python never reads `assets/config.json`.
   - `src/LumiTracker.Watcher/watcher/config.py` becomes the single source of truth for Python runtime-internal defaults (`INTERNAL_DEFAULTS`, including `frame_limit = 50`, CV crop boxes, thresholds, and database parameters), still overridable via `user_config_path` for local developer debugging and injectable in tests while ignored by Stage 1A offline verification.
   - `agent/scripts/build_database.py` owns offline-only build parameters (`DEFAULT_ANN_N_TREES = 20`, CLI `--cards-dir` / `--assets-dir` defaults).
   - `ProcessWatcher.cs` resolves one validated `LOG_INTERVAL` (`0.1..3600`, default `10`) per session, resets FPS accumulators on session start, passes that exact snapshot to `PythonBackend`, and aggregates host FPS by sample count (`_fps_sum / _fps_count`) so non-default intervals and disposable telemetry drops do not bias reported FPS.
2. **Unified Capture Thread + Atomic `FrameMailbox` + Self-Owned `MainLoop` (`threading`):**
   - Introduce `FrameMailbox` (`watcher/capture/mailbox.py`) storing an atomic `FramePacket(frame, width, height, generation)` and one atomic `SessionController.OnPacketArrived(packet)` admission boundary so geometry, step-generation checks, and pixels always match (eliminating frame/resize and pre-step TOCTOU races), plus an interruptible `FramePacer` (`winmm.timeBeginPeriod(1)` with balanced per-owner leases).
   - Run live capture sources (`BitBlt`, `WindowsCapture`, and future live `IFrameSource`) on a dedicated `backend-capture` producer pipeline feeding `FrameMailbox`, while a permit-aware, self-owned `MainLoop` pops fresh frames and paces consumption at `frame_limit`.
   - In `WindowsCapture`, deduplicate the pinned `windows-capture 1.2.0` padded-row double callback (`frame is self._last_wgc_frame`), take an owned buffer copy inside `on_frame_arrived`, capture callback errors, and return immediately (zero recognition work, zero sleep inside the WGC callback).
   - **Real processed capture-frame FPS invariant:** `MainLoop` suspends recognition at ~0% CPU when paused or idle and emits zero `LogFps` ticks during silence (no synthetic zero-FPS timer and no fake loop ticks); WGC processes unique presentation frames (e.g., 24 FPS game -> ~24 FPS reported, capped at `frame_limit`), and `BitBlt` polls non-minimized frames up to `frame_limit` (emitting nothing while minimized).
   - Preserve deterministic, zero-drop synchronous replay/step behavior for `SyntheticFrameSource` and Stage 1A offline video evaluation.
3. **Dedicated Async Outbound Message Mailer Thread (`ProtocolWriter`):**
   - Add an asynchronous outbound writer thread (`backend-event-writer`, `daemon=True`) backed by a bounded 2-lane queue:
     - **Lane 1 (Reliable, FIFO, priority):** `event`, `ack`, `lifecycle` (pre-validated before enqueue, bounded admission timeout + reserved non-blocking shutdown control headroom so `stop` never deadlocks on a stalled pipe, explicit failure propagation on stream/pipe errors, and reliable writes in non-open states always raise `ProtocolError`).
     - **Lane 2 (Disposable, `DropOldest`):** `telemetry`, `diagnostic` (never blocks producers; increments `dropped_telemetry` / `dropped_diagnostics` counters surfaced via `status` acks after a brief non-locked `Flush(timeout=0.1)`).
   - Assign strictly monotonic `seq` (`1, 2, 3, ...`) **only inside `backend-event-writer` at wire-write time (after Lane 2 eviction)** so dropping stale telemetry or diagnostics never causes false `SEQ_GAP` faults on C#.
   - Keep `async_writer=False` available for synchronous unit tests while running `async_writer=True` in `WindowWatcher`; use one shared Python shutdown deadline (`1.2s`) inside C# `PythonBackend.StopAsync()` (`2.0s`), drain buffered stderr/channels before `Kill()` on graceful exit, and invalidate host tracking (`TrackingIncomplete`) on post-ready fatal `lifecycle:error`.
4. **Typed Internal Event & Telemetry API (`RuntimeContext`):**
   - Add `ctx.EmitEvent(event_type, **payload)` and `ctx.EmitTelemetry(telemetry_type, **payload)` on `RuntimeContext` (rejecting invalid enums and caller-supplied `type` keys), wired directly to `ProtocolWriter.EmitEvent` / `EmitTelemetry` / `EmitDiagnostic` while remaining backward-compatible with callable sinks used by Stage 1A and unit tests.
   - Reserve `ctx.LogDebug` / `LogInfo` / `LogWarning` / `LogError` strictly for diagnostics, and separate `RegionTable`'s event vs diagnostic sinks (migrating both `frame_manager.py` and `tasks/characters.py`).
   - Migrate all 13 event/telemetry call sites while preserving **full JSON-object equivalence** (including all existing auxiliary fields such as `info`, `name`, and `names`).

## Explicit Non-Goals & Next-Stage Roadmap Items

The following items are **explicitly out of scope** for M5 and are documented in `design.md` as next-stage roadmap items:

- **No recognition/CV algorithm changes:** Thresholds, pHash/Annoy descriptors, state transitions, default regions, and the deferred Stage 2 WeMeet `OnResize` defect remain frozen (verified against the 171-case Stage 1A baseline).
- **No wire protocol v2 breaking changes:** Emitted NDJSON envelopes, `GameEventMessage` shapes (including stringified `fps` on `LogFps`), OB framing, `LumiTracker.ini`, `VersionSelector.exe`, and user data formats remain 100% v1 compatible (with `init.json` `log_interval` as a strictly optional additive v1 field).
- **No `Package-Python` or `Package-Assets` churn:** Python runtime stays Python 3.9 with zero new pip dependencies; `assets/images` is untouched, so upgrading `v1.3.14` clients still download only `Package-Patch`.
- **No C# recognition backend port yet:** The native C# backend (`CSharpBackend : IRecognitionBackend`, WinRT WGC, `OpenCvSharp4`, and exact 100-bit SIMD `PopCount` Hamming search retiring Annoy) remains a concise directional roadmap item in `design.md` §5 and `Backend.cs` until a dedicated future OpenSpec change is opened.

## Delivery & Execution Model

- **Branch & Worktree:** `refactor/m5-backend-threading-config`, stacked cleanly on `refactor/m4-features-tools`, developed in a sibling worktree initialized via `cicd/worktree_init.ps1`. `develop` and `refactor/m1..m4` remain untouched.
- **Operating Roles:** Lead Architect / Integrator / Final Gatekeeper with bounded delegated implementation and independent read-only reviews inside the M5 worktree.
- **Checkpoint Discipline:** This OpenSpec is reviewed and approved by the maintainer before any M5 source code is modified.
