## ADDED Requirements

### Requirement: Modular project boundaries, type-level separation, and isolated test builds

The C# solution SHALL separate pure domain/protocol logic (`LumiTracker.Core`), shared WPF presentation (`LumiTracker.UI`), Windows/Python watcher adaptation (`LumiTracker.Watcher`), configuration/localization (`LumiTracker.Config`), main application shell (`LumiTracker`), observer shell (`LumiTracker.OB`), native launcher (`LumiTracker.Launcher`), and automated tests (`tests/LumiTracker.Tests`). `LumiTracker.Config` SHALL own `IAppPaths`/`AppEnvironment` with zero upward dependencies. `LumiTracker.Core` SHALL inherit `net8.0-windows10.0.17763.0` with `<UseWPF>false</UseWPF>`, use plain models without WPF, `CommunityToolkit.Mvvm`, `Swordfish`, or `Watcher` references, and split domain DTOs/reducers cleanly from WPF presentation models (`BuildStats`, `ActionCardView`). `LumiTracker.UI` SHALL NOT depend on `LumiTracker` or `LumiTracker.Watcher` (keeping Main-only `WindowSnapper`, `DeckStatisticsConverters`, and `CanvasWindowViewModel` in `LumiTracker`, and abstracting active-deck summary/record persistence on shared `DeckWindowViewModel`). `LumiTracker.Watcher` SHALL remain separate from `LumiTracker.Core`. `LumiTracker.OB` SHALL NOT reference `LumiTracker.csproj` or `LumiTracker.Watcher.csproj`. `Directory.Build.props` SHALL resolve paths via `<RepoRoot>` independent of `SolutionDir` and support global `-p:LumiTestBuild=true` redirecting **all** project outputs in the test build graph under `bin\tests\` while disabling `Config` and `Watcher` PreBuild junction hooks. `RS0030` banned-API severity SHALL apply to both `src/` and `tests/`.

#### Scenario: Building the full solution and isolated direct tests

- **WHEN** `msbuild LumiTracker.sln` runs for `Debug|x64` and `Release|x64` and `dotnet test tests/LumiTracker.Tests/LumiTracker.Tests.csproj -p:Configuration=Debug -p:Platform=x64 -p:LumiTestBuild=true` executes directly from a fresh checkout
- **THEN** all 8 projects (including `LumiTracker.OB` and `LumiTracker.Launcher`) compile with zero errors and zero `RS0030` diagnostics
- **AND** all test-graph outputs stay under `bin\tests\` without polluting `LumiTrackerApp-<ver>\` or creating runtime junctions, and `tests/LumiTracker.Tests` executes strictly with `<UseWPF>false</UseWPF>` and zero writes to `MyDocuments\LumiTracker`.

#### Scenario: Owner-scoped WPF resource and URI verification

- **WHEN** shared controls, styles, or embedded assets are moved into `LumiTracker.UI`
- **THEN** UI-owned embedded URIs use `pack://application:,,,/LumiTracker.UI;component/...`, external runtime image converters preserve `pack://siteoforigin:,,,/...`, and `Lang` satellite resources remain bound to `LumiTracker.Config`
- **AND** both an owner-scoped static audit in `LumiTracker.Tests` and `--smoke-resources` in `LumiTrackerApp.exe` / `LumiTrackerOB.exe` under isolated paths pass.

---

### Requirement: Decoupled Python 3.9 backend runtime with machine-checked Stage 1A parity

The Python backend (`src/LumiTracker.Watcher/watcher/`) SHALL remain Python 3.9 compatible with zero added runtime pip dependencies, extract runtime-safe `watcher/image_io.py`, separate read-only runtime database loading (`watcher/db/runtime.py`, zero `mkdir`/writes, zero `cards/`, zero `exit(1)`) from offline database generation (`agent/scripts/build_database.py` with explicit `--cards-dir`, `--assets-dir`, `--repo-root`), eliminate process-global mutable state (`GTasks`, import-time `cfg`/`REGIONS`, import-time `feature.py:463` default threshold) via `RuntimeContext` propagated through `feature.py`/`stream_filter.py` and instance-scoped `TaskRegistry`, migrate Stage 1A `watcher/test/pipeline/` cleanly onto these seams (replacing class-level monkeypatching with a per-instance observer hook), extract WeMeet cropping with synchronous per-frame capture→engine scheduling, and preserve/defer the known Stage 2 WeMeet `OnResize` defect. Recognition algorithms, thresholds, descriptors, and default regions SHALL remain frozen.

#### Scenario: Machine-checked semantic parity, latency, and interleaved isolation

- **WHEN** Stage 1A executes `test_pipeline.py`, `validate --all`, `run --suite fast`, `run --suite all --benchmark`, and `cicd/compare_runs.py` against the pre-refactor baseline
- **THEN** `cicd/compare_runs.py` confirms identical case membership, observations, ordered semantic events, and transitions (preserving `OBSERVED`/`XFAIL` statuses) with zero semantic regressions and latency within tolerance, and `test_pipeline.py` asserts zero filesystem writes by runtime `CardDatabase`
- **AND** two interleaved `FrameManager` instances with distinct configs, regions, clocks, sinks, and databases execute in one process without cross-contamination, while Stage 1A ignores personal `%Documents%\LumiTracker\config\config.json`.

---

### Requirement: 2-tier public/private configuration pinned to published defaults and full environment isolation

Configuration SHALL use the existing public shipped files (`assets/config.json`, `assets/obconfig.json`, `assets/regions.json`) pinned to exact **published** defaults (`closing_behavior: "Minimize"`, `show_ui_outside: false`, zero dev keys) plus shared app constants (`update_feeds`, `notices_url`, `tracked_cards`) accessible to both Main and OB, and reuse `%Documents%\LumiTracker\{config\config.json,ob\obconfig.json}` for both user preferences and developer overrides (`DEBUG`, `DEBUG_SAVE`, `debug_dir`) across C# and Python. Missing-key defaults and user-first `DEBUG` loading SHALL be installed before dev keys are removed from `assets/config.json`. `AppEnvironment`/`IAppPaths` SHALL support injectable `UserDataRoot` (`LUMITRACKER_DATA_ROOT`), `AppDir`/`AssetsDir`/`InstallRoot`, `AppFlavor`, and disposable logger lifetime (explicitly excluding `Launcher.cpp`).

#### Scenario: Isolated C# tests and safe key removal in Milestone 1

- **WHEN** `assets/config.json` and `assets/obconfig.json` contain zero dev keys and tests run with `LUMITRACKER_DATA_ROOT` and injectable `AssetsDir`
- **THEN** Main, OB, Python runtime, and Stage 1A initialize cleanly with `DEBUG` defaulting to `false`, user/dev overrides load before logger level selection, unknown user keys are preserved on save, OB accesses shared app constants, and `MyDocuments\LumiTracker` is never read or modified.

---

### Requirement: Frozen wire contract, causal event ordering, and verified Stage 2a fixes

A concrete wire and `init.json` specification (`agent/openspec/changes/code-structure-refactor/protocol-contract.md`) plus golden byte fixtures (`tests/fixtures/protocol_vectors.json`) SHALL be frozen before parallel M2A/M2B work. Python <-> C# startup SHALL register consumers/readiness state, call `Process.Start()`, immediately start a single bounded `StandardError.BaseStream` pump (replacing `BeginErrorReadLine`, enforcing max frame size before line accumulation), await `stderr` `ready`, and then connect TCP. Both Python <-> C# and Main <-> OB transports SHALL enforce incremental UTF-8 decoding, bounded queues, and backward-compatible OB GUID+1-byte-ack+NDJSON framing; Python <-> C# SHALL additionally enforce stale-session rejection, `seq`-gap handling, and unified control commands (`CaptureTest`, `start`, `pause`, `step`, `resume`, `status`, `stop`) responsive while paused/idle. One ordered `MatchEventCoordinator` SHALL act as the single `InitialDeck` producer, never stalling gameplay when no deck matches or characters are absent/late, and enqueuing `InitialDeck` synchronously before subsequent events whenever `MyCharacters` matches a saved deck. Verified UI/OB defects (`StartViewModel` modal `MessageBox`/threading, `TrackedCards.Add(card_ids)` leak, `OBServerService` parse-error buffer wipe, synchronous OBS disk I/O) SHALL be fixed and tested.

#### Scenario: Causal ordering, protocol faults, persistence compatibility, and enum parity

- **WHEN** `tests/LumiTracker.Tests` executes protocol, persistence, synthetic IPC latency (vs. pre-M2 synthetic baseline), and whitelisted enum parity suites
- **THEN** whitelisted shared enums (plus generated card IDs) match 1:1 between `Enums.cs` and `enums.py`, fragmented chunks / split UTF-8 / malformed frames / multiline logs / duplicate `request_id`s behave deterministically, conditional `InitialDeck` ordering passes matched (delayed UI), no-match, missing-character, draw-before-character, and duplicate-init fixtures, golden legacy `config/decks.json` / `builds/<guid>/meta.json` / `builds/<guid>/<YYYYMM>.json` / unknown `-1` card fixtures pass, and synthetic IPC latency meets recorded budgets.

---

### Requirement: External backward compatibility, Phase 2A-lite updater safety, and transactional offline tooling

Refactored internal modules SHALL preserve 100% compatibility with Gitee/GitHub update feeds, `Package-*.zip`, `LumiTracker.ini`, `VersionSelector.exe`, `Utils.bat`, and user data formats. The first release upgrading from `v1.3.14` SHALL use a distinct `InfoName`. Phase 2A-lite `LumiTracker.Core.Updating` SHALL enforce an async-safe install-root file lock (`.update.lock`), losing-probe cancellation & ranked mirror failover, `CancellationToken`, pre-activation rollback via `.staging-*` and `.bak` files, `LumiTracker.ini.bak` + single-commit-point atomic INI swap, unified deferred cleanup (`CleanupObsoleteVersions()` replacing both `MainWindow` and `OBMainWindow` startup cleanup calls while preserving the previous version), and explicit `ActivatedDirectoryToken` passed to both `LumiTracker.ini` and `updated_to` for Main and OB hotfix restarts. Offline `agent/scripts/update_cards_db.py` and `fetch_cards_data.py` SHALL accept explicit `--cards-dir`/`--updates-dir` paths, and `update_cards_db.py` SHALL support `--dry-run` (zero mutations) and full CSV+image rollback on failure. `cicd/packaging/package.py` SHALL parse version from directory basename (safe on hyphenated worktrees) with explicit `--repo-root`/`--version`/`--iscc`, reject zero/ambiguous staged directories, and propagate Inno Setup exit codes.

#### Scenario: Old `v1.3.14` client artifact compatibility and failure injection

- **WHEN** M4 runs isolated Publish (distinct simulated `InfoName` e.g. `1.3.15`) + `cicd/packaging/package.py` under an empty directory in `agent/temp/` with a concrete resolved `--python-baseline` from `develop\publish\` and failure-injection tests execute on updater and card tooling
- **THEN** Patch-only upgrade holds when installed Assets/Python IDs match preserved baselines, `Package-Patch-*.zip` and metadata `.txt` pass v1.3.14 `Split('-')` & non-overwrite extraction validation (including all DLLs, `.deps.json`, `.runtimeconfig.json`, satellites, both EXEs, `watcher/`, `assets/`, launcher), `develop\publish\` is untouched, updater pre-commit failures leave the live install & INI intact, and card-update failures roll back both CSVs and images cleanly.

---

### Requirement: Bare-root worktree, `_shared\` mutation guards, and agent commit governance

Refactoring SHALL use bare-root worktrees (`<repo>/{.git,_shared,develop,<milestone-worktrees>}`) with `repositoryformatversion = 0`, full relative pointers (`<name>\.git` and `.git\worktrees\<name>\gitdir`), `.gitignore` WSL junction entries (`/python/Lib`, `/python/Scripts`), idempotent `cicd/worktree_init.ps1`, and `dev_assets/` reorganized into `cicd/`. Tooling scripts (`cicd/setup_python.bat`, offline card/DB scripts) SHALL reject mutations resolving into `_shared\` unless explicitly authorized. `develop` SHALL remain clean, buildable, and untouched until maintainer PR merges across the 4 linear branches (`m1` -> `m2` -> `m3` -> `m4`). Autonomous agent commits SHALL use author `ai-agent <agent@lumitracker.local>`, subject `[agent] <scope>: <summary>` (no model on line 1), bullets, and single final trailer `Model: <Full Model Name>`. Merging milestone branches into `develop` SHALL NOT amend original commit authors.

#### Scenario: Worktree creation and `_shared\` mutation protection

- **WHEN** `git worktree add <dir> -b <branch> <base>` and `cicd/worktree_init.ps1 <dir>` execute, or a script attempts to write through a `_shared\` junction without explicit override
- **THEN** both relative pointers and required junctions are configured cleanly without deleting data (verified in both Windows and WSL Git), and unauthorized writes to `_shared\` are rejected cleanly while `develop` remains untouched.
