# Design: Whole-System Code Structure Refactor

Status: finalized high-level architecture specification hardened via Pass 1 + parallel Warm/Cold Pass 2 GPT-6 Astra High read-only reviews. Frozen contracts for Milestones 1–4. No production source code is modified by this document.

## 1. Whole-System Target Architecture

### 1.1 C# Solution Dependency Graph (8 Projects)

```text
                       ┌──────────────────────┐
                       │ LumiTracker.Launcher │  (C++20 VersionSelector.exe, unchanged)
                       └──────────▲───────────┘
                                  │ (build order / copy only)
       ┌──────────────────────────┴───────────────────────────┐
       │                                                      │
┌──────┴────────────┐                               ┌─────────┴──────────┐
│   LumiTracker     │ (Main WPF EXE)                │   LumiTracker.OB   │ (OB WPF EXE)
│ - Main Views/VMs  │                               │ - OB Views/VMs     │
│ - WindowSnapper   │                               │ - Async OBS Writer │
│ - GameWatcher     │                               │                    │
└────┬─────────┬────┘                               └────┬──────────┬────┘
     │         │                                         │          │
     │    ┌────▼─────────────────────────────────────────▼────┐     │
     │    │            LumiTracker.UI (NEW WPF Lib)           │     │
     │    │  .Controls  .Converters  .Services  .ViewModels   │     │
     │    └────────────────────────┬──────────────────────────┘     │
     │                             │                                │
┌────▼──────────────┐       ┌──────▼──────────────────────┐         │
│LumiTracker.Watcher│──────►│   LumiTracker.Core (NEW)    │◄────────┘
│ (Win32 + Python   │       │  UseWPF=false, plain models │
│  runtime adapter; │       │  .Abstractions  .Decks      │
│  future C# seam)  │       │  .State  .Protocol .Updating│
└────────┬──────────┘       └──────────────┬──────────────┘
         └────────────────► ┌──────────────▼──────────────┐
                            │     LumiTracker.Config      │
                            │  IAppPaths, AppEnvironment, │
                            │  2-tier Config, Shared      │
                            │  Constants, Enums, Regions, │
                            │  Localization, Logger       │
                            └─────────────────────────────┘

tests/LumiTracker.Tests (NEW xUnit, strictly UseWPF=false, bin\tests\) ──► Config + Core + Watcher
(Runtime WPF resource smoke runs via `--smoke-resources` in Main/OB EXEs under isolated paths)
```

### 1.2 Hard Dependency & Build Isolation Rules

1. **`Directory.Build.props` & `.editorconfig` contract (landed in M1):**
   - Define `<RepoRoot>$(MSBuildThisFileDirectory)</RepoRoot>` and replace remaining `$(SolutionDir)` dependencies inside `.csproj` hooks (`Config`, `Watcher`, `LumiTracker`, `LumiTracker.OB`) so both `msbuild LumiTracker.sln` and direct `dotnet test` / `dotnet build` resolve paths identically.
   - All C# projects inherit `<TargetFramework>net8.0-windows10.0.17763.0</TargetFramework>` from `Directory.Build.props`. Non-WPF libraries (`Config`, `Core`, `Watcher`, `Tests`) set `<UseWPF>false</UseWPF>` and MUST NOT reference WPF assemblies (`PresentationCore`, `PresentationFramework`, `WindowsBase`).
   - **Graph-wide test-build isolation (avoids `Directory.Build.props` pre-project evaluation trap):** Define a global MSBuild property `LumiTestBuild` (passed as `-p:LumiTestBuild=true` on `dotnet test`). When `'$(LumiTestBuild)' == 'true'`, `Directory.Build.props` redirects **all** projects in the build graph (test project AND referenced `Config`/`Core`/`Watcher` projects) to `<OutputPath>$(RepoRoot)bin\tests\$(Platform)\$(Configuration)\$(MSBuildProjectName)\</OutputPath>` and `<BaseIntermediateOutputPath>$(RepoRoot)bin\obj-tests\$(MSBuildProjectName)\</BaseIntermediateOutputPath>`, and sets `<CreateRuntimeJunctions>false</CreateRuntimeJunctions>` (gating **both** `LumiTracker.Config.csproj` and `LumiTracker.Watcher.csproj` PreBuild junction targets!). Standard test command: `dotnet test tests/LumiTracker.Tests/LumiTracker.Tests.csproj -p:Configuration=Debug -p:Platform=x64 -p:LumiTestBuild=true`.
   - Extend `.editorconfig` `RS0030 = error` (`Microsoft.CodeAnalysis.BannedApiAnalyzers`) to cover `tests/` as well as `src/`.
2. **`LumiTracker.Config`:** Zero project references, `<UseWPF>false</UseWPF>`. Owns `IAppPaths`, `AppEnvironment`, `Configuration`, shared constants accessor, `Enums`, `Regions`, `Lang` (`Lang.Designer.cs` is pure `System.Resources`, not WPF), `Logger`, `AppVersion`. Move `RevealInExplorerAsync` (`explorer.exe`) out to `LumiTracker.UI`.
3. **`LumiTracker.Core`:** `<UseWPF>false</UseWPF>`, depends **only** on `LumiTracker.Config`. Plain C# models only—**no** `CommunityToolkit.Mvvm`, **no** `Swordfish.NET.CollectionsV3`, **no** WPF `Dispatcher`/`Brush`/`Visibility`/`BindingOperations`/`Application.Current`.
4. **`LumiTracker.Watcher`:** Kept **separate** from `LumiTracker.Core` (`<UseWPF>false</UseWPF>`, retains Win32/WinRT `Windows.Foundation.Metadata` & Job Objects). Implements `LumiTracker.Core.Abstractions` (`IRecognitionBackend`, `IBackendTransport`), owns `ProcessWatcher`, `PythonBackend`, Python `watcher/`, and gated PreBuild `python`/`watcher` junctions (`Condition="'$(CreateRuntimeJunctions)' == 'true'"`).
5. **`LumiTracker.UI`:** `<UseWPF>true</UseWPF>`, depends **only** on `LumiTracker.Core` and `LumiTracker.Config`. Owns `ObservableObject`/`Swordfish` presentation wrappers, shared controls, dialogs, converters, localization markup, shared services, and shared overlay ViewModels.
6. **`LumiTracker.OB`:** `<UseWPF>true</UseWPF>`, depends **only** on `LumiTracker.UI`, `LumiTracker.Core`, and `LumiTracker.Config`. **MUST NOT** reference `LumiTracker.csproj` or `LumiTracker.Watcher.csproj`.
7. **`LumiTracker` (Main WPF EXE):** Composes `LumiTracker.UI`, `LumiTracker.Core`, `LumiTracker.Watcher`, `LumiTracker.Config`, and `LumiTracker.Launcher`. Retains Main-only `WindowSnapper` (OB does not snap to the Genshin window) and Main composition root.

### 1.3 C# Symbol Ownership & Type-Level Split Table

Because existing models mix persistence, statistics, WPF bindings, and Watcher locks, extraction to `Core` and `UI` MUST split types explicitly (not move files blindly):

| Existing Symbol / File | Target Owner | Concrete Split / Refactor Rule |
| --- | --- | --- |
| `Configuration`, `IAppPaths`, `AppEnvironment`, `Enums*`, `Regions`, `Lang*`, `Logger`, `AppVersion` | `LumiTracker.Config` | `IAppPaths` & `AppEnvironment` live solely in `Config`. Remove `RevealInExplorerAsync` to `LumiTracker.UI`. |
| `SpinLockGuard` (`LumiTracker.Watcher`) | Retired from domain / kept local to Watcher if needed | Replace `SpinLockGuard` in `DeckData`/`DeckRepository` with `SemaphoreSlim` (zero `Core -> Watcher` edge). |
| `DeckUtils` (`DecodeShareCode`, `EncodeShareCode`, `ActionCardCompare`, `CharacterIdsToKey`, `GetActualDeckName`) | `LumiTracker.Core.Decks` | Change `GetActualDeckName` signature to accept `int[] characterIds` / `DeckBuildData` instead of WPF-coupled `BuildStats`. |
| `DeckInfo`, `BuildEdit`, `DuelRecord`, `MatchupStats` (`DeckData.cs`), `config/decks.json`, `builds/<guid>/meta.json`, & `builds/<guid>/<YYYYMM>.json` I/O | `LumiTracker.Core.Decks` | Plain persistence DTOs (`DeckInfoData`, `BuildEditData`, `DuelRecord`, `MatchupStatsData`) preserving exact legacy JSON serialization: flattened `DeckInfo`+`BuildEdit` in `config/decks.json`, `builds/<guid>/meta.json`, 6-digit `builds/<guid>/<YYYYMM>.json` (`DeckViewModel.cs:308`, `DeckData.cs:406`), custom date converter, and `DeckUtils.cs:375` GUID hash. `DeckRepository` (instance-scoped cache, no static cache) & `DeckStatsCalculator` own disk I/O & aggregation. |
| `BuildStats` (`ActionCardView` lists), `CardList`, `ActionCardView` | Split: `LumiTracker.Core.State` + `LumiTracker.UI.ViewModels` | Pure `CardCollection` & `MatchSessionState` in `Core.State` (handling unknown `-1` placeholder removal, duplicates, `KeepZero`, timestamp order, and `TrackedCards` filtering). WPF `CardListViewModel` / `ActionCardView` / `BuildStatsViewModel` wrap `Core` state in `UI` via `Dispatcher.InvokeAsync`. |
| `GameEventMessage`, typed event payloads, `IGameEventSource`, `IInitialDeckSender`, `IDeckSummaryProvider`, `IDuelRecordSink`, `MatchEventCoordinator` | `LumiTracker.Core.Protocol` & `.State` | Move `GameEventMessage` out of `LumiTracker.Watcher` into `Core.Protocol` so `OBServerService` and `UI` drop Watcher refs. Shared `DeckWindowViewModel` (in `UI`) depends only on `Core` state + `IGameEventSource` + optional `IDeckSummaryProvider` / `IDuelRecordSink` (null/no-op in OB, eliminating concrete `DeckViewModel` and `GameWatcher` refs!). |
| `OBClientService`, framed `OBTransport` codec | `LumiTracker.Core.Protocol` | Preserves existing OB wire format (**GUID + 1-byte ack + NDJSON `GameEventMessage`**) while fixing fragmented GUID reads, incremental UTF-8, and parse-error buffer wipe across Main (`OBClientService`) and OB (`OBServerService`). |
| `UpdateService`, `UpdateContext`, `ReleaseMeta`, `AttachMeta` | Split: M3 mechanical move to `LumiTracker.UI` -> M4 logic to `LumiTracker.Core.Updating` | M3 moves `UpdateContext`/dialog contract into `LumiTracker.UI` so `StyledContentDialogService` compiles standalone in M3. M4 replaces the engine internals with `Core.Updating` (`IReleaseFeedProvider`, `IMirrorSelector`, `PackageDownloader`, `ReleaseInstaller`, `UpdateCoordinator`). |
| `WindowSnapper`, `DeckStatistics`, `DeckItem`, `DeckStatisticsConverters`, `CanvasWindowViewModel` | `LumiTracker` (Main EXE) | Main-only presentation types remain in `LumiTracker` (not used by OB). `CanvasWindowViewModel` switches from Watcher's `GameEventHook` to Core's `IGameEventSource`. |
| `ActionCardViewListItem`, `AvatarsView`, `DeckWindow*` controls, Dialogs, shared `Helpers/Converters/*` (excluding `DeckStatisticsConverters`), `LocalizationExtension`, `MarkdownParser`, `AppSingleInstanceGuard`, `ApplicationHostService`, `ApplicationThemeService`, `LocalizationService`, `PageService`, `StyledContentDialogService`, `RevealInExplorerAsync` | `LumiTracker.UI` | Shared across Main and OB. Global `Usings.cs` MVVM usings stay in `UI`/apps, never in `Core`. `AppSingleInstanceGuard` supports optional `LUMITRACKER_INSTANCE_ID` env suffix for isolated smoke runs. |

### 1.4 Python 3.9 Backend Architecture (`src/LumiTracker.Watcher/watcher/`)

All Python runtime code MUST remain **Python 3.9 compatible** and add **zero new third-party runtime dependencies** (preserving `Package-Python` reuse).

```text
src/LumiTracker.Watcher/watcher/
├── context.py              # RuntimeContext (merged config, RegionTable, clock, event_sink, db)
├── config.py               # Missing-key defaults (M1), 2-tier public/user overlay, legacy cfg facade
├── regions.py              # RegionTable instance + legacy REGIONS facade
├── clock.py                # Existing injectable clock seam (preserved)
├── enums.py                # Shared protocol/system enums (whitelisted parity test with Enums.cs)
├── _enums_gen.py           # Auto-generated card IDs (never hand-edited)
├── image_io.py             # Runtime-safe LoadImage/SaveImage (decoupled from offline DB builder!)
├── db/
│   ├── __init__.py
│   └── runtime.py          # Read-only CardDatabase & AnnIndexStore (ZERO mkdir/writes, ZERO cards/, ZERO exit(1))
├── database.py             # Thin compatibility shim (runtime Database + explicit CLI forward to build_database.py)
├── protocol/               # Stage 2a unified control & framed transport (frozen in M2.0!)
│   ├── __init__.py
│   ├── schema.py           # Versioned envelope, command/ack/event/telemetry/lifecycle codecs
│   ├── transport.py        # Framed NDJSON, max-frame guard, incremental UTF-8, bounded queues
│   └── session.py          # SessionController (CaptureTest/start/pause/step/resume/status/stop)
├── capture/
│   ├── base.py             # Pure IFrameSource (idempotent winmm.timeEndPeriod; synchronous frame callback)
│   ├── bit_blt.py          # BitBlt frame producer
│   ├── windows_capture.py  # Windows.Graphics.Capture frame producer
│   └── preprocess.py       # Extracted WeMeetContentCropper (moved out of FrameManager)
├── engine/
│   ├── match_state.py      # Explicit MatchState dataclass (round, turn, card backs, characters)
│   ├── task_registry.py    # Instance-scoped TaskRegistry (replaces global GTasks singleton)
│   └── frame_manager.py    # Pure frame/state coordinator using RuntimeContext + TaskRegistry
├── states/                 # Game states using ctx/task_registry (algorithms frozen)
├── tasks/                  # Recognition tasks using ctx/event_sink (algorithms frozen)
├── feature.py              # Call-time threshold resolution (fixes import-time default at :463; algorithms frozen)
├── stream_filter.py        # Temporal filters (algorithms frozen)
├── window_watcher.py       # Thin entrypoint wiring SessionController + IFrameSource + FrameManager
└── test/pipeline/          # Stage 1A v2 migrated cleanly onto RuntimeContext/TaskRegistry/CardDatabase
```

**Capture Scheduling & Frozen-Bug Policy:**
- **Synchronous per-frame capture→engine handoff:** Capture callbacks invoke `FrameManager.OnFrameArrived` synchronously in resize-before-frame order (no lossy async frame buffer that could alter temporal voting/recognition). Command transport reads on its dedicated reader thread and applies control commands at explicit frame boundaries or immediately when paused/idle so `status` and `stop` remain bounded even with zero incoming frames.
- **Explicit deferred defect policy:** The known missing-`ratio_type` call in WeMeet cropping (`src/LumiTracker.Watcher/watcher/frame_manager.py:130` vs. `src/LumiTracker.Watcher/watcher/states/base.py:63`) is explicitly **preserved/deferred to Stage 2** per `agent/openspec/backend-optimization-roadmap.md:17`. Moving the cropper must not silently alter recognition behavior; add synthetic capture-source unit tests covering lifecycle, resize-before-frame ordering, pause/resume, and idempotent `timeEndPeriod` cleanup.

---

## 2. Subsystem Designs

### 2.1 Configuration Architecture (2-Tier Public + Private, Pinned to Published Defaults)

Zero new config files are invented—the refactor cleans and reuses the **exact existing 3 public + 2 private/user files**:

| File | Visibility | Shipped? | Responsibility |
| --- | --- | --- | --- |
| `assets/config.json` | **Public** (tracked, read-only) | Yes (`Package-Patch`) | Main **published** release defaults, frozen engine CV parameters, and **shared app constants** (`update_feeds`, `download_test_md5`, `notices_url`, `tracked_cards`) readable by **both** Main and OB. Zero dev keys (`DEBUG`, `DEBUG_SAVE`, `debug_dir`, `cards_dir` removed). |
| `assets/obconfig.json` | **Public** (tracked, read-only) | Yes (`Package-Patch`) | OB **published** release defaults (`closing_behavior: "Minimize"`, `port: 25251`, `max_tracked_tokens: 3`, etc.). Zero dev keys (`DEBUG` removed). |
| `assets/regions.json` | **Public** (tracked, read-only) | Yes (`Package-Patch`) | Aspect-ratio ROI coordinates (unchanged). |
| `%Documents%\LumiTracker\config\config.json` | **Private / User** (machine-local) | No | User preferences **and** local developer overrides (`"DEBUG": true`, `"DEBUG_SAVE": true`, `"debug_dir"`), read via one shared `UserOverride -> PublicDefault` overlay in **both** C# and Python. Unknown user keys preserved on save. |
| `%Documents%\LumiTracker\ob\obconfig.json` | **Private / User** (machine-local) | No | OB user preferences and optional OB `"DEBUG": true` override over `assets/obconfig.json`. Unknown user keys preserved on save. |
| `<InstallRoot>\LumiTracker.ini` | Runtime install metadata | Generated | Unchanged launcher/update INI (`Version`, `Console`, `Patch`, `Assets`, `Python`). |

#### Before / After Shipped Defaults Table (Retiring `publish_reset_config.py`)

| Key | Old Source `assets/*.json` | Old Published (`publish_reset_config.py`) | **New Shipped `assets/*.json`** |
| --- | --- | --- | --- |
| `DEBUG` | `true` | `false` | **Removed** (code default `false`; dev sets in `%Documents%\LumiTracker\config\config.json`) |
| `DEBUG_SAVE` | `false` | `false` | **Removed** (code default `false`) |
| `debug_dir` | `"temp"` | `"temp"` | **Removed** (code default `"temp"`) |
| `cards_dir` | `"cards"` | `"cards"` | **Removed** (offline CLI `--cards-dir`, default `./cards`) |
| `closing_behavior` (Main & OB) | `"Quit"` | `"Minimize"` | **`"Minimize"`** (matches published default!) |
| `show_ui_outside` (Main) | `true` | `false` | **`false`** (matches published default!) |
| `frame_limit`, `lang`, `theme`, `client_type`, `capture_type`, `show_closing_dialog`, `check_updates_on_startup`, `subscribe_to_beta_updates`, `update_retries`, engine CV params, OB params | Same as published | Same | **Unchanged** |
| `update_feeds`, `notices_url`, `tracked_cards` | Hardcoded in C# | Hardcoded in C# | **Added to `assets/config.json`** (exposed via shared read-only constants accessor to both Main & OB!) |

#### Full Environment & Test Isolation (`IAppPaths` / `AppEnvironment`)
- **`IAppPaths` / `AppEnvironment` (`LumiTracker.Config`):** Injectable container holding `UserDataRoot` (default `%Documents%\LumiTracker`, overridable via `LUMITRACKER_DATA_ROOT`), `AppDir`, `InstallRoot`, `AssetsDir`, `AppFlavor` (`Main` | `OB` | `Test`), `AppVersion`, instance-scoped GUID & region caches (eliminating static `Configuration._guid` and one-time `RegionUtils` static state leakage across tests), and disposable logger lifetime. Eliminates `Assembly.GetEntryAssembly()` `testhost` failures and shared-singleton pollution across unit tests.
- **Initialization Order & M1 Safety Fix:** `Configuration` MUST load `_userConfig` **before** reading `DEBUG` to configure log level (defaulting to `false` if absent/null/malformed). In M1, `watcher/config.py` MUST supply safe missing-key defaults (`DEBUG=False`, `DEBUG_SAVE=False`, `debug_dir="temp"`, `cards_dir="cards"`) AND `database.py:617–618` MUST stop rewriting `assets/config.json` **before** dev keys are deleted from `assets/config.json`. Cross-language C#→Python user-config overlay propagation via `init.json` lands cleanly in M2.
- **Stage 1A Determinism Rule:** Stage 1A offline runner (`watcher/test/pipeline/`) MUST load only public `assets/config.json` (+ explicit case overrides) and **ignore** `%Documents%\LumiTracker\config\config.json` so developer local overrides never skew offline recognition parity. Pass `ctx` through `feature.py` & `stream_filter.py` and replace global monkeypatching in `pipeline/backend.py:81–107` with a simple per-instance observer hook on `FrameManager`/`TaskBase`.
- **Launcher Boundary:** `LumiTracker.Launcher` (`Launcher.cpp`) is untouched in Phase 1 and explicitly excluded from `LUMITRACKER_DATA_ROOT`.

### 2.2 Frozen Wire Contract & Causal Event Sequencing (M2.0 → M2A ‖ M2B)

Before branching M2A (Python) and M2B (C#) in parallel, **M2.0** commits an exact frozen wire specification under `agent/openspec/changes/code-structure-refactor/protocol-contract.md` (obeying `AGENTS.md` OpenSpec-location rules) + shared golden byte fixtures (`tests/fixtures/protocol_vectors.json`) defining:
- **Versioned NDJSON envelope & `init.json` schema:** `protocol_version` (int `1`), `session_id` (UUID string), `kind` (`command` | `ack` | `event` | `telemetry` | `diagnostic` | `lifecycle`), monotonic `seq` (uint64 per session for emitted events), `request_id` (UUID string for command/ack correlation), `ts_ms` (monotonic/source ms), `payload` (object), optional `error` (`{code, message}`), stale-session rejection & sequence-gap handling on Python↔C# Watcher channel, plus exact `init.json` fields (including `user_config_path`).
- **Strict input-buffer byte bound BEFORE line accumulation:** Replace `Process.BeginErrorReadLine()` in `PythonBackend` with a single bounded chunk reader over `StandardError.BaseStream` + `System.Text.Decoder` (incremental UTF-8) enforcing a hard max frame size (`64 KiB`) before accumulating a line; mirror with `codecs.getincrementaldecoder("utf-8")` + max-line guard in Python and `OBServerService`. Never emit pretty-printed multiline JSON (`indent=2`) on the protocol stream.
- **Valid, deadlock-free startup sequence (fixing `BaseStream` timing):**
  1. Register C# consumer handlers, bounded queues, and a `ready` completion signal (`TaskCompletionSource`).
  2. Call `process.Start()`.
  3. Immediately start the single bounded `StandardError.BaseStream` pump (never combined with `BeginErrorReadLine`).
  4. Python loads engine + binds TCP listener, then emits `{"protocol_version":1,"kind":"lifecycle","payload":{"event":"ready","port":<port>,"capabilities":[...]}}` on `stderr`.
  5. C# awaits validated `ready` (with timeout/cancellation), connects TCP, then emits `WindowWatcherStart` and begins recognition.
- **Unified commands (`CaptureTest`, `start`, `pause`, `step`, `resume`, `status`, `stop`):** Separate `accepted` and `applied`/`completed` acks, `request_id` idempotency per session, bounded queue count/bytes with explicit backpressure/error policy (only disposable telemetry like `LogFps` may coalesce/drop with counters; never silently drop gameplay events).
- **OB Handshake & Conditional Causal `InitialDeck` Ordering:**
  - Keep existing OB wire format (**GUID + 1-byte ack + NDJSON `GameEventMessage`**) backward-compatible while fixing fragmented GUID reads, incremental UTF-8, and parse-error buffer wipe (no over-engineered mixed-version OB negotiation matrix).
  - **`MatchEventCoordinator` (`LumiTracker.Core.State`):** Single ordered semantic event sequencer consuming Watcher events (single producer for `InitialDeck`—removing duplicate sending from `GameWatcher`/`DeckWindowViewModel`). **Never** stalls `MyDrawn` or other gameplay events waiting for `MyCharacters` or a deck match; **when** `MyCharacters` arrives and matches a saved deck, deck matching runs synchronously inside the sequencer against an immutable deck snapshot and enqueues `InitialDeck` **before** subsequent events are processed. Late or duplicate `InitialDeck` after cards were already drawn/initialized is handled cleanly without resetting active draw state.

### 2.3 Phase 2A-Lite Updater Lifecycle, Concurrency, and Hotfix Contract (M4)

Keeping Phase 2A-lite simple (no WAL crash-recovery journal) while closing every real concurrency/hotfix hazard:
- **Async-Safe File Lock:** Acquire an exclusive file lock (`<InstallRoot>\.update.lock` with `FileShare.None`) across Main and OB during staging, activation, and cleanup (avoids thread-affine named `Mutex` issues across `await` boundaries).
- **Pre-Activation Rollback & State Machine:**
  1. `Discover` (`IReleaseFeedProvider` — `GiteeGitHubLegacyFeedProvider` preserving exact Gitee/GitHub/`Package-*.txt`/`PatchN.md` contract) ->
  2. `ProbeMirrors` (`IMirrorSelector` with `CancellationTokenSource` canceling losing probes + ranked fallback chain) ->
  3. `Download` (`PackageDownloader` with `CancellationToken`, progress, per-package mirror failover, MD5 checksum) ->
  4. `Stage` (extract & copy reused Assets/Python into `<InstallRoot>\.staging-<ver>-<guid>\` and verify complete file layout before touching live files) ->
  5. `Activate` (single commit point = `LumiTracker.ini` swap):
     - **Distinct `InfoName` (standard/beta bump — REQUIRED for the first upgrade from `v1.3.14` because old `v1.3.14` extracts without overwrite into `LumiTrackerApp-<InfoName>`!):** Move staging dir to `LumiTrackerApp-<InfoName>\`, copy `VersionSelector.exe`/`Utils.bat` with `.bak` backup, back up `LumiTracker.ini` -> `LumiTracker.ini.bak`, and atomically replace `LumiTracker.ini` (temp file + `File.Move(..., overwrite: true)`). On any failure before `LumiTracker.ini` swap, clean `.staging-*` and restore `.bak` files cleanly.
     - **Future same-`InfoName` hotfix (`PatchNumber > 0`, installed by the refactored updater):** Compute explicit `ActivatedDirectoryToken` (`<InfoName>-Patch<N>`), stage into `LumiTrackerApp-<ActivatedDirectoryToken>\`, write `Version = <ActivatedDirectoryToken>` in `LumiTracker.ini` (matching `Launcher.cpp:417`), AND pass `ActivatedDirectoryToken` in `updated_to` so `OB/App.xaml.cs:135` restarts into the exact same hotfix directory!
  6. `Cleanup` (unified & deferred): Replace all existing startup cleanup call sites (`MainWindow.xaml.cs:106` & `OBMainWindow.xaml.cs:107`) with one shared `ReleaseInstaller.CleanupObsoleteVersions()` that removes `.staging-*` leftovers and obsolete versions ONLY after the new version starts cleanly, **retaining the immediately preceding version directory + `LumiTracker.ini.bak`** (automatic boot-time rollback in `Launcher.cpp` remains out of scope for Phase 2A-lite).

### 2.4 Shared WPF Layer (`LumiTracker.UI`), Resource Ownership, and `cicd/` Tooling

- **Scoped Resource & URI Audit (M3 — preserving `<UseWPF>false</UseWPF>` on `LumiTracker.Tests`):** Categorize every URI by owner:
  1. **UI Embedded Assets (`LumiTracker.UI`):** Explicit `pack://application:,,,/LumiTracker.UI;component/...`
  2. **External Runtime Images (`ImageConverters.cs:21`):** Preserve `pack://siteoforigin:,,,/...` (MUST NOT be rewritten!)
  3. **Localization Satellites (`LumiTracker.Config`):** Bound to `LumiTracker.Config`'s `Lang` ResourceManager.
  - Validate with **both** an owner-scoped static audit in `LumiTracker.Tests` **and** a lightweight `--smoke-resources` CLI mode in `LumiTrackerApp.exe` / `LumiTrackerOB.exe` (launched under isolated `LUMITRACKER_DATA_ROOT` + `LUMITRACKER_INSTANCE_ID`) that instantiates WPF ResourceDictionaries & shared controls and exits 0.
- **`dev_assets/` -> `cicd/` (M1):**
  ```text
  cicd/
  ├── wheels/                      # Local Python 3.9 wheels (annoy, windows_capture) + get-pip.py
  ├── packaging/
  │   ├── package.py               # Uses os.path.basename(app_dir) (fixes hyphen worktree bug!),
  │   │                            # explicit --repo-root / --version / --iscc, rejects zero/ambiguous dirs,
  │   │                            # accepts concrete --python-baseline file path, propagates ISCC exit code
  │   ├── setup.iss                # Inno Setup definition
  │   ├── package_full.bat
  │   ├── package_patch_only.bat
  │   ├── README.txt
  │   └── info.bat
  ├── setup_python.bat             # Rejects _shared\ junction mutation unless --allow-shared-write
  ├── worktree_init.ps1            # Clears Hidden/ReadOnly, writes BOTH relative pointers (v0), verifies/attaches junctions
  ├── compare_runs.py              # Two-run Stage 1A semantic parity & latency regression gate (~80 lines)
  └── verify.ps1                   # Unified local & CI gate (MSBuild Debug+Release x64, dotnet test -p:LumiTestBuild=true, parity, Stage 1A)
  ```
- **Offline Card Pipeline (`agent/scripts/`):**
  - `build_database.py` accepts independent `--cards-dir`, `--assets-dir`, and `--repo-root` (never derives enum output from `cards_dir/..`, never mutates `assets/config.json`, refuses `_shared\` writes unless `--allow-shared-write`).
  - `fetch_cards_data.py` and `update_cards_db.py` accept explicit `--cards-dir` and `--updates-dir` CLI overrides so fixture tests in `agent/temp/` never resolve `_shared/cards`. `update_cards_db.py` computes a complete planned write set first; `--dry-run` mutates zero files; apply stages and rolls back **both** CSVs and created/overwritten PNG art on any mid-batch error; preserves existing workbook/artifact-order human checkpoints in `agent/scripts/README.md`.

---

## 3. End-User Transparency & `v1.3.14` Compatibility Matrix

| User Touchpoint | Preserved Contract | Verification Gate |
| --- | --- | --- |
| Auto-upgrade (`v1.3.14` -> Refactored) | Unchanged Gitee API, GitHub `Packages`/`Packages-Beta`, `Package-*.txt`, `PatchN.md`, `DownloadTest`, `LumiTracker.ini`, `VersionSelector.exe`. **First refactor release MUST bump `InfoName` (not `PatchNumber`-only)** because old `v1.3.14` extracts without overwrite. | Isolated M4 artifact + old-client extract gate under `agent/temp/` using a distinct simulated version (`1.3.15`) and concrete `--python-baseline` resolved from `develop\publish\`: verifies v1.3.14 `Split('-')` parser, non-overwrite extraction, reused Python ID (Patch-only when installed Assets/Python IDs match baselines), and complete presence of `LumiTrackerApp.exe`, `LumiTrackerOB.exe`, `LumiTracker.Core.dll`, `LumiTracker.UI.dll`, `.deps.json`, `.runtimeconfig.json`, `zh-HANS`/`ja-JP` satellites, `watcher/`, `assets/`, `VersionSelector.exe`, `Utils.bat`. |
| User Settings & Deck Data | `%Documents%\LumiTracker\config\config.json`, `config\decks.json` (flattened `DeckInfo`+`BuildEdit`), `builds\<guid>\meta.json`, `builds\<guid>\<YYYYMM>.json`, `ob\obconfig.json`, `GUID.txt` | Golden load/save fixtures generated from legacy serializers + unknown-key preservation tests in `LumiTracker.Tests`. |
| Recognition & UI Behavior | Frozen recognition algorithms/thresholds, published defaults (`Minimize`, `show_ui_outside: false`), existing localization | `cicd/compare_runs.py` (two-run exact case/event/transition parity + explicit p95 latency regression gate) + pre/post-M2 synthetic IPC latency tests (explicitly labeled synthetic transport coverage). |

---

## 4. Worktree, Parallel Ownership, and Git Governance

### 4.1 Bare-Root Worktree Layout & `_shared/` Mutation Boundary

Using Windows Git `2.56.1` + WSL Git `2.50.1` with `repositoryformatversion = 0` (never enabling `worktree.useRelativePaths = true`) and full relative pointers in both `<name>\.git` and `.git\worktrees\<name>\gitdir`:

```text
<LumiTracker-bare-root>\
├── .git\                    # Shared bare Git database (core.bare=true, HEAD -> refs/heads/_bare)
├── _shared\                 # Shared local/private inputs (treated as IMMUTABLE during refactor!)
│   ├── cards\               # Private nested Git repo (source CSVs, art, testcases/media)
│   ├── assets_images\       # Ignored runtime images (avatars/, snapshots/, costs/, empty.png)
│   └── python_env\          # Ignored Python 3.9 installed Lib/ and Scripts/
├── develop\                 # Primary worktree (ALWAYS clean/buildable/untouched; keeps publish/, temp/, agent/temp/, .vscode/)
├── refactor-m1-foundation\  # PR #1 worktree
├── refactor-m2-backend-ipc\ # PR #2 worktree (integrates temporary m2a-python & m2b-csharp)
├── refactor-m3-wpf-ob\      # PR #3 worktree
└── refactor-m4-features\    # PR #4 worktree (branched sequentially off M3!)
```

- **Shared-Target Safety Policy (replaces vague "read-only junction"):** Because Windows NTFS junctions are writable aliases, `cicd/setup_python.bat`, `build_database.py`, and `update_cards_db.py` MUST detect targets resolving into `_shared\` and abort unless explicitly authorized (`--allow-shared-write`). All automated tests and Publish smoke checks write strictly to isolated directories under `agent/temp/` and NEVER modify `develop\publish\` or `_shared\`.
- **WSL `.gitignore` hygiene:** Add `/python/Lib` and `/python/Scripts` (without trailing slashes) to `.gitignore` in M1 so WSL Git treats those NTFS junctions as ignored.

### 4.2 Linear 4-PR Stack & Parallel Track Ownership

```text
develop  (ALWAYS buildable & untouched until final human PR merges)
  └── PR #1: refactor/m1-foundation
        └── (M2.0 Wire Contract Freeze on m2-backend-ipc)
              ├── (temp) refactor/m2a-python-backend ──┐ (parallel Astra High — Python only)
              ├── (temp) refactor/m2b-csharp-ipc     ──┴──► PR #2: refactor/m2-backend-ipc
                                                              └── PR #3: refactor/m3-wpf-ob
                                                                    └── PR #4: refactor/m4-features-tools
                                                                          (internal m4a C# updater ‖ m4b Python card CLI)
```

| Shared Area | Single-Owner Coordination Rule |
| --- | --- |
| `LumiTracker.sln`, `Directory.Build.props`, `.editorconfig`, `.csproj` scaffolding | M1 (Leader-owned) |
| `assets/config.json`, `assets/obconfig.json`, `IAppPaths`, `cicd/packaging/package.py` | M1 (schema & paths frozen before M2 split) |
| Wire schema (`agent/openspec/changes/code-structure-refactor/protocol-contract.md`), `init.json` schema, & golden byte vectors (`tests/fixtures/protocol_vectors.json`) | M2.0 (Leader-owned, frozen **before** M2A ‖ M2B split) |
| `GameEventMessage`, `MatchEventCoordinator`, `OBClientService` framing | M2B (single C# contract owner) |
| Shared WPF dialogs, `UpdateContext`, mechanical `UpdateService` move, `App.xaml.cs` | M3 (single WPF composition owner; completes **before** M4) |
| `LumiTracker.Core.Updating` & `UpdateViewModel` replacement vs. offline card scripts | M4 (C# updater vs. Python card scripts are 100% file-disjoint!) |

- **Orchestration Mode (Hybrid):** Leader (`Gemini 4 Neon xHigh`) designs contracts/prompts, reviews all diffs, and runs integration gates; `GPT-6 Astra High` workers execute via `codex-delegate` (`--cwd <worktree> --model gpt-6-astra --reasoning-effort high --no-open`, default Codex sandbox, prompt files under `<worktree>\agent\temp\`). Selective Sub-Worker Neon supervisor only for noisy multi-iteration debug loops (never altering frozen contracts).
- **Antigravity Handoff:** Open the **`develop/`** worktree in Antigravity (`Non-Workspace File Access: allow`, `Auto-Execution Policy: always-proceed`) and run the concise `/goal` prompt referencing this OpenSpec directory.

### 4.3 Git Commit & Attribution Policy

- **Autonomous agent commits (on milestone worktree branches):**
  - **Author:** `ai-agent <agent@lumitracker.local>`
  - **Subject (`<= 72 chars`):** `[agent] <scope>: <concise summary>` (NO model name on line 1)
  - **Body:** Bulleted list of main points
  - **Final line (single Git trailer):** `Model: Gemini 4 Neon xHigh` (recording the reviewing/finalizing model)
- **Human merges to `develop`:** Preserve original `ai-agent` commit authors on branch commits (do **not** amend authors); `--no-ff` merge commits into `develop` (and direct small human edits on `develop`) use the maintainer's configured Git identity.
- **Mandatory rules sync:** Update `AGENTS.md` concisely in M1 with project boundaries, worktree rules, commit policy, and compatibility guardrails.
