using System.Security.Cryptography;
using LumiTracker.Config;

namespace LumiTracker.Core.Updating;

public sealed class UpdateCoordinator(IReleaseFeedProvider feed, IMirrorSelector mirrors, PackageDownloader downloader,
    ReleaseInstaller installer, IAppPaths paths)
{
    private static readonly EPackageType[] PackageTypes = [EPackageType.Patch, EPackageType.Assets, EPackageType.Python];

    public static string GetCacheDir(IAppPaths paths) => Path.Combine(paths.UserDataRoot, "update-cache");

    public Task<ReleaseMeta> DiscoverAsync(bool subscribeToBeta, string defaultPatchLog, CancellationToken cancellationToken = default)
        => feed.DiscoverAsync(subscribeToBeta, defaultPatchLog, cancellationToken);

    public async Task<ReleaseMeta> DiscoverWithRetryAsync(bool subscribeToBeta, string defaultPatchLog,
        CancellationToken cancellationToken = default, int attempts = 3)
    {
        ArgumentOutOfRangeException.ThrowIfLessThan(attempts, 1);
        for (int attempt = 0; ; attempt++)
        {
            cancellationToken.ThrowIfCancellationRequested();
            try
            {
                return await DiscoverAsync(subscribeToBeta, defaultPatchLog, cancellationToken).ConfigureAwait(false);
            }
            catch (Exception ex) when (attempt + 1 < attempts && !cancellationToken.IsCancellationRequested
                && ex is HttpRequestException or IOException or TimeoutException or OperationCanceledException)
            {
                await Task.Delay(TimeSpan.FromMilliseconds(500 * (attempt + 1)), cancellationToken).ConfigureAwait(false);
            }
        }
    }

    public async Task<UpdateInstallResult> InstallAsync(AppVersion currentVersion, ReleaseMeta release,
        IReadOnlyDictionary<string, string> installed, IProgress<UpdateDownloadProgress>? progress = null,
        IProgress<EUpdateState>? stages = null, CancellationToken cancellationToken = default)
    {
        cancellationToken.ThrowIfCancellationRequested();
        string cacheDir = GetCacheDir(paths);
        // Always acquire the shared cache lock before the install lock to match the elevated handoff order.
        using var cacheLock = UpdateInstallLock.TryAcquire(cacheDir)
            ?? throw new IOException("Another application is already preparing an update.");
        using var installLock = UpdateInstallLock.TryAcquire(paths.InstallRoot)
            ?? throw new IOException("Another application is already updating this installation.");
        var live = ReadLive(currentVersion, release.version);
        if (live.AlreadyInstalled != null)
        {
            stages?.Report(EUpdateState.ReadyToRestart);
            return live.AlreadyInstalled;
        }
        stages?.Report(EUpdateState.ProcessMetadata);
        var plan = feed.PlanInstall(release, live.EffectiveInstalled, cacheDir);
        var alreadyInstalled = FindIdenticalHotfix(live, release.version, plan.PackagesToDownload, plan.DeclaredPackages);
        if (alreadyInstalled != null)
        {
            stages?.Report(EUpdateState.ReadyToRestart);
            return alreadyInstalled;
        }
        await DownloadAsync(release.version, plan.PackagesToDownload, progress, stages, cancellationToken).ConfigureAwait(false);
        var ids = BuildPackageIds(plan, live.EffectiveInstalled);
        var result = await StageAndActivateAsync(live, release.version, plan.PackagesToDownload, plan.ReusedPackages, ids,
            stages, null, cancellationToken).ConfigureAwait(false);
        foreach (var package in plan.PackagesToDownload)
        {
            DeleteOwnedCacheFile(package.ZipPath);
        }
        return result;
    }

    public async Task<PreparedUpdate> PreparePackagesAsync(AppVersion currentVersion, ReleaseMeta release, string cacheDir,
        IProgress<UpdateDownloadProgress>? progress = null, IProgress<EUpdateState>? stages = null,
        CancellationToken cancellationToken = default)
    {
        cancellationToken.ThrowIfCancellationRequested();
        var live = ReadLive(currentVersion, release.version);
        if (live.AlreadyInstalled != null)
        {
            return new(live.AlreadyInstalled, null);
        }
        stages?.Report(EUpdateState.ProcessMetadata);
        var plan = feed.PlanInstall(release, live.EffectiveInstalled, Path.GetFullPath(cacheDir));
        var alreadyInstalled = FindIdenticalHotfix(live, release.version, plan.PackagesToDownload, plan.DeclaredPackages);
        if (alreadyInstalled != null)
        {
            return new(alreadyInstalled, null);
        }
        await DownloadAsync(release.version, plan.PackagesToDownload, progress, stages, cancellationToken).ConfigureAwait(false);
        var expectedIds = BuildPackageIds(plan, live.EffectiveInstalled);
        return new(null, new PreparedUpdatePlan(live.CommittedVersion.FullName, release.version.FullName,
            Path.GetFullPath(cacheDir), plan.PackagesToDownload.Select(package => new PreparedPackage(package.Package,
                package.PackageId, package.Size, package.Checksum, package.ZipName)).ToArray(),
            expectedIds));
    }

    public async Task<UpdateInstallResult> ApplyPreparedAsync(PreparedUpdatePlan plan, CancellationToken cancellationToken = default)
    {
        cancellationToken.ThrowIfCancellationRequested();
        UpdatePaths.ValidateToken(plan.CurrentVersion);
        UpdatePaths.ValidateToken(plan.TargetVersion);
        var currentVersion = AppVersion.Parse(plan.CurrentVersion);
        var targetVersion = AppVersion.Parse(plan.TargetVersion);
        if (!Path.IsPathFullyQualified(plan.CacheDir) || !Directory.Exists(plan.CacheDir))
        {
            throw new InvalidDataException("Prepared package cache must be an existing absolute directory.");
        }
        UpdatePaths.RejectReparsePoints(plan.CacheDir);
        var declared = new HashSet<EPackageType>();
        foreach (var (key, id) in plan.ExpectedPackageIds)
        {
            if (!Enum.TryParse<EPackageType>(key, out var type) || !PackageTypes.Contains(type) || type.ToString() != key)
            {
                throw new InvalidDataException("Invalid declared package type.");
            }
            UpdatePaths.ValidateToken(id);
            declared.Add(type);
        }
        if (!declared.Contains(EPackageType.Patch))
        {
            throw new InvalidDataException("Missing prepared Patch package.");
        }
        var packages = new List<AttachMeta>();
        var downloaded = new HashSet<EPackageType>();
        foreach (var package in plan.DownloadedPackages)
        {
            if (!declared.Contains(package.Package) || !downloaded.Add(package.Package)
                || !string.Equals(plan.ExpectedPackageIds[package.Package.ToString()], package.PackageId, StringComparison.OrdinalIgnoreCase)
                || package.ZipName != $"Package-{package.Package}-{package.PackageId}.zip"
                || Path.GetFileName(package.ZipName) != package.ZipName || package.Size < 0
                || package.Checksum.Length != 32 || !package.Checksum.All(Uri.IsHexDigit))
            {
                throw new InvalidDataException("Invalid prepared package metadata.");
            }
            packages.Add(new AttachMeta
            {
                Package = package.Package,
                PackageId = package.PackageId,
                Size = package.Size,
                Checksum = package.Checksum,
                ZipPath = Path.Combine(plan.CacheDir, Path.GetFileName(package.ZipName))
            });
        }
        if (!downloaded.Contains(EPackageType.Patch))
        {
            throw new InvalidDataException("Missing prepared Patch archive.");
        }
        using var installLock = UpdateInstallLock.TryAcquire(paths.InstallRoot)
            ?? throw new IOException("Another application is already updating this installation.");
        var live = ReadLive(currentVersion, targetVersion);
        if (live.AlreadyInstalled != null)
        {
            return live.AlreadyInstalled;
        }
        var reused = declared.Except(downloaded).ToHashSet();
        foreach (var type in reused)
        {
            if (live.ReuseAppDir == null || !live.EffectiveInstalled.TryGetValue(type.ToString(), out string? id)
                || !string.Equals(id, plan.ExpectedPackageIds[type.ToString()], StringComparison.OrdinalIgnoreCase)
                || !ReleaseInstaller.HasReusableResource(live.ReuseAppDir, type))
            {
                throw new InvalidDataException("Reusable package changed after preparation: " + type);
            }
        }
        var alreadyInstalled = FindIdenticalHotfix(live, targetVersion, packages, declared);
        if (alreadyInstalled != null)
        {
            return alreadyInstalled;
        }
        var streams = new Dictionary<EPackageType, Stream>();
        try
        {
            foreach (var package in packages)
            {
                UpdatePaths.RejectReparsePoints(package.ZipPath);
                var stream = new FileStream(package.ZipPath, FileMode.Open, FileAccess.Read, FileShare.Read, 81920, true);
                streams.Add(package.Package, stream);
                if (package.Size > 0 && stream.Length != package.Size)
                {
                    throw new InvalidDataException("Prepared package size mismatch.");
                }
                string hash = UpdateFormatting.HashBytesToString(await MD5.HashDataAsync(stream, cancellationToken).ConfigureAwait(false));
                if (!string.Equals(hash, package.Checksum, StringComparison.OrdinalIgnoreCase))
                {
                    throw new InvalidDataException("Prepared package checksum mismatch.");
                }
                stream.Position = 0;
            }
            var result = await StageAndActivateAsync(live, targetVersion, packages, reused, plan.ExpectedPackageIds,
                null, streams, cancellationToken).ConfigureAwait(false);
            installer.CleanupAfterActivation(result.ActivatedDirectoryToken, targetVersion);
            return result;
        }
        finally
        {
            foreach (var stream in streams.Values)
            {
                stream.Dispose();
            }
        }
    }

    private async Task DownloadAsync(AppVersion target, IReadOnlyList<AttachMeta> packages,
        IProgress<UpdateDownloadProgress>? progress, IProgress<EUpdateState>? stages, CancellationToken cancellationToken)
    {
        var rankedMirrors = await mirrors.RankAsync(target.IsBeta, cancellationToken).ConfigureAwait(false);
        stages?.Report(EUpdateState.Download);
        await downloader.DownloadAsync(packages, rankedMirrors, progress, cancellationToken).ConfigureAwait(false);
    }

    private async Task<UpdateInstallResult> StageAndActivateAsync(LiveInstallation live, AppVersion target,
        IReadOnlyList<AttachMeta> packages, IReadOnlySet<EPackageType> reused, IReadOnlyDictionary<string, string> ids,
        IProgress<EUpdateState>? stages, IReadOnlyDictionary<EPackageType, Stream>? streams, CancellationToken cancellationToken)
    {
        stages?.Report(EUpdateState.UnzipAndCopy);
        string staging = await installer.StageAsync(live.CommittedVersion, target, packages, cancellationToken,
            live.ReuseAppDir, reused, streams).ConfigureAwait(false);
        try
        {
            stages?.Report(EUpdateState.UpdateLauncher);
        }
        catch
        {
            Directory.Delete(staging, recursive: true);
            throw;
        }
        var result = installer.Activate(staging, live.CommittedVersion, target, ids, cancellationToken);
        stages?.Report(EUpdateState.ReadyToRestart);
        return result;
    }

    private LiveInstallation ReadLive(AppVersion currentVersion, AppVersion targetVersion)
    {
        var ini = ReleaseInstaller.ReadIniApplicationSection(paths.IniFilePath);
        string? reuse = null;
        string? token = null;
        var committed = currentVersion;
        UpdateInstallResult? alreadyInstalled = null;
        if (ini.TryGetValue("Version", out token) && !string.IsNullOrWhiteSpace(token))
        {
            UpdatePaths.ValidateToken(token);
            if (AppVersion.TryParse(token, out var liveVersion))
            {
                string directory = Path.Combine(paths.InstallRoot, "LumiTrackerApp-" + token);
                if (Directory.Exists(directory) && Directory.EnumerateFileSystemEntries(directory).Any())
                {
                    UpdatePaths.RejectReparsePoints(directory);
                    committed = liveVersion;
                    reuse = directory;
                    if (liveVersion >= targetVersion)
                    {
                        alreadyInstalled = new(token, AlreadyInstalledByAnotherProcess: true);
                    }
                }
            }
        }
        var effective = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (alreadyInstalled != null)
        {
            return new(committed, token, reuse, ini, effective, alreadyInstalled);
        }
        foreach (var type in PackageTypes)
        {
            string key = type.ToString();
            if (reuse != null && ini.TryGetValue(key, out string? id) && !string.IsNullOrWhiteSpace(id)
                && (type == EPackageType.Patch || ReleaseInstaller.HasReusableResource(reuse, type)))
            {
                effective[key] = id;
            }
        }
        return new(committed, token, reuse, ini, effective, alreadyInstalled);
    }

    private static UpdateInstallResult? FindIdenticalHotfix(LiveInstallation live, AppVersion target,
        IReadOnlyList<AttachMeta> packages, IReadOnlySet<EPackageType> declared)
    {
        bool removedOptional = PackageTypes.Where(type => type != EPackageType.Patch).Any(type =>
            live.Ini.TryGetValue(type.ToString(), out string? id) && !string.IsNullOrWhiteSpace(id) && !declared.Contains(type));
        return live.ReuseAppDir != null && string.Equals(live.CommittedVersion.InfoName, target.InfoName, StringComparison.OrdinalIgnoreCase)
            && packages.Count > 0 && packages.All(package => live.EffectiveInstalled.TryGetValue(package.Package.ToString(), out string? id)
                && string.Equals(id, package.PackageId, StringComparison.OrdinalIgnoreCase)) && !removedOptional
            ? new(live.Token!, AlreadyInstalledByAnotherProcess: true) : null;
    }

    private static Dictionary<string, string> BuildPackageIds(PackagePlan plan, IReadOnlyDictionary<string, string> installed)
    {
        var ids = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (var type in plan.DeclaredPackages)
        {
            ids[type.ToString()] = plan.ReusedPackages.Contains(type) ? installed[type.ToString()]
                : plan.PackagesToDownload.Single(package => package.Package == type).PackageId;
        }
        return ids;
    }

    private static void DeleteOwnedCacheFile(string path)
    {
        try
        {
            File.Delete(path);
        }
        catch (IOException)
        {
        }
        catch (UnauthorizedAccessException)
        {
        }
    }

    private sealed record LiveInstallation(AppVersion CommittedVersion, string? Token, string? ReuseAppDir,
        Dictionary<string, string> Ini, Dictionary<string, string> EffectiveInstalled, UpdateInstallResult? AlreadyInstalled);
}
