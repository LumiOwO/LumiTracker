using System.Diagnostics;
using System.Net;
using System.Net.Http.Headers;

namespace LumiTracker.Core.Updating;

public sealed class PackageDownloader(HttpClient client, int attemptsPerMirror = 1, TimeSpan? readTimeout = null)
{
    private readonly TimeSpan _readTimeout = readTimeout ?? TimeSpan.FromSeconds(30);

    public async Task DownloadAsync(IReadOnlyList<AttachMeta> packages, IReadOnlyList<string> rankedMirrors,
        IProgress<UpdateDownloadProgress>? progress = null, CancellationToken cancellationToken = default)
    {
        long total = packages.Sum(package => Math.Max(0, package.Size));
        long completed = 0;
        long sessionTransferred = 0;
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
            progress?.Report(new(bytes, total, elapsed > 0 ? sessionTransferred / elapsed : 0, elapsed));
        }
        Report(0, force: true);
        foreach (var package in packages)
        {
            cancellationToken.ThrowIfCancellationRequested();
            Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(package.ZipPath))!);
            string part = package.ZipPath + ".part";
            bool ignoreExistingPart = false;
            try
            {
                if (File.Exists(package.ZipPath)
                    && (package.Size <= 0 || new FileInfo(package.ZipPath).Length == package.Size)
                    && await HasExpectedChecksumAsync(package.ZipPath, package, cancellationToken).ConfigureAwait(false))
                {
                    completed += Math.Max(0, package.Size);
                    Report(completed, force: true);
                    continue;
                }
                if (File.Exists(part) && package.Size > 0)
                {
                    long partLength = new FileInfo(part).Length;
                    if (partLength == package.Size
                        && await HasExpectedChecksumAsync(part, package, cancellationToken).ConfigureAwait(false))
                    {
                        cancellationToken.ThrowIfCancellationRequested();
                        File.Move(part, package.ZipPath, overwrite: true);
                        completed += package.Size;
                        Report(completed, force: true);
                        continue;
                    }
                    if (partLength >= package.Size)
                    {
                        ignoreExistingPart = true;
                        DeletePart(part);
                    }
                }

                Exception? failure = null;
                bool verified = false;
                foreach (string mirror in rankedMirrors)
                {
                    for (int attempt = 0; attempt < Math.Max(1, attemptsPerMirror); attempt++)
                    {
                        bool resetPart = false;
                        bool recovered416 = false;
                        try
                        {
                            while (true)
                            {
                                cancellationToken.ThrowIfCancellationRequested();
                                long existingOffset = !ignoreExistingPart && File.Exists(part) ? new FileInfo(part).Length : 0;
                                if (package.Size > 0 && existingOffset >= package.Size)
                                {
                                    existingOffset = 0;
                                }
                                using var request = new HttpRequestMessage(HttpMethod.Get, mirror.TrimEnd('/') + "/" + package.ZipName);
                                if (existingOffset > 0)
                                {
                                    request.Headers.Range = new RangeHeaderValue(existingOffset, null);
                                }
                                using var headerCts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
                                headerCts.CancelAfter(_readTimeout);
                                using var response = await client.SendAsync(request,
                                    HttpCompletionOption.ResponseHeadersRead, headerCts.Token).ConfigureAwait(false);
                                if (response.StatusCode == HttpStatusCode.RequestedRangeNotSatisfiable && existingOffset > 0)
                                {
                                    ignoreExistingPart = true;
                                    DeletePart(part);
                                    if (!recovered416)
                                    {
                                        recovered416 = true;
                                        continue;
                                    }
                                }
                                response.EnsureSuccessStatusCode();
                                bool isPartial = response.StatusCode == HttpStatusCode.PartialContent;
                                long expectedSegmentEnd = 0;
                                long effectiveTotalSize = package.Size;
                                if (isPartial)
                                {
                                    var range = response.Content.Headers.ContentRange;
                                    if (existingOffset <= 0 || range == null || !range.HasRange
                                        || !string.Equals(range.Unit, "bytes", StringComparison.OrdinalIgnoreCase)
                                        || range.From != existingOffset || range.To is not long rangeTo || rangeTo < existingOffset
                                        || !range.HasLength || range.Length is not long rangeTotal || rangeTo >= rangeTotal
                                        || (package.Size > 0 && rangeTotal != package.Size)
                                        || (response.Content.Headers.ContentLength is long segmentLength
                                            && segmentLength != rangeTo - existingOffset + 1))
                                    {
                                        throw new InvalidDataException("Invalid package Content-Range.");
                                    }
                                    expectedSegmentEnd = rangeTo + 1;
                                    effectiveTotalSize = package.Size > 0 ? package.Size : rangeTotal;
                                }
                                else if (response.StatusCode == HttpStatusCode.OK)
                                {
                                    if (package.Size > 0 && response.Content.Headers.ContentLength is long contentLength
                                        && contentLength != package.Size)
                                    {
                                        throw new InvalidDataException("Package Content-Length mismatch.");
                                    }
                                }
                                else
                                {
                                    throw new InvalidDataException("Unexpected package response status.");
                                }

                                long current = isPartial ? existingOffset : 0;
                                await using (var input = await response.Content.ReadAsStreamAsync(headerCts.Token).ConfigureAwait(false))
                                await using (var output = new FileStream(part, isPartial ? FileMode.Append : FileMode.Create,
                                    FileAccess.Write, FileShare.Read, 81920, true))
                                {
                                    if (isPartial && output.Length != existingOffset)
                                    {
                                        throw new IOException("Partial package changed before resuming.");
                                    }
                                    ignoreExistingPart = false;
                                    byte[] buffer = new byte[81920];
                                    while (true)
                                    {
                                        using var readCts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
                                        readCts.CancelAfter(_readTimeout);
                                        int count = await input.ReadAsync(buffer, readCts.Token).ConfigureAwait(false);
                                        if (count <= 0)
                                        {
                                            break;
                                        }
                                        if ((package.Size > 0 && count > package.Size - current)
                                            || (isPartial && count > expectedSegmentEnd - current))
                                        {
                                            resetPart = true;
                                            throw new InvalidDataException("Package response exceeds its declared size.");
                                        }
                                        await output.WriteAsync(buffer.AsMemory(0, count), cancellationToken).ConfigureAwait(false);
                                        current += count;
                                        sessionTransferred += count;
                                        Report(completed + (package.Size > 0 ? Math.Min(current, package.Size) : 0));
                                    }
                                }
                                if ((isPartial && current < expectedSegmentEnd) || (!isPartial && package.Size > 0 && current < package.Size))
                                {
                                    throw new IOException("Package download ended prematurely.");
                                }
                                if (isPartial && current < effectiveTotalSize)
                                {
                                    // A complete bounded segment advances without consuming a failure retry.
                                    continue;
                                }
                                if (!await HasExpectedChecksumAsync(part, package, cancellationToken).ConfigureAwait(false))
                                {
                                    resetPart = true;
                                    throw new InvalidDataException("Package checksum mismatch.");
                                }
                                cancellationToken.ThrowIfCancellationRequested();
                                File.Move(part, package.ZipPath, overwrite: true);
                                verified = true;
                                break;
                            }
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
                            if (resetPart)
                            {
                                ignoreExistingPart = true;
                                DeletePart(part);
                            }
                        }
                        if (verified)
                        {
                            break;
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
                completed += Math.Max(0, package.Size);
                Report(completed, force: true);
            }
            catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
            {
                // Keep .part on caller cancellation so a subsequent run resumes via HTTP Range.
                throw;
            }
        }
    }

    private static async Task<bool> HasExpectedChecksumAsync(string path, AttachMeta package, CancellationToken cancellationToken)
        => string.Equals(await UpdateFormatting.ComputeFileMd5Async(path, cancellationToken).ConfigureAwait(false),
            package.Checksum, StringComparison.OrdinalIgnoreCase);

    private static void DeletePart(string part)
    {
        try
        {
            File.Delete(part);
        }
        catch (IOException)
        {
        }
        catch (UnauthorizedAccessException)
        {
        }
    }
}
