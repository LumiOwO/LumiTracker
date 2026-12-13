# Proposal: Stage 3 Sync, Packaging, Release & Updater Hardening

## Why

Card Studio's Stage 1 (fetch/announcement) and Stage 2 (3-pane review/crop/triage) are complete and verified, while Stage 3 (packaging, external sync, and release) and the post-refactor updater still have critical release-blocking gaps:

1. **Packaging pipeline break**: Studio's package buttons and `cicd/scripts/build.ps1 -Action Publish` invoke `cicd/packaging/package.py` directly without first running `MSBuild /t:Publish` or archiving stale `publish/` artifacts, causing stale builds to be repackaged or `publish.py` to fail when multiple `Package-*.zip` files accumulate. `package.py` also lacks a producer-side current-release completeness gate, a 3-package zero-overlap gate (required for legacy `v1.3.14` clients whose `ZipFile.ExtractToDirectory` does not overwrite), and Windows registry discovery for Inno Setup installed on non-system drives.
2. **Incomplete Stage 3 release & version controls**: Studio cannot edit `Directory.Build.props` (`VersionNumber`, `BetaNumber`, `PatchNumber`), does not consistently surface both card-database `game_version` and app version across stages, has no Stage 3 manual-step checklist (e.g., Baidu Pan upload, Bilibili release post, Git commit reminder), and exposes only read-only dry-run rather than the full confirmation-gated upload workflow.
3. **QQ Docs manual-only sync**: Synchronizing the 5-tab collaborative workbook (`language`, `characters`, `actions`, `tokens`, `artifacts`) is currently manual copy-paste and misses `Lang*.resx` keys such as `GameVersion`. Tencent Docs now exposes official HTTP MCP endpoints (`sheet-mcp` + `tencent-docs`) supporting multi-sheet reads, precise batched cell updates, mid-table row insertion, cloud validation, and `.xlsx` export, allowing the entire sync-and-verify loop to become a deterministic script while keeping pure-manual fallback.
4. **Release publisher & updater hardening**: `cicd/scripts/publish.py` lacks Gitee resume idempotency, proxy separation (GitHub via system proxy, Gitee direct without proxy), `DownloadTest` reachability verification, GitHub partial-asset recovery, and retry handling. On the client side, `UpdateService._client` still applies a `300 s` total timeout cap instead of letting `PackageDownloader`'s `30 s` read-stall timeout govern slow links, `ReleaseInstaller.ValidateInstalledLayout()` still hardcodes legacy filenames, and the refactored updater has not yet passed an isolated real-package + `v1.3.14` upgrade/rollback matrix or a live Beta release rehearsal.

## What Changes

1. **Studio Version Visibility, Version Editor & Manual Checklist**:
   - Surface current card-database `game_version` and app version (`Directory.Build.props`) in the corresponding Studio stages.
   - Add validated `Directory.Build.props` (`VersionNumber`, `BetaNumber`, `PatchNumber`) editing at the top of Stage 3, automatically invalidating downstream `built` / `packaged` / `release_dry_run_ok` flags on change.
   - Add a persistent per-batch Stage 3 manual release checklist covering human-only external steps (Baidu Pan full-package upload, Bilibili release announcement, repository Git review/commit, live client verification).

2. **End-to-End Publish & Producer-Side Packaging Gate**:
   - Wire `cicd/scripts/build.ps1 -Action Publish` and Studio's packaging endpoints to run the full sequence: preserve `Package-Python` reuse baseline and archive/clean stale staging/package artifacts -> `MSBuild /t:Publish` (`Release|x64`, `PublishProfile=publish-x64`) -> `cicd/packaging/package.py`.
   - Add producer-side completeness, zero-overlap (`Patch` vs `Assets` vs `Python`), single-app-directory, and Windows Uninstall registry `ISCC.exe` discovery to `cicd/packaging/package.py`.

3. **Deterministic QQ Docs Scripted Sync & Verification (Zero-Credential Design)**:
   - Add `cicd/card_studio/qq_docs.py` (pure stdlib MCP Streamable HTTP JSON-RPC client for `sheet-mcp` and `tencent-docs` endpoints), CLI subcommands, and Studio Stage 3 integration.
   - Support deterministic 5-sheet remote read & cell-level diff against `cards/generated/*.csv` and `src/LumiTracker.Config/Lang*.resx` (`language`), conflict detection, explicit confirmation-gated batched write (`sheet.set_range_value`, `sheet.insert_dimension`), cloud validation (`sheet.validate_file_data`), automated `.xlsx` export/download (`manage.export_file` / `manage.export_progress`), and `verify_workbook` 6/6 byte-for-byte verification.
   - Preserve pure-manual TSV + `.xlsx` verification whenever local credentials are absent; never store or echo tokens, account logins, document IDs/URLs, or local absolute paths in tracked files, `cards/`, or UI DOM.

4. **Idempotent Proxy-Aware `publish.py` + Studio Live Release Flow**:
   - Route GitHub requests through the Windows system proxy while forcing Gitee requests direct (`ProxyHandler({})`, no proxy).
   - Make Stage 4 (Gitee) fully idempotent (`GET` existing tag release, skip existing attachments), handle GitHub partial (`starter`) or conflicting assets, verify `DownloadTest` reachability, support configurable/detected Gitee `target_commitish`, add transient retries, and support hotfix `PatchN.md` drafting.
   - Expose confirmation-gated live release execution in Studio Stage 3 (requiring passed Dry-Run, local credential readiness, and explicit typed tag confirmation) with live streaming job logs.

5. **Post-Refactor Updater Stability & Real-Package Verification**:
   - Set `UpdateService._client.Timeout = Timeout.InfiniteTimeSpan` so `PackageDownloader`'s `30 s` header/body stall timeout governs slow networks without aborting healthy sustained downloads.
   - Align `ReleaseInstaller.ValidateInstalledLayout()` with minimal forward-compatible layout validation and verify reusable `assets/images` / `python` directories only when reuse is planned.
   - Execute isolated real-package regression tests under `agent/temp/` (clean `.7z` / `Setup.exe` install, `v1.3.14` -> new version upgrades, hotfix `Patch1` -> `Patch2`, lock contention, failover, rollback) and live external verification (local Eagle sync, QQ Docs sync, and Beta-channel GitHub+Gitee release & real `v1.3.14` client upgrade) upon maintainer authorization.

## Non-Goals

- Changing Python recognition algorithms, thresholds, regions, or database/ANN binary formats.
- Modifying the native C++ launcher (`src/LumiTracker.Launcher/`).
- Automating Git commits/pushes, Baidu Pan uploads, or Bilibili posting inside Card Studio.
- Embedding OAuth/login UI, account tokens, or personal document URLs inside tracked code or `cards/`.
