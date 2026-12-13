# Design: Updater Forward Compatibility, Resume & Privilege Closure

## 1. Delta Audit vs Pre-Refactor `v1.3.14` (Practical Scope Only)

| Capability | Legacy `v1.3.14` | Current `develop` (`f6a45be`) | Final Target in `updater-closure` |
| --- | --- | --- | --- |
| Architecture & threading | 960-line WPF monolith, hardcoded URLs | Non-WPF `Core.Updating`, config-driven feeds, off-UI install + exit rollback wait | Preserve; add `PackagePlan`, `InstallRootAccess`, `ElevatedUpdateRunner`, and split `Prepare`/`Apply` for UAC |
| Mirror racing (`ghproxy`) | `WhenAny` first return (no failover, losers uncancelled) | Concurrent MD5-verified probe, cancels losers, ordered failover list | Keep client racing; add `cicd/scripts/ghproxy_sync.py` direct mirror scan in release Dry-Run & Gitee `ghproxy.txt` sync in release Execute |
| Slow-network & stall guard | `Timeout=300s` total hard cutoff | `Timeout=Infinite`, 30 s per-header/per-read stall failover | Add best-effort `.part` delete + oversized/mismatched-200 rejection |
| Resume & cache reuse | None | None (always deletes `.part`, ignores `cache/`) | **Add unified `UserDataRoot\update-cache` verified reuse + byte-level HTTP `Range` (`206`/`200`/`416`) + user-cancellable download preserving `.part` for resume** |
| Client layout validation | None | Hardcoded `*.exe` + non-empty `python/` | **Simplify to directory exists & non-empty only** (keep ZipSlip/symlink/token guards; quality checks remain in `package.py`) |
| Optional `Python`/`Assets` | Assumed all 3 always exist | `UpdateCoordinator`/`StageAsync` still require `Assets` & `Python`; missing local dir aborts | **Full 3-state `PackagePlan` (download/reuse/omitted) + self-healing download during version upgrades if local reuse dir is missing** |
| Transactional activation & cleanup | Deleted old dirs upfront; in-place extract; no hotfix dir isolation | `.staging-*` + `.replaced-*` + `.bak` + atomic INI swap + `.update.lock` + `PatchN` isolation + kept predecessor | Keep transactional safety (`File.Replace` + `FileBackup` rollback); simplify post-restart cleanup to delete all inactive `LumiTrackerApp-*`, `.bak`, `.staging-*`, and stale cache |
| Session `releaseMeta` cache | Permanent per-session cache | Still permanently cached in `UpdateService` | **Always fetch fresh on check + `_disposed` guard + retry backoff (via Core helper)** |
| Inno legacy detection & UAC | `HKLM32` admin (`Program Files`) | `PrivilegesRequired=lowest` + `dialog`; no fallback prompt; no in-app UAC | **Scheme A: Inno `AlwaysShowDirOnReadyPage=yes` + `[Code]` `HKLM32` safety net -> non-`runas` `/ALLUSERS` + in-app non-elevated download & hidden-window, log-free elevated `--apply-update` Stage+Activate** |

## 2. Optional Package Forward Compatibility, Minimal Validation & Self-Healing Reuse

### 2.1 `PackagePlan` & `IReleaseFeedProvider`
Introduce an immutable plan record in `src/LumiTracker.Core/Updating/UpdateModels.cs`:
```csharp
public sealed record PackagePlan(
    IReadOnlyList<AttachMeta> PackagesToDownload,
    IReadOnlySet<EPackageType> ReusedPackages,
    IReadOnlySet<EPackageType> DeclaredPackages);
```
Add `PackagePlan PlanInstall(ReleaseMeta meta, IReadOnlyDictionary<string, string> installed, string cacheDir)` to `IReleaseFeedProvider` and implement it in `GiteeGitHubLegacyFeedProvider`:
- `PlanPackages(...)` remains on `IReleaseFeedProvider` and delegates to `PlanInstall(...).PackagesToDownload` so existing unit tests and callers stay compatible.
- Each `Package-<Type>-<Id>-<Size>-<Md5>.txt` asset is parsed and validated identically to today (`Patch` remains mandatory; duplicate types throw `InvalidDataException`).
- `DeclaredPackages` contains every parsed `EPackageType` present in `meta.assets`.
- For `Assets` and `Python`:
  - Declared & ID differs from `installed` (or `installed` lacks the key) -> in `PackagesToDownload` and `DeclaredPackages`.
  - Declared & ID matches `installed` (case-insensitive) -> in `ReusedPackages` and `DeclaredPackages`.
  - Not present in `meta.assets` -> in none of `PackagesToDownload`, `ReusedPackages`, or `DeclaredPackages`.

### 2.2 Self-Healing Reuse & Omission-Aware Planning (`UpdateCoordinator`)
In `UpdateCoordinator`:
- **Equal-or-newer version boundary**: When live `LumiTracker.ini` points to an existing non-empty `liveDir` with `liveVersion >= release.version`, preserve the existing `AlreadyInstalledByAnotherProcess = true` early return (never attempting to replace an equal/newer or running version directory). Self-healing of missing optional `assets/images` or `python` directories applies specifically to **version-advancing upgrades** (`liveVersion < release.version`).
- When resolving `effectiveInstalled` from `liveIni` and `reuseAppDir`:
  - Populate `effectiveInstalled[key] = liveId` for `Patch`, and for optional `Assets` / `Python` **only when `ReleaseInstaller.HasReusableResource(reuseAppDir, type)` is true** (`assets/images` or `python` exists and contains at least one entry).
  - Consequence:
    1. Declared optional package with matching ID and present local directory -> reused locally, 0 extra download.
    2. Declared optional package with matching ID but missing/empty local directory -> omitted from `effectiveInstalled`, so `PlanInstall` automatically places it in `PackagesToDownload` (self-healing!).
    3. Omitted optional package (`Package-Python-*.txt` or `Package-Assets-*.txt` absent from `meta.assets`) -> omitted from `DeclaredPackages`, `ReusedPackages`, and `PackagesToDownload` regardless of local directories.
    4. Missing `liveDir` (`reuseAppDir == null`) -> `effectiveInstalled` is empty, so all declared packages download fresh instead of borrowing stale IDs from the running process snapshot.
- **Same-`InfoName` hotfix idempotence guard**:
  - Short-circuit as `AlreadyInstalledByAnotherProcess` only when:
    - `reuseAppDir != null` and `committedVersion.InfoName` equals `release.version.InfoName` (case-insensitive),
    - `plan.PackagesToDownload.Count > 0` and every package in `plan.PackagesToDownload` already equals `effectiveInstalled[type]` (which also guarantees no self-healing optional package was missing), AND
    - No optional package (`Assets`, `Python`) recorded with a non-empty value in `liveIni` was removed from `plan.DeclaredPackages`.
- **Target INI package IDs**:
  - Build target `ids` strictly from `plan.DeclaredPackages`: carry `effectiveInstalled[type]` for `plan.ReusedPackages`, set downloaded `PackageId` for `plan.PackagesToDownload`, and leave omitted optional packages absent (so `ReleaseInstaller.Activate` writes an empty value such as `Python = ` without inheriting stale IDs).

### 2.3 Directory-Agnostic Client Validation & Stream-Pinned Extraction (`ReleaseInstaller`)
- Simplify `ValidateLayout(string directory)` and `ValidateInstalledLayout(string directory)` to verify only:
  ```csharp
  Directory.Exists(directory) && Directory.EnumerateFileSystemEntries(directory).Any()
  ```
- Remove hardcoded `*.exe` top-level checks and `python/` non-empty checks from the client updater. Keep all security & transaction guards: ZipSlip/symlink rejection in `ExtractAsync`, `UpdatePaths.ValidateToken`, non-reparse-point staging/target checks, and refusal to overwrite the running `_paths.AppDir`.
- `HasReusableResource(string directory, EPackageType package)` checks non-empty `assets/images` (`Assets`) or `python` (`Python`) solely to decide reuse vs self-healing download.
- `ReleaseInstaller.ReadIniApplicationSection` opens `LumiTracker.ini` via `FileStream(..., FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)` wrapped in `StreamReader` (instead of `File.ReadLines`), so concurrent unlocked preparation reads never block another updater's atomic `File.Move(temporaryIni, ini, overwrite: true)`.
- `ReleaseInstaller.StageAsync` accepts optional `IReadOnlySet<EPackageType>? reusedPackages = null` and optional `IReadOnlyDictionary<EPackageType, Stream>? pinnedPackageStreams = null`:
  - When `reusedPackages != null`, copy `assets/images` iff `reusedPackages.Contains(EPackageType.Assets)` and copy `python` iff `reusedPackages.Contains(EPackageType.Python)`.
  - When `reusedPackages == null` (legacy direct unit-test callers), preserve `!packages.Any(...)` default behavior.
  - When `pinnedPackageStreams` supplies an already-open, already-verified `Stream` for a package (rewound to position `0`), `ExtractAsync` opens `new ZipArchive(stream, ZipArchiveMode.Read, leaveOpen: true)` directly instead of reopening the path by filename — eliminating TOCTOU between MD5 verification and extraction.

## 3. Download Resilience, Verified Cache Reuse & Byte-Level HTTP `Range` (`PackageDownloader`)

### 3.1 Package-Level Verified Cache Reuse & Complete `.part` Promotion
For each `package` in `packages`:
1. Ensure cache directory exists.
2. If `File.Exists(package.ZipPath)`:
   - Verify `(package.Size <= 0 || new FileInfo(package.ZipPath).Length == package.Size)` and MD5 matches `package.Checksum` (case-insensitive).
   - On match: skip network transfer, add `package.Size > 0 ? package.Size : 0` to `completed` (keeping `completed` strictly consistent with `total = packages.Sum(p => Math.Max(0, p.Size))`), report progress (`force: true`), and continue.
   - On mismatch: do not trust; leave untouched until replaced atomically by a newly verified `.part`.
3. Before HTTP requests, inspect `part = package.ZipPath + ".part"` when `File.Exists(part)` and `package.Size > 0`:
   - If `partLen == package.Size`: compute MD5; if matching `package.Checksum`, `File.Move(part, package.ZipPath, overwrite: true)` immediately (0 HTTP requests); otherwise best-effort delete `part` and set `ignoreExistingPart = true`.
   - If `partLen > package.Size`: best-effort delete `part` and set `ignoreExistingPart = true`.

### 3.2 Byte-Level HTTP `Range` Resume (`206` / `200` Fallback / `416` Recovery)
Maintain per-package `bool ignoreExistingPart = false`. Within the `(mirror, attempt)` loop (allowing at most **one** in-place full-GET recovery per `(mirror, attempt)` upon `416`, guarded by `bool recovered416 = false`, and an inner bounded-continuation `while (true)` loop so valid advancing bounded `206` segments do NOT burn failure retry attempts):
1. Determine `existingOffset`:
   - If `!ignoreExistingPart && File.Exists(part)`, read its byte length; use `existingOffset > 0 && (package.Size <= 0 || existingOffset < package.Size)` to decide whether to attach `Range: bytes=<existingOffset>-` on an explicit `HttpRequestMessage(HttpMethod.Get, url)`.
   - If `ignoreExistingPart` is true, set `existingOffset = 0` and send a plain GET without `Range`.
2. Send request with `HttpCompletionOption.ResponseHeadersRead` guarded by `headerCts` (`_readTimeout`).
3. Handle response status:
   - **`416 Range Not Satisfiable`** (when `existingOffset > 0`):
     - Best-effort delete `part` AND set `ignoreExistingPart = true` (guarantees full rewrite on next request even if an AV scanner blocks deletion!).
     - If `!recovered416`, set `recovered416 = true` and immediately retry this same `(mirror, attempt)` once from offset `0`; otherwise record failure and continue failover.
   - **`206 Partial Content`**:
     - Valid ONLY when `existingOffset > 0`, `response.Content.Headers.ContentRange` has `HasRange == true`, `string.Equals(range.Unit, "bytes", StringComparison.OrdinalIgnoreCase)`, `range.From == existingOffset`, `range.To is long rangeTo && rangeTo >= existingOffset`, `range.HasLength && range.Length is long rangeTotal && rangeTo < rangeTotal`, and when `package.Size > 0`: `(rangeTotal == package.Size)` and `(ContentLength == null || ContentLength == rangeTo - existingOffset + 1)`. Record `expectedSegmentEnd = rangeTo + 1` and `effectiveTotalSize = package.Size > 0 ? package.Size : rangeTotal`.
     - If invalid `Content-Range` or unexpected `206` with `existingOffset == 0`: throw `InvalidDataException` and fail over without modifying `part`.
     - Open `part` with `FileMode.Append` (verifying `output.Length == existingOffset`), set `current = existingOffset`.
   - **`200 OK`**:
     - When `package.Size > 0` and `response.Content.Headers.ContentLength is long contentLength && contentLength != package.Size`: throw `InvalidDataException` immediately before opening/truncating `part` (rejects bogus error HTML pages without discarding a healthy `.part`).
     - Open `part` with `FileMode.Create` (truncating/overwriting from `0`), clear `ignoreExistingPart = false`, set `current = 0`.
   - Any other non-success status: `EnsureSuccessStatusCode()` throws `HttpRequestException`; preserve `part` and fail over.
4. Body streaming:
   - Read chunks under per-read `readCts` (`_readTimeout`).
   - **Oversized body guard**: if `(package.Size > 0 && current + count > package.Size)` OR `(isPartial && current + count > expectedSegmentEnd)`, abort transfer, mark `resetPart = true`, and throw `InvalidDataException` to fail over immediately.
   - Increment `current += count` and `sessionTransferred += count`.
   - Report progress with `DownloadedBytes = completed + (package.Size > 0 ? Math.Min(current, package.Size) : 0)`, `TotalBytes = total`, `BytesPerSecond = elapsed > 0 ? sessionTransferred / elapsed : 0`, `ElapsedSeconds = elapsed`.
5. Post-stream verification:
   - For a `206` response: if `current < expectedSegmentEnd`, the response ended prematurely mid-segment -> throw `IOException("Package download ended prematurely.")` (charging a failure attempt while keeping `part` for resume). If `current == expectedSegmentEnd && current < effectiveTotalSize` (a complete, valid RFC-9110 bounded segment with strict forward progress), continue the inner loop immediately to fetch the next range **without charging a failure retry**!
   - For a `200` response: if `package.Size > 0 && current < package.Size`, throw `IOException("Package download ended prematurely.")` and **keep `part`** (`ignoreExistingPart = false`) so the next retry/mirror resumes from `current`.
   - Once complete (`current == effectiveTotalSize`, or EOF for unknown-size `200`), compute MD5 of `part`: if mismatch, mark `resetPart = true` and throw `InvalidDataException("Package checksum mismatch.")`.
   - On MD5 match: `cancellationToken.ThrowIfCancellationRequested()`, `File.Move(part, package.ZipPath, overwrite: true)`.
6. **Best-effort `.part` cleanup & cancellation resume**:
   - When `resetPart` is true (MD5 mismatch, oversized stream, or `416`): set `ignoreExistingPart = true` and attempt `File.Delete(part)` catching `IOException` / `UnauthorizedAccessException` so transient AV locks never abort failover or cause repeated rejected `Range` loops.
   - Preserve `part` across user cancellation (`cancellationToken.IsCancellationRequested`), transient network/stream drops, premature EOF, and read-stall timeouts so retrying the same version resumes immediately via HTTP `Range`.

## 4. `UpdateService` Freshness, Download Cancellation & Simplified Startup Cleanup

- **Testable Core discovery helper (`UpdateCoordinator.DiscoverWithRetryAsync`)**:
  - Moves the retry + cancellable backoff (`500ms * (attempt + 1)`) discovery loop into `LumiTracker.Core.Updating` so `LumiTracker.Tests` can directly unit-test fresh discovery, retry exhaustion, backoff, and cancellation without WPF dependencies.
- **`src/LumiTracker.UI/Services/UpdateService.cs` & `StyledContentDialogService.cs`**:
  - Guard `if (_disposed) return;` at entry of `TryUpdateAsync` (after dispatcher marshal) before creating the linked `CancellationTokenSource`.
  - Always query `_coordinator.DiscoverWithRetryAsync(...)` fresh (remove `Configuration.Get<ReleaseMeta>("releaseMeta")` read short-circuit; keep `Configuration.SetTemporal("releaseMeta", release)` after successful discovery).
  - Expose an active Cancel button (`Lang.Cancel`, reusing existing localization keys with zero `Lang*.resx` changes) during `ProcessMetadata`/`Download`, disable it during `UnzipAndCopy`/`UpdateLauncher`, and switch it to `Lang.OK` (`Checkmark24`/`Success`) upon `ReadyToRestart`. Cancelling during download retains `.part` in `UserDataRoot\update-cache` and resets the prompt to `UpdatePrompt_UpdateAvailable` (orange) so clicking Update again resumes the same version.
- **`src/LumiTracker.Core/Updating/ReleaseInstaller.cs`**:
  - Simplify `CleanupObsoleteVersions()` (run on post-update restart) to remove all inactive `LumiTrackerApp-*` directories (no previous-version backup retained), obsolete `LumiTracker.ini.bak`, `.staging-*`, legacy `AppDir\cache`, and stale files under `UserDataRoot\update-cache` (under `cacheLock`, preserving `.update.lock`).
  - When `InstallRoot` is read-only (`UnauthorizedAccessException`), log a diagnostic skip for `InstallRoot` while still pruning stale files in `UserDataRoot\update-cache` if running the active version.

## 5. Scheme A: Inno Legacy `HKLM32` Safety Net, In-App `--apply-update` UAC & `ghproxy` Maintenance

### 5.1 Inno Setup (`cicd/packaging/setup.iss`)
- Preserve `ArchitecturesAllowed=x64` (32-bit install mode, matching legacy `v1.3.14`), `PrivilegesRequired=lowest`, `PrivilegesRequiredOverridesAllowed=dialog`, and `DefaultDirName={autopf64}\{#MyAppName}-Release`; add `AlwaysShowDirOnReadyPage=yes` so the Ready page always displays the resolved target installation directory.
- Note: Inno Setup's default `UsePreviousPrivileges=yes` automatically selects admin mode for ordinary upgrades over an existing `HKLM32` `v1.3.14` install.
- Add 3-language `[CustomMessages]` (`english`, `chinesesimplified` inside `#if FileExists(...)`, `japanese`) and a compact `[Code]` `InitializeSetup()` safety net for non-admin runs (`not IsAdminInstallMode` and `not WizardSilent`, e.g. `/CURRENTUSER` or explicit per-user mode):
  - Query `HKLM32\Software\Microsoft\Windows\CurrentVersion\Uninstall\{BCAFDB6D-6D6F-4482-A8B3-745B1A2C3AB2}_is1` (`InstallLocation`, fallback `Inno Setup: App Path`).
  - If a legacy path is found, prompt with `MsgBox(FmtMessage(CustomMessage('LegacyAdminInstallPrompt'), [OldPath]), mbConfirmation, MB_YESNO)`:
    - **IDYES**: launch via a small external Win32 `ShellExecuteW@shell32.dll` import (`NativeShellExecute(0, '', ExpandConstant('{srcexe}'), '/ALLUSERS', '', SW_SHOWNORMAL)`) — **NOT Inno's built-in `ShellExec`**, which blocks executing `{srcexe}` before installation via `IsProtectedSrcExe` (`ERROR_ACCESS_DENIED`), and with **empty verb `''` (NOT `'runas'`)** so Inno Setup's own elevation bootstrap triggers UAC and preserves `runasoriginaluser` for post-install launch! Check pointer-width return `Res > 32`: return `False` only when launch succeeded; if `Res <= 32`, report failure cleanly instead of vanishing silently.
    - **IDNO**: return `True` to allow an explicit separate per-user install.

### 5.2 In-App Non-Elevated Download + Log-Free, TOCTOU-Free Elevated `--apply-update`
1. **Write-access probe (`InstallRootAccess` in `LumiTracker.Core.Updating`)**:
   - `CanWrite(string directory)` creates and deletes a unique `.write-probe-<guid>.tmp` file in `directory` (`FileOptions.DeleteOnClose`), returning `false` on `UnauthorizedAccessException` (or access-denied `IOException`) and `true` on success.
2. **Unified shared cache serialization & scoped cleanup**:
   - Both writable (`UpdateCoordinator.InstallAsync`) and read-only elevated (`UpdateService.InstallAsync`) paths unify download caching in `UpdateCoordinator.GetCacheDir(paths)` (`Path.Combine(paths.UserDataRoot, "update-cache")`), keeping `.staging-*` in `InstallRoot` so `Directory.Move` stays atomic on the same volume.
   - Global lock order: acquire `UpdateInstallLock.TryAcquire(userCacheDir)` BEFORE `UpdateInstallLock.TryAcquire(paths.InstallRoot)` (in the elevated path, parent holds `cacheLock` while the elevated child holds `installLock`).
   - Post-success cleanup removes ONLY this run's owned files (`planPath`, `resultPath`, and the downloaded package ZIPs listed in the plan) rather than wiping the whole `update-cache` directory.
3. **Two-phase `UpdateCoordinator` API (existing `InstallAsync` remains intact for writable installs)**:
   - `PreparePackagesAsync(AppVersion currentVersion, ReleaseMeta release, string cacheDir, IProgress<UpdateDownloadProgress>? progress = null, IProgress<EUpdateState>? stages = null, CancellationToken cancellationToken = default)`:
     - Reads live `LumiTracker.ini` read-only (`ReleaseInstaller.ReadIniApplicationSection`) without acquiring `.update.lock`.
     - If live installed version already `>= release.version` (non-empty dir), returns `AlreadyInstalled` immediately (no download, no UAC).
     - Computes `effectiveInstalled` (with `HasReusableResource` self-healing), `PackagePlan`, and omission-aware hotfix idempotence check.
     - Ranks mirrors and runs `PackageDownloader.DownloadAsync` into `cacheDir`.
     - Returns `PreparedUpdate(UpdateInstallResult? AlreadyInstalled, PreparedUpdatePlan? Plan)`. `PreparedUpdatePlan` explicitly records `CurrentVersion`, `TargetVersion`, `CacheDir`, `DownloadedPackages` (`Package`, `PackageId`, `Size`, `Checksum`, `ZipName`), and `ExpectedPackageIds` (mapping **every** declared `EPackageType.ToString()` — including reused optional packages — to its exact expected `PackageId` from `ReleaseMeta`).
   - `ApplyPreparedAsync(PreparedUpdatePlan plan, CancellationToken cancellationToken = default)`:
     - Always uses `paths.InstallRoot` and `paths.AppDir` derived from the helper executable's own `AppPaths(flavor)` (`AppContext.BaseDirectory`), NEVER from manifest fields.
     - Acquires `UpdateInstallLock.TryAcquire(paths.InstallRoot)`.
     - Re-reads live `LumiTracker.ini` under lock (handles concurrent updates / already-installed check / fresh `committedVersion` & `reuseAppDir`).
     - Resolves each `PreparedPackage` strictly by `Path.GetFileName(pkg.ZipName)` inside `plan.CacheDir` (account-independent parent-resolved absolute path; rejects path traversal or reparse-point cache/archive paths).
     - **TOCTOU-free verification & extraction**: opens each required ZIP ONCE with `FileStream(zipPath, FileMode.Open, FileAccess.Read, FileShare.Read)` (denying write/delete on Windows while open), checks length (when `Size > 0`), computes MD5 directly from that stream, rewinds to `0`, and passes the open stream dictionary directly into `installer.StageAsync(..., pinnedPackageStreams)` before disposing handles in `finally`!
     - Re-evaluates needed vs reusable packages against live INI under lock: for every declared optional package in `plan.ExpectedPackageIds` that is NOT in `plan.DownloadedPackages`, require `reuseAppDir != null`, `liveIni.TryGetValue(key, out liveId) && string.Equals(liveId, expectedId, StringComparison.OrdinalIgnoreCase)`, AND `ReleaseInstaller.HasReusableResource(reuseAppDir, type)`; otherwise fail cleanly before staging (preventing silent package-ID drift if another process changed the installation between prepare and apply).
     - Runs `installer.StageAsync(...)` + `installer.Activate(...)`.
     - While still elevated under lock, best-effort removes all older `LumiTrackerApp-*` folders strictly excluding `_paths.AppDir`, the newly activated target, and any newer versions.
     - Returns `UpdateInstallResult`.
4. **Tamper-resistant Manifest Handoff & Log-Free Child Lifecycle (`ElevatedUpdateRunner` in `LumiTracker.Core.Updating`)**:
   - **Manifest binding**: Parent writes UTF-8 JSON to `planPath`, computes `planSha256 = SHA256(bytes)`, opens a read-only lock handle (`FileMode.Open, FileAccess.Read, FileShare.Read` — denying write/delete while child runs), and launches:
     `ProcessStartInfo { FileName = Environment.ProcessPath!, Arguments = $"--apply-update \"{planPath}\" \"{resultPath}\" {planSha256}", Verb = "runas", UseShellExecute = true, WindowStyle = ProcessWindowStyle.Hidden, WorkingDirectory = paths.AppDir }` (`WindowStyle.Hidden` prevents a console window flash because `LumiTrackerApp.exe` / `LumiTrackerOB.exe` are built with `<OutputType>Exe</OutputType>`).
   - **Cancellation & shutdown contract**: Check `token.ThrowIfCancellationRequested()` immediately BEFORE launching the child. Once launched, do NOT kill the child or delete `planPath`/`resultPath` while it is still running; track the child wait inside `_activeInstall` so `CancelAndWaitForRollback(TimeSpan.FromSeconds(10))` waits cleanly for activation to complete, and keep the child self-sufficient if bounded shutdown wait expires before exit.
   - **Log-free elevated child (`Main/App.xaml.cs` & `OB/App.xaml.cs`)**:
     - Detect `private readonly bool _applyUpdate = Environment.GetCommandLineArgs().Contains("--apply-update");` at field initialization (alongside `_smokeResources`) BEFORE `App()` subscribes to `SystemEvents.SessionSwitch` (which would otherwise touch `Configuration.Logger` and lazily initialize default Main `AppEnvironment`!), and guard `OnExit` and `OnDispatcherUnhandledException` when `_applyUpdate` is true so neither touches `Configuration.Logger`, `_host`, `SingleInstanceGuard`, or `MessageBox`.
     - In `OnStartup`, when `_applyUpdate` is true, construct ONLY `new AppPaths(EAppFlavor.Main)` (or `EAppFlavor.OB`), run `ElevatedUpdateRunner.RunAsync(args, paths)`, and call `Shutdown(exitCode)` without showing any window.
     - Inside `ElevatedUpdateRunner.RunAsync`:
       1. Validate `planPath` and `resultPath` (non-reparse regular file paths; `resultPath` in same directory as `planPath`).
       2. Open `planPath` with `FileShare.Read`, read bytes once, verify `SHA256(bytes) == expectedPlanSha256` (constant-time / exact hex compare), deserialize `PreparedUpdatePlan`.
       3. Execute `UpdateCoordinator.ApplyPreparedAsync(...)` with `NullLogger.Instance` (capturing diagnostic error details in `ElevatedUpdateResult` JSON written atomically to `resultPath`).
       4. Parent reads `resultPath`, logs any helper error/result into the parent's already-open `Configuration.Logger`, cleans owned temp/cache files only after child exit, sets `updated_to` + `restart = true`, and restarts non-elevated.
     - On UAC cancel (`Win32Exception` `NativeErrorCode == 1223`): log cleanly, release `planPath` lock and delete only temp `planPath`/`resultPath`, **preserve verified ZIPs in `userCacheDir`**, clear update dialog, set `UpdatePrompt_Failed`.

### 5.3 Automated Public Mirror Scanning & Gitee `ghproxy.txt` Maintenance
- **`cicd/scripts/ghproxy_sync.py`** (pure stdlib, forced direct via `ProxyHandler({})`, zero hardcoded secrets):
  - Merges the current remote `LumiOwO/LumiTracker-Beta@master:ghproxy.txt` with a built-in public mirror pool (~25 mirrors) and concurrently streams `DownloadTest` to verify full MD5 (`18b5491df4f3abef7dfc25f52f508d58`), latency/speed, and `Range: bytes=0-1023` (`206`) support.
  - Ranks healthy mirrors (`range_206` first, then lowest latency, top `max_mirrors=6`) and hard-refuses updating Gitee when 0 healthy mirrors are found.
  - Commits changes via Gitee Contents API (`GET`/`PUT /api/v5/repos/LumiOwO/LumiTracker-Beta/contents/ghproxy.txt`) reusing `cicd/card_studio/credentials.py` (`GITEE_TOKEN`), with idempotent skip and secret sanitization.
- **Release & Studio integration (zero new UI buttons)**:
  - `cicd/scripts/publish.py`: `--scan-ghproxy` runs read-only mirror probing during `plan_release` (warning-only on scan failure); `--sync-ghproxy` runs non-fatal Gitee `ghproxy.txt` sync after Step 4 in `execute_release`.
  - `cicd/card_studio/web/server.py` & `stage3_release.js`: automatically enables `--scan-ghproxy` during Dry-Run (surfacing summary in logs & Dry-Run status banner) and `--sync-ghproxy` during Execute.

## 6. 4-Layer Automated Verification Strategy (All Isolated Under `agent/temp/`)

1. **Layer 1 — Automated xUnit Suite**:
   `dotnet test tests/LumiTracker.Tests/LumiTracker.Tests.csproj -p:Configuration=Debug -p:Platform=x64 -p:LumiTestBuild=true`
   Covering:
   - `PackagePlan` optional `Python`/`Assets` omission + chained upgrades + omission-aware hotfix idempotence;
   - Self-healing missing local reusable dir during version upgrades (and preservation of equal-version early return);
   - Simplified directory-exists & non-empty layout validation;
   - `PackageDownloader`: verified `cache/` reuse, corrupt cache rejection, complete `.part` promotion, byte-level `Range` (`206` full & bounded tail, `bytes` unit check, `200` fallback, `416` recovery including undeletable-but-writable `.part` via `ignoreExistingPart`, premature EOF resume, MD5 mismatch & cancel `.part` delete, AV lock tolerance, oversized/mismatched-200 rejection, session-transferred speed/ETA, mixed `Size == 0` + known-size progress consistency);
   - `DiscoverWithRetryAsync` fresh discovery, backoff & cancellation;
   - `CleanupObsoleteVersions` read-only `UnauthorizedAccessException` graceful skip;
   - `InstallRootAccess.CanWrite`, `PreparePackagesAsync`/`ApplyPreparedAsync`, manifest SHA-256 tamper rejection, single-handle TOCTOU protection, and shared cache lock serialization.
2. **Layer 2 — Repository Gate**:
   `cicd/scripts/verify.ps1 -Suite fast` (Debug/Release x64 0 err/0 warn, full xUnit, Main+OB `--smoke-resources`, Python/CICD suites, Stage 1A).
3. **Layer 3 — Phase A Real Remote Pull (`agent/temp/updater-live-test/`)**:
   Isolated harness (`currentVersion = 0.0.0`, isolated `LUMITRACKER_DATA_ROOT`) against live Gitee + `ghproxy.txt` + GitHub `/releases/latest` (currently `v1.3.14`) with an instrumented `HttpMessageHandler` recording actual ZIP requests and `Range` headers:
   - **Run 1 (Cold pull)**: Full real Gitee discovery, mirror race, download, MD5, unpack, `LumiTracker.ini` write; pin the discovered `ReleaseMeta` for Runs 2 & 3 so concurrent remote publishes cannot flake cache/resume assertions; assert real ZIP downloads > 0.
   - **Run 2 (Cache reuse)**: Reset isolated `install` dir back to `0.0.0` while preserving `cache/`; run update with pinned `ReleaseMeta`; assert **0 ZIP HTTP requests** (distinct from discovery/mirror probes) and successful unpack/activation.
   - **Run 3 (Live Range / 200 fallback)**: Reset isolated `install` dir back to `0.0.0`, remove one complete cached ZIP and place a truncated `.part` (first 256 KB of the real ZIP); run update with pinned `ReleaseMeta`; assert `Range: bytes=262144-` was sent on the wire, log actual remote status (`206` or `200`), and assert MD5 pass + activation.
4. **Layer 4 — Phase B Local Packaged Loopback Replay (`agent/temp/updater-loopback-test/`)**:
   - Isolated `Release x64` Publish + `cicd/packaging/package.py` producing real `Package-{Patch,Assets,Python}-*.{zip,txt}` and `LumiTracker_v*_Setup.exe` (verifying ISCC compiles updated `setup.iss` cleanly without touching `Directory.Build.props` or `develop/publish/`).
   - Local `127.0.0.1` HTTP server exercising real `UpdateCoordinator` + `ReleaseInstaller` + packaged executables:
     - Full cross-version upgrade + `--smoke-resources` on unpacked `LumiTrackerApp.exe` and `LumiTrackerOB.exe`.
     - Omitted `Package-Python` & `Package-Assets` single and chained upgrades.
     - Same-base hotfix isolation (`Patch1 -> Patch2`) and idempotence.
     - Fault injection: mid-stream drop, stall timeout, bogus/oversized 200, bounded multi-segment `206` resume, `200` fallback, `416` recovery, and pre-commit activation rollback.
     - Real NTFS read-only ACL directory verifying `InstallRootAccess.CanWrite == false`, non-elevated `PreparePackagesAsync` into `UserDataRoot\update-cache`, and read-only `CleanupObsoleteVersions` graceful skip.
     - **Real child-process Main & OB `--apply-update` handoff**: while a test parent holds `LumiTracker.log` and `LumiTrackerOB.log` open with `FileShare.Read` (and verifies OB helper does not create/touch Main's log), spawn the real packaged `LumiTrackerApp.exe --apply-update ...` and `LumiTrackerOB.exe --apply-update ...` against isolated writable install dirs and verify exit code `0`, valid `result.json`, committed `LumiTracker.ini`, and zero log-lock errors.
5. **Human Review Handoff (3 required items before shipping Scheme A)**:
   - **Inno Setup acceptance**: Manual double-click of built `Setup.exe` over a legacy `HKLM32` install (verifying both automatic `UsePreviousPrivileges=yes` mode and `/CURRENTUSER` custom prompt -> Win32 `ShellExecuteW` `/ALLUSERS` relaunch + non-elevated post-install launch).
   - **Real UAC elevation acceptance** (required before declaring Scheme A verified end-to-end, since automation cannot click Windows Secure Desktop UAC prompts): update a protected `Program Files` install via in-app update covering UAC accept + non-elevated restart and UAC cancel retaining `UserDataRoot\update-cache` (note alternate-admin credentials if tested, or record as unverified).
   - **Final staged `git diff --cached` review and commit authorization**.
