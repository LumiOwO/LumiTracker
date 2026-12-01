# Proposal: Backend Runtime Unification, Dedicated Named Thread Host, Top-Level Pacing, and Black-Box Video Simulation

Status: Implemented and verified (Phase 1 + Phase 2: `BackendThreadSlot` / `BackendThreadHost`, unified `watcher/main.py` + `watcher/__main__.py`, compiled C# `BackendEntrypoint`, Scheme A forward-compatible `ReleaseInstaller`, all Code Review and OpenSpec audit fixes, and zero-scroll 7-tab `architecture.html`); pending maintainer review and commit approval.

## Why

Real-world validation of the live `Video` capture path (PotPlayer 1344x756 and 2560x1440 under `WindowsCapture`) and subsequent architectural review exposed five structural flaws in the pre-unification design (`4743926`):

1. **Inverted pacing ownership caused a severe WGC FPS regression (48.6 FPS -> 36.1 FPS):**
   - Both `BitBlt.MainLoop()` and `WindowsCapture.on_frame_arrived()` manually recorded `started = time.perf_counter()` and called `self.PaceFrame(started)` inside the subclass.
   - Because `WindowsCapture` is a push callback, WinRT/DWM spends `between_callbacks` (~5-7 ms at 1344x756 or 2K Genshin, ~25-38 ms at 2K PotPlayer) outside Python before invoking `on_frame_arrived`. Starting the timer inside the callback discarded `between_callbacks`, forcing a full 20 ms sleep on top of it (`~7 ms + 20.7 ms = 27.7 ms -> 36.1 FPS`, and collapsing 24 FPS sources to `~16 FPS`).
2. **Thread creation and task ownership were still scattered across business components:**
   - Even with a shared `BackendThread` base class, creating and starting the four threads remained split across `mailer.py`, `command_server.py`, `session.py`, `main_loop.py`, and `runtime.py`.
   - Thread creation and OS naming belong in one top-level `BackendThreadHost` that pre-creates the dedicated named OS thread slots at startup and mounts each subsystem's long-running loop once onto its assigned slot — leaving `ProtocolWriter`, `CommandServer`, and `CapturePipeline` as pure business objects.
3. **Fragmented entrypoint modules and hardcoded legacy entrypoint / layout references:**
   - Splitting the Python entrypoint and runtime orchestration across `window_watcher.py` (44 lines), `runtime.py` (119 lines), and `main_loop.py` (235 lines — holding `CapturePipeline` and `CaptureThread`) created unnecessary navigation hops and naming confusion.
   - C# hardcoded `"watcher.window_watcher"` in `PythonBackend.cs`. Additionally, `ReleaseInstaller.cs` hardcoded 22 internal/external filenames in `RequiredLayoutFiles` plus 3 unconditional directory checks (`assets/images`, `python`, `watcher`) and turned `VersionSelector.exe` / `Utils.bat` root-file copies into hard throws (regressing from `v1.3.14`'s optional root-file updates), creating a forward-upgrade hazard where an installed old updater would reject future internal DLL, entrypoint, locale, or launcher-name changes.
4. **Disconnected execution paths prevented black-box end-to-end simulation:**
   - `SyntheticFrameSource` bypassed `CapturePipeline` and `FrameMailbox`, and no `VideoFileCapture` driver existed to run real `.mp4` media through the exact 4-thread production framework (`realtime` push/pull simulation and `fast_forward` virtual-clock lossless replay).
5. **Architecture documentation discoverability:**
   - Stacking multiple full-width SVGs and tables vertically in `agent/architecture.html` pushed key diagrams (Triple-Buffer SwapChain, C# host inventory) below the browser fold behind scrollbars.

## What Changes

This change (`backend-runtime-unification`) delivers the complete unified runtime architecture with **zero CLI argument changes**, **zero wire protocol changes**, **zero `assets/config.json` changes**, **100% frozen CV recognition**, and **zero regression to steady-state memory, copy, or lock counts**:

1. **Dedicated Named Thread Host (`BackendThreadSlot` & `BackendThreadHost`):**
   - Implement lightweight one-shot named OS thread slots (`BackendThreadSlot`) and a top-level host (`BackendThreadHost`) in `watcher/threading_utils.py` (keeping `Backend*` naming consistent with `BackendRuntime` and avoiding conflict with `watcher/engine/`).
   - `BackendRuntime.Run()` pre-creates the three background named OS threads (`message-out`, `message-in`, `capture`) with Windows `SetThreadDescription` parked idle at 0% CPU (GIL released), mounts each subsystem's long-running loop once in deterministic order, and runs `logic` inline on the calling thread via `RunInline("logic", ...)`.
   - Remove the four dispersed thread subclasses (`MessageOutThread`, `MessageInThread`, `CaptureThread`, `LogicThread`); `ProtocolWriter`, `CommandServer`, and `CapturePipeline` become pure business components accepting optional injected `BackendThreadSlot`s while preserving idempotent `Start()` and unmounted `Close()` cleanup.
2. **Unified Python Entrypoint (`watcher/main.py` + `watcher/__main__.py`) & Orthogonal Time/Pacing Primitives:**
   - Consolidate `window_watcher.py`, `runtime.py`, and `main_loop.py` into a single cohesive **`watcher/main.py`** (`main()`, `BackendRuntime`, `CapturePipeline`, removing the redundant `WindowWatcher` wrapper) and add a 4-line **`watcher/__main__.py`** supporting both `python -m watcher <init.json>` and `python -m watcher.main <init.json>`.
   - Keep `watcher/clock.py` (pure stdlib read-only/virtual time source used by CV & Stage 1A) and `watcher/pacer.py` (Win32 `kernel32`/`winmm` hardware timer lease & real-time capture pacer) explicitly separate — never polluting pure CV recognition with Win32 DLL side effects.
3. **Minimal Compiled C# Entrypoint Constant & Forward-Compatible Updater Contract (Scheme A — Zero Business Filename Hardcoding):**
   - Define `LumiTracker.Config.BackendEntrypoint` (`public const string PythonModule = "watcher.main"`, compiled C# code — NOT in `assets/config.json`) and replace hardcoded `"watcher.window_watcher"` in `PythonBackend.cs` and C# integration tests.
   - Remove `ReleaseInstaller.RequiredLayoutFiles` (22 hardcoded entries) and the unconditional `assets/images`/`python`/`watcher` checks from `ValidateLayout()`; replace them with filename-agnostic structural guards only (staging top-level contains at least one `*.exe`, preventing empty or mis-nested ZIPs, and if a `python/` directory exists it is non-empty) — never hardcoding `LumiTrackerApp.exe`, `LumiTrackerOB.exe`, `VersionSelector.exe`, `Utils.bat`, internal DLLs, or `watcher/*.py`.
   - Restore `v1.3.14`'s optional root-file update semantics in `ReleaseInstaller.Activate()` so `VersionSelector.exe` -> `LumiTracker.exe` and `Utils.bat` -> `Utils.bat` are backed up and copied when present and skipped cleanly if renamed/omitted in future releases.
   - Keep `UpdateCoordinator` / `StageAsync` / `ValidateInstalledLayout` 3-package (`Patch`/`Assets`/`Python`) flow unchanged in this change; producer-side current-release completeness checks (`cicd/packaging/package.py`) and future OB/Python-optional migration are explicitly tracked in the roadmap.
4. **Top-Level Stateful `IPacer` (`FramePacer` / `NoOpPacer`) & Pull/Push `CaptureBase` Decoupling:**
   - Cross-frame `_next_frame` pacing with post-wait oversleep re-anchoring in `FramePacer.Pace(stop_event)` and zero-lease `NoOpPacer`, cleanly split into `PullCaptureBase` (`BitBlt`) and `PushCaptureBase` (`WindowsCapture`, `VideoFileCapture`), removing all subclass pacing timers and recovering WGC `1344x756` throughput from `36.1 FPS` to `~50 FPS`.
5. **Unified 3-Slot `FrameMailbox` (`lossless` + `Finish` + `timestamp`), `VirtualClock`, `SyntheticFrameSource`, & Black-Box `VideoFileCapture`:**
   - Unified `FrameMailbox` supporting both O(1) Live overwrite and zero-drop `lossless=True` commit/resize backpressure + `Finish()` EOF drain; `VirtualClock` advancing only on admitted frames; `SyntheticFrameSource` running through the full 4-thread framework; `VideoFileCapture` configured purely via additive `init.json` `video` fields (explicit `resolution`, no `scale`, H.264 repeat-frame cache + small forward `grab()`, exact EOF frame-count discovery on unknown/overstated metadata under realtime `loop=True`, and exact rational integer pull-mode indexing).
6. **Zero-Scroll Full-Viewport 7-Tab `agent/architecture.html`:**
   - Redesign `agent/architecture.html` as a `100vw x 100vh` viewport-locked interactive workbench with zero outer vertical/horizontal scrollbars across 7 dedicated single-screen tabs so every diagram is immediately visible above the fold.

## Explicit Non-Goals

- **Zero wire protocol or `assets/config.json` changes:** NDJSON v1 schemas, TCP Channel B commands, `assets/config.json` keys, WPF UI, OB app, `UpdateCoordinator` 3-package feed protocol, and the C++ `LumiTracker.Launcher` remain untouched.
- **Zero extra CLI arguments:** All launch parameters stay inside `init.json`.
- **Zero CV recognition changes & Stage 1A preserved:** Recognition thresholds, regions, tasks, states, and Stage 1A's offline single-image probes / HTML `Observer` remain untouched.
- **Zero performance regression (non-negotiable):** Warmed ordinary steady-state per-frame buffer allocations, frees, pixel copies, and application-level lock synchronization counts SHALL NOT increase above the current baseline (`4743926`).
