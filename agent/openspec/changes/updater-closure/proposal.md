# Proposal: Updater Forward Compatibility, Resume & Privilege Closure

## Why

Prior refactoring (`e92f07d` .. `f6a45be`) established core updater resilience compared to legacy `v1.3.14`: non-WPF `LumiTracker.Core.Updating` separation, concurrent `ghproxy` mirror racing with MD5-verified failover, `Timeout.InfiniteTimeSpan` + 30 s per-header/per-read stall failover, `.part` atomic download commits, ZipSlip/symlink guards, `.staging-*` transactional activation with rollback, same-base hotfix directory isolation (`Patch1 -> Patch2`), `.update.lock` cross-process locking, and deferred obsolete-version cleanup.

Four practical gaps remain before closing out the Updater track (without modifying the remote Gitee/GitHub wire protocol):

1. **Optional `Package-Python` / `Package-Assets` forward-compatibility & residual client layout coupling**:
   - `GiteeGitHubLegacyFeedProvider.PlanPackages` discards the declared package set from remote release metadata. `UpdateCoordinator.InstallAsync` and `ReleaseInstaller.StageAsync` therefore still assume `Assets` and `Python` always exist, blocking future releases that omit `Package-Python-*.txt` (or `Package-Assets-*.txt`) and carrying stale INI IDs.
   - `ReleaseInstaller.ValidateLayout` / `ValidateInstalledLayout` still encode structural assumptions (`*.exe` top-level check and non-empty `python/` check) inside the client updater, even though archive integrity is guaranteed by MD5 and release quality is gated by packager smoke probes.
   - When a user's local reusable `assets/images/` or `python/` directory is missing/empty during an upgrade while remote metadata declares the same package ID, the updater currently fails hard instead of self-healing by downloading that package fresh.
2. **No resume / verified-cache reuse on retry**:
   - `PackageDownloader` always deletes `.part` on failure and never reuses an already-verified zip in `cache/`. Interrupting a multi-package or large `Package-Python` download forces restarting from zero.
   - Transient antivirus locks during `.part` cleanup can interrupt mirror failover or leave stale `.part` files blocking recovery, and bogus/oversized HTTP `200 OK` responses from degraded `ghproxy` nodes are not rejected early.
3. **Session-long stale `releaseMeta` cache & read-only cleanup risk**:
   - `UpdateService.TryUpdateAsync` permanently short-circuits using temporal `releaseMeta` within the same process session, preventing manual "Check for Updates" from observing newly published releases or hotfixes.
   - `ReleaseInstaller.CleanupObsoleteVersions` does not catch `UnauthorizedAccessException` when `InstallRoot` is not writable after `just_updated`.
4. **Inno Setup legacy-install discovery & `Program Files` in-app UAC gap**:
   - Legacy `v1.3.14` installed per-machine in 32-bit install mode (`HKLM32`, `C:\Program Files\LumiTracker-Release`), whereas refactored `cicd/packaging/setup.iss` uses `PrivilegesRequired=lowest` + `PrivilegesRequiredOverridesAllowed=dialog`. While Inno's `UsePreviousPrivileges=yes` normally preserves mode on upgrades, any non-admin invocation (e.g. `/CURRENTUSER` or explicit per-user mode selection) bypasses `HKLM32` detection and can create a duplicate installation.
   - Non-elevated in-app updates against a `Program Files` installation fail immediately with `UnauthorizedAccessException` on `.update.lock` and `AppDir\cache`.

## What Changes

All decisions are confirmed by the maintainer and refined through Round 1 architecture review. Changes stay strictly practical and preserve 100% remote protocol compatibility with legacy `v1.3.14`:

1. **Optional package forward compatibility, directory-agnostic validation & self-healing reuse** (`GiteeGitHubLegacyFeedProvider`, `UpdateCoordinator`, `ReleaseInstaller`):
   - Introduce `PackagePlan(PackagesToDownload, ReusedPackages, DeclaredPackages)` and `PlanInstall` so optional packages (`Assets`, `Python`) cleanly distinguish *download*, *reuse*, and *omitted*.
   - Self-heal missing/empty local reusable directories (`assets/images` or `python`) during version-advancing upgrades by automatically falling back to downloading that declared package fresh instead of aborting.
   - Simplify client `ValidateLayout` / `ValidateInstalledLayout` to check only that the version directory exists and is non-empty (removing hardcoded `*.exe` and `python/` checks while keeping ZipSlip/symlink/token/running-dir safety guards).
2. **Download resilience, verified cache reuse & byte-level HTTP `Range` resume** (`PackageDownloader`):
   - Reuse `cache/<ZipName>` only when both byte size (when `> 0`) and MD5 checksum match; never trust corrupt/truncated archives.
   - Implement byte-level HTTP `Range: bytes=<offset>-` resume across retries/mirrors: retain `.part` on network/stall failures, append only on strictly verified `206 Partial Content` + `Content-Range` (`bytes` unit, matching `From`, valid span/total), fall back cleanly to full rewrite on valid `200 OK`, recover from `416`/MD5 mismatch/oversized stream via explicit `ignoreExistingPart` full-rewrite state (even if `.part` cannot be deleted due to AV locks), and promote an already-complete MD5-verified `.part` without re-downloading.
   - Make `.part` deletion best-effort, reject mismatched/oversized HTTP `200` payloads early when `package.Size > 0`, and compute download speed/ETA from session-transferred bytes with consistent known-size totals.
3. **`UpdateService` freshness & read-only startup cleanup resilience** (`UpdateService.cs`, `ReleaseInstaller.cs`):
   - Remove the session-long `releaseMeta` read short-circuit in `TryUpdateAsync`, extract testable discovery/elevation helpers into `LumiTracker.Core.Updating`, add `_disposed` guard and cancellable discovery retry backoff, and keep all WPF `Lang*.resx` localization strings untouched.
   - Gracefully skip `CleanupObsoleteVersions` on `UnauthorizedAccessException`.
4. **Inno legacy `HKLM32` safety net & Scheme A in-app `--apply-update` UAC elevation** (`setup.iss`, `LumiTracker.Core.Updating`, `UpdateService`, `Main/App.xaml.cs`, `OB/App.xaml.cs`):
   - Keep per-user default in `cicd/packaging/setup.iss` and add `[Code]` `InitializeSetup` safety-net detection of `HKLM32` legacy uninstall entries with 3-language `[CustomMessages]` prompting to relaunch via normal `ShellExec` with `/ALLUSERS` (letting Inno's own elevation bootstrap preserve `runasoriginaluser`).
   - Probe `InstallRoot` write access before install: writable installs use the existing in-process flow; non-writable installs (e.g., `Program Files`) serialize on a shared cache lock in `UserDataRoot\update-cache`, download non-elevated (keeping full WPF progress UI, user proxy, and resume), bind the prepared plan via SHA-256 digest + locked read handle, and spawn an elevated `--apply-update` child process (no `AppEnvironment` initialization so it never collides with the parent's locked `LumiTracker.log`) that verifies SHA-256 and hashes/extracts each ZIP through a single `FileShare.Read` handle (zero TOCTOU) for `Stage + Activate`, after which the non-elevated parent cleans only its owned artifacts and restarts normally.
5. **4-layer automated verification & 3-item human review**:
   - Layer 1: Isolated xUnit suite (`-p:LumiTestBuild=true`).
   - Layer 2: `cicd/scripts/verify.ps1 -Suite fast`.
   - Layer 3 (Phase A): Isolated `agent/temp/updater-live-test/` run with `currentVersion = 0.0.0` against real Gitee/GitHub `v1.3.14`, resetting install state between runs to genuinely exercise full pull, `cache/` reuse (0 ZIP downloads), and truncated `.part` `Range` header / `206`-or-`200` replay.
   - Layer 4 (Phase B): Isolated Release Publish + `package.py` + `Setup.exe` build under `agent/temp/updater-loopback-test/` with a local `127.0.0.1` loopback server exercising real package upgrades, `--smoke-resources`, optional package omission, hotfixes, fault/Range/rollback, real NTFS read-only ACL probe, and real Main/OB `--apply-update` child-process execution while parent log files remain locked open.

## Non-Goals

- Changing the remote Gitee/GitHub release wire protocol or hosting infrastructure (deferred to future iteration).
- Touching Python recognition logic, `src/LumiTracker.Watcher/watcher/`, or database/ANN formats.
- Modifying the native C++ launcher (`src/LumiTracker.Launcher/`).
- Bumping `Directory.Build.props` `VersionNumber` prematurely.
- Adding or modifying WPF localization copy in `Lang*.resx`.
- Executing `git commit` or `git push` without explicit maintainer authorization.
