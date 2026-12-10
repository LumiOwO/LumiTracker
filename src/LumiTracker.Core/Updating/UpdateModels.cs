using LumiTracker.Config;
using Newtonsoft.Json;

namespace LumiTracker.Core.Updating;

public enum EPackageType
{
    Patch,
    Assets,
    Python,
    NumPackages
}

public enum EUpdateState
{
    None,
    GetReleaseMeta,
    AlreadyLatest,
    ClearOldFiles,
    ProcessMetadata,
    Download,
    UnzipAndCopy,
    UpdateLauncher,
    ReadyToRestart,
    NumStages
}

public sealed class AttachMeta
{
    public string name { get; set; } = "";
    [JsonProperty("browser_download_url")]
    public string url { get; set; } = "";
    public long size { get; set; }
    [JsonIgnore]
    public EPackageType Package { get; set; }
    [JsonIgnore]
    public string PackageId { get; set; } = "";
    [JsonIgnore]
    public long Size { get; set; }
    [JsonIgnore]
    public string Checksum { get; set; } = "";
    [JsonIgnore]
    public string ZipPath { get; set; } = "";
    [JsonIgnore]
    public bool NeedUpdate { get; set; }
    [JsonIgnore]
    public string ZipName => $"Package-{Package}-{PackageId}.zip";
}

public sealed class ReleaseMeta
{
    public string id { get; set; } = "";
    [JsonProperty("tag_name")]
    public string tag { get; set; } = "";
    public string body { get; set; } = "";
    public AttachMeta[] assets { get; set; } = [];
    public AppVersion version { get; set; } = new();
    public string patch_log { get; set; } = "";
}

public sealed record UpdateInstallResult(string ActivatedDirectoryToken, bool AlreadyInstalledByAnotherProcess = false);

public sealed record PackagePlan(IReadOnlyList<AttachMeta> PackagesToDownload,
    IReadOnlySet<EPackageType> ReusedPackages, IReadOnlySet<EPackageType> DeclaredPackages);

public sealed record PreparedPackage(EPackageType Package, string PackageId, long Size, string Checksum, string ZipName);

public sealed record PreparedUpdatePlan(string CurrentVersion, string TargetVersion, string CacheDir,
    IReadOnlyList<PreparedPackage> DownloadedPackages, IReadOnlyDictionary<string, string> ExpectedPackageIds);

public sealed record PreparedUpdate(UpdateInstallResult? AlreadyInstalled, PreparedUpdatePlan? Plan);

public sealed record ElevatedUpdateResult(bool Success, UpdateInstallResult? Result, string? Error);

public sealed record UpdateRestartPlan(string Executable, string Arguments, string WorkingDirectory)
{
    public static UpdateRestartPlan Build(EAppFlavor flavor, string installRoot, string activatedDirectoryToken)
    {
        if (flavor == EAppFlavor.Main)
        {
            if (!string.IsNullOrEmpty(activatedDirectoryToken))
            {
                UpdatePaths.ValidateToken(activatedDirectoryToken);
                // Launcher.cpp reads the committed Version entry from LumiTracker.ini.
                return new(Path.Combine(installRoot, "LumiTracker.exe"), "--delay=1.5 --just_updated", installRoot);
            }
            return new(Path.Combine(installRoot, "LumiTracker.exe"), "--delay=1.5", installRoot);
        }
        if (flavor != EAppFlavor.OB)
        {
            throw new ArgumentOutOfRangeException(nameof(flavor));
        }
        UpdatePaths.ValidateToken(activatedDirectoryToken);
        string directory = Path.Combine(installRoot, $"LumiTrackerApp-{activatedDirectoryToken}");
        return new(Path.Combine(directory, "LumiTrackerOB.exe"), "just_updated", directory);
    }
}

internal static class UpdatePaths
{
    public static void RejectReparsePoints(string path)
    {
        for (string? current = Path.GetFullPath(path); current != null; current = Path.GetDirectoryName(current))
        {
            if ((File.Exists(current) || Directory.Exists(current))
                && (File.GetAttributes(current) & FileAttributes.ReparsePoint) != 0)
            {
                throw new InvalidDataException("Linked update paths are not allowed.");
            }
        }
    }

    public static void ValidateToken(string token)
    {
        if (string.IsNullOrWhiteSpace(token) || token.Any(c => !char.IsAsciiLetterOrDigit(c) && c != '.' && c != '-')
            || token is "." or "..")
        {
            throw new InvalidDataException("Invalid update path token.");
        }
    }

    public static bool Equal(string left, string right) => string.Equals(
        Path.TrimEndingDirectorySeparator(Path.GetFullPath(left)),
        Path.TrimEndingDirectorySeparator(Path.GetFullPath(right)),
        OperatingSystem.IsWindows() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal);
}
