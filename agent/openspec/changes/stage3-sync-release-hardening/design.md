# Design: Stage 3 Sync, Packaging, Release & Updater Hardening

## 1. Strict Privacy & Credential Isolation Contract

Zero secrets, zero personal document IDs/URLs, zero local absolute paths, and zero login/OAuth UI exist anywhere in tracked files, `cards/`, or the Studio web app.

- **Local credential resolution order** (settings panel override takes precedence over auto-detected defaults; read-only fallback never persists secrets):
  - **GitHub / Gitee (`GITHUB_TOKEN`, `GITEE_TOKEN`)**:
    1. Settings panel local override in gitignored `temp/card_studio/local_credentials.json` (or injectable `--credentials-file` for tests).
    2. Process environment variables (`GITHUB_TOKEN`, `GITEE_TOKEN`).
    3. Legacy compatibility file `agent/temp/release_tokens.json` (gitignored).
    4. In-memory fallback via `git credential fill` (`protocol=https`, host `github.com` / `gitee.com`) — never written to disk or logged.
  - **QQ Docs (`TENCENT_DOCS_TOKEN`, `TENCENT_DOCS_FILE_ID`)**:
    1. Settings panel local override in `temp/card_studio/local_credentials.json` (pasting a full QQ Docs sheet URL extracts `file_id` locally).
    2. Process environment variables (`TENCENT_DOCS_TOKEN`, `TENCENT_DOCS_FILE_ID`).
  - **Eagle**: No token input in Settings UI (local Eagle runs directly on `127.0.0.1:41595`; optional `EAGLE_API_TOKEN` env var stays supported). Stage 3's Eagle card displays live reachability status via a lightweight `application/info`-only quiet probe (15s cadence + immediate refresh on Stage 3 enter/focus, zero CSV/image scanning) so launching Eagle turns it ready automatically without background CPU/socket churn.
- **Settings panel (`⚙`) & API exposure**:
  - `GET /api/credentials` and `/api/state` return only boolean `configured`, `has_override`, and `source` (`"override" | "env" | "legacy_file" | "git_gcm" | "none"`) — never raw token strings, `Authorization` headers, or raw private document IDs/URLs.
  - `POST /api/credentials` saves non-empty overrides into `temp/card_studio/local_credentials.json` (leaving blank inputs unchanged) and supports per-key clearing (`clear: [...]`) to fall back to auto-detected defaults.
- **Zero-credential floor**: Every workflow remains usable without external credentials (manual TSV + `.xlsx` verify, local packaging, dry-run validation).

## 2. Version Visibility, Decluttered UX, Unified Task Progress & Ordered Stage 3 Checklist

- **Exception-only topbar & unified multi-task progress (`TaskCenter`)**:
  - Topbar omits noisy healthy-state pills: `#connectionStatus` is hidden while online (shown only when offline/disconnected), `#saveStatus` is hidden when saved (shown only on offline-queued or save-failed with retry), and the bottom log bar omits redundant `#jobStatusPill` (`空闲` / `已完成`).
  - A shared `#globalTaskPill` immediately left of the connection indicator stays hidden at rest and updates persistent DOM children in-place (zero `innerHTML` teardown or ellipsis truncation): for 1 active task it displays progress ring + full active phase text + inline progress bar and real `%` (clicking toggles the bottom live log bar); when 2+ concurrent tasks run simultaneously, the pill keeps the identical single-task layout for the first active task plus a compact `+N ▾` badge that opens a floating `#taskListPopover` listing every running task's independent label, step detail, and progress bar/ring (with a footer shortcut to toggle live logs). Job polling uses a per-job Map (`state.activeJobs`), passes `?include_logs=0`, skips log fetching while `#logBar` is collapsed, and skips redundant DOM rebuilds when status is unchanged.
  - All async buttons immediately show an inline spinner on click and restore cleanly on completion.
- **Scoped domain concurrency (non-conflicting tasks run in parallel)**:
  - Backend replaces the single coarse dataset mutex with a deadlock-free `DomainLockManager` across 5 domains (`cards_write`, `build_pkg`, `eagle`, `qq_docs`, `fetch`): `cards_write` (apply, rollback, pipeline steps 1–2, resx sync) is mutually exclusive across all 4 operational domains; once `cards/` writes finish, `build_pkg` (compile, verify, package, live release, pipeline steps 3–5), `eagle` (local Eagle sync), and `qq_docs` (QQ Docs diff/sync & `.xlsx` verify) run freely in parallel with each other while remaining mutually exclusive within their own domain.
- **Version visibility, relocated app-version editor & decluttered Stage 3 controls**:
  - `/api/state` returns `db_version` (`assets/database/db.json`), `cards_version` (`cards/metadata.json`), `existing_token_next_id`, and `props` (`version_number`, `beta_number`, `patch_number`, `informational_version`, `tag`).
  - Stages 1, 2, and 3 display `卡牌数据版本 vX.Y` when `cards/` and `db.json` agree, or a warning pill **`卡库 vX.Y ≠ 运行库 vZ.W`** (with explanatory tooltip) when out of sync.
  - The `Directory.Build.props` editor (`记牌器版本`, `Beta` allowing `0` or blank for stable, `Patch`, live target tag & channel preview) sits at the top of the Stage 3 **left pane** (`本地构建与验证`, above `一键执行全部流程`), with **no manual `保存版本` button**: inputs perform lightweight live validation and automatically validate + persist to `Directory.Build.props` before `一键执行全部流程`, `编译 Release x64`, or `打包`. Before compiling, Studio runs a fast remote-version check (`POST /api/props/check-remote`, 3s timeout, silent if offline) and prompts a confirmation dialog if local `<=` remote latest (while release dry-run/execute still hard-blocks). `find_app_dir()` prioritizes exact `LumiTrackerApp-{informational_version}` matching over raw mtime.
  - Stage 3's right-pane `打包与发布` header displays ONLY the read-only `卡牌数据版本` and `APP版本` pills (folding `PatchN` when `PatchNumber > 0`); credential status lives strictly inside the `⚙` Settings popover.
  - Stage 3 local build card drops the redundant 5-chip stepper (`#s3Stepper`) and status pill (`#s3PipelinePill`), showing progress and completion directly on the hero button and 2×2 step buttons; local acceptance drops `#s3BuildReadyPill`; Eagle keeps only the live online pill (`#s3EagleOnlinePill`); QQ Docs drops header credential/verify pills and prompts via toast if credentials are missing when clicked.
- **Right-aligned primary actions, 4-tier semantic colors & completed-button convergence**:
  - All 5 Stage 3 two-column button rows place secondary/read-only actions on the left and primary/execution actions on the right (`生成/重新生成测试码` | `启动 LumiTrackerApp`, `只读检查缺失` | `同步缺失 PNG`, `打包补丁包` | `打包完整安装包`, `发布预演 Dry-Run` | `正式上传发布`, `远程 Diff 预检` | `同步到在线文档并校验`).
  - 4-tier action color semantics:
    1. Soft blue (`tonal`): read-only previews, helper actions, and individual local build steps.
    2. Bright theme blue (`primary`): safe in-app/local primary actions (`启动 LumiTrackerApp` stays always-bright, `打包完整安装包`, Stage 1 `拉取数据`).
    3. Restrained deep crimson (`danger-solid`): actions mutating external software/data (`同步缺失 PNG` into Eagle, `同步到在线文档并校验` into QQ Docs).
    4. Solid emerald green (`publish-solid`): final public release (`正式上传发布` and its tag confirmation button).
  - Completed workflow step buttons (local 2×2 steps, matching `packaged_mode` package button, synced Eagle/QQ buttons, published release) converge to a calm soft-emerald `.is-done` style (translucent emerald fill/border + bright green `✓` icon) so remaining pending actions stand out immediately; completed external sync buttons subtly reveal a crimson border/tint on hover as a reminder that re-clicking modifies external data.
  - Result panels (Eagle, QQ Docs, `.xlsx` verification, multi-error/warning Dry-Run) render inside collapsible `<details open>` containers. All read-only Dry-Run/Diff previews use calm cyan-blue `.alert.info` / `.s3-summary.info`; green `.alert.ok` / `.s3-summary.ok` is reserved strictly for actual execution/verification passes.
- **Safe `Directory.Build.props` write (`POST /api/props`)**:
  - Strictly validates `VersionNumber` (`^\d+\.\d+\.\d+$` within `AppVersion` bit limits: Major `0..7`, Minor `0..31`, Build `0..255`), `BetaNumber` (`""`, `"0"` normalized to `""`, or `1..255`), `PatchNumber` (`0..255`).
  - Replaces only the three XML tag contents in-place while preserving exact formatting/line endings (`CRLF`), automatically deriving `stable` vs `beta` release channel from `BetaNumber`.
  - Automatically resets `built`, `fast_verified`, `packaged`, `packaged_mode`, `release_dry_run_ok`, and `release_published` flags on the active batch when values change.
- **Stage 2 Token Defaults, Ordering, Confirmable Review Dots & Stage 3 Pending Gate**:
  - Newly fetched candidate tokens (both Yatta details and OBC ch234) default to `decision: "include"` (`decision_auto: true`, cleared upon manual triage so AI review hints proposing `ignore_non_hand`/`defer_variant` remain `pending` until reviewed), display live projected `tokens.csv` `#id`s (`预计 #N` / `已入库 #N`), and support drag-and-drop plus `↑ 上移` / `↓ 下移` reordering before apply.
  - Stage 3 (`btnDryRun`, `btnApplyBuild`, `btnRunAllPipeline`, and `apply.py`) hard-blocks any candidate tokens still in `pending` state.
  - Stage 2 special checks (`圣遗物排序（锚点 104）` and `旧卡属性变动`) persist `artifacts_reviewed` / `patches_reviewed` in `workflow_state` so operators can explicitly confirm them to turn the left-rail indicator green (`dot-ok`), while remaining non-blocking visual checklists.
- **Unified Console, Local-Timezone Logs & Chinese User-Facing Errors**:
  - Console stdout prints only a concise Chinese startup/shutdown banner (URL, `cards_dir`, `studio.log` path, Ctrl+C hint); `StudioHTTPServer.handle_error` suppresses benign browser disconnect tracebacks and routes genuine unexpected exceptions into `studio.log`; `StudioLogger` stamps entries in local timezone; launching `LumiTrackerApp.exe` detaches stdio/process group; QQ Docs diff logs structured 5-tab summaries/conflicts (including remote Chinese card names); `--smoke-resources` synthetic shutdown self-tests and `run_pipeline.py` PASS `exit 3` are clearly annotated without false red log alarms; all user-facing backend errors (`publish.py`, `qq_docs.py`, `apply.py`, `share_code.py`, `verify_workbook.py`, `credentials.py`, `ops.py`, `server.py`) are localized in clear Chinese.
- **Ordered Stage 3 Checklist & Strict Dry-Run / Publish Gate**:
  - Pinned at the top of the Stage 3 right pane as a flex-wrap flow (earlier rows filled, last row left-aligned, dashed arrow connectors between items, green border without strikethrough when checked) in exact release order:
    1. `本地构建与回归` (auto)
    2. `Release 打包` (auto)
    3. `Eagle 图库同步` (auto; 0-missing read-only check also marks synced)
    4. `QQ 文档 & 六表校验` (auto; 0-diff read-only check also marks verified)
    5. `核对并提交 Git` (manual, persisted in `batch.json` `manual_checklist`)
    6. `GitHub & Gitee 发布` (auto)
    7. `百度网盘全量包` (manual)
    8. `B 站更新动态` (manual)
  - Items 1–5 have no mutual ordering lock; **both `发布预演 Dry-Run` and `正式上传发布` require all 5 preceding items checked** (and no active `build_pkg`/`cards_write` job), with `正式上传发布` additionally requiring passing `发布预演 Dry-Run` + configured GitHub/Gitee credentials + exact typed tag confirmation.

## 3. Packaging & `MSBuild /t:Publish` Closure

### 3.1 Clean Staging & Python Baseline Preservation
- Add a dedicated staging preparation step before `MSBuild /t:Publish` + `package.py` (shared by `build.ps1 -Action Publish` and Studio `/api/ops/package`):
  1. Preserve existing valid `Package-Python-*.zip` + matching `.txt` baselines by copying/storing them in a dedicated `publish/.python-baselines/` cache (outside the top-level `publish/` scanned by `publish.py`).
  2. Clean stale top-level `publish/Package-{Patch,Assets,Python}-*.{zip,txt}`, stale `publish/LumiTracker_v*.{7z,exe}`, and stale `publish/LumiTracker/LumiTrackerApp-*` directories (rejecting junctions/`_shared` paths).
  3. Run `MSBuild src/LumiTracker/LumiTracker.csproj /t:Publish /p:Configuration=Release /p:Platform=x64 /p:PublishProfile=publish-x64` (forwarding `PublishDir` when isolated).
  4. Invoke `cicd/packaging/package.py` passing discovered Python baseline(s) from `.python-baselines/` (or explicit `--python-baseline`). When packaging completes, copy the active `Package-Python-*.zip/.txt` back into `.python-baselines/` so future builds continue reusing unchanged Python packages while top-level `publish/` always contains **exactly 1** `Patch`, **1** `Assets`, and **1** `Python` package pair for `publish.py`.

### 3.2 Producer-Side Protocol Gate & Dynamic Staged Smoke Probes in `cicd/packaging/package.py`
- Avoid hardcoding business/dependency filename whitelists (such as `.ann` names, `python39.dll`, or OB/site-package names) inside `package.py` so future refactors (Python version upgrades, `.ann` changes, OB removal, or pure-C# migration) never require lockstep packaging-script edits.
- Instead, split producer verification into two decoupled layers executed after pruning and before emitting any archive:
  1. **Protocol-only structural invariants (`validate_staged_release()`)**:
     - At least one non-empty top-level `*.exe` exists in `app_dir`, `Package-Patch` is non-empty, and `assets/images/` / `python/` (when present) are non-empty.
     - Zero test leakage: `watcher/test/` absent and no `*.Tests.dll` / `xunit*.dll` test assemblies in `app_dir`.
     - **Zero-overlap invariant**: relative extraction paths across `Package-Patch`, `assets/` (`Package-Assets`), and `python/` (`Package-Python`) are strictly pairwise disjoint so legacy `v1.3.14` `ZipFile.ExtractToDirectory` never collides on existing files.
     - Full-mode (`not skip_full`) checks under `root_dir`: strictly one `LumiTrackerApp-*` directory matching `LumiTrackerApp-<version>`, non-empty root `LumiTracker.exe`, and no leftover `Utils.bat`.
  2. **Dynamic staged smoke probes (`smoke_staged_release()`, enabled via `--smoke-staged` in `build.ps1 -Action Publish` and the packaging `.bat` wrappers)**:
     - Dynamically discovers every top-level `LumiTracker*.exe` in `app_dir` and executes `--smoke-resources` under an isolated temporary `LUMITRACKER_DATA_ROOT`.
     - When bundled `python/python.exe` and `watcher/` are present, runs `python.exe -B` (with `PYTHONDONTWRITEBYTECODE=1` so zero `.pyc` files pollute the staged tree) to execute `import watcher.main; from watcher.db.runtime import CardDatabase; db = CardDatabase(); db.Load(); db.Close()`, verifying the exact pruned Python runtime, `db.json`, and every `EAnnType` `.ann` index via single-source-of-truth runtime code.
- **Inno Setup compiler discovery**:
  - Preserve precedence: `--iscc` -> `INNO_SETUP_COMPILER` -> `PATH` -> `%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe` -> `%ProgramFiles%\Inno Setup 6\ISCC.exe` -> **Windows Uninstall registry lookup** (`Inno Setup 6_is1` across HKLM/HKCU 32/64-bit views, reading `InstallLocation` / `Inno Setup: App Path` + `ISCC.exe`). Zero hardcoded drive letters or machine paths.

## 4. Deterministic QQ Docs Scripted Sync (`cicd/card_studio/qq_docs.py`)

### 4.1 Pure-Python MCP Streamable HTTP Client
- Speaks standard MCP JSON-RPC 2.0 (`initialize`, `notifications/initialized`, `tools/call`) directly over `urllib.request` (supporting both `application/json` and `text/event-stream` SSE responses, tracking `Mcp-Session-Id` header if returned):
  - Sheet engine endpoint: `https://docs.qq.com/api/v6/sheet/mcp` (unprefixed live tool names: `get_sheet_info`, `get_cell_data`, `set_range_value`, `clear_range_cells`, `insert_dimension`, `validate_file_data`)
  - File management endpoint: `https://docs.qq.com/openapi/mcp` (`manage.query_file_info`, `manage.export_file`, `manage.export_progress`)
  - Auth header: `Authorization: <TENCENT_DOCS_TOKEN>` (direct connection or system proxy via default opener; injectable `http_fn` for unit tests).

### 4.2 Deterministic 5-Sheet Diff (`Lang*.resx` Merged Into `language`) & Conflict Model
- Local canonical sources by ownership:
  - `characters`, `actions`, `tokens`, `artifacts`: read directly from `cards/generated/{name}.csv` (private card dataset is SSOT).
  - `language`: `src/LumiTracker.Config/Lang*.resx` is the code SSOT for UI strings (compiled via VS `Lang.Designer.cs`); `cards/generated/language.csv` is the synchronized TSV mirror for `.xlsx` 6-table verification. Read-only remote diff overlays `Lang*.resx` additions/updates directly onto `language.csv` (reporting 3-way conflicts whenever both remote and `Lang*.resx` diverge from `language.csv`), and executed sync automatically updates `cards/generated/language.csv` before pushing all 5 tabs and verifying 6/6 zero diff.
- Remote read:
  - `get_sheet_info(file_id)` locates all 5 tabs by exact `sheet_name`.
  - `get_cell_data` reads each sheet in row chunks respecting the `<= 20,000` cell limit (`return_csv=false` so types and empty cells stay exact).
- Diff & safety classification:
  - Align rows by primary key (`id` for `characters`/`actions`/`tokens`/`artifacts`, `Key` for `language`).
  - Produce structured operations per sheet:
    - `appends`: new rows appended at bottom (`set_range_value` with explicit `NUMBER`/`STRING` typing).
    - `cell_updates`: in-place cell value updates (`set_range_value`, chunked `< 512 KB` per call).
    - `row_insertions` (for `artifacts` ordering): `insert_dimension(dimension_type="row", direction="before")` followed by `set_range_value` for inserted rows, preserving existing rows and order.
    - `conflicts`: any remote-only rows, deleted rows, 3-way `Lang*.resx` vs remote translation edits, or header schema mismatches. **If conflicts exist, refuse blind overwrite and surface exact diffs for human/Agent review.**
- Execution, automatic verification & clean local `.xlsx` update (`--execute`):
  1. Require clean pre-flight diff (zero unresolved conflicts) and check `last_modify_time` hasn't changed since preview (optimistic lock).
  2. If `language` has `resx_sync_needed`, automatically sync `Lang*.resx -> cards/generated/language.csv`.
  3. Apply deterministic batched mutations across changed sheets.
  4. Call `validate_file_data(file_id, is_latest=true)`.
  5. Call `manage.export_file(file_id)` -> poll `manage.export_progress(task_id)` -> download exported `.xlsx`.
  6. Run `verify_workbook(exported_xlsx, cards_dir, save_verified_to=cards_dir / "【七圣】多语言文本&卡牌数据.xlsx")` requiring 6/6 byte-for-byte zero diff, atomically saving the clean directly-readable workbook copy only on 6/6 pass.
- CLI & Studio integration:
  - CLI: `python -B -m cicd.card_studio.cli qq-sync [--execute] [--no-update-local-xlsx] [--json]`
  - Studio Stage 3 right card: streamlined 2-column bar (`远程 Diff 预检` + `同步到在线文档并校验`), collapsible diff/sync results (blue `.alert.info` for read-only diff, green `.alert.ok` for verified live sync), and a collapsed `<details>` manual fallback drawer containing fixed-path `校验本地 .xlsx`, manual TSV copy, and custom `.xlsx` upload.

## 5. Proxy-Aware Idempotent `cicd/scripts/publish.py` & Studio Live Release

- **Host-based proxy routing**:
  - Build two `urllib.request.OpenerDirector`s:
    - `_github_opener`: default `ProxyHandler()` (honors Windows system proxy / `HTTP_PROXY` / `HTTPS_PROXY`).
    - `_gitee_opener`: `ProxyHandler({})` (strictly bypasses system/env proxy, always direct).
  - Route by URL host (`github.com`, `api.github.com`, `uploads.github.com` -> GitHub opener; `gitee.com` -> Gitee opener).
- **Idempotency & resilience**:
  - **Step 1 (GitHub Packages/Packages-Beta ZIPs)**:
    - If asset exists with matching size and `state == "uploaded"` -> skip.
    - If asset exists with `state == "starter"` (broken partial upload) -> `DELETE` asset via GitHub API, then upload.
    - If asset exists with `state == "uploaded"` and *different* size -> fail loudly for hash-addressed `Package-*.zip` (integrity guard); for full assets (`*.7z` / `*_Setup.exe`), fail loudly unless `--replace-full-assets` is explicitly passed.
    - Retry transient network / 5xx upload errors up to 3 times with short backoff.
  - **Step 2 (GitHub HEAD reachability)**:
    - Verify all 3 package ZIP URLs AND verify `DownloadTest` asset exists on `Packages` / `Packages-Beta` (fail or warn explicitly so mirror probing stays healthy).
  - **Step 3 (GitHub version release `v<ver>` + full `.7z`/`Setup.exe`)**: same idempotent get-or-create + asset skip/retry logic.
  - **Step 4 (Gitee metadata release — ALWAYS LAST)**:
    - `_gitee_get_or_create_release`: `GET /api/v5/repos/{repo}/releases/tags/{tag}?access_token=...` -> reuse existing release `id` on 200; on 404 detect/use `--target-commitish` (defaulting to repo's `default_branch` queried via `GET /api/v5/repos/{repo}`, fallback `master`) and `POST /releases`.
    - `_gitee_list_attach_files`: `GET /api/v5/repos/{repo}/releases/{id}/attach_files?access_token=...` -> skip already-attached filenames cleanly on rerun!
- **Studio Stage 3 Live Release & Remote Version Guard**:
  - Exposes `PatchN.md` editor automatically when `PatchNumber > 0`; release channel (`stable` / `beta`) is automatically derived from `Directory.Build.props` `BetaNumber`.
  - `发布预演 Dry-Run` runs read-only validation including `--check-remote-version` (mirroring `src/LumiTracker.Config/Version.cs` 32-bit `AppVersion` ordering against Gitee latest releases so `local <= remote` is blocked cleanly) and surfaces failures via error toast + inline card without auto-opening the raw log drawer.
  - `正式上传发布` requires all 5 preceding checklist items (`本地构建与回归`, `Release 打包`, `Eagle 图库同步`, `QQ 文档 & 六表校验`, `核对并提交 Git`), passing Dry-Run, configured local credentials, and explicit modal typed tag confirmation before starting a streaming background job executing `publish.py --execute --yes`.

## 6. Post-Refactor Updater Stability & Real-Package Verification

- **Slow-network download robustness (`UpdateService.cs` + `PackageDownloader.cs`)**:
  - Change `UpdateService._client.Timeout` from `TimeSpan.FromSeconds(300)` to `Timeout.InfiniteTimeSpan`.
  - Keep `PackageDownloader`'s explicit per-request header timeout (`30 s`) and per-read stall timeout (`30 s`), ensuring slow-but-steady downloads complete while truly stalled mirrors fail over within `30 s`.
  - Add unit tests proving a slow trickle stream longer than a short total duration succeeds while a stalled stream exceeds `readTimeout` and fails over.
- **Forward-compatible committed layout check (`ReleaseInstaller.cs` + `UpdateCoordinator.cs`)**:
  - Relax `ReleaseInstaller.ValidateInstalledLayout(directory)` to match `ValidateLayout(directory)` (directory exists + at least one top-level `*.exe` + non-empty `python/` if `python/` exists).
  - When `UpdateCoordinator` plans to *reuse* `Assets` or `Python` from `reuseAppDir` (not downloading that package), verify that `reuseAppDir/assets/images` or `reuseAppDir/python` exists before proceeding — preserving strict safety against missing reusable files while removing hardcoded `LumiTrackerApp.exe` / `LumiTrackerOB.exe` / `python/python.exe` assumptions for future releases.
- **Isolated real-package regression harness (under `agent/temp/`)**:
  - Exercises real published/packaged artifacts (never mutating `develop/publish/`), Inno Setup silent install/upgrade/uninstall, `.7z` portable launch, real `v1.3.14` -> refactored version upgrades (3-package & patch-only), same-base hotfix `Patch1` -> `Patch2`, stale-process idempotence, `LumiTracker.ini.bak`, `CleanupObsoleteVersions()`, `.update.lock` contention, slow/stalled/corrupt download failover, cancellation, and locked `LumiTracker.ini` / `LumiTracker.exe` rollback verified via real `VersionSelector.exe`.
