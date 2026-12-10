using System.Security.Cryptography;
using System.Text;
using LumiTracker.Config;
using Microsoft.Extensions.Logging.Abstractions;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace LumiTracker.Core.Updating;

public static class ElevatedUpdateRunner
{
    public static async Task<int> RunAsync(string[] args, IAppPaths paths, CancellationToken cancellationToken = default)
    {
        string? resultPath = null;
        ElevatedUpdateResult result;
        try
        {
            if (args.Length != 4 || args[0] != "--apply-update")
            {
                throw new InvalidDataException("Invalid apply-update arguments.");
            }
            string planPath = Path.GetFullPath(args[1]);
            string candidateResult = Path.GetFullPath(args[2]);
            if (!Path.IsPathFullyQualified(args[1]) || !Path.IsPathFullyQualified(args[2])
                || !UpdatePaths.Equal(Path.GetDirectoryName(planPath)!, Path.GetDirectoryName(candidateResult)!)
                || UpdatePaths.Equal(planPath, candidateResult)
                || Directory.Exists(planPath) || Directory.Exists(candidateResult))
            {
                throw new InvalidDataException("Invalid prepared update handoff paths.");
            }
            UpdatePaths.RejectReparsePoints(planPath);
            UpdatePaths.RejectReparsePoints(candidateResult);
            resultPath = candidateResult;
            using var stream = new FileStream(planPath, FileMode.Open, FileAccess.Read, FileShare.Read);
            using var bytes = new MemoryStream();
            await stream.CopyToAsync(bytes, cancellationToken).ConfigureAwait(false);
            byte[] data = bytes.ToArray();
            if (args[3].Length != 64 || !args[3].All(Uri.IsHexDigit)
                || !CryptographicOperations.FixedTimeEquals(SHA256.HashData(data), Convert.FromHexString(args[3])))
            {
                throw new InvalidDataException("Prepared update manifest SHA-256 mismatch.");
            }
            var plan = JsonConvert.DeserializeObject<PreparedUpdatePlan>(Encoding.UTF8.GetString(data))
                ?? throw new InvalidDataException("Missing prepared update plan.");
            using var client = new HttpClient();
            var feeds = AppConstants.Load(new JObject()).UpdateFeeds;
            var coordinator = new UpdateCoordinator(new GiteeGitHubLegacyFeedProvider(client, feeds),
                new HttpMirrorSelector(client, feeds), new PackageDownloader(client),
                new ReleaseInstaller(paths, NullLogger.Instance), paths);
            var installed = await coordinator.ApplyPreparedAsync(plan, cancellationToken).ConfigureAwait(false);
            result = new(true, installed, null);
        }
        catch (Exception ex)
        {
            result = new(false, null, ex.ToString());
        }
        if (resultPath != null)
        {
            string temporary = resultPath + ".tmp-" + Guid.NewGuid().ToString("N");
            try
            {
                UpdatePaths.RejectReparsePoints(resultPath);
                await File.WriteAllTextAsync(temporary, JsonConvert.SerializeObject(result), Encoding.UTF8,
                    CancellationToken.None).ConfigureAwait(false);
                File.Move(temporary, resultPath, overwrite: true);
            }
            catch
            {
                return 1;
            }
            finally
            {
                try
                {
                    File.Delete(temporary);
                }
                catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
                {
                    // Result cleanup must not hide the apply outcome.
                }
            }
        }
        return result.Success ? 0 : 1;
    }
}
