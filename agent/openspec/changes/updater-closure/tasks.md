# Tasks: Updater Closure

## Phase 0: Align Decisions & OpenSpec Review (Complete Before Coding)
- [x] Confirm **D1**: Package-level verified `cache/` reuse + byte-level HTTP `Range` (`206`/`200`/`416`) resume.
- [x] Confirm **D2**: Scheme A — Inno `HKLM32` legacy safety net + non-`runas` `/ALLUSERS` relaunch (3-lang `[CustomMessages]` in `setup.iss`) + in-app non-elevated download (`UserDataRoot\update-cache`) & log-free, TOCTOU-free elevated `--apply-update` Stage+Activate.
- [x] Confirm client layout simplification (directory exists & non-empty only) + self-healing download fallback during upgrades when local reusable directory is missing.
- [x] Confirm 4-layer automated verification (xUnit, `verify.ps1`, Phase A `0.0.0` live pull, Phase B local packaged loopback + real Main/OB `--apply-update` child process test) + 3-item human review handoff.
- [x] Complete OpenSpec Review Round 1 (Astra single review) & triage findings into OpenSpec.
- [x] Complete OpenSpec Review Round 2 (Astra resume P0-only + Astra cold-start full review in parallel) & finalize OpenSpec.

## Phase 1: Forward Compatibility, Minimal Validation & Self-Healing (`LumiTracker.Core.Updating`)
- [x] Add `PackagePlan` and `PlanInstall` to `IReleaseFeedProvider` / `GiteeGitHubLegacyFeedProvider` (keeping `PlanPackages` delegating cleanly).
- [x] Update `UpdateCoordinator` to use `PackagePlan`, self-heal missing local reusable `Assets`/`Python` directories on version-advancing upgrades, omit stale INI IDs for omitted optional packages, preserve equal-version early return, and guard same-`InfoName` hotfix idempotence when optional packages are removed.
- [x] Simplify `ReleaseInstaller.ValidateLayout` / `ValidateInstalledLayout` to directory exists & non-empty only, open `ReadIniApplicationSection` with `FileShare.ReadWrite | FileShare.Delete`, add `HasReusableResource`, update `StageAsync` with optional `reusedPackages` and `pinnedPackageStreams` (TOCTOU-free `ZipArchive`), and make `CleanupObsoleteVersions` skip gracefully on `UnauthorizedAccessException`.
- [x] Update and expand xUnit tests in `ReleaseFeedTests.cs`, `ReleaseInstallerTests.cs`, and `UpdateLifecycleTests.cs`.

## Phase 2: Download Resilience, Cache Reuse, HTTP `Range` & `UpdateService` Freshness
- [x] Implement verified `cache/` reuse, complete `.part` promotion, byte-level HTTP `Range` (`206` with `bytes` unit & bounded span support / `200` fallback / `416` recovery with `ignoreExistingPart` state), premature-EOF preservation, oversized/mismatched-200 rejection, best-effort `.part` delete, and session-transferred speed/ETA with consistent known-size totals in `PackageDownloader`.
- [x] Add `UpdateCoordinator.DiscoverWithRetryAsync` (fresh discovery + cancellable backoff), remove permanent session `releaseMeta` short-circuit in `UpdateService.TryUpdateAsync`, and add `_disposed` guard without touching WPF `Lang*.resx`.
- [x] Add targeted xUnit coverage in `tests/LumiTracker.Tests/Updating/UpdateTransportTests.cs`.

## Phase 3: Inno Legacy `HKLM32` Safety Net & In-App `--apply-update` UAC Elevation (Scheme A)
- [x] Add `HKLM32` legacy safety-net detection `[Code]` (calling Win32 `ShellExecuteW` with empty verb + `/ALLUSERS` and `Res > 32` check to bypass Inno `IsProtectedSrcExe` and preserve `runasoriginaluser`) and 3-language `[CustomMessages]` to `cicd/packaging/setup.iss`.
- [x] Add `InstallRootAccess.CanWrite`, `UpdateCoordinator.PreparePackagesAsync` / `ApplyPreparedAsync` (recording `ExpectedPackageIds` for all declared packages, single-handle `FileShare.Read` MD5+extract TOCTOU elimination, account-independent cache path validation, safe obsolete cleanup), and `ElevatedUpdateRunner` (SHA-256 manifest binding, log-free execution).
- [x] Wire shared cache lock (`UserDataRoot\update-cache`), scoped post-success cleanup, locked manifest handoff, and `--apply-update` lifecycle (detected before constructor `SessionSwitch` subscription, guarding `OnExit`/`OnDispatcherUnhandledException`, no `AppEnvironment` in child, clean parent shutdown tracking) into `UpdateService.cs`, `src/LumiTracker/App.xaml.cs`, and `src/LumiTracker.OB/App.xaml.cs`.
- [x] Add xUnit coverage for write-access probing, `PreparePackagesAsync`/`ApplyPreparedAsync`, manifest SHA-256 tamper rejection, TOCTOU-free pinned extraction, shared cache lock serialization, and read-only `CleanupObsoleteVersions`.

## Phase 4: 4-Layer Verification, Dual-Stage Code Review & Visual Report
- [x] Run Layer 1 (isolated xUnit `-p:LumiTestBuild=true`) and Layer 2 (`cicd/scripts/verify.ps1 -Suite fast`).
- [x] Run Layer 3 (Phase A: `currentVersion = 0.0.0` live remote pull + reset-install cache reuse with 0 ZIP requests + truncated `.part` live `Range` replay under `agent/temp/updater-live-test/`).
- [x] Run Layer 4 (Phase B: isolated Release Publish + `package.py` + `Setup.exe` + `127.0.0.1` loopback replay + `--smoke-resources` + NTFS read-only ACL test + real Main & OB `--apply-update` child-process execution under locked parent logs under `agent/temp/updater-loopback-test/`).
- [x] Stage all intended changes (`git add`, no commit) and complete Code Review Round 1 (Astra single review on staged diff) + triage & fix genuine issues.
- [x] Complete Code Review Round 2 (Astra resume P0-only + Astra cold-start full review in parallel on staged diff) + triage, fix if needed, re-verify, and re-stage.
- [x] Perform Leader systematic final acceptance audit and deliver visual HTML report + human review checklist (`Setup.exe` path, optional UAC click, final diff review).

## Phase 5: Closing Polish & Mirror Sync Integration
- [x] Add `AlwaysShowDirOnReadyPage=yes` to `cicd/packaging/setup.iss` and `WindowStyle = ProcessWindowStyle.Hidden` to elevated `--apply-update` launch in `UpdateService.cs`.
- [x] Enable Cancel during download in `StyledContentDialogService.cs` / `UpdateService.cs` (zero new `Lang*.resx` keys), retain `.part` on caller cancellation in `PackageDownloader.cs`, and unify download cache at `UserDataRoot\update-cache` with ordered `cacheLock -> installLock` acquisition.
- [x] Simplify `CleanupObsoleteVersions` and `CleanupAfterActivation` in `ReleaseInstaller.cs` to remove all inactive `LumiTrackerApp-*`, `.bak`, `.staging-*`, and stale `update-cache` files without retaining a predecessor backup.
- [x] Implement `cicd/scripts/ghproxy_sync.py` (forced-direct MD5 + `Range 206` scanner + Gitee Contents API sync reusing Studio `GITEE_TOKEN`) and integrate into `publish.py` Dry-Run/Execute and Card Studio (`server.py`, `stage3_release.js`) with zero new Studio UI buttons.
- [x] Run full C# xUnit, Debug/Release x64 MSBuild + resource smoke, Python `cicd/tests/`, rebuild isolated `Setup.exe` & `0.0.0` UAC bundle, run live read-only `ghproxy_sync --dry-run`, stage clean files, and update the final HTML report.

Execution results (2026-12-10): Layer 1 C# xUnit passed 258/258 (0 failed, 0 skipped); Debug & Release x64 MSBuild 0 warnings / 0 errors; 4/4 Main/OB `--smoke-resources` passed; Python CICD passed 107/107 (including `test_ghproxy_sync.py` real loopback trickle + subprocess exit regressions); Phase 5 Astra high-effort standard-mode reviews (R1 single + R2 parallel resume P0 & cold-start full) closed all 5 findings (0 P0 remaining); isolated Release `Setup.exe` + `0.0.0` UAC bundle rebuilt cleanly; live read-only `ghproxy_sync --dry-run` verified 8/25 healthy mirrors (top 6 all `<5s` with MD5 + strict `Content-Range` 206). Layer 2 `verify.ps1 -Suite fast` retained only pre-existing out-of-scope failures (4 unchanged card-script tests + 12 `cards/` source-art descriptor mismatches). The checked verification tasks record execution, not final human commit authorization.
