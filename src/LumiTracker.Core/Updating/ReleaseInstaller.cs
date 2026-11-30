using System.IO.Compression;
using System.Text;
using LumiTracker.Config;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Logging.Abstractions;

namespace LumiTracker.Core.Updating;

public sealed class ReleaseInstaller
{
    private readonly IAppPaths _paths;
    private readonly ILogger _logger;
    private readonly Action<string>? _beforeStep;

    public ReleaseInstaller(IAppPaths paths, ILogger? logger = null, Action<string>? beforeStep = null)
    {
        _paths = paths;
        _logger = logger ?? NullLogger.Instance;
        _beforeStep = beforeStep;
    }

    private static readonly string[] RequiredLayoutFiles =
    [
        "LumiTrackerApp.exe",
        "LumiTrackerApp.dll",
        "LumiTrackerApp.deps.json",
        "LumiTrackerApp.runtimeconfig.json",
        "LumiTrackerOB.exe",
        "LumiTrackerOB.dll",
        "LumiTrackerOB.deps.json",
        "LumiTrackerOB.runtimeconfig.json",
        "LumiTracker.Config.dll",
        "LumiTracker.Core.dll",
        "LumiTracker.UI.dll",
        "LumiTracker.Watcher.dll",
        Path.Combine("zh-HANS", "LumiTracker.Config.resources.dll"),
        Path.Combine("ja-JP", "LumiTracker.Config.resources.dll"),
        "VersionSelector.exe",
        "Utils.bat",
        Path.Combine("assets", "config.json"),
        Path.Combine("assets", "obconfig.json"),
        Path.Combine("assets", "regions.json"),
        Path.Combine("assets", "database", "db.json"),
        Path.Combine("watcher", "window_watcher.py"),
        Path.Combine("python", "python.exe"),
    ];

    public static string GetActivatedDirectoryToken(AppVersion currentVersion, AppVersion targetVersion)
    {
        bool sameInfoName = string.Equals(currentVersion.InfoName, targetVersion.InfoName, StringComparison.OrdinalIgnoreCase);
        return sameInfoName && targetVersion.HasPatch ? targetVersion.FullName : targetVersion.InfoName;
    }

    public async Task<string> StageAsync(AppVersion currentVersion, AppVersion targetVersion, IReadOnlyList<AttachMeta> packages,
        CancellationToken cancellationToken = default, string? reuseAppDir = null)
    {
        reuseAppDir ??= _paths.AppDir;
        string staging = Path.Combine(_paths.InstallRoot,
            $".staging-{GetActivatedDirectoryToken(currentVersion, targetVersion)}-{Guid.NewGuid():N}");
        try
        {
            Directory.CreateDirectory(staging);
            foreach (var package in packages.OrderBy(package => package.Package))
            {
                string destination = package.Package switch
                {
                    EPackageType.Patch => staging,
                    EPackageType.Assets => Path.Combine(staging, "assets"),
                    EPackageType.Python => Path.Combine(staging, "python"),
                    _ => throw new InvalidDataException("Invalid package type.")
                };
                await ExtractAsync(package.ZipPath, destination, cancellationToken).ConfigureAwait(false);
            }
            if (!packages.Any(package => package.Package == EPackageType.Assets))
            {
                await CopyDirectoryAsync(Path.Combine(reuseAppDir, "assets", "images"),
                    Path.Combine(staging, "assets", "images"), cancellationToken).ConfigureAwait(false);
            }
            if (!packages.Any(package => package.Package == EPackageType.Python))
            {
                await CopyDirectoryAsync(Path.Combine(reuseAppDir, "python"), Path.Combine(staging, "python"), cancellationToken).ConfigureAwait(false);
            }
            cancellationToken.ThrowIfCancellationRequested();
            ValidateLayout(staging);
            return staging;
        }
        catch
        {
            DeleteDirectory(staging);
            throw;
        }
    }

    private static void ValidateLayout(string directory)
    {
        if (!Directory.Exists(Path.Combine(directory, "assets", "images"))
            || !Directory.Exists(Path.Combine(directory, "python"))
            || !Directory.Exists(Path.Combine(directory, "watcher")))
        {
            throw new InvalidDataException("Staged application directory structure is incomplete.");
        }
        foreach (string relativePath in RequiredLayoutFiles)
        {
            if (!File.Exists(Path.Combine(directory, relativePath)))
            {
                throw new InvalidDataException("Staged application layout is missing required file: " + relativePath);
            }
        }
    }

    internal static void ValidateInstalledLayout(string directory)
    {
        // Older releases predate Core/UI; require only the shared runtime layout.
        if (!File.Exists(Path.Combine(directory, "LumiTrackerApp.exe"))
            || !File.Exists(Path.Combine(directory, "LumiTrackerOB.exe"))
            || !File.Exists(Path.Combine(directory, "python", "python.exe"))
            || !Directory.Exists(Path.Combine(directory, "assets", "images")))
        {
            throw new InvalidDataException("Committed installation layout is incomplete: " + directory);
        }
    }

    private static async Task ExtractAsync(string zipPath, string destination, CancellationToken cancellationToken)
    {
        Directory.CreateDirectory(destination);
        string root = Path.GetFullPath(destination) + Path.DirectorySeparatorChar;
        using var archive = ZipFile.OpenRead(zipPath);
        foreach (var entry in archive.Entries)
        {
            cancellationToken.ThrowIfCancellationRequested();
            string name = entry.FullName.Replace('\\', '/');
            string path = Path.GetFullPath(Path.Combine(root, name));
            if (Path.IsPathRooted(name) || name.Contains(':')
                || !path.StartsWith(root, OperatingSystem.IsWindows() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal)
                || ((entry.ExternalAttributes >> 16) & 0xf000) == 0xa000)
            {
                throw new InvalidDataException("Archive entry escapes its extraction directory or is a symbolic link.");
            }
            if (name.EndsWith('/'))
            {
                Directory.CreateDirectory(path);
                continue;
            }
            Directory.CreateDirectory(Path.GetDirectoryName(path)!);
            await using var input = entry.Open();
            await using var output = new FileStream(path, FileMode.Create, FileAccess.Write, FileShare.None, 81920, true);
            await input.CopyToAsync(output, cancellationToken).ConfigureAwait(false);
        }
    }

    private static async Task CopyDirectoryAsync(string source, string destination, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        if (!Directory.Exists(source))
        {
            throw new DirectoryNotFoundException("Missing reusable package directory: " + source);
        }
        Directory.CreateDirectory(destination);
        foreach (string file in Directory.EnumerateFiles(source))
        {
            cancellationToken.ThrowIfCancellationRequested();
            await using var input = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.Read, 81920, true);
            await using var output = new FileStream(Path.Combine(destination, Path.GetFileName(file)), FileMode.Create,
                FileAccess.Write, FileShare.None, 81920, true);
            await input.CopyToAsync(output, cancellationToken).ConfigureAwait(false);
        }
        foreach (string child in Directory.EnumerateDirectories(source))
        {
            await CopyDirectoryAsync(child, Path.Combine(destination, Path.GetFileName(child)), cancellationToken).ConfigureAwait(false);
        }
    }

    // The coordinator owns the install lock through download, staging and this transaction.
    public UpdateInstallResult Activate(string staging, AppVersion currentVersion, AppVersion targetVersion,
        IReadOnlyDictionary<string, string> packageIds, CancellationToken cancellationToken = default)
    {
        string token = GetActivatedDirectoryToken(currentVersion, targetVersion);
        string target = Path.Combine(_paths.InstallRoot, "LumiTrackerApp-" + token);
        string displaced = target + ".replaced-" + Guid.NewGuid().ToString("N");
        string ini = _paths.IniFilePath;
        string temporaryIni = ini + ".tmp";
        var backups = new List<FileBackup>();
        bool movedTarget = false;
        bool displacedTarget = false;
        bool committed = false;
        if (!UpdatePaths.Equal(Path.GetDirectoryName(Path.GetFullPath(staging))!, _paths.InstallRoot)
            || !Path.GetFileName(staging).StartsWith(".staging-", StringComparison.Ordinal)
            || UpdatePaths.Equal(staging, _paths.AppDir)
            || (File.GetAttributes(staging) & FileAttributes.ReparsePoint) != 0)
        {
            throw new InvalidDataException("Invalid staging directory.");
        }
        try
        {
            ValidateLayout(staging);
            cancellationToken.ThrowIfCancellationRequested();
            if (UpdatePaths.Equal(target, _paths.AppDir))
            {
                throw new InvalidOperationException("Cannot replace the running application directory.");
            }
            if (Directory.Exists(target))
            {
                if ((File.GetAttributes(target) & FileAttributes.ReparsePoint) != 0)
                {
                    throw new IOException("Cannot replace a linked application directory.");
                }
                Directory.Move(target, displaced);
                displacedTarget = true;
            }
            Directory.Move(staging, target);
            movedTarget = true;
            Step("AfterMove");
            ReplaceRootFile("VersionSelector.exe", "LumiTracker.exe", "BeforeLauncherCopy");
            ReplaceRootFile("Utils.bat", "Utils.bat", "BeforeUtilsCopy");

            var iniBackup = new FileBackup(ini, retainOnCommit: true);
            backups.Add(iniBackup);
            iniBackup.Prepare();
            var text = new StringBuilder().AppendLine("[Application]").AppendLine("Version = " + token).AppendLine("Console = 0");
            foreach (var type in new[] { EPackageType.Patch, EPackageType.Assets, EPackageType.Python })
            {
                packageIds.TryGetValue(type.ToString(), out string? id);
                if (id != null && (id.Contains('\r') || id.Contains('\n')))
                {
                    throw new InvalidDataException("Invalid package identifier.");
                }
                text.AppendLine(type + " = " + id);
            }
            File.WriteAllText(temporaryIni, text.ToString());
            Step("BeforeIniSwap");
            File.Move(temporaryIni, ini, overwrite: true);
            committed = true;
        }
        catch (Exception original)
        {
            var errors = new List<Exception> { original };
            void RollBack(Action action)
            {
                try
                {
                    action();
                }
                catch (Exception error)
                {
                    errors.Add(error);
                }
            }
            foreach (var backup in backups.AsEnumerable().Reverse())
            {
                RollBack(backup.RollBack);
            }
            RollBack(() => File.Delete(temporaryIni));
            if (movedTarget)
            {
                RollBack(() => DeleteDirectory(target));
            }
            if (displacedTarget)
            {
                RollBack(() => Directory.Move(displaced, target));
            }
            RollBack(() => DeleteDirectory(staging));
            if (errors.Count > 1)
            {
                throw new AggregateException("Update failed; some rollback operations also failed.", errors);
            }
            throw;
        }
        finally
        {
            if (committed)
            {
                // A cleanup failure after the commit must never trigger another installation attempt.
                foreach (var backup in backups)
                {
                    BestEffort(backup.Commit);
                }
                if (displacedTarget)
                {
                    BestEffort(() => DeleteDirectory(displaced));
                }
            }
        }
        return new(token);

        void Step(string name)
        {
            _beforeStep?.Invoke(name);
            cancellationToken.ThrowIfCancellationRequested();
        }

        void ReplaceRootFile(string sourceName, string destinationName, string step)
        {
            string source = Path.Combine(target, sourceName);
            if (!File.Exists(source))
            {
                throw new FileNotFoundException("Missing required staged root file: " + sourceName, source);
            }
            string destination = Path.Combine(_paths.InstallRoot, destinationName);
            var backup = new FileBackup(destination);
            backups.Add(backup);
            backup.Prepare();
            Step(step);
            backup.MarkChanged();
            File.Copy(source, destination, overwrite: true);
        }
    }

    internal static Dictionary<string, string> ReadIniApplicationSection(string iniPath)
    {
        var values = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (!File.Exists(iniPath))
        {
            return values;
        }
        bool application = false;
        foreach (string line in File.ReadLines(iniPath))
        {
            string trimmed = line.Trim();
            if (string.IsNullOrEmpty(trimmed) || trimmed.StartsWith(';'))
            {
                continue;
            }
            if (trimmed.StartsWith('[') && trimmed.EndsWith(']'))
            {
                application = trimmed.Equals("[Application]", StringComparison.OrdinalIgnoreCase);
                continue;
            }
            if (!application)
            {
                continue;
            }
            string[] parts = trimmed.Split('=', 2, StringSplitOptions.TrimEntries);
            if (parts.Length == 2)
            {
                values[parts[0]] = parts[1];
            }
        }
        return values;
    }

    private static string? TryReadIniVersionDirectory(string iniPath, string installRoot)
    {
        var values = ReadIniApplicationSection(iniPath);
        if (!values.TryGetValue("Version", out string? token) || string.IsNullOrWhiteSpace(token))
        {
            return null;
        }
        UpdatePaths.ValidateToken(token);
        return Path.Combine(installRoot, "LumiTrackerApp-" + token);
    }

    public void CleanupObsoleteVersions()
    {
        using var installLock = UpdateInstallLock.TryAcquire(_paths.InstallRoot);
        if (installLock == null)
        {
            _logger.LogInformation("[Update] Cleanup skipped while an installation is in progress.");
            return;
        }

        string? activeIniDir = null;
        try
        {
            activeIniDir = TryReadIniVersionDirectory(_paths.IniFilePath, _paths.InstallRoot);
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "[Update] Failed to read live INI during deferred cleanup; skipping cleanup.");
            return;
        }
        if (activeIniDir != null && !UpdatePaths.Equal(activeIniDir, _paths.AppDir))
        {
            _logger.LogInformation("[Update] Cleanup skipped because live INI already points to a newer or different installation.");
            return;
        }

        BestEffort(() => DeleteDirectory(_paths.CacheDir));
        foreach (string staging in Directory.EnumerateDirectories(_paths.InstallRoot, ".staging-*"))
        {
            if (!UpdatePaths.Equal(staging, _paths.AppDir))
            {
                BestEffort(() => DeleteDirectory(staging));
            }
        }
        var obsolete = Directory.EnumerateDirectories(_paths.InstallRoot, "LumiTrackerApp-*")
            .Where(path => !UpdatePaths.Equal(path, _paths.AppDir)
                && (activeIniDir == null || !UpdatePaths.Equal(path, activeIniDir)))
            .ToList();
        string? previous = null;
        BestEffort(() =>
        {
            string? candidate = TryReadIniVersionDirectory(_paths.IniFilePath + ".bak", _paths.InstallRoot);
            if (candidate != null)
            {
                previous = obsolete.FirstOrDefault(path => UpdatePaths.Equal(path, candidate));
            }
        });
        previous ??= obsolete.OrderByDescending(Directory.GetLastWriteTimeUtc).ThenBy(path => path, StringComparer.Ordinal).FirstOrDefault();
        foreach (string directory in obsolete)
        {
            if (previous == null || !UpdatePaths.Equal(directory, previous))
            {
                BestEffort(() => DeleteDirectory(directory));
            }
        }
    }

    private void BestEffort(Action action)
    {
        try
        {
            action();
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "[Update] Deferred cleanup could not remove an obsolete file.");
        }
    }

    private static void DeleteDirectory(string directory)
    {
        if (Directory.Exists(directory))
        {
            Directory.Delete(directory, recursive: true);
        }
    }

    private sealed class FileBackup(string path, bool retainOnCommit = false)
    {
        private readonly string _backup = path + ".bak";
        private readonly string _savedBackup = path + ".bak.saved-" + Guid.NewGuid().ToString("N");
        private bool _saved;
        private bool _created;
        private bool _changed;
        private bool _existed;

        public void Prepare()
        {
            _existed = File.Exists(path);
            if (File.Exists(_backup))
            {
                File.Move(_backup, _savedBackup);
                _saved = true;
            }
            if (_existed)
            {
                _created = true;
                File.Copy(path, _backup);
            }
        }

        public void MarkChanged() => _changed = true;

        public void RollBack()
        {
            if (_changed)
            {
                if (_existed)
                {
                    File.Copy(_backup, path, overwrite: true);
                }
                else
                {
                    File.Delete(path);
                }
            }
            if (_created)
            {
                File.Delete(_backup);
            }
            if (_saved)
            {
                File.Move(_savedBackup, _backup);
            }
        }

        public void Commit()
        {
            if (!retainOnCommit && _created)
            {
                File.Delete(_backup);
            }
            if (_saved)
            {
                File.Delete(_savedBackup);
            }
        }
    }
}
