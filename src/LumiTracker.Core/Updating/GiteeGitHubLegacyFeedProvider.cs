using System.Globalization;
using LumiTracker.Config;
using Newtonsoft.Json;

namespace LumiTracker.Core.Updating;

public interface IReleaseFeedProvider
{
    Task<ReleaseMeta> DiscoverAsync(bool subscribeToBeta, string defaultPatchLog, CancellationToken cancellationToken = default);
    PackagePlan PlanInstall(ReleaseMeta meta, IReadOnlyDictionary<string, string> installed, string cacheDir);
    IReadOnlyList<AttachMeta> PlanPackages(ReleaseMeta meta, IReadOnlyDictionary<string, string> installed, string cacheDir);
}

public sealed class GiteeGitHubLegacyFeedProvider(HttpClient client, UpdateFeedConstants feeds) : IReleaseFeedProvider
{
    public async Task<ReleaseMeta> DiscoverAsync(bool subscribeToBeta, string defaultPatchLog, CancellationToken cancellationToken = default)
    {
        var stable = await FetchAsync(feeds.ReleaseMetaUrl, defaultPatchLog, cancellationToken).ConfigureAwait(false);
        if (subscribeToBeta)
        {
            var beta = await FetchAsync(feeds.BetaMetaUrl, defaultPatchLog, cancellationToken).ConfigureAwait(false);
            if (stable.version < beta.version)
            {
                return beta;
            }
        }
        return stable;
    }

    private async Task<ReleaseMeta> FetchAsync(string url, string defaultPatchLog, CancellationToken cancellationToken)
    {
        string json = await client.GetStringAsync(url, cancellationToken).ConfigureAwait(false);
        var meta = JsonConvert.DeserializeObject<ReleaseMeta>(json) ?? throw new InvalidDataException("Missing release metadata.");
        int patch = 0;
        string? patchUrl = null;
        foreach (var asset in meta.assets)
        {
            string name = asset.name;
            if (name.StartsWith("Patch", StringComparison.OrdinalIgnoreCase) && name.EndsWith(".md", StringComparison.OrdinalIgnoreCase)
                && int.TryParse(name[5..^3], NumberStyles.Integer, CultureInfo.InvariantCulture, out int number) && number > patch)
            {
                patch = number;
                patchUrl = asset.url;
            }
        }
        if (!AppVersion.TryParse(meta.tag, out var version, patch))
        {
            throw new InvalidDataException("Invalid release version.");
        }
        meta.version = version;
        if (patchUrl != null)
        {
            try
            {
                meta.patch_log = await client.GetStringAsync(patchUrl, cancellationToken).ConfigureAwait(false);
            }
            catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException && !cancellationToken.IsCancellationRequested)
            {
                meta.patch_log = "";
            }
            if (string.IsNullOrWhiteSpace(meta.patch_log))
            {
                meta.patch_log = defaultPatchLog;
            }
        }
        cancellationToken.ThrowIfCancellationRequested();
        return meta;
    }

    public IReadOnlyList<AttachMeta> PlanPackages(ReleaseMeta meta, IReadOnlyDictionary<string, string> installed, string cacheDir)
        => PlanInstall(meta, installed, cacheDir).PackagesToDownload;

    public PackagePlan PlanInstall(ReleaseMeta meta, IReadOnlyDictionary<string, string> installed, string cacheDir)
    {
        var packages = new List<AttachMeta>();
        var seen = new HashSet<EPackageType>();
        var reused = new HashSet<EPackageType>();
        foreach (var asset in meta.assets)
        {
            if (!asset.name.StartsWith("Package-", StringComparison.OrdinalIgnoreCase)
                || !asset.name.EndsWith(".txt", StringComparison.OrdinalIgnoreCase))
            {
                continue;
            }
            string[] fields = asset.name[..^4].Split('-');
            if (fields.Length != 5 || !Enum.TryParse<EPackageType>(fields[1], true, out var type)
                || type < EPackageType.Patch || type >= EPackageType.NumPackages
                || !string.Equals(type.ToString(), fields[1], StringComparison.OrdinalIgnoreCase)
                || !long.TryParse(fields[3], NumberStyles.None, CultureInfo.InvariantCulture, out long size)
                || fields[2].Length == 0 || fields[4].Length != 32 || !fields[4].All(Uri.IsHexDigit))
            {
                throw new InvalidDataException("Invalid package metadata filename.");
            }
            UpdatePaths.ValidateToken(fields[2]);
            if (!seen.Add(type))
            {
                throw new InvalidDataException("Duplicate package metadata.");
            }
            asset.Package = type;
            asset.PackageId = fields[2];
            asset.Size = size;
            asset.Checksum = fields[4];
            asset.ZipPath = Path.Combine(cacheDir, asset.ZipName);
            installed.TryGetValue(type.ToString(), out string? previousId);
            asset.NeedUpdate = type == EPackageType.Patch || !string.Equals(previousId, asset.PackageId, StringComparison.OrdinalIgnoreCase);
            if (asset.NeedUpdate)
            {
                packages.Add(asset);
            }
            else
            {
                reused.Add(type);
            }
        }
        if (!seen.Contains(EPackageType.Patch))
        {
            throw new InvalidDataException("Missing Patch package.");
        }
        return new PackagePlan(packages, reused, seen);
    }
}
