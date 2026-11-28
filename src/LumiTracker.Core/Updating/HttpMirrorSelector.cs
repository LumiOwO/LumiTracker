using System.Security.Cryptography;
using LumiTracker.Config;

namespace LumiTracker.Core.Updating;

public interface IMirrorSelector
{
    Task<IReadOnlyList<string>> RankAsync(bool isBeta, CancellationToken cancellationToken = default);
}

public sealed class HttpMirrorSelector(HttpClient client, UpdateFeedConstants feeds, TimeSpan? probeTimeout = null) : IMirrorSelector
{
    public async Task<IReadOnlyList<string>> RankAsync(bool isBeta, CancellationToken cancellationToken = default)
    {
        var prefixes = new List<string> { "" };
        try
        {
            string content = await client.GetStringAsync(feeds.GhproxyUrl, cancellationToken).ConfigureAwait(false);
            foreach (string line in content.Split(['\r', '\n'], StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries))
            {
                if (Uri.TryCreate(line, UriKind.Absolute, out var uri) && uri.Scheme is "https" or "http")
                {
                    string prefix = line.TrimEnd('/') + "/";
                    if (!prefixes.Contains(prefix, StringComparer.Ordinal))
                    {
                        prefixes.Add(prefix);
                    }
                }
            }
        }
        catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException && !cancellationToken.IsCancellationRequested)
        {
            // The direct route is always available as a fallback.
        }
        cancellationToken.ThrowIfCancellationRequested();
        string packagesUrl = (isBeta ? feeds.BetaPackagesUrl : feeds.ReleasePackagesUrl).TrimEnd('/');
        var candidates = prefixes.Select(prefix => prefix + packagesUrl).ToList();
        using var losers = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        var pending = candidates.Select(candidate => ProbeAsync(candidate, losers.Token)).ToList();
        var all = pending.ToArray();
        string? winner = null;
        try
        {
            while (pending.Count > 0)
            {
                var finished = await Task.WhenAny(pending).ConfigureAwait(false);
                pending.Remove(finished);
                winner = await finished.ConfigureAwait(false);
                if (winner != null)
                {
                    losers.Cancel();
                    break;
                }
            }
        }
        finally
        {
            losers.Cancel();
            await Task.WhenAll(all).ConfigureAwait(false);
        }
        cancellationToken.ThrowIfCancellationRequested();
        if (winner != null)
        {
            candidates.Remove(winner);
            candidates.Insert(0, winner);
        }
        return candidates;
    }

    private async Task<string?> ProbeAsync(string mirror, CancellationToken cancellationToken)
    {
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        timeout.CancelAfter(probeTimeout ?? TimeSpan.FromSeconds(10));
        try
        {
            using var response = await client.GetAsync(mirror + "/DownloadTest", HttpCompletionOption.ResponseHeadersRead, timeout.Token).ConfigureAwait(false);
            response.EnsureSuccessStatusCode();
            await using var stream = await response.Content.ReadAsStreamAsync(timeout.Token).ConfigureAwait(false);
            string hash = UpdateFormatting.HashBytesToString(await MD5.HashDataAsync(stream, timeout.Token).ConfigureAwait(false));
            return string.Equals(hash, feeds.DownloadTestMd5, StringComparison.OrdinalIgnoreCase) ? mirror : null;
        }
        catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException)
        {
            return null;
        }
    }
}
