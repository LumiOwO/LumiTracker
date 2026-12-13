# Code Structure Refactor: Modular Frontend, Backend, Messaging, and Tooling Architecture

Status: Implemented and merged into `develop` (Milestones 1–4); later extended by M5 (`backend-threading-config`), M6 (`m6-ergonomics-polish`), Milestone A (`backend-triple-buffer`), and Milestone B (`backend-message-streamline`). Sequenced immediately after Stage 1A on frozen recognition logic; absorbs Stage 2a `backend-message-control`. Hardened via two-pass independent read-only Principal Architect reviews.

## Why

LumiTracker has grown organically across five projects (`LumiTracker`, `LumiTracker.OB`, `LumiTracker.Watcher`, `LumiTracker.Config`, `LumiTracker.Launcher`), an embedded Python 3.9 recognition backend (`watcher/`), card-maintenance scripts (`agent/scripts/`), and packaging scripts (`dev_assets/`). Full-repo static inspection confirmed tightly coupled structural bottlenecks across both frontend and backend:

1. **Inverted EXE-to-EXE project dependency:** `LumiTracker.OB.csproj` directly references `LumiTracker.csproj` (the main WPF executable) and hardcodes `assembly=LumiTrackerApp` across XAML views, while `OBGameWatcherProxy` constructs `new DeckViewModel(null, null)` to reuse deck-tracking state and `LumiTracker.csproj` triggers `PublishOB` post-publish.
2. **Global static god-singleton (`Configuration.cs`):** Referenced 355 times across 32 files, combining `static readonly` `MyDocuments\LumiTracker` paths, `Assembly.GetEntryAssembly()` install paths, an exclusive `error.log` lock, JSON/INI loading (reading public `DEBUG` before user config), card DB access, GUID creation, and `explorer.exe` invocation. This blocks isolated C# tests and concurrent worktree runs.
3. **Domain logic entangled with WPF threading and monoliths:** `CardList` / `ActionCardView` invoke `Application.Current.Dispatcher.Invoke` and `BindingOperations.SetBinding`; `BuildStats` mixes stats with WPF `ActionCardView` and Watcher's `SpinLockGuard`; `DeckViewModel.cs` (1,004 lines) mixes `config/decks.json`, `builds/<guid>/meta.json`, and `builds/<guid>/<YYYYMM>.json` I/O, statistics loading, and UI commands; `UpdateService.cs` (959 lines) mixes Gitee/GitHub HTTP, mirror probing, ZIP extraction, and WPF `Brush`/`Visibility`/dialog state.
4. **Fragile cross-language IPC and verified UI/OB defects (Stage 2a scope):** Startup TCP race against Annoy loading, unbounded `BeginErrorReadLine`, unserialized sends, per-chunk UTF-8 decoding, multiline `LogWarning(indent=2)` breaking line-by-line JSON parsing, modal `MessageBox.Show` blocking stderr consumption in `StartViewModel`, `TrackedCards.Add(card_ids)` leaking untracked cards in `DeckWindowViewModel`, `InitialDeck` causality race against `GameStart`/`MyDrawn`, raw fragmented OB GUID handshake, `OBServerService` parse-error buffer wipe, and synchronous OBS `File.Copy` on the socket loop.
5. **Python backend global singletons and mixed runtime/offline concerns:** Process-global `GTasks`, import-time CWD-relative `cfg` and `REGIONS`, import-time `feature.py:463` default threshold capture, `database.py` (662 lines) mixing read-only runtime loading with offline ANN/enum/image building and rewriting `assets/config.json`, WeMeet HSV margin-cropping embedded in `FrameManager`, and `CaptureBase` gating `InputManager.Tick()` on frame arrival.
6. **Hardcoded magic values, dev-key leakage in published `assets/`, brittle build/packaging paths, and zero C# tests:** External URLs, `DownloadTest` MD5, and `CardsToTrack` are hardcoded in source; `assets/config.json` ships dev keys (`DEBUG`, `DEBUG_SAVE`, `debug_dir`, `cards_dir`) and dev defaults requiring `publish_reset_config.py`; `package.py` misparses hyphenated worktree paths; `Directory.Build.props` couples all outputs to `SolutionDir` and app `OutputPath`; and the solution has no automated C# test project.

Executing this structural refactor **right after Stage 1A**—while recognition algorithms remain **100% frozen**—delivers clean modular boundaries, absorbs Stage 2a without double work, establishes automated C# + Python regression coverage, and gives Backend Roadmap Stages 2–5 a clean, isolated foundation.

## What Changes

- **Modular 8-project .NET solution with clean build/test isolation:**
  - Harden `Directory.Build.props` with `<RepoRoot>`, graph-wide test isolation (`-p:LumiTestBuild=true` redirecting all project outputs to `bin\tests\` and disabling `Config`/`Watcher` runtime junction hooks), and extend `.editorconfig` `RS0030=error` to `tests/`.
  - Keep `LumiTracker.Config` (injectable `IAppPaths`/`AppEnvironment` covering user root, install/assets root, app flavor, instance-scoped caches, and disposable logger; clean 2-tier public/private config overlay with shared constants accessor for both Main and OB; enums, regions, localization, logging, version; remove shell/UI leakage).
  - Add `LumiTracker.Core` (inherits `net8.0-windows10.0.17763.0`, `<UseWPF>false</UseWPF>`, zero WPF, plain models without `CommunityToolkit.Mvvm`/`Swordfish`): `.Abstractions`, `.Decks`, `.State` (including ordered `MatchEventCoordinator` handling conditional `InitialDeck` causality), `.Protocol` (frozen Stage 2a wire contract, bounded `BaseStream` reader, incremental UTF-8, framed OB handshake/transport), and `.Updating` (Phase 2A-lite updater core).
  - Add `LumiTracker.UI` (shared WPF class library): `.Controls`, `.Converters`, `.Services`, `.ViewModels`, eliminating `LumiTracker.OB`'s dependency on both `LumiTracker.csproj` and `LumiTracker.Watcher.csproj`. Keep Main-only `WindowSnapper`, `DeckStatisticsConverters`, and `CanvasWindowViewModel` in `LumiTracker`.
  - Keep `LumiTracker.Watcher` separate as the Win32/Python runtime adapter (preserving the clean seam for a future C# recognition backend).
  - Keep `LumiTracker` (thin Main WPF EXE), `LumiTracker.OB` (thin OB WPF EXE, verified for clean compilation), and `LumiTracker.Launcher` (C++20 `VersionSelector.exe`, untouched for full upgrade compatibility).
  - Add `tests/LumiTracker.Tests` (xUnit, strictly `<UseWPF>false</UseWPF>`; runtime WPF resource verification runs via a lightweight `--smoke-resources` mode in `LumiTrackerApp.exe` / `LumiTrackerOB.exe` under isolated paths) covering storage/install isolation, golden `config/decks.json` + `builds/<guid>/meta.json` + `builds/<guid>/<YYYYMM>.json` persistence fixtures, `CardList` `-1` placeholder behavior, protocol framing/UTF-8/fragmentation, conditional `InitialDeck` causality under delayed UI dispatch, synthetic IPC latency benchmarks, `Enums.cs <-> enums.py` whitelisted parity, owner-scoped static resource URI checks, `v1.3.14` upgrade artifact compatibility, and Stage 1A trace replay parity.
- **Python 3.9 backend structural cleanup (`src/LumiTracker.Watcher/watcher/`):**
  - Install missing-key defaults in `watcher/config.py` before removing dev keys from `assets/config.json`; fix `feature.py:463` call-time threshold resolution.
  - Split `database.py` into read-only `watcher/db/runtime.py` and offline `agent/scripts/build_database.py` with independent `--cards-dir`, `--assets-dir`, and `--repo-root` paths (never rewriting `assets/config.json`, never deriving enum paths from `cards_dir/..`, removing legacy `temp/` debug blocks and `exit(1)` calls, preserving a thin `watcher/database.py` shim).
  - Replace global `GTasks`, `cfg`, and `REGIONS` with `RuntimeContext` and instance-scoped `TaskRegistry`; migrate Stage 1A `watcher/test/pipeline/` seams cleanly (including updating `test_pipeline.py:108` from `mkdir` to zero-writes and adding an interleaved two-`FrameManager` isolation test); keep Stage 1A deterministic by ignoring personal `%Documents%\LumiTracker\config\config.json`.
  - Extract WeMeet HSV cropping into `watcher/capture/preprocess.py` (preserving/deferring the known Stage 2 `OnResize` missing-arg defect cleanly), preserve synchronous per-frame capture→engine scheduling, fix `winmm.timeEndPeriod(1)` cleanup, and decouple `CaptureBase` from `SessionController` + frozen Stage 2a framed NDJSON protocol.
  - Keep all recognition algorithms, thresholds, descriptors, and default regions **100% frozen** (verified via a two-run Stage 1A comparator `cicd/compare_runs.py` checking case membership, normalized semantic events/transitions, and p95 latency tolerance).
- **2-tier public + private configuration and constant extraction (published defaults pinned):**
  - Keep the exact existing 3 public files (`assets/config.json`, `assets/obconfig.json`, `assets/regions.json`) and 2 private/user override files (`%Documents%\LumiTracker\config\config.json`, `%Documents%\LumiTracker\ob\obconfig.json`)—zero new config files.
  - Pin shipped `assets/config.json` and `assets/obconfig.json` to exact **published** defaults (`closing_behavior: "Minimize"`, `show_ui_outside: false`, zero dev keys), retire `publish_reset_config.py`, and extract hardcoded URLs, `DownloadTest` MD5, `notices_url`, and `tracked_cards` into `assets/config.json` accessible to both Main and OB.
- **Feature module refactoring (unchanged external contracts):**
  - **Phase 2A-lite In-App Updater (`LumiTracker.Core.Updating`):** Async-safe file lock (`.update.lock`), `IReleaseFeedProvider` (`GiteeGitHubLegacyFeedProvider`), `IMirrorSelector` with losing-probe cancellation & ranked failover, `PackageDownloader`, staged `ReleaseInstaller` with pre-activation rollback, `LumiTracker.ini.bak`, deferred old-version cleanup across both Main and OB, and explicit `ActivatedDirectoryToken` for same-`InfoName` hotfixes (note: first release upgrading from `v1.3.14` MUST bump `InfoName`).
  - **Offline Card Pipeline & `cicd/` (`dev_assets/` -> `cicd/`):** Rename `dev_assets/` -> `cicd/`, harden `package.py` path/version parsing (`basename`, `--repo-root`, `--version`, `--iscc`, rejecting zero/ambiguous dirs) and quoted/isolated `PublishDir` forwarding in M1, add `cicd/compare_runs.py` and `_shared\` mutation guards, add `--cards-dir`/`--updates-dir`/`--dry-run` and full CSV+image transactional rollback to `update_cards_db.py`, add `cicd/worktree_init.ps1` and `cicd/verify.ps1`, and update `AGENTS.md`.

## Capabilities

### New Capabilities

- `code-structure-refactor`: Modular 8-project C# solution, decoupled Python 3.9 backend runtime, 2-tier public/private config with full environment/storage isolation, Phase 2A-lite updater core, transactional offline card tooling, `cicd/` verification/packaging scripts, bare-root worktree workflow, and agent commit governance.

### Modified / Absorbed Capabilities

- Absorbs and delivers [Stage 2a (`backend-message-control`)](../backend-message-control/proposal.md) across Milestones 1–3 on frozen recognition logic (including synthetic end-to-end IPC latency measurements).
- Preserves and migrates [Stage 1A (`backend-test-pipeline`)](../backend-test-pipeline/proposal.md) as the mandatory Python recognition semantic (`compare`) and latency (`perf-compare`) gate.

## Scope, Boundaries, and Non-Goals

- **Frozen recognition logic:** No tuning of recognition thresholds, feature descriptors, ANN indexes, region coordinates, or Stage 2–5 algorithm bug fixes (including the deferred WeMeet `OnResize` defect). Those proceed cleanly on top of this refactored architecture after Milestones 1–4 merge.
- **Unchanged external & user contracts (100% end-user transparent):** Gitee/GitHub release feed & `Package-*.zip` layout, `LumiTracker.ini`, `VersionSelector.exe`, Yatta API, `%Documents%\LumiTracker\` config/`decks.json`/`builds/<guid>/meta.json`/`builds/<guid>/<YYYYMM>.json`/GUID formats, and OBS export format remain backward-compatible; verified via an explicit `v1.3.14` upgrade exercise against a distinct simulated target `InfoName` (Patch-only upgrade applies when installed Assets/Python IDs match preserved release baselines).
- **OB verification priority:** `LumiTracker.OB` is decoupled from `LumiTracker` and `LumiTracker.Watcher`, receives its Stage 2a protocol/disk-writer fixes, and is verified for clean compilation (Debug & Release x64); full interactive OB runtime testing is deferred by maintainer decision.
- **Launcher & Release CD upload automation:** `LumiTracker.Launcher` remains untouched (no `LUMITRACKER_DATA_ROOT` override or boot-time auto-rollback in Phase 1). Automated GitHub/Gitee release upload CD remains a later phase built on top of `cicd/`.

## Review Checkpoints and Autonomous Execution Model

1. **Checkpoint 1 (Completed):** Stage 1A finished and committed cleanly (`develop @ 70cd936` and `cards @ 10bf3ee`).
2. **Checkpoint 2 (Completed):** Maintainer approved this OpenSpec architecture, reverted stray `CHANGELOG.md`, and verified the bare-root worktree conversion (`<LumiTracker-bare-root>/{.git,_shared,develop}` with full relative pointers under `repositoryformatversion = 0`) plus initial smoke tests (MSBuild Debug x64, Python imports, Stage 1A `validate`/`fast`).
3. **Autonomous Execution (Linear 4-PR Pipeline, Completed):** `develop` was untouched during branch work. The Lead Architect captured the pre-refactor Stage 1A `--suite all --benchmark --repeat 3` baseline, then orchestrated worker runs through:
   - **M1 (`refactor/m1-foundation`)** ->
   - **M2.0 (Wire Contract Freeze) -> M2A ‖ M2B -> M2 (`refactor/m2-backend-ipc`)** ->
   - **M3 (`refactor/m3-wpf-ob`)** ->
   - **M4 (`refactor/m4-features-tools`, sequentially on top of M3; internal C# updater ‖ Python card tooling parallelizable behind disjoint file ownership)**.
4. **Final Review (4 Linear PR Merges):** Maintainer reviews the 4 linear stacked PR branches (`refactor/m1-foundation` -> `refactor/m2-backend-ipc` -> `refactor/m3-wpf-ob` -> `refactor/m4-features-tools`) and merges each into `develop` with `--no-ff` (preserving original `ai-agent` commit authors), keeping `develop` buildable and runnable after every merge.

See [architecture design](design.md), [milestone tasks](tasks.md), and [normative requirements](specs/code-structure-refactor/spec.md).
