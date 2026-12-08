# Tasks: Stage 3 Sync, Packaging, Release & Updater Hardening

Status: Implementation, automated tests (98/98 `cicd/tests` + xUnit), isolated real-package & Updater regression, browser visual QA, local Eagle sync (47 lossless PNGs + 4 tokens, byte-level audit clean), QQ Docs live sync (6/6 zero-diff verified, committed in `cards 607a4ea`), full end-to-end 7.1->7.2 Studio/Agent rehearsal, docs sync, and privacy audit completed and committed in `develop 8bb2d06`. Only optional live Beta-channel upload & `v1.3.14` online upgrade verification remain pending.

## 0. OpenSpec Review Checkpoint
- [x] Author `.openspec.yaml`, `proposal.md`, `design.md`, `specs/stage3-sync-release-hardening/spec.md`, and `tasks.md` under `agent/openspec/changes/stage3-sync-release-hardening/`.
- [x] Maintainer approved plan (Settings popover local overrides with `git credential fill` auto-detection, live auto-refreshing Eagle status without Settings token input, clean resaved `.xlsx` overwrite on 6/6 zero diff, and unified CSV-first `language.csv` sync).

## 1. Packaging Gate, Publish Closure & Inno Setup Discovery
- [x] Add decoupled producer-side protocol invariants (`validate_staged_release()`: 3-package zero-overlap, forbidden test-artifact checks, single-app-dir & root launcher checks without hardcoded business/dependency filenames) and live dynamic staged smoke probes (`smoke_staged_release()`: `LumiTracker*.exe --smoke-resources` + pruned `python.exe -B` `watcher.main` & `CardDatabase.Load()`) to `cicd/packaging/package.py`.
- [x] Add portable Windows Uninstall registry fallback discovery for `ISCC.exe` in `cicd/packaging/package.py`.
- [x] Add clean staging + Python baseline preservation (`.python-baselines/`), real `MSBuild /t:Publish`, and `--smoke-staged` invocation in `cicd/scripts/build.ps1 -Action Publish` and Studio `/api/ops/package`.
- [x] Expand `cicd/tests/test_packaging.py` to cover protocol invariants (including future OB/Python-optional layouts), overlap rejection, stale sibling directory rejection, dynamic staged smoke probes, registry `ISCC.exe` discovery, and baseline preservation.

## 2. Credentials Helper & Deterministic QQ Docs Scripted Sync (`cicd/card_studio/{credentials,qq_docs}.py`)
- [x] Implement shared zero-leak local credential resolver (`cicd/card_studio/credentials.py`) supporting Settings override (`temp/card_studio/local_credentials.json`) > env vars > legacy file > in-memory `git credential fill` (GitHub/Gitee), URL-to-`file_id` extraction, per-key clear, and boolean+source status reporting.
- [x] Implement pure-stdlib MCP Streamable HTTP client (`sheet-mcp` + `tencent-docs`) and 5-sheet CSV-first diff engine (`characters`, `actions`, `tokens`, `artifacts` including mid-table row insertion, `language.csv`) plus read-only `Lang*.resx` vs `language.csv` drift check/sync helper.
- [x] Implement `--execute` batched write (`sheet.insert_dimension`, `sheet.set_range_value`), `sheet.validate_file_data`, `.xlsx` export/download (`manage.export_file` / `manage.export_progress`), and `verify_workbook` 6/6 zero-diff check that atomically updates `cards/【七圣】多语言文本&卡牌数据.xlsx` using the clean directly-readable (resaved if needed) workbook copy.
- [x] Wire `qq-sync` CLI subcommand in `cicd/card_studio/cli.py` and add unit tests with mocked MCP HTTP responses (JSON + SSE, conflict abort, append/patch/artifact-insert, `language.csv` sync, clean `.xlsx` overwrite, missing credentials).

## 3. Proxy-Aware Idempotent `publish.py` & Updater Stability
- [x] Upgrade `cicd/scripts/publish.py`: system-proxy opener for GitHub vs direct `ProxyHandler({})` opener for Gitee, Gitee release/attachment idempotency, GitHub `starter`/conflict handling, `DownloadTest` reachability check, configurable/detected Gitee `target_commitish`, transient retries, and local credential fallback.
- [x] Expand `cicd/tests/test_release_publish.py` for proxy separation, Gitee resume/skip, GitHub partial-asset recovery, `DownloadTest` check, and hotfix `PatchN.md`.
- [x] Update `src/LumiTracker.UI/Services/UpdateService.cs` (`_client.Timeout = Timeout.InfiniteTimeSpan`) and `src/LumiTracker.Core/Updating/{ReleaseInstaller,UpdateCoordinator}.cs` (forward-compatible `ValidateInstalledLayout` + on-demand reuse directory checks).
- [x] Add C# xUnit tests in `tests/LumiTracker.Tests/Updating/` covering slow trickle survival, stall failover, and future-layout (`no OB` / `no Python` / `renamed exe`) acceptance.

## 4. Card Studio Stage 3 Complete Flow, Decluttered UX, Unified Progress & Checklist Gate
- [x] Expose `db_version`, `cards_version`, editable `POST /api/props` (`Directory.Build.props` validation + checkpoint invalidation), `GET/POST /api/credentials` & manual `POST /api/credentials/verify`, `AppVersion`-parity `--check-remote-version` in `publish.py`, `Lang*.resx`-merged QQ Docs diff/sync endpoints, zero-diff auto-pass for Eagle/QQ, and confirmation-gated live release endpoint (`POST /api/ops/release-execute`) in `cicd/card_studio/web/server.py` and `ops.py`.
- [x] Apply final approved Stage 3 UX polish:
  - Right-align primary actions (`生成/重新生成测试码` | `启动 LumiTrackerApp`, `打包补丁包` | `打包完整安装包`).
  - Declutter topbar/card chrome (hide healthy `服务在线`/`已保存`, remove `#s3Stepper`, `#s3PipelinePill`, `#s3BuildReadyPill`, `#s3EaglePill`, `#s3PkgPill`, `#changelogBadge`, `.s3-cred-strip`, `#s3QqCredPill`, `#s3WorkbookPill`, checklist strikethrough, and collapsed log-bar noise; keep explicit `卡牌数据版本` + `APP版本` tags).
  - Apply 4-tier button color semantics (`tonal` read-only/local steps, `primary` bright blue for `启动 LumiTrackerApp` & `打包完整安装包`, `danger-solid` deep crimson for external Eagle/QQ data sync, `publish-solid` emerald green for `正式上传发布`), soft-emerald `.is-done` convergence for completed workflow buttons (with crimson hover cue on external sync buttons and `packaged_mode` precision), and blue `.info` banners for all read-only Dry-Run/Diff previews (reserving green `.ok` strictly for actual completed operations).
- [x] Update JS & Python Studio tests (`cicd/tests/test_card_studio*.py`, `card_studio_ui_checks.js`), sync `README.md`, and verify via full test suite + 1440×900 visual QA.

## 5. Isolated Real-Package Regression & Authorized Live External Acceptance
- [x] Run isolated real-package & installer regression under `agent/temp/updater-regression/` (portable `.7z`, Inno `Setup.exe` fresh/upgrade/uninstall, `v1.3.14` -> new version 3-pkg & patch-only, `Patch1` -> `Patch2`, lock contention, failover, rollback via real `VersionSelector.exe`).
- [x] Maintainer-authorized local Eagle real test (replaced 47 legacy/WebP items with official lossless PNGs + imported 4 added token PNGs; 4-folder byte-size audit clean).
- [x] Maintainer-authorized QQ Docs live test (synced 13 legacy action fixes, 4 tokens, and `GameVersion` -> automated export & 6/6 zero-diff verification passed; committed in `cards 607a4ea`).
- [ ] Maintainer-authorized Beta-channel live release (`publish.py` / Studio Stage 3) -> second-run idempotency check -> isolated real `v1.3.14` client online upgrade verification.
- [x] Sync documentation (`cicd/card_studio/README.md`, `agent/release.md`, `agent/card-update.md`) and verify zero privacy leaks (`git diff --check` + secret/path audit) before any authorized commit.

## 6. Post-Rehearsal Ergonomics, Concurrency, Localization & Console Hardening
- [x] Show explicit mismatch warning pill (`卡库 vX.Y ≠ 运行库 vZ.W`) when `cards/metadata.json` and `assets/database/db.json` differ.
- [x] Move app version inputs (`VersionNumber` / `Beta` allowing `0` / `Patch`) to Stage 3 left pane top, remove manual `保存版本` button, auto-validate & persist before build/package, and add advisory remote-version confirmation before compile (`POST /api/props/check-remote`).
- [x] Replace single global job lock with scoped `DomainLockManager` (`cards_write`, `build_pkg`, `eagle`, `qq_docs`, `fetch`) and upgrade frontend `state.activeJobs` + `#globalTaskPill` (`+N ▾` collapsible multi-task popover).
- [x] Gate `发布预演 Dry-Run` on the same 5 pre-release checklist items as `正式上传发布`.
- [x] Default newly fetched candidate tokens to `include` (`decision_auto: true` for AI review compatibility), add Stage 3 `pending` token hard-block, and add confirmable green-dot review state (`artifacts_reviewed` / `patches_reviewed`) for Stage 2 special checks.
- [x] Localize all user-facing backend error/warning strings (`publish.py`, `qq_docs.py` including remote Chinese card names in conflicts, `apply.py`, `share_code.py`, `verify_workbook.py`, `credentials.py`, `ops.py`, `server.py`) and `.xlsx` status labels.
- [x] Unify console/logging hygiene: clean Chinese startup banner, suppress benign HTTP disconnect tracebacks in `StudioHTTPServer.handle_error`, local-timezone `studio.log`, detach `LumiTrackerApp.exe` stdio, exact version match in `find_app_dir()`, QQ diff log summary, `--smoke-resources` / `exit 3` log annotations, and InnoSetup newline fix.
- [x] Add Stage 2 global top-of-center review checklist (`#s2ChecklistCard` above `.pane.s2-center` with two-part checkbox + jump-label capsules and per-card `裁剪预览 (M/N)` tracking), gate Stage 3 `一键执行全部流程` & `写入并重建 DB` with hover tooltips (zero redundant Stage 3 UI; `预检 Dry-Run` stays unlocked), and simplify `PatchN.md` label (remove `，三语分隔符 ----------`).
- [x] Add graceful Studio shutdown (`POST /api/shutdown`, `⚙` Settings `关闭 Card Studio 服务` button, `cli studio-stop`), prohibit Agent direct `cli studio` launch in `agent/card-update.md` (guiding Agent to provide a clickable `cicd/card_studio.bat` link at Checkpoint #1), Stage 2 topbar checkmark sync (Scheme A), Stage 2 `share_id`-sorted action reordering (`↑ 上移`/`↓ 下移` + left-rail drag bidirectionally synced with `牌表总览`), and full-length Miyoushe `七圣召唤` announcement extraction (no 40-line truncation).
