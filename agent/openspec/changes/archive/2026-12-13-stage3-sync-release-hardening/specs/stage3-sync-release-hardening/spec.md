# Spec Delta: Stage 3 Sync, Packaging, Release & Updater Hardening

## ADDED Requirements

### Requirement: Zero-Credential and Privacy Isolation Across Studio, CLI, and Dataset
All tracked source files, OpenSpec documents, Card Studio assets, and `cards/` files MUST remain completely free of credentials, personal account logins, document IDs/URLs, and machine-local absolute paths.

#### Scenario: Missing local credentials degrade gracefully without login UI
- **WHEN** `TENCENT_DOCS_TOKEN`, `TENCENT_DOCS_FILE_ID`, `GITHUB_TOKEN`, and `GITEE_TOKEN` are absent from both environment variables and gitignored local config files
- **THEN** Card Studio and CLI report boolean `configured: false` status only, render zero login/OAuth forms, never fail startup, and keep pure-manual TSV/`.xlsx` verification, local packaging, and dry-run release preview fully operational.

#### Scenario: Settings panel overrides auto-detected defaults without exposing secrets
- **WHEN** `git credential fill` or environment variables supply GitHub/Gitee credentials and the operator later saves an explicit override in the Settings popover (`temp/card_studio/local_credentials.json`)
- **THEN** the Settings popover displays the detected source (`override` / `env` / `git_gcm` / `none`) without ever echoing raw tokens or private document IDs in HTTP responses, DOM, or logs, and the explicit override takes precedence until cleared.

#### Scenario: Eagle availability auto-refreshes in Stage 3 without a token input
- **WHEN** the Settings popover is opened and Stage 3 is displayed while local Eagle starts or stops
- **THEN** the Settings popover contains no Eagle token field, and Stage 3's Eagle card automatically reflects live Eagle availability (`在线` vs `未启动`) when Stage 3 is viewed or refocused.

### Requirement: Studio Version Visibility, Decluttered Controls, Unified Progress, and Ordered Release Checklist
Card Studio MUST display explicit card-database and app versions across stages, keep normal-state chrome noise-free (hiding healthy online/saved indicators and redundant card pills), provide unified button + topbar progress feedback across all async actions, allow validated `Directory.Build.props` editing in Stage 3, and enforce an ordered 8-item release checklist gating live publishing.

#### Scenario: Updating app version at top of Stage 3 left pane auto-persists before build with remote-version confirmation
- **WHEN** an operator edits `VersionNumber`, `BetaNumber` (`0` or blank treated as stable), or `PatchNumber` in the Stage 3 left pane (`本地构建与验证`) without a manual save button, and triggers build/pipeline/packaging
- **THEN** Studio validates range constraints, atomically persists changed values to `Directory.Build.props` (resetting downstream `built`, `fast_verified`, `packaged`, `packaged_mode`, `release_dry_run_ok`, and `release_published` flags), checks remote latest version before compiling (prompting confirmation if `local <= remote`), and displays `卡库 vX.Y ≠ 运行库 vZ.W` whenever `cards/metadata.json` and `assets/database/db.json` disagree.

#### Scenario: Non-conflicting Stage 3 tasks execute concurrently with collapsible multi-task progress
- **WHEN** an operator launches Release packaging (`build_pkg`), local Eagle sync (`eagle`), and QQ Docs diff/sync (`qq_docs`) simultaneously while `cards_write` is idle
- **THEN** all three run in parallel without blocking one another, the topbar `#globalTaskPill` displays the first active task in its standard single-task layout plus a `+N ▾` badge, and clicking opens a collapsible task popover displaying every concurrent task's live progress.

#### Scenario: Ordered checklist gates both release dry-run and live release
- **WHEN** an operator works through Stage 3 in any order across the 5 pre-release checklist items (`本地构建与回归`, `Release 打包`, `Eagle 图库同步`, `QQ 文档 & 六表校验`, `核对并提交 Git`)
- **THEN** 0-missing Eagle check and 0-diff QQ check auto-complete their respective items, completed step buttons converge to soft-emerald `.is-done` states while read-only Dry-Run banners render in blue `.info`, `发布预演 Dry-Run` enables ONLY once all 5 preceding items are complete (with no conflicting build/package job), and `正式上传发布` enables ONLY once all 5 preceding items, Dry-Run, and credentials pass.

#### Scenario: Stage 2 token defaults, reordering, confirmable special checks, and pending hard-block
- **WHEN** a new batch is fetched and reviewed in Stage 2
- **THEN** candidate tokens default to `include` with live projected `#id` previews and drag/`↑`/`↓` reordering (preserving AI review hint visibility via `decision_auto`), `圣遗物排序` and `旧卡属性变动` provide explicit confirmation controls that persist green-dot completion without blocking Stage 3, and Stage 3 hard-blocks writes if any candidate token remains `pending`.

### Requirement: Complete Publish-to-Package Chain with Decoupled Protocol Gate and Dynamic Smoke Probes
Packaging invoked via `cicd/scripts/build.ps1 -Action Publish` or Card Studio Stage 3 MUST produce fresh staged output via `MSBuild /t:Publish`, isolate superseded artifacts while preserving Python reuse baselines, enforce decoupled packaging protocol invariants (zero business/dependency filename whitelists), and execute live staged smoke probes against the pruned binaries and optional Python runtime before writing update packages.

#### Scenario: Producer protocol gate and dynamic staged smoke reject broken staging without hardcoding business filenames
- **WHEN** staged output contains no launchable top-level `.exe`, contains `watcher/test/` or `*.Tests.dll`/`xunit*.dll`, contains overlapping paths across `Patch`/`Assets`/`Python`, contains stale sibling `LumiTrackerApp-*` / `Utils.bat` or misses root `LumiTracker.exe` in full mode, OR fails dynamic staged probes (`LumiTracker*.exe --smoke-resources` / pruned `python.exe -B` `watcher.main` & `CardDatabase.Load()`)
- **THEN** `cicd/packaging/package.py` exits non-zero before emitting checksummed `.zip`/`.txt`/`.7z`/`Setup.exe` artifacts and reports every violation clearly, while future OB-optional or Python-optional layouts pass cleanly without modifying `package.py`.

#### Scenario: Non-system-drive Inno Setup installation is discovered portably
- **WHEN** `ISCC.exe` is neither passed via `--iscc` / `INNO_SETUP_COMPILER` nor on `PATH` / `%ProgramFiles%`, but Inno Setup 6 is registered in Windows Uninstall registry keys
- **THEN** `find_inno_setup()` resolves the registered `ISCC.exe` path without any hardcoded drive or machine path.

### Requirement: Deterministic Scripted QQ Docs Sync and Automated 6-Table Verification
`cicd/card_studio/qq_docs.py` MUST synchronize all five workbook tabs (`language`, `characters`, `actions`, `tokens`, `artifacts`) deterministically over Tencent Docs HTTP MCP endpoints, refuse blind overwrites on remote conflicts, and verify every live write via exported `.xlsx` 6/6 byte-for-byte comparison.

#### Scenario: Read-only diff merges Lang*.resx into the language tab with 3-way conflict protection
- **WHEN** `qq-sync` runs without `--execute`
- **THEN** it performs strictly read-only MCP calls (`manage.query_file_info`, `get_sheet_info`, chunked `get_cell_data`), diffs `characters`/`actions`/`tokens`/`artifacts` against `cards/generated/*.csv` and `language` against `cards/generated/language.csv` overlaid with `src/LumiTracker.Config/Lang*.resx`, flags 3-way conflicts whenever both remote and `Lang*.resx` diverge from `language.csv`, and reports exact planned operations without mutating `cards/` or the cloud workbook.

#### Scenario: Executed sync auto-updates language.csv, validates cloud sheet, verifies 6/6 zero diff, and saves clean workbook
- **WHEN** `qq-sync --execute` runs with zero unresolved conflicts
- **THEN** it first syncs any `Lang*.resx` additions/updates into `cards/generated/language.csv`, applies batched writes (`insert_dimension` + `set_range_value`), runs `validate_file_data(is_latest=true)`, exports and downloads the updated `.xlsx` via `manage.export_file` / `manage.export_progress`, runs `verify_workbook` requiring 6/6 byte-for-byte zero diff, and atomically updates `cards/【七圣】多语言文本&卡牌数据.xlsx` only upon full 6/6 pass.

### Requirement: Proxy-Separated Idempotent GitHub and Gitee Release Publishing
`cicd/scripts/publish.py` MUST route GitHub traffic through the system proxy and Gitee traffic directly without proxy, enforce strict GitHub-before-Gitee ordering with `DownloadTest` verification, and support idempotent re-execution after partial failures.

#### Scenario: GitHub uses system proxy while Gitee bypasses proxy
- **WHEN** `publish.py` builds HTTP openers for GitHub (`github.com`, `api.github.com`, `uploads.github.com`) and Gitee (`gitee.com`)
- **THEN** GitHub requests use the system/environment proxy handler while Gitee requests use an empty `ProxyHandler({})` direct opener.

#### Scenario: Re-running after a partial Gitee failure skips already uploaded release and attachments
- **WHEN** Stage 1-3 succeeded and Stage 4 created the Gitee release plus 1 of 3 metadata attachments before failing, and the operator re-runs `--execute`
- **THEN** GitHub assets are skipped by name+size match, Gitee reuses the existing release by tag, already-attached files are skipped, and only missing attachments are uploaded.

#### Scenario: Studio live release requires all 5 prerequisites, remote-version-checked dry-run, and explicit tag confirmation
- **WHEN** an operator runs release dry-run or triggers live release from Card Studio Stage 3
- **THEN** dry-run verifies local `AppVersion > remote latest` using `Version.cs` 32-bit ordering and surfaces errors directly via toast + inline error card without auto-opening raw logs, and live release requires all 5 pre-release checklist items, passing dry-run, configured credentials, and exact typed tag confirmation.

### Requirement: Slow-Network Safe and Forward-Compatible Client Updater
The client updater MUST allow healthy slow-network downloads to complete under per-read stall timeouts and preserve forward-compatible validation of newer committed installation layouts.

#### Scenario: Healthy slow trickle download succeeds while stalled stream fails over
- **WHEN** `UpdateService` downloads a large package over a slow link whose total duration exceeds 300 seconds while data arrives within every 30-second read window
- **THEN** `HttpClient.Timeout` (`Timeout.InfiniteTimeSpan`) does not abort the transfer, whereas a stalled stream exceeding `PackageDownloader`'s read timeout times out and fails over to the next mirror.

#### Scenario: Newer layout without legacy optional components is not falsely rejected
- **WHEN** an older running client checks a newer committed installation in `LumiTracker.ini` that renamed the main executable or omitted `LumiTrackerOB.exe` / `python/`
- **THEN** `ReleaseInstaller.ValidateInstalledLayout()` accepts the minimal launchable layout and only requires reusable `assets/images` or `python` directories when the update plan actually reuses them.
