using LumiTracker.Config;

namespace LumiTracker.Core.Updating;

public sealed class UpdateCoordinator(IReleaseFeedProvider feed, IMirrorSelector mirrors, PackageDownloader downloader,
    ReleaseInstaller installer, IAppPaths paths)
{
    public Task<ReleaseMeta> DiscoverAsync(bool subscribeToBeta, string defaultPatchLog, CancellationToken cancellationToken = default)
        => feed.DiscoverAsync(subscribeToBeta, defaultPatchLog, cancellationToken);

    public async Task<UpdateInstallResult> InstallAsync(AppVersion currentVersion, ReleaseMeta release,
        IReadOnlyDictionary<string, string> installed, IProgress<UpdateDownloadProgress>? progress = null,
        IProgress<EUpdateState>? stages = null, CancellationToken cancellationToken = default)
    {
        cancellationToken.ThrowIfCancellationRequested();
        using var installLock = UpdateInstallLock.TryAcquire(paths.InstallRoot)
            ?? throw new IOException("Another application is already updating this installation.");

        // Revalidate live INI under the lock so concurrent/stale dialogs never overwrite a newer install.
        var liveIni = ReleaseInstaller.ReadIniApplicationSection(paths.IniFilePath);
        string? reuseAppDir = null;
        var committedVersion = currentVersion;
        if (liveIni.TryGetValue("Version", out string? liveToken) && !string.IsNullOrWhiteSpace(liveToken))
        {
            UpdatePaths.ValidateToken(liveToken);
            if (AppVersion.TryParse(liveToken, out AppVersion liveVersion))
            {
                string liveDir = Path.Combine(paths.InstallRoot, "LumiTrackerApp-" + liveToken);
                if (Directory.Exists(liveDir))
                {
                    ReleaseInstaller.ValidateInstalledLayout(liveDir);
                    committedVersion = liveVersion;
                    if (liveVersion >= release.version)
                    {
                        stages?.Report(EUpdateState.ReadyToRestart);
                        return new UpdateInstallResult(liveToken, AlreadyInstalledByAnotherProcess: true);
                    }
                    reuseAppDir = liveDir;
                }
            }
        }

        // Reuse IDs and files must describe the same installation, even in an older running app.
        var effectiveInstalled = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (var type in new[] { EPackageType.Patch, EPackageType.Assets, EPackageType.Python })
        {
            string key = type.ToString();
            if (reuseAppDir != null && liveIni.TryGetValue(key, out string? liveId) && !string.IsNullOrWhiteSpace(liveId))
            {
                effectiveInstalled[key] = liveId;
            }
        }

        stages?.Report(EUpdateState.ProcessMetadata);
        var packages = feed.PlanPackages(release, effectiveInstalled, paths.CacheDir);
        string resourceSourceDir = reuseAppDir ?? paths.AppDir;
        foreach (var type in new[] { EPackageType.Assets, EPackageType.Python })
        {
            bool downloading = packages.Any(package => package.Package == type);
            if (!effectiveInstalled.ContainsKey(type.ToString()) && !downloading)
            {
                throw new InvalidDataException($"No verified installation or download is available for {type}.");
            }
            if (!downloading)
            {
                ReleaseInstaller.ValidateReusableResource(resourceSourceDir, type);
            }
        }
        // Legacy cross-version installs may store only InfoName, even for a hotfix.
        if (reuseAppDir != null && string.Equals(committedVersion.InfoName, release.version.InfoName,
                StringComparison.OrdinalIgnoreCase)
            && packages.Count > 0 && packages.All(package =>
                effectiveInstalled.TryGetValue(package.Package.ToString(), out string? id)
                && string.Equals(id, package.PackageId, StringComparison.OrdinalIgnoreCase)))
        {
            stages?.Report(EUpdateState.ReadyToRestart);
            return new UpdateInstallResult(liveToken!, AlreadyInstalledByAnotherProcess: true);
        }
        var rankedMirrors = await mirrors.RankAsync(release.version.IsBeta, cancellationToken).ConfigureAwait(false);
        stages?.Report(EUpdateState.Download);
        await downloader.DownloadAsync(packages, rankedMirrors, progress, cancellationToken).ConfigureAwait(false);
        var ids = new Dictionary<string, string>(effectiveInstalled, StringComparer.OrdinalIgnoreCase);
        foreach (var package in packages)
        {
            ids[package.Package.ToString()] = package.PackageId;
        }
        stages?.Report(EUpdateState.UnzipAndCopy);
        string staging = await installer.StageAsync(committedVersion, release.version, packages, cancellationToken, reuseAppDir).ConfigureAwait(false);
        try
        {
            stages?.Report(EUpdateState.UpdateLauncher);
        }
        catch
        {
            Directory.Delete(staging, recursive: true);
            throw;
        }
        // Activate also owns cancellation cleanup after staging has completed.
        var result = installer.Activate(staging, committedVersion, release.version, ids, cancellationToken);
        stages?.Report(EUpdateState.ReadyToRestart);
        return result;
    }
}
