using System.Diagnostics;

namespace LumiTracker.Core.Updating;

public sealed class PackageDownloader(HttpClient client, int attemptsPerMirror = 1, TimeSpan? readTimeout = null)
{
    private readonly TimeSpan _readTimeout = readTimeout ?? TimeSpan.FromSeconds(30);

    public async Task DownloadAsync(IReadOnlyList<AttachMeta> packages, IReadOnlyList<string> rankedMirrors,
        IProgress<UpdateDownloadProgress>? progress = null, CancellationToken cancellationToken = default)
    {
        long total = packages.Sum(package => package.Size);
        long completed = 0;
        var watch = Stopwatch.StartNew();
        double nextReport = 0;
        void Report(long bytes, bool force = false)
        {
            double elapsed = watch.Elapsed.TotalSeconds;
            if (!force && elapsed < nextReport)
            {
                return;
            }
            nextReport = elapsed + 0.2;
            progress?.Report(new(bytes, total, elapsed > 0 ? bytes / elapsed : 0, elapsed));
        }
        Report(0, force: true);
        foreach (var package in packages)
        {
            cancellationToken.ThrowIfCancellationRequested();
            Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(package.ZipPath))!);
            string part = package.ZipPath + ".part";
            Exception? failure = null;
            bool verified = false;
            foreach (string mirror in rankedMirrors)
            {
                for (int attempt = 0; attempt < Math.Max(1, attemptsPerMirror); attempt++)
                {
                    try
                    {
                        using var headerCts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
                        headerCts.CancelAfter(_readTimeout);
                        using var response = await client.GetAsync(mirror.TrimEnd('/') + "/" + package.ZipName,
                            HttpCompletionOption.ResponseHeadersRead, headerCts.Token).ConfigureAwait(false);
                        response.EnsureSuccessStatusCode();
                        await using (var input = await response.Content.ReadAsStreamAsync(headerCts.Token).ConfigureAwait(false))
                        await using (var output = new FileStream(part, FileMode.Create, FileAccess.Write, FileShare.None, 81920, true))
                        {
                            byte[] buffer = new byte[81920];
                            long current = 0;
                            while (true)
                            {
                                using var readCts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
                                readCts.CancelAfter(_readTimeout);
                                int count = await input.ReadAsync(buffer, readCts.Token).ConfigureAwait(false);
                                if (count <= 0)
                                {
                                    break;
                                }
                                await output.WriteAsync(buffer.AsMemory(0, count), cancellationToken).ConfigureAwait(false);
                                current += count;
                                Report(completed + current);
                            }
                        }
                        string hash = await UpdateFormatting.ComputeFileMd5Async(part, cancellationToken).ConfigureAwait(false);
                        if (!string.Equals(hash, package.Checksum, StringComparison.OrdinalIgnoreCase))
                        {
                            throw new InvalidDataException("Package checksum mismatch.");
                        }
                        cancellationToken.ThrowIfCancellationRequested();
                        File.Move(part, package.ZipPath, overwrite: true);
                        verified = true;
                        break;
                    }
                    catch (OperationCanceledException ex) when (!cancellationToken.IsCancellationRequested)
                    {
                        failure = new TimeoutException("Package download stalled before completing.", ex);
                    }
                    catch (Exception ex) when (ex is HttpRequestException or IOException or InvalidDataException or TimeoutException)
                    {
                        failure = ex;
                        cancellationToken.ThrowIfCancellationRequested();
                    }
                    finally
                    {
                        if (File.Exists(part))
                        {
                            File.Delete(part);
                        }
                    }
                }
                if (verified)
                {
                    break;
                }
            }
            if (!verified)
            {
                throw new IOException("All package download routes failed.", failure);
            }
            completed += package.Size;
            Report(completed, force: true);
        }
    }
}
