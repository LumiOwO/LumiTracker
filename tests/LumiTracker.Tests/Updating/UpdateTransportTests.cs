using System.Globalization;
using System.Net;
using System.Text;
using LumiTracker.Core.Updating;
using Xunit;

namespace LumiTracker.Tests.Updating;

public sealed class UpdateTransportTests
{
    [Fact]
    public async Task DownloadProgressIsThrottledAndStillReportsVerifiedCompletion()
    {
        using var workspace = new UpdateWorkspace();
        byte[] bytes = new byte[10 * 1024 * 1024];
        using var client = new HttpClient(new MockUpdateHttp((_, _) => Task.FromResult(
            new HttpResponseMessage(HttpStatusCode.OK) { Content = new ByteArrayContent(bytes) })));
        var samples = new List<UpdateDownloadProgress>();
        var package = new AttachMeta
        {
            ZipPath = Path.Combine(workspace.Root, "progress.zip"),
            Size = bytes.Length,
            Checksum = UpdateFormatting.HashBytesToString(System.Security.Cryptography.MD5.HashData(bytes)),
        };
        await new PackageDownloader(client).DownloadAsync([package], ["https://one.test"],
            new InlineProgress<UpdateDownloadProgress>(samples.Add));
        Assert.True(samples.Count >= 2);
        Assert.Equal(0, samples[0].DownloadedBytes);
        Assert.Equal(bytes.Length, samples[^1].DownloadedBytes);
        Assert.Equal(1, samples[^1].Progress);
        for (int i = 1; i < samples.Count - 1; i++)
        {
            Assert.True(samples[i].ElapsedSeconds - samples[i - 1].ElapsedSeconds >= 0.199);
        }
        Assert.True(File.Exists(package.ZipPath));
        Assert.False(File.Exists(package.ZipPath + ".part"));
    }

    [Fact]
    public async Task FirstValidMirrorWinsCancelsLosersAndKeepsDeterministicFallbacks()
    {
        var slowStarted = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        CancellationToken losingToken = default;
        bool loserCancelled = false;
        using var client = new HttpClient(new MockUpdateHttp(async (request, token) =>
        {
            var uri = request.RequestUri!;
            if (uri.AbsolutePath == "/proxies")
            {
                return MockUpdateHttp.Text("https://bad.test\nhttps://winner.test/\r\nhttps://slow.test\nhttps://winner.test/\n");
            }
            if (uri.Host == "packages.test")
            {
                return MockUpdateHttp.Text("fast failure", HttpStatusCode.InternalServerError);
            }
            if (uri.Host == "bad.test")
            {
                return MockUpdateHttp.Text("wrong MD5");
            }
            if (uri.Host == "winner.test")
            {
                await slowStarted.Task.WaitAsync(TimeSpan.FromSeconds(5), token);
                return MockUpdateHttp.Text("verified");
            }
            losingToken = token;
            slowStarted.TrySetResult();
            try
            {
                await Task.Delay(Timeout.InfiniteTimeSpan, token);
            }
            catch (OperationCanceledException)
            {
                loserCancelled = true;
                throw;
            }
            throw new InvalidOperationException("Unreachable.");
        }));
        var ranked = await new HttpMirrorSelector(client, MockUpdateHttp.Feeds).RankAsync(false).WaitAsync(TimeSpan.FromSeconds(5));
        Assert.Equal(new[]
        {
            "https://winner.test/https://packages.test/stable", "https://packages.test/stable",
            "https://bad.test/https://packages.test/stable", "https://slow.test/https://packages.test/stable"
        }, ranked);
        Assert.True(loserCancelled);
        Assert.True(losingToken.IsCancellationRequested);
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task FailedProxyListFallsBackToDirectAndAllFailedProbesRemainDownloadCandidates(bool failList)
    {
        using var client = new HttpClient(new MockUpdateHttp((request, _) => Task.FromResult(
            request.RequestUri!.AbsolutePath == "/proxies"
                ? MockUpdateHttp.Text("https://proxy.test", failList ? HttpStatusCode.BadGateway : HttpStatusCode.OK)
                : MockUpdateHttp.Text("bad", HttpStatusCode.NotFound))));
        var ranked = await new HttpMirrorSelector(client, MockUpdateHttp.Feeds).RankAsync(true);
        Assert.Equal("https://packages.test/beta", ranked[0]);
        Assert.Equal(failList ? 1 : 2, ranked.Count);
    }

    [Fact]
    public async Task ProbeTimeoutAndCallerCancellationAreBounded()
    {
        var started = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        using var client = new HttpClient(new MockUpdateHttp(async (request, token) =>
        {
            if (request.RequestUri!.AbsolutePath == "/proxies")
            {
                return MockUpdateHttp.Text("");
            }
            started.TrySetResult();
            await Task.Delay(Timeout.InfiniteTimeSpan, token);
            throw new InvalidOperationException("Unreachable.");
        }));
        var fallback = await new HttpMirrorSelector(client, MockUpdateHttp.Feeds, TimeSpan.FromMilliseconds(20)).RankAsync(false);
        Assert.Single(fallback);
        using var cancellation = new CancellationTokenSource();
        var pending = new HttpMirrorSelector(client, MockUpdateHttp.Feeds).RankAsync(false, cancellation.Token);
        await started.Task;
        cancellation.Cancel();
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => pending);
    }

    [Theory]
    [InlineData("http")]
    [InlineData("checksum")]
    [InlineData("stream")]
    public async Task PackageFailoverResumesTransientPartAndPreservesVerifiedOutput(string failure)
    {
        using var workspace = new UpdateWorkspace();
        string path = Path.Combine(workspace.Root, "download.zip");
        File.WriteAllText(path, "previous verified file");
        var requests = new List<string>();
        var progress = new List<UpdateDownloadProgress>();
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            string host = request.RequestUri!.Host;
            requests.Add(host);
            Assert.Equal("previous verified file", File.ReadAllText(path));
            if (host == "first.test")
            {
                return Task.FromResult(failure switch
                {
                    "http" => MockUpdateHttp.Text("failure", HttpStatusCode.InternalServerError),
                    "stream" => StreamResponse(new FailingStream(), 8),
                    _ => MockUpdateHttp.Text("corrupt!")
                });
            }
            Assert.Equal(failure == "stream", File.Exists(path + ".part"));
            Assert.Equal(failure == "stream" ? "bytes=3-" : null, request.Headers.Range?.ToString());
            return Task.FromResult(MockUpdateHttp.Text("verified"));
        }));
        var package = new AttachMeta { Package = EPackageType.Patch, PackageId = "id", Size = 8, ZipPath = path, Checksum = MockUpdateHttp.Md5("verified").ToUpperInvariant() };
        await new PackageDownloader(client).DownloadAsync([package], ["https://first.test", "https://second.test"], new InlineProgress<UpdateDownloadProgress>(progress.Add));
        Assert.Equal(new[] { "first.test", "second.test" }, requests);
        Assert.Equal("verified", File.ReadAllText(path));
        Assert.False(File.Exists(path + ".part"));
        Assert.All(progress, value => Assert.InRange(value.Progress, 0, 1));
        Assert.Equal(1, progress[^1].Progress);
    }

    [Fact]
    public async Task CancellingInFlightStreamPreservesPartialFileForResumeAndDoesNotFailOver()
    {
        using var workspace = new UpdateWorkspace();
        var stream = new BlockingReadStream();
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((_, _) =>
        {
            requests++;
            return Task.FromResult(StreamResponse(stream, 2));
        }));
        using var cancellation = new CancellationTokenSource();
        string path = Path.Combine(workspace.Root, "cancelled.zip");
        var task = new PackageDownloader(client).DownloadAsync([new AttachMeta { ZipPath = path, Size = 2 }],
            ["https://one.test", "https://two.test"], cancellationToken: cancellation.Token);
        await stream.Blocked.Task.WaitAsync(TimeSpan.FromSeconds(5));
        Assert.True(File.Exists(path + ".part"));
        cancellation.Cancel();
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => task);
        Assert.True(stream.ReadToken.IsCancellationRequested);
        Assert.Equal(1, requests);
        Assert.True(File.Exists(path + ".part"));
        Assert.False(File.Exists(path));
    }

    [Fact]
    public async Task CancelledDownloadResumesSamePackageViaRangeAndCompletes()
    {
        using var workspace = new UpdateWorkspace();
        const string payload = "resumable-payload";
        var stream = new PrefixThenBlockStream(Encoding.UTF8.GetBytes(payload[..5]));
        var ranges = new List<string?>();
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            ranges.Add(request.Headers.Range?.ToString());
            if (ranges.Count == 1)
            {
                return Task.FromResult(StreamResponse(stream, payload.Length));
            }
            var response = MockUpdateHttp.Text(payload[5..], HttpStatusCode.PartialContent);
            response.Content.Headers.ContentRange = new System.Net.Http.Headers.ContentRangeHeaderValue(5, payload.Length - 1, payload.Length);
            return Task.FromResult(response);
        }));
        string path = Path.Combine(workspace.Root, "resume-after-cancel.zip");
        var package = new AttachMeta
        {
            Package = EPackageType.Patch,
            PackageId = "resume-id",
            ZipPath = path,
            Size = payload.Length,
            Checksum = MockUpdateHttp.Md5(payload),
        };
        using var cancel = new CancellationTokenSource();
        var first = new PackageDownloader(client).DownloadAsync([package], ["https://one.test"], cancellationToken: cancel.Token);
        await stream.Blocked.Task.WaitAsync(TimeSpan.FromSeconds(5));
        cancel.Cancel();
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => first);
        Assert.Equal(payload[..5], File.ReadAllText(path + ".part"));

        await new PackageDownloader(client).DownloadAsync([package], ["https://one.test"]);
        Assert.Equal(new[] { null, "bytes=5-" }, ranges);
        Assert.Equal(payload, File.ReadAllText(path));
        Assert.False(File.Exists(path + ".part"));
    }

    [Fact]
    public async Task StalledBodyReadTimesOutAndFailsOverToNextMirror()
    {
        using var workspace = new UpdateWorkspace();
        var stalled = new BlockingReadStream();
        var hosts = new List<string>();
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            hosts.Add(request.RequestUri!.Host);
            return Task.FromResult(request.RequestUri.Host == "stalled.test"
                ? StreamResponse(stalled, 8)
                : MockUpdateHttp.Text("verified"));
        }));
        string path = Path.Combine(workspace.Root, "stalled-failover.zip");
        var package = new AttachMeta { Package = EPackageType.Patch, PackageId = "id", Size = 8, ZipPath = path, Checksum = MockUpdateHttp.Md5("verified") };
        await new PackageDownloader(client, readTimeout: TimeSpan.FromMilliseconds(50)).DownloadAsync(
            [package], ["https://stalled.test", "https://healthy.test"]);
        Assert.Equal(new[] { "stalled.test", "healthy.test" }, hosts);
        Assert.Equal("verified", File.ReadAllText(path));
        Assert.False(File.Exists(path + ".part"));
    }

    [Fact]
    public async Task ZeroByteProgressAndConfiguredRetriesAreSafe()
    {
        using var workspace = new UpdateWorkspace();
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((_, _) => Task.FromResult(++requests == 1
            ? MockUpdateHttp.Text("fail", HttpStatusCode.BadGateway) : MockUpdateHttp.Text(""))));
        var samples = new List<UpdateDownloadProgress>();
        var package = new AttachMeta { ZipPath = Path.Combine(workspace.Root, "empty.zip"), Checksum = MockUpdateHttp.Md5("") };
        await new PackageDownloader(client, 2).DownloadAsync([package], ["https://one.test"], new InlineProgress<UpdateDownloadProgress>(samples.Add));
        Assert.Equal(2, requests);
        Assert.All(samples, sample =>
        {
            Assert.InRange(sample.Progress, 0, 1);
            Assert.True(double.IsFinite(sample.RemainingSeconds));
            Assert.True(double.IsFinite(sample.BytesPerSecond));
        });
        Assert.Empty(File.ReadAllBytes(package.ZipPath));
    }

    [Fact]
    public async Task ExhaustedMirrorsLeaveExistingZipUntouched()
    {
        using var workspace = new UpdateWorkspace();
        string path = Path.Combine(workspace.Root, "existing.zip");
        File.WriteAllText(path, "existing");
        using var client = new HttpClient(new MockUpdateHttp((_, _) => Task.FromResult(MockUpdateHttp.Text("corrupt"))));
        await Assert.ThrowsAsync<IOException>(() => new PackageDownloader(client).DownloadAsync(
            [new AttachMeta { ZipPath = path, Checksum = MockUpdateHttp.Md5("wanted") }], ["https://one.test", "https://two.test"]));
        Assert.Equal("existing", File.ReadAllText(path));
        Assert.False(File.Exists(path + ".part"));
    }

    [Fact]
    public async Task LockSurvivesAwaitAndIsReleasedOnDispose()
    {
        using var workspace = new UpdateWorkspace();
        using (var installLock = UpdateInstallLock.TryAcquire(workspace.Root))
        {
            Assert.NotNull(installLock);
            await Task.Yield();
            Assert.Null(await Task.Run(() => UpdateInstallLock.TryAcquire(workspace.Root)));
        }
        using var acquired = UpdateInstallLock.TryAcquire(workspace.Root);
        Assert.NotNull(acquired);
    }

    [Fact]
    public async Task FormattingAndHashingAreCultureIndependent()
    {
        using var workspace = new UpdateWorkspace();
        string path = Path.Combine(workspace.Root, "hash");
        await File.WriteAllTextAsync(path, "verified");
        var previous = CultureInfo.CurrentCulture;
        try
        {
            CultureInfo.CurrentCulture = CultureInfo.GetCultureInfo("fr-FR");
            Assert.Equal("1.50 MB", UpdateFormatting.FormatBytes(1.5 * 1024 * 1024));
            Assert.Equal("01:05", UpdateFormatting.FormatTime(65));
            Assert.Equal("99:59", UpdateFormatting.FormatTime(double.PositiveInfinity));
            Assert.Equal("00:00", UpdateFormatting.FormatTime(double.NaN));
            Assert.Equal(MockUpdateHttp.Md5("verified"), await UpdateFormatting.ComputeFileMd5Async(path));
        }
        finally
        {
            CultureInfo.CurrentCulture = previous;
        }
    }

    [Fact]
    public async Task SlowTrickleDownloadCompletesUnderInfiniteClientTimeoutWhileReadTimeoutGuardsStalls()
    {
        using var workspace = new UpdateWorkspace();
        byte[] expected = System.Text.Encoding.UTF8.GetBytes("slow-but-healthy-stream-payload");
        using var client = new HttpClient(new MockUpdateHttp((_, _) => Task.FromResult(
            new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StreamContent(new SlowTrickleStream(expected, chunkSize: 4, delay: TimeSpan.FromMilliseconds(25)))
            })))
        {
            Timeout = Timeout.InfiniteTimeSpan
        };
        string path = Path.Combine(workspace.Root, "trickle.zip");
        var package = new AttachMeta
        {
            Package = EPackageType.Patch,
            PackageId = "slow",
            Size = expected.Length,
            ZipPath = path,
            Checksum = MockUpdateHttp.Md5("slow-but-healthy-stream-payload"),
        };
        // Total transfer (~200ms) exceeds per-read timeout (120ms), proving sustained slow links survive.
        await new PackageDownloader(client, readTimeout: TimeSpan.FromMilliseconds(120)).DownloadAsync(
            [package], ["https://slow-healthy.test"]);
        Assert.Equal(expected, File.ReadAllBytes(path));
        Assert.False(File.Exists(path + ".part"));
    }

    private sealed class FailingStream : MemoryStream
    {
        private bool _read;

        public override ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken cancellationToken = default)
        {
            if (_read)
            {
                return ValueTask.FromException<int>(new IOException("Injected stream failure."));
            }
            _read = true;
            Encoding.UTF8.GetBytes("ver").AsMemory().CopyTo(buffer);
            return ValueTask.FromResult(3);
        }
    }

    private static HttpResponseMessage StreamResponse(Stream stream, long? contentLength = null)
    {
        var response = new HttpResponseMessage(HttpStatusCode.OK) { Content = new StreamContent(stream) };
        response.Content.Headers.ContentLength = contentLength;
        return response;
    }

    private sealed class PrefixThenBlockStream(byte[] prefix) : Stream
    {
        private bool _sent;
        public TaskCompletionSource Blocked { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public override bool CanRead => true;
        public override bool CanSeek => false;
        public override bool CanWrite => false;
        public override long Length => throw new NotSupportedException();
        public override long Position { get => throw new NotSupportedException(); set => throw new NotSupportedException(); }
        public override void Flush() { }
        public override int Read(byte[] buffer, int offset, int count) => throw new NotSupportedException();
        public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
        public override void SetLength(long value) => throw new NotSupportedException();
        public override void Write(byte[] buffer, int offset, int count) => throw new NotSupportedException();

        public override async ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken cancellationToken = default)
        {
            if (!_sent)
            {
                _sent = true;
                prefix.AsMemory().CopyTo(buffer);
                return prefix.Length;
            }
            Blocked.TrySetResult();
            await Task.Delay(Timeout.InfiniteTimeSpan, cancellationToken).ConfigureAwait(false);
            return 0;
        }
    }

    private sealed class SlowTrickleStream(byte[] payload, int chunkSize, TimeSpan delay) : Stream
    {
        private int _offset;
        public override bool CanRead => true;
        public override bool CanSeek => false;
        public override bool CanWrite => false;
        public override long Length => payload.Length;
        public override long Position { get => _offset; set => throw new NotSupportedException(); }
        public override void Flush() { }
        public override int Read(byte[] buffer, int offset, int count) => throw new NotSupportedException();
        public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
        public override void SetLength(long value) => throw new NotSupportedException();
        public override void Write(byte[] buffer, int offset, int count) => throw new NotSupportedException();

        public override async ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken cancellationToken = default)
        {
            if (_offset >= payload.Length)
            {
                return 0;
            }
            await Task.Delay(delay, cancellationToken).ConfigureAwait(false);
            int count = Math.Min(chunkSize, Math.Min(buffer.Length, payload.Length - _offset));
            payload.AsMemory(_offset, count).CopyTo(buffer);
            _offset += count;
            return count;
        }
    }
}
