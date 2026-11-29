# Design: M6 Ergonomics, Game-Engine Module Polish, Living Architecture Map, and CI/CD Shortcuts

## 1. High-Level C# Layering: Core-Owned `ITrackingIntegritySource`

### 1.1 Why `LumiTracker.Core` (Not `LumiTracker.Watcher` and Not `<Compile Include>`)

```text
LumiTracker.Config
       ^
LumiTracker.Core  (owns IGameEventSource, ITrackingIntegritySource, MatchEventCoordinator.ObserveIntegrity)
   ^         ^
LumiTracker.Watcher (GameEventHook implements IGameEventSource, ITrackingIntegritySource)
   ^         ^
LumiTracker (MainMatchService wires Coordinator.ObserveIntegrity(watcher))
LumiTracker.Tests (UseWPF=false; normal ProjectReference to Config, Core, Watcher -- zero linked source files)
```

- Placing `ObserveTrackingIntegrity` in `LumiTracker.Watcher` would force the event-producer layer to depend on `MatchEventCoordinator` (domain state orchestration).
- Keeping `MainMatchService.Tracking.cs` linked via `<Compile Include>` in `LumiTracker.Tests.csproj` works around WPF isolation but splits one class across two assemblies.
- Placing `ITrackingIntegritySource` in `src/LumiTracker.Core/Abstractions/Contracts.cs` alongside `IGameEventSource`, and adding `public IDisposable ObserveIntegrity(ITrackingIntegritySource source)` directly on `MatchEventCoordinator` (`src/LumiTracker.Core/State/MatchEventCoordinator.cs`), respects every dependency boundary cleanly:
  - The returned `IDisposable` uses a one-time `Interlocked.Exchange(ref disposed, 1)` guard so double-disposing an old subscription can never remove a later subscription's delegate on the same source/coordinator pair.
  - `GameEventHook` (`src/LumiTracker.Watcher/GameEventHook.cs`) simply adds `ITrackingIntegritySource` to its interface list (it already exposes `SequenceGapDetected` and `TrackingIncompleteDetected`).
  - `MainMatchService` replaces `ObserveTrackingIntegrity(watcher, Coordinator)` with `Coordinator.ObserveIntegrity(watcher)`.
  - `src/LumiTracker/Services/MainMatchService.Tracking.cs` is deleted and `<Compile Include ...>` is removed from `tests/LumiTracker.Tests/LumiTracker.Tests.csproj`.
  - `tests/LumiTracker.Tests/BackendThreadingConfigTests.cs` removes `using LumiTracker.Services;` and updates all three call sites (lines 109, 183, 227) to `coordinator.ObserveIntegrity(...)`.

---

## 2. Python `watcher/` Flat 1-Level Game-Engine Structure (Zero Logic Changes)

Keep packages strictly 1 level deep under `src/LumiTracker.Watcher/watcher/`, aligned to the bottom-up game-engine mental model where messaging primitives sit below threads and `main_loop.py` / `window_watcher.py` sit at the top entrypoint:

| Layer (Bottom -> Top) | Location | Files |
| --- | --- | --- |
| **0. Base Primitives & Config** | `watcher/` root | `config.py`, `context.py`, `clock.py`, `enums.py`, `_enums_gen.py`, `image_io.py`, `pacer.py` (extracted `FramePacer`), `database.py` (preserved CLI shim for `python -m watcher.database`) |
| **1. Messaging & IPC Transport** | `watcher/mailbox.py`<br>`watcher/protocol/` | `mailbox.py` (`FramePacket`, `FrameMailbox`)<br>`protocol/schema.py` (`Envelope`, `InitConfig`, `SequenceTracker`)<br>`protocol/framing.py` (`FramedNdjsonReader`)<br>`protocol/mailer.py` (`ProtocolWriter` / `backend-event-writer`)<br>`protocol/command_server.py` (`BoundedCommandQueue`, `CommandServer` / `backend-command-reader` + `backend-commands`)<br>`protocol/session.py` (`SessionController`) |
| **2. OS Drivers & Read-Only DB** | `watcher/capture/`<br>`watcher/db/` | `capture/{base,bit_blt,windows_capture,synthetic,preprocess}.py` (OS drivers only; `CaptureBase` imports `FramePacer` from `..pacer`)<br>`db/runtime.py` (`CardDatabase`) |
| **3. Pure Recognition Logic** | `watcher/` + `engine/` + `states/` + `tasks/` | `feature.py`, `stream_filter.py`, `regions.py`<br>`engine/{frame_manager,match_state,task_registry}.py`<br>`states/*.py` (5 files), `tasks/*.py` (10 files) |
| **4. Game-Engine Entrypoint** | `watcher/` top-level | `main_loop.py` (`CapturePipeline` + `MainLoop` + `backend-capture` worker)<br>`window_watcher.py` (CLI composition root wiring Layers 0-4) |

### 2.1 File Moves, Splits, and Removals

- **Move:** `watcher/capture/pipeline.py` -> `watcher/main_loop.py`
- **Move:** `watcher/capture/mailbox.py` -> `watcher/mailbox.py`
- **Extract:** `FramePacer`, `kernel32`, `winmm` -> `watcher/pacer.py` (sharing one `winmm` DLL object via `from ..pacer import FramePacer, kernel32, winmm` in `capture/base.py`, and retargeting timer patches consistently in both `test_runtime.py:205` and `test_m5_threading.py:537,600`).
- **Split & Delete `protocol/transport.py`:**
  - `watcher/protocol/framing.py`: `FramedNdjsonReader`
  - `watcher/protocol/mailer.py`: `ProtocolWriter`
  - `watcher/protocol/command_server.py`: `BoundedCommandQueue`, `CommandServer`
  - Delete `watcher/protocol/transport.py` and update all internal & test imports (`session.py`, `window_watcher.py`, `test_protocol.py`, `test_runtime.py`, `test_m5_*.py`, including embedded `LIVE_SCRIPT` at `test_m5_threading.py:840,842`).
- **Delete obsolete M2 shims:**
  - Delete `watcher/input_manager.py` (zero callers across repo).
  - Delete `watcher/frame_manager.py` and update all imports (`window_watcher.py`, `test/pipeline/backend.py`, `test/pipeline/test_pipeline.py:28,258` including string patch target, `test_runtime.py`, `test_m5_*.py`, and legacy debug scripts `test/{card_back,card_flow,game_over,game_phase,game_start,round}.py`) to `watcher.engine.frame_manager`.
- **Keep `watcher/database.py`:** Documented CLI `python -m watcher.database` per `AGENTS.md` Rule 3 and tested by `test_database_builder.py` + legacy debug scripts.

---

## 3. Living Architecture Visualization (`agent/architecture.html`)

Place a single self-contained, zero-dependency HTML file at `agent/architecture.html` (no new `docs/` directory), linked from `agent/README.md`:

- **Tab 1 - End-to-End Runtime Data Flow (Interactive SVG):** 3-process architecture (Python 4 subsystems / 5 named threads -> Channels A/B -> Main WPF -> Channel C -> OB), clickable node inspector synced to final M6 file paths (`watcher/main_loop.py`, `watcher/mailbox.py`, `watcher/pacer.py`, `watcher/protocol/{framing,mailer,command_server}.py`, `ITrackingIntegritySource`), and 6 scenario simulators.
- **Tab 2 - Static Logic & Module Architecture (NEW):**
  - Interactive C# 8-project dependency DAG (`Config` -> `Core` -> `UI` & `Watcher` -> `Main` & `OB` + `Launcher` + `Tests` with `UseWPF=false`), showing `LumiTracker.Core` pure domain subsystems (`Decks`, `State`, `Protocol`, `Updating`, `Abstractions`).
  - Interactive Python Recognition Logic map (`FrameManager` -> `MatchState` + `TaskRegistry` -> 4-state FSM `GameNotStarted -> StartingHand -> ActionPhase <-> NatureAndWisdom` -> 9 `Task*` detectors -> `CardHandler` / `StreamFilter` / `RegionTable` / read-only `CardDatabase`).
- **Tab 3 - Thread Model & GIL Swimlanes:** Multi-core GIL release timeline + lock/queue/shutdown table.
- **Tab 4 - 3-Spot Configuration & `tracked_cards` Map:** Complete 32-key breakdown (19 frontend / 11 Python internal / 2 offline build).
- **Tab 5 - Flat Bottom-Up Backend Structure:** Final M6 `watcher/` game-engine map (Layers 0-4).
- **Tab 6 - M1-M6 Evolution Stack:** Clean visual milestone history on untouched `develop @ cbffdf8`.
- **Maintenance rule in `agent/README.md`:** Update `agent/architecture.html` only on structural/milestone changes, never routine card updates or small bug fixes.

---

## 4. Human CI/CD `.bat` Wrappers, `-Jobs` Option & `cicd/tests` Gate Wiring

### 4.1 `cicd/verify.ps1` `-Jobs` Enhancement & `cicd/tests` Integration
- Add `[ValidateRange(1, 61)][int]$Jobs = 1` parameter to `cicd/verify.ps1` (capped at `61` to match Python 3.9's Windows `ProcessPoolExecutor` `_MAX_WINDOWS_WORKERS` limit).
- Fail-fast guard **before** MSBuild: if `$Benchmark -and $Jobs -gt 1`, throw a clear error (`"-Benchmark requires -Jobs 1 for noise-free latency measurements."`).
- When `$Jobs -gt 1` (and not `$Benchmark`), pass `@('--jobs', [string]$Jobs)` to `run_pipeline.py run`.
- Wire `python -m unittest discover -s cicd\tests -p "test_*.py" -v` into `cicd/verify.ps1` using the tooling Python interpreter (same interpreter used for `test_card_scripts.py`).
- Add tests in `cicd/tests/` verifying `-Jobs` range/benchmark guard, `--jobs` forwarding, and actual `.bat` wrapper execution against a lightweight stub script (verifying quoted paths, unrelated working directory, `CI=1`, `--no-pause` stripping, and PowerShell exit code preservation before `pause`).

### 4.2 Click-to-Run `.bat` Shortcuts at `cicd/` Root
Three thin, readable ASCII batch files calling `cicd/verify.ps1` via PowerShell `-NoProfile -ExecutionPolicy Bypass` (supporting an optional env override `LUMITRACKER_VERIFY_SCRIPT` or stub test copy for fast unit testing), capturing PowerShell's exit code before optional `pause` (skipped when `CI=1` or `--no-pause` is supplied):

1. `cicd/verify_fast.bat` -> `verify.ps1` (~45 s: full Debug+Release build + 142 xUnit + isolation + 4x `--smoke-resources` + all Python & `cicd` tests + Stage 1A `validate` + `fast`).
2. `cicd/verify_nobuild.bat` -> `verify.ps1 -SkipBuild` (~20 s: skips MSBuild when binaries are already built).
3. `cicd/verify_all_videos.bat` -> `verify.ps1 -Suite all -Jobs 4` (~2 min: 1x parallel full 171-case verification run preserving `OBSERVED` status for unreviewed videos; pass `-BaselineReport <report.json>` for semantic diffing).

Document all three shortcuts accurately in `agent/README.md`.

---

## 5. Roadmap Sync (`agent/openspec/backend-optimization-roadmap.md`)

Update `agent/openspec/backend-optimization-roadmap.md` to:
1. Distinguish **implemented infrastructure** (Stage 1A test pipeline, M1-M4 `code-structure-refactor` / Stage 2a, M5 `backend-threading-config`, and M6 `m6-ergonomics-polish` on frozen recognition logic) from **still-pending human acceptance gates** (human video ground-truth review, clean idle-host benchmark review, and maintainer acceptance).
2. Update the obsolete "Planned maintenance: database runtime / offline-update decoupling" section (lines 99-107) to note it was completed in M2 (`watcher/db/runtime.py` + `agent/scripts/build_database.py` + `watcher/database.py` CLI shim).
3. Add a concise **Deferred Future Engineering Tracks** section recording:
   - **Stage 1A Test-Case Cleanup & Idle-Host Latency Baseline:** Prune redundant full-length recordings in private `cards/testcases/` in favor of short targeted clips (keeping 1-2 representative full matches) and re-run a clean idle-CPU `--benchmark --repeat 3` baseline.
   - **Wire Protocol v2 Schema Refinements:** Switch Python `LogFps` emission from stringified to numeric float, promote `event_type` to a dedicated typed schema, retire `PythonBackend`'s legacy `{"level","data"}` compatibility wrapper, and surface `dropped_frames` telemetry.
   - **Backend Stage 2 (CV Accuracy & Speed):** Fix the deferred WeMeet `OnResize` missing `ratio_type` defect, resolve documented recognition defects (`CardBack` skip in `StartingHand`, `OpCharacters` completion-order drop, sticky `is_strict`, `CardFlow` weak votes), and evaluate coarse multi-slot extraction parallelism if benchmarks warrant it.
   - **Future Native C# Backend (`CSharpBackend : IRecognitionBackend`):** Implement WinRT WGC + `BitBlt` + `OpenCvSharp4` + exact 100-bit SIMD `BitOperations.PopCount` Hamming search over the ~1,000-entry catalog, retiring Annoy and the ~87 MB `Package-Python` runtime after 171-case Stage 1A parity verification.
