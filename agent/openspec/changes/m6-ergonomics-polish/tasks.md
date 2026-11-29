# Implementation Tasks: `m6-ergonomics-polish` (M6)

Branch: `refactor/m5-backend-threading-config` (clean follow-up commit stacked directly on M5 `6d96358`).
Operating Roles: `Gemini 4 Neon xHigh` (Lead Architect / Integrator / Final Gatekeeper) + `GPT-6 Astra Max` (`--model gpt-6-astra --reasoning-effort max`, delegated implementation & read-only review via `codex-delegate` in this worktree).

## 6.0 OpenSpec Review Checkpoint
- [x] Author `.openspec.yaml`, `proposal.md`, `design.md`, `tasks.md`, and `specs/m6-ergonomics-polish/spec.md` under `agent/openspec/changes/m6-ergonomics-polish/`.
- [x] Run read-only `GPT-6 Astra Max` M6 OpenSpec audit (`0` Critical / `0` High) and apply all 7 approved refinements.
- [x] **CHECKPOINT:** Maintainer approves updated M6 OpenSpec to start implementation.

## 6.1 Core-Owned `ITrackingIntegritySource` (Remove `<Compile Include>` Link)
- [x] Add `ITrackingIntegritySource` (`SequenceGapDetected`, `TrackingIncompleteDetected`) to `src/LumiTracker.Core/Abstractions/Contracts.cs`.
- [x] Add `ObserveIntegrity(ITrackingIntegritySource source) -> IDisposable` with a one-time `Interlocked.Exchange` disposal guard to `MatchEventCoordinator` in `src/LumiTracker.Core/State/MatchEventCoordinator.cs`.
- [x] Implement `ITrackingIntegritySource` on `GameEventHook` (`src/LumiTracker.Watcher/GameEventHook.cs`).
- [x] Update `src/LumiTracker/Services/MainMatchService.cs` to use `Coordinator.ObserveIntegrity(watcher)` and remove `partial` modifier; delete `src/LumiTracker/Services/MainMatchService.Tracking.cs`.
- [x] Remove `<Compile Include="../../src/LumiTracker/Services/MainMatchService.Tracking.cs" ... />` from `tests/LumiTracker.Tests/LumiTracker.Tests.csproj`; in `tests/LumiTracker.Tests/BackendThreadingConfigTests.cs`, remove `using LumiTracker.Services;` (line 4), update all 3 sites (lines 109, 183, 227) to `coordinator.ObserveIntegrity(...)`, and add a double-dispose test with an intervening subscription B.

## 6.2 Python `watcher/` Flat Game-Engine Naming & Cleanup
- [x] Extract `FramePacer` (`kernel32`/`winmm`) into `src/LumiTracker.Watcher/watcher/pacer.py`, wire `capture/base.py` to share the same `winmm` object, and retarget timer patches cleanly in `test_runtime.py:205` and `test_m5_threading.py:537,600`.
- [x] Move `watcher/capture/mailbox.py` -> `watcher/mailbox.py` and `watcher/capture/pipeline.py` -> `watcher/main_loop.py`.
- [x] Split `watcher/protocol/transport.py` into `watcher/protocol/framing.py`, `watcher/protocol/mailer.py`, and `watcher/protocol/command_server.py`, delete `transport.py`, and update all internal & test imports (including embedded `LIVE_SCRIPT` at `test_m5_threading.py:840,842`).
- [x] Delete `watcher/input_manager.py` and `watcher/frame_manager.py`, updating all imports (including `window_watcher.py`, `test/pipeline/backend.py`, `test/pipeline/test_pipeline.py:28,258` import and patch string, unit tests, and legacy debug scripts `watcher/test/{card_back,card_flow,game_over,game_phase,game_start,round}.py`) to `watcher.engine.frame_manager`. Preserve `watcher/database.py` CLI shim intact.

## 6.3 Living Architecture Map (`agent/architecture.html`) & Roadmap Sync
- [x] Create self-contained `agent/architecture.html` (zero privacy/machine-local paths) synced to final M6 paths, including the new **Static Logic & Module Architecture** tab (C# 8-project DAG + `LumiTracker.Core` decoupling + Python `engine/states/tasks` FSM architecture).
- [x] Update `agent/openspec/backend-optimization-roadmap.md` distinguishing implemented M1-M6 infrastructure from still-pending human acceptance gates, marking the obsolete "planned" database split (lines 99-107) completed in M2, and adding the **Deferred Future Engineering Tracks** section.
- [x] Update `agent/README.md` to link `agent/architecture.html` (with anti-staleness update guidance), reflect the updated `watcher/` module entry points, and accurately document the `cicd/*.bat` shortcuts.

## 6.4 Human CI/CD `.bat` Shortcuts, `-Jobs` Flag & `cicd/tests` Gate Wiring
- [x] Add `[ValidateRange(1, 61)][int]$Jobs = 1` to `cicd/verify.ps1` (fail-fast `-Benchmark -Jobs > 1` check BEFORE MSBuild, forwarding `--jobs $Jobs` on non-benchmark runs) and wire `cicd/tests/` into `verify.ps1` using tooling Python.
- [x] Create `cicd/verify_fast.bat`, `cicd/verify_nobuild.bat`, and `cicd/verify_all_videos.bat` (handling quoted paths, unrelated CWD, `CI=1`, `--no-pause` stripping, and preserving PowerShell exit code before `pause`).
- [x] Add unit tests in `cicd/tests/` covering `verify.ps1` `-Jobs` bounds/benchmark guard AND real `.bat` argument forwarding / CWD / exit-code behavior via a lightweight stub.

## 6.5 Verification, Adversarial Review & Commit
- [x] Run fast targeted check (~10 s: changed build target + touched Python/C#/`cicd` unit tests) before code review to avoid wasting review tokens on syntax/import issues.
- [x] Run independent read-only code review via `GPT-6 Astra Max` (`--model gpt-6-astra --reasoning-effort max --sandbox read-only`) and resolve any validated findings (+ fast targeted regression check).
- [x] Run `cicd/verify.ps1 -BaselineReport <M5 report> -CompareSubset` ONCE as the single comprehensive pre-commit gate (MSBuild Debug+Release x64 0 err/0 warn, all xUnit + test isolation, 4/4 `--smoke-resources`, all Python + `cicd` tests, Stage 1A `validate --all` + `run --suite fast` + semantic parity vs M5 baseline).
- [x] Confirm privacy/path scan clean, Windows & WSL `git status` clean, `develop` & `refactor/m1..m4` untouched, and commit M6 cleanly on `refactor/m5-backend-threading-config`.
