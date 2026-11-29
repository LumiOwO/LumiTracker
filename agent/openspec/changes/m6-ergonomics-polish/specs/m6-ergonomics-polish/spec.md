## ADDED Requirements

### Requirement: Core-owned tracking integrity abstraction without cross-project linked source files

`LumiTracker.Core` SHALL define `ITrackingIntegritySource` (`SequenceGapDetected`, `TrackingIncompleteDetected`) alongside `IGameEventSource` in `src/LumiTracker.Core/Abstractions/Contracts.cs`, and `MatchEventCoordinator` SHALL expose `ObserveIntegrity(ITrackingIntegritySource source) -> IDisposable` with a one-time disposal guard so double-disposing an earlier subscription never unsubscribes a newer subscription on the same source/coordinator pair. `GameEventHook` (`LumiTracker.Watcher`) SHALL implement `ITrackingIntegritySource` without referencing `MatchEventCoordinator`. `MainMatchService` (`LumiTracker`) SHALL use `Coordinator.ObserveIntegrity(watcher)`, `src/LumiTracker/Services/MainMatchService.Tracking.cs` SHALL be removed, and `tests/LumiTracker.Tests/LumiTracker.Tests.csproj` SHALL contain zero `<Compile Include>` links while preserving `<UseWPF>false</UseWPF>`.

#### Scenario: Pure Core/Watcher tracking integrity testing without linked Main files

- **WHEN** `tests/LumiTracker.Tests` builds and runs with `<UseWPF>false</UseWPF>` and `-p:LumiTestBuild=true`
- **THEN** `LumiTracker.Tests.csproj` compiles strictly through `<ProjectReference>` (`Config`, `Core`, `Watcher`) with zero `<Compile Include>` entries
- **AND** `BackendThreadingConfigTests` verifies post-ready fatal `lifecycle:error`, non-zero abnormal exit, and double-dispose idempotence with an intervening second subscription via `coordinator.ObserveIntegrity(frontend)`.

---

### Requirement: Flat 1-level game-engine module naming in Python `watcher/` with zero behavioral changes

`src/LumiTracker.Watcher/watcher/` SHALL organize its runtime, messaging, and transport modules into clear 1-level flat files reflecting the bottom-up game-engine hierarchy:
- `watcher/pacer.py` (`FramePacer`), `watcher/mailbox.py` (`FramePacket`, `FrameMailbox`), and `watcher/main_loop.py` (`CapturePipeline` / `MainLoop`) sit at top-level alongside `watcher/window_watcher.py` (never nested under `capture/`).
- `watcher/capture/` SHALL contain OS frame capture drivers and preprocessing only (`base.py`, `bit_blt.py`, `windows_capture.py`, `synthetic.py`, `preprocess.py`).
- `watcher/protocol/` SHALL separate wire framing (`framing.py`), outbound async mailer (`mailer.py`), inbound TCP command server (`command_server.py`), schema (`schema.py`), and session control (`session.py`), deleting combined `protocol/transport.py`.
- Unused M2 shims `watcher/frame_manager.py` and `watcher/input_manager.py` SHALL be removed (migrating all internal, test, and legacy debug imports to `watcher.engine.frame_manager`), while `watcher/database.py` SHALL remain intact as the documented CLI wrapper (`python -m watcher.database`).

#### Scenario: Zero-regression parity after flat game-engine rename and shim retirement

- **WHEN** `cicd/verify.ps1 -BaselineReport <M5 report> -CompareSubset` executes all Python test suites (`test_pipeline.py`, `test_protocol.py`, `test_runtime.py`, `test_database_builder.py`, `test_m5_config_events.py`, `test_m5_threading.py`, `test_card_scripts.py`), `cicd/tests/`, `python -m watcher.database` CLI check, and Stage 1A `validate --all` + `run --suite fast`
- **THEN** every suite passes with zero import errors, zero broken legacy debug script imports, and `cicd/compare_runs.py` confirms exact semantic parity across all 162 fast cases (`149 PASS / 8 XFAIL / 5 OBSERVED`).

---

### Requirement: Checked-in architecture visualization, click-to-run CI/CD wrappers, parallel `-Jobs`, and roadmap sync

1. `agent/architecture.html` SHALL be checked into the repository (with no new `docs/` directory), zero external dependencies, zero machine-local paths or personal data, synced to M6 module names, and include both runtime data-flow/thread views and a **Static Logic & Module Architecture** view covering C# 8-project dependencies and Python `engine/states/tasks` architecture.
2. `cicd/verify.ps1` SHALL accept `[ValidateRange(1, 61)][int]$Jobs = 1`, fail fast before MSBuild when `-Benchmark` is combined with `-Jobs > 1`, forward `--jobs $Jobs` to `run_pipeline.py` on non-benchmark runs, and execute `cicd/tests/` via tooling Python.
3. `cicd/verify_fast.bat`, `cicd/verify_nobuild.bat`, and `cicd/verify_all_videos.bat` SHALL provide click-to-run human shortcuts handling quoted paths, arbitrary working directories, `CI=1` / `--no-pause` stripping, and PowerShell exit-code preservation before `pause`, documented accurately in `agent/README.md`.
4. `agent/openspec/backend-optimization-roadmap.md` SHALL distinguish implemented M1-M6 infrastructure from still-pending human acceptance gates, mark the M2 database split completed, and record all deferred future engineering tracks (Stage 1A video corpus cleanup + idle-host benchmark, Wire Protocol v2, Backend Stage 2, and Native C# Backend).

#### Scenario: Stubbed batch verification, `-Jobs` guard, single-pass gate, and hygiene validation

- **WHEN** `cicd/tests/` exercises `.bat` forwarding/CWD/exit-code behavior via a stub and tests `cicd/verify.ps1 -Benchmark -Jobs 2` and `-Jobs 62`, and `agent/architecture.html` + `agent/openspec/` are scanned
- **THEN** `.bat` wrappers preserve exit codes and strip `--no-pause` cleanly from any working directory, `verify.ps1` fails fast on invalid `-Jobs` before MSBuild, `cicd/verify.ps1` executes once as the comprehensive pre-commit gate, and zero machine-local paths or personal usernames exist in any checked-in document.
