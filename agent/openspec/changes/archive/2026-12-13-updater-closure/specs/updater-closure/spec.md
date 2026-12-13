# Spec Delta: Updater Closure

## Requirement 1: Optional Package Omission, Directory-Agnostic Validation & Self-Healing Reuse

`IReleaseFeedProvider`, `UpdateCoordinator`, and `ReleaseInstaller` SHALL distinguish between optional packages (`Assets`, `Python`) that are *declared and downloaded*, *declared and reused*, and *omitted* by remote release metadata, SHALL avoid hardcoded internal file/subdirectory assumptions during layout validation, and SHALL self-heal missing local reusable directories during version-advancing upgrades by downloading the declared package fresh.

- **WHEN** remote release metadata omits `Package-Python-*.txt` (or `Package-Assets-*.txt`)
- **THEN** `UpdateCoordinator` SHALL NOT fail on missing local `python/` (or `assets/images/`), `ReleaseInstaller.StageAsync` SHALL NOT copy the omitted directory from `reuseAppDir`, the committed `LumiTracker.ini` SHALL NOT carry over a stale package ID for the omitted package, and same-`InfoName` hotfix idempotence SHALL NOT falsely short-circuit if a previously installed optional package was dropped.
- **WHEN** upgrading (`liveVersion < release.version`) and remote release metadata declares `Package-Python-*.txt` (or `Package-Assets-*.txt`) with an ID matching live `LumiTracker.ini` AND the corresponding reusable directory in `reuseAppDir` exists and is non-empty
- **THEN** `UpdateCoordinator` SHALL reuse that directory from `reuseAppDir` without re-downloading.
- **WHEN** upgrading (`liveVersion < release.version`) and remote release metadata declares `Package-Python-*.txt` (or `Package-Assets-*.txt`) with an ID matching live `LumiTracker.ini` BUT the corresponding reusable directory in `reuseAppDir` is missing or empty (or `reuseAppDir` is missing)
- **THEN** `UpdateCoordinator` SHALL NOT fail on reuse validation and SHALL instead include that declared package in `PackagesToDownload` to self-heal from remote.
- **WHEN** live `LumiTracker.ini` already points to an existing non-empty installation with `liveVersion >= release.version`
- **THEN** `UpdateCoordinator` SHALL preserve the `AlreadyInstalledByAnotherProcess` early return without attempting to replace an equal/newer or running version directory.
- **WHEN** validating a staged or committed `LumiTrackerApp-<token>` directory
- **THEN** `ReleaseInstaller` SHALL require only that the directory exists and contains at least one filesystem entry (no hardcoded `*.exe` or `python/` assumptions), while preserving ZipSlip, symlink, token, and running-directory protection.

## Requirement 2: Verified Cache Reuse, Byte-Level HTTP `Range` Resume & Download Guardrails

`PackageDownloader` SHALL reuse verified cached archives, support byte-level HTTP `Range` resume with safe automatic fallback, and protect failover against transient `.part` delete locks and bogus/oversized `200 OK` responses.

- **WHEN** `package.ZipPath` already exists with matching `Size` (when `> 0`) and `Checksum` (MD5)
- **THEN** `PackageDownloader` SHALL skip network transfer for that package and advance overall progress consistently without skewing transfer speed or known-size totals.
- **WHEN** `package.ZipPath` exists with truncated or corrupt bytes
- **THEN** `PackageDownloader` SHALL NOT reuse it and SHALL replace it atomically only after a verified download.
- **WHEN** `package.ZipPath + ".part"` exists with length equal to `package.Size > 0` and matching MD5
- **THEN** `PackageDownloader` SHALL promote it atomically to `package.ZipPath` without network transfer; if MD5 mismatches or length exceeds `package.Size`, it SHALL mark `ignoreExistingPart` and attempt best-effort deletion before downloading from offset `0`.
- **WHEN** a transfer stalls or drops mid-stream (`HttpRequestException`, `IOException`, premature EOF, or `TimeoutException`)
- **THEN** `PackageDownloader` SHALL retain `.part` and send `Range: bytes=<offset>-` on the next attempt/mirror, appending only on verified `206 Partial Content` (`bytes` unit, matching `From`, valid span/total), continuing valid advancing bounded `206` segments without consuming failure retries, falling back to full rewrite from offset `0` on valid `200 OK`, and recovering from `416 Range Not Satisfiable` via `ignoreExistingPart` full-rewrite state (bounded to at most one immediate same-mirror recovery) even if `.part` cannot be deleted.
- **WHEN** a mirror returns HTTP `200 OK` with `Content-Length != package.Size` or streams more than `package.Size` bytes (for `package.Size > 0`)
- **THEN** `PackageDownloader` SHALL abort the transfer and fail over to the next mirror without corrupting a healthy existing `.part` on header rejection.
- **WHEN** `.part` reset is required (MD5 mismatch, oversized stream, or `416`)
- **THEN** deletion SHALL be best-effort (ignoring transient `IOException`/`UnauthorizedAccessException`) paired with `ignoreExistingPart = true` so antivirus locks never abort failover or cause repeated rejected `Range` loops; when the caller cancels a download (`cancellationToken.IsCancellationRequested`), `.part` SHALL be retained so retrying the same version resumes via HTTP `Range`.

## Requirement 3: Fresh Release Discovery, Cancellable Download & Simplified Cleanup

`UpdateService.TryUpdateAsync` SHALL NOT permanently short-circuit using a cached `releaseMeta` from earlier in the same process session, SHALL guard against calls after disposal, SHALL retry discovery via Core's cancellable backoff helper, SHALL allow user cancellation during Connecting/Downloading (disabling Cancel during `UnzipAndCopy`/`UpdateLauncher` and retaining `.part` for same-version resume), and SHALL NOT alter WPF `Lang*.resx` localization strings. Both writable and elevated installs SHALL unify download caching in `UserDataRoot\update-cache` (keeping `.staging-*` in `InstallRoot`). `ReleaseInstaller.CleanupObsoleteVersions` SHALL delete all inactive `LumiTrackerApp-*` versions, obsolete `LumiTracker.ini.bak`, `.staging-*`, legacy `AppDir\cache`, and stale `UserDataRoot\update-cache` files (catching `UnauthorizedAccessException` gracefully on read-only `InstallRoot` while still pruning `UserDataRoot\update-cache`).

## Requirement 4: Inno Legacy `HKLM32` Safety Net, Hidden Elevated `--apply-update` & `ghproxy` Sync

- **WHEN** `Setup.exe` runs in non-admin mode (`not IsAdminInstallMode`) interactively (`not WizardSilent`) and a legacy installation exists in `HKLM32` under `{BCAFDB6D-6D6F-4482-A8B3-745B1A2C3AB2}_is1`
- **THEN** `cicd/packaging/setup.iss` SHALL display the target directory on the Ready page (`AlwaysShowDirOnReadyPage=yes`) and prompt the user (using 3-language `[CustomMessages]`) to relaunch via Win32 `ShellExecuteW` with empty verb and `/ALLUSERS` (bypassing Inno's `IsProtectedSrcExe` restriction while preserving Inno's UAC bootstrap and `runasoriginaluser` post-install launch), exiting the original instance only when `Res > 32`.
- **WHEN** in-app update starts and `InstallRootAccess.CanWrite(paths.InstallRoot)` returns `false`
- **THEN** `UpdateService` SHALL serialize preparation with a lock at `UserDataRoot\update-cache`, execute `UpdateCoordinator.PreparePackagesAsync` non-elevated using delete-sharing INI reads (`FileShare.ReadWrite | FileShare.Delete`), record `ExpectedPackageIds` for every declared package (including reused packages), bind the prepared plan file via SHA-256 digest and a read-only lock handle, and only after packages are verified SHALL spawn an elevated `--apply-update` child process (`runas`, `WindowStyle = ProcessWindowStyle.Hidden`) to execute `UpdateCoordinator.ApplyPreparedAsync`.
- **WHEN** `--apply-update` runs elevated
- **THEN** the app entry point (`Main` and `OB`) SHALL detect `--apply-update` before constructor `SystemEvents.SessionSwitch` subscription and guard `OnExit`/`OnDispatcherUnhandledException`, bypass `SingleInstanceGuard`, GUI creation, and `AppEnvironment` initialization (avoiding lock collisions on the parent's open log file or initializing Main's log from OB), derive `InstallRoot` strictly from its own executable's `AppPaths`, verify the manifest SHA-256 digest, acquire `InstallRoot\.update.lock`, re-read live `LumiTracker.ini` and verify reused package IDs match `ExpectedPackageIds`, hash and extract every prepared archive through a single `FileShare.Read` handle (zero TOCTOU), execute `StageAsync` + `Activate`, best-effort clean all older inactive `LumiTrackerApp-*` directories, write the result JSON atomically, and exit so the non-elevated parent logs diagnostics, removes only its owned temp/cache files after child exit, and restarts normally without retaining admin privileges.
- **WHEN** the user cancels UAC elevation (`Win32Exception` `1223`) or elevated apply fails
- **THEN** `UpdateService` SHALL report failure cleanly without crashing, SHALL NOT delete in-flight files while a launched child is still running, and SHALL retain verified archives in `UserDataRoot\update-cache` so retrying avoids re-downloading.
- **WHEN** release Dry-Run or Publish executes via `cicd/scripts/publish.py` or Card Studio
- **THEN** `cicd/scripts/ghproxy_sync.py` SHALL probe public mirrors directly (`ProxyHandler({})`) against `DownloadTest` MD5 + `Range 206` during Dry-Run (read-only) and commit refreshed mirrors to Gitee `ghproxy.txt` during Publish (non-fatal after release, idempotent, reusing `GITEE_TOKEN` from Studio credentials, hard-blocking empty overwrites on 0 healthy mirrors, with zero new Studio UI buttons).
