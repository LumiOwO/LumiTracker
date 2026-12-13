# Proposal: M6 Ergonomics, Game-Engine Module Polish, Living Architecture Map, and CI/CD Shortcuts

Status: Implemented and merged into `develop`; `agent/architecture.html` and the backend capture/messaging layers were subsequently extended by Milestones A (`backend-triple-buffer`, `d34c283`) and B (`backend-message-streamline`, `dd00524`).

## Why

Milestones 1 through 5 completed the structural refactor across C# (`LumiTracker.Core`, `LumiTracker.UI`, `LumiTracker.OB`, transactional updater) and Python (read-only runtime DB, 3-spot config separation, 4-subsystem threading model, async 2-lane mailer, and typed internal events). Maintainer review of M5 identified four focused ergonomics and layering cleanups that improve day-to-day navigability without changing any recognition algorithms or wire protocols:

1. **Cross-project `<Compile Include>` link for `MainMatchService.Tracking.cs`:** To keep `tests/LumiTracker.Tests` strictly `<UseWPF>false</UseWPF>`, M5 linked `src/LumiTracker/Services/MainMatchService.Tracking.cs` directly into the test project. In a clean high-level architecture, tracking-integrity observation belongs in `LumiTracker.Core` (as an abstraction `ITrackingIntegritySource` + `MatchEventCoordinator.ObserveIntegrity`), not in a cross-project linked partial file and not in `LumiTracker.Watcher` (which should remain an event producer with zero knowledge of `MatchEventCoordinator`).
2. **Backend file naming/grouping does not yet mirror the game-engine hierarchy:** `MainLoop` sits inside `capture/pipeline.py` (making it look like capture owns the engine), `protocol/transport.py` combines framing + outbound mailer + inbound TCP server in one file, and two unused M2 re-export shims (`watcher/frame_manager.py`, `watcher/input_manager.py`) remain at `watcher/` root alongside `watcher/engine/frame_manager.py`.
3. **No checked-in visual architecture map or click-to-run CI/CD shortcuts for humans:** Developers and future agents benefit from a single checked-in `agent/architecture.html` (covering both runtime data flow/threads and static C#/Python logic module dependencies), double-clickable `cicd/*.bat` shortcuts, and a `-Jobs` option on `cicd/verify.ps1` for fast parallel non-benchmark video runs.
4. **Deferred future engineering tracks should be captured in the roadmap:** Post-refactor tracks (Stage 1A video corpus cleanup + idle-host latency re-baseline, Wire Protocol v2, Backend Stage 2, and Native C# Backend) should be recorded cleanly in `agent/openspec/backend-optimization-roadmap.md` so nothing is forgotten.

## What Changes

Executed directly on the `refactor/m5-backend-threading-config` branch as a clean follow-up commit (preserving `6d96358` intact in history):

1. **Core-Owned Tracking Integrity (`LumiTracker.Core` + `LumiTracker.Watcher` + `LumiTracker`):**
   - Add `ITrackingIntegritySource` to `src/LumiTracker.Core/Abstractions/Contracts.cs` and `ObserveIntegrity(ITrackingIntegritySource)` to `MatchEventCoordinator`.
   - Implement `ITrackingIntegritySource` on `GameEventHook` (`LumiTracker.Watcher`).
   - Update `MainMatchService` and `BackendThreadingConfigTests` to call `Coordinator.ObserveIntegrity(...)`, delete `MainMatchService.Tracking.cs`, and remove `<Compile Include>` from `tests/LumiTracker.Tests/LumiTracker.Tests.csproj`.
2. **Python `watcher/` Flat 1-Level Game-Engine Naming Polish (Zero Logic Changes):**
   - Promote `watcher/capture/pipeline.py` -> `watcher/main_loop.py`, move `watcher/capture/mailbox.py` -> `watcher/mailbox.py`, and extract `FramePacer` -> `watcher/pacer.py`.
   - Split `watcher/protocol/transport.py` into `watcher/protocol/framing.py`, `watcher/protocol/mailer.py`, and `watcher/protocol/command_server.py` (deleting `transport.py`).
   - Retire `watcher/frame_manager.py` and `watcher/input_manager.py` (migrating all internal/test/debug imports to `watcher.engine.frame_manager`), while explicitly preserving `watcher/database.py` (documented CLI `python -m watcher.database`).
3. **Checked-In Living Architecture Visualization (`agent/architecture.html`):**
   - Add self-contained `agent/architecture.html` synced to final M6 module paths, including a dedicated **Static Module & Logic Architecture** tab (C# 8-project dependency DAG + `LumiTracker.Core` decoupling + Python `engine/states/tasks` FSM architecture), linked from `agent/README.md`.
4. **Human CI/CD `.bat` Shortcuts, `-Jobs` Flag & Roadmap Update:**
   - Add `-Jobs <N>` (`1..61`, matching Windows Python 3.9 `ProcessPoolExecutor` max workers) to `cicd/verify.ps1` (parallel non-benchmark runs; fail-fast guard before MSBuild when `-Benchmark` and `-Jobs > 1`) and wire `cicd/tests/` into `verify.ps1`.
   - Add double-clickable `cicd/verify_fast.bat`, `cicd/verify_nobuild.bat`, and `cicd/verify_all_videos.bat`.
   - Update `agent/openspec/backend-optimization-roadmap.md` to reflect implemented M1-M6 infrastructure (preserving pending human ground-truth/benchmark acceptance gates and marking the M2 database split completed) and add the explicit **Deferred Future Engineering Tracks** list.

## Explicit Non-Goals

- Zero behavioral changes to recognition algorithms, thresholds, regions, IPC wire format, threading invariants, or packaging contents (`Package-Python` and `Package-Assets` IDs stay unchanged).
- No idle-host 3x full-video latency benchmark in M6 (explicitly deferred to the Stage 1A corpus-cleanup track).
- No deep nested folder hierarchies under `watcher/` (stays strictly 1-level flat).
