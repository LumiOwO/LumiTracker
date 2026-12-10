using System.Net;
using System.Net.Http.Headers;
using System.Text;
using LumiTracker.Core.Updating;
using Xunit;

namespace LumiTracker.Tests.Updating;

public sealed class PackageDownloaderTests
{
    private const string Payload = "verified-package";

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task VerifiedCacheSkipsHttpAndDoesNotCountAsTransferredBytes(bool knownSize)
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace, knownSize: knownSize);
        File.WriteAllText(package.ZipPath, Payload);
        using var client = new HttpClient(new MockUpdateHttp((_, _) => throw new InvalidOperationException("Unexpected HTTP request.")));
        var samples = new List<UpdateDownloadProgress>();

        await new PackageDownloader(client).DownloadAsync([package], ["https://one.test"], new InlineProgress<UpdateDownloadProgress>(samples.Add));

        Assert.Equal(knownSize ? Payload.Length : 0, samples[^1].DownloadedBytes);
        Assert.Equal(knownSize ? Payload.Length : 0, samples[^1].TotalBytes);
        Assert.All(samples, sample => Assert.Equal(0, sample.BytesPerSecond));
    }

    [Theory]
    [InlineData("truncated")]
    [InlineData("corrupt!-package")]
    public async Task InvalidCacheIsKeptUntilVerifiedReplacement(string cached)
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        File.WriteAllText(package.ZipPath, cached);
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((_, _) =>
        {
            requests++;
            Assert.Equal(cached, File.ReadAllText(package.ZipPath));
            return Task.FromResult(MockUpdateHttp.Text(Payload));
        }));

        await new PackageDownloader(client).DownloadAsync([package], ["https://one.test"]);

        Assert.Equal(1, requests);
        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
    }

    [Fact]
    public async Task MatchingChecksumDoesNotPermitWrongCachedSize()
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        package.Size++;
        File.WriteAllText(package.ZipPath, Payload);
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((_, _) =>
        {
            requests++;
            return Task.FromResult(new HttpResponseMessage(HttpStatusCode.BadGateway));
        }));

        await Assert.ThrowsAsync<IOException>(() => new PackageDownloader(client).DownloadAsync([package], ["https://one.test"]));

        Assert.Equal(1, requests);
        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
    }

    [Fact]
    public async Task CompleteVerifiedPartIsPromotedWithoutHttp()
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        File.WriteAllText(package.ZipPath, "previous");
        File.WriteAllText(package.ZipPath + ".part", Payload);
        using var client = new HttpClient(new MockUpdateHttp((_, _) => throw new InvalidOperationException("Unexpected HTTP request.")));
        var samples = new List<UpdateDownloadProgress>();

        await new PackageDownloader(client).DownloadAsync([package], [], new InlineProgress<UpdateDownloadProgress>(samples.Add));

        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
        Assert.False(File.Exists(package.ZipPath + ".part"));
        Assert.Equal(Payload.Length, samples[^1].DownloadedBytes);
        Assert.Equal(0, samples[^1].BytesPerSecond);
    }

    [Theory]
    [InlineData("corrupt!-package")]
    [InlineData("verified-package-too-long")]
    public async Task CompleteCorruptOrOversizedPartRestartsWithoutRange(string partial)
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        File.WriteAllText(package.ZipPath + ".part", partial);
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            Assert.Null(request.Headers.Range);
            Assert.False(File.Exists(package.ZipPath + ".part"));
            return Task.FromResult(MockUpdateHttp.Text(Payload));
        }));

        await new PackageDownloader(client).DownloadAsync([package], ["https://one.test"]);

        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task BoundedPartialSegmentsContinueBeyondFailureRetryBudget(bool knownSize)
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace, knownSize: knownSize);
        File.WriteAllText(package.ZipPath + ".part", Payload[..1]);
        var offsets = new List<long>();
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            long offset = Assert.Single(request.Headers.Range!.Ranges).From!.Value;
            offsets.Add(offset);
            return Task.FromResult(Partial(Payload[(int)offset..((int)offset + 1)], offset, offset, Payload.Length));
        }));
        var samples = new List<UpdateDownloadProgress>();

        await new PackageDownloader(client, attemptsPerMirror: 1).DownloadAsync([package], ["https://one.test"],
            new InlineProgress<UpdateDownloadProgress>(samples.Add));

        Assert.Equal(Enumerable.Range(1, Payload.Length - 1).Select(value => (long)value), offsets);
        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
        Assert.Equal(Payload.Length - 1, samples[^1].BytesPerSecond * samples[^1].ElapsedSeconds, 6);
        Assert.Equal(knownSize ? Payload.Length : 0, samples[^1].DownloadedBytes);
    }

    [Theory]
    [InlineData("unit")]
    [InlineData("from")]
    [InlineData("total")]
    [InlineData("length")]
    [InlineData("missing")]
    [InlineData("unknown-total")]
    [InlineData("unsolicited")]
    public async Task InvalidPartialHeadersDoNotTouchHealthyPart(string invalid)
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        string prefix = invalid == "unsolicited" ? "" : Payload[..3];
        File.WriteAllText(package.ZipPath + ".part", prefix);
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((_, _) =>
        {
            requests++;
            if (requests == 2)
            {
                Assert.Equal(prefix, File.ReadAllText(package.ZipPath + ".part"));
                return Task.FromResult(MockUpdateHttp.Text(Payload));
            }
            var response = Partial(Payload[3..], 3, Payload.Length - 1, Payload.Length);
            switch (invalid)
            {
                case "unit":
                    response.Content.Headers.ContentRange!.Unit = "items";
                    break;
                case "from":
                    response.Content.Headers.ContentRange = new ContentRangeHeaderValue(2, Payload.Length - 1, Payload.Length);
                    break;
                case "total":
                    response.Content.Headers.ContentRange = new ContentRangeHeaderValue(3, Payload.Length - 1, Payload.Length + 1);
                    break;
                case "length":
                    response.Content.Headers.ContentLength = 1;
                    break;
                case "missing":
                    response.Content.Headers.ContentRange = null;
                    break;
                case "unknown-total":
                    response.Content.Headers.ContentRange = new ContentRangeHeaderValue(3, Payload.Length - 1);
                    break;
            }
            return Task.FromResult(response);
        }));

        await new PackageDownloader(client).DownloadAsync([package], ["https://bad.test", "https://good.test"]);

        Assert.Equal(2, requests);
        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
    }

    [Theory]
    [InlineData(3)]
    [InlineData(100)]
    public async Task MismatchedFullResponseLengthPreservesHealthyPart(long length)
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        File.WriteAllText(package.ZipPath + ".part", Payload[..3]);
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            Assert.Equal("bytes=3-", request.Headers.Range?.ToString());
            Assert.Equal(Payload[..3], File.ReadAllText(package.ZipPath + ".part"));
            requests++;
            if (requests == 2)
            {
                return Task.FromResult(Partial(Payload[3..], 3, Payload.Length - 1, Payload.Length));
            }
            var response = MockUpdateHttp.Text("bad");
            response.Content.Headers.ContentLength = length;
            return Task.FromResult(response);
        }));

        await new PackageDownloader(client).DownloadAsync([package], ["https://bad.test", "https://good.test"]);

        Assert.Equal(2, requests);
        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task PrematureEofPreservesPartAndResumesFromActualWrittenLength(bool partialResponse)
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        if (partialResponse)
        {
            File.WriteAllText(package.ZipPath + ".part", Payload[..3]);
        }
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            requests++;
            if (requests == 1)
            {
                var response = partialResponse
                    ? Partial(Payload[3..6], 3, Payload.Length - 1, Payload.Length)
                    : MockUpdateHttp.Text(Payload[..6]);
                response.Content.Headers.ContentLength = partialResponse ? Payload.Length - 3 : Payload.Length;
                return Task.FromResult(response);
            }
            Assert.Equal("bytes=6-", request.Headers.Range?.ToString());
            Assert.Equal(Payload[..6], File.ReadAllText(package.ZipPath + ".part"));
            return Task.FromResult(Partial(Payload[6..], 6, Payload.Length - 1, Payload.Length));
        }));

        await new PackageDownloader(client, attemptsPerMirror: 2).DownloadAsync([package], ["https://one.test"]);

        Assert.Equal(2, requests);
        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task OversizedBodyResetsPartBeforeFailover(bool partialResponse)
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        File.WriteAllText(package.ZipPath + ".part", Payload[..3]);
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            requests++;
            if (requests == 2)
            {
                Assert.Null(request.Headers.Range);
                Assert.False(File.Exists(package.ZipPath + ".part"));
                return Task.FromResult(MockUpdateHttp.Text(Payload));
            }
            var response = new HttpResponseMessage(partialResponse ? HttpStatusCode.PartialContent : HttpStatusCode.OK)
            {
                Content = new StreamContent(new UnseekableStream(Payload + "excess"))
            };
            if (partialResponse)
            {
                response.Content.Headers.ContentRange = new ContentRangeHeaderValue(3, 5, Payload.Length);
            }
            return Task.FromResult(response);
        }));

        await new PackageDownloader(client).DownloadAsync([package], ["https://bad.test", "https://good.test"]);

        Assert.Equal(2, requests);
        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
    }

    [Fact]
    public async Task RangeIgnoredByServerRewritesFromZero()
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        File.WriteAllText(package.ZipPath + ".part", "wrong");
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            Assert.Equal("bytes=5-", request.Headers.Range?.ToString());
            return Task.FromResult(MockUpdateHttp.Text(Payload));
        }));

        await new PackageDownloader(client).DownloadAsync([package], ["https://one.test"]);

        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
    }

    [Fact]
    public async Task PartLengthChangeBetweenRequestAndAppendIsRejected()
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        string part = package.ZipPath + ".part";
        File.WriteAllText(part, Payload[..3]);
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            requests++;
            if (requests == 1)
            {
                Assert.Equal("bytes=3-", request.Headers.Range?.ToString());
                File.AppendAllText(part, "X");
                return Task.FromResult(Partial(Payload[3..], 3, Payload.Length - 1, Payload.Length));
            }
            Assert.Equal("bytes=4-", request.Headers.Range?.ToString());
            Assert.Equal(Payload[..3] + "X", File.ReadAllText(part));
            return Task.FromResult(MockUpdateHttp.Text(Payload));
        }));

        await new PackageDownloader(client).DownloadAsync([package], ["https://one.test", "https://two.test"]);

        Assert.Equal(2, requests);
        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task Range416ImmediatelyRetriesWithoutRangeEvenWhenPartCannotBeDeleted(bool lockPart)
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        string part = package.ZipPath + ".part";
        File.WriteAllText(part, Payload[..3]);
        using var lockedPart = lockPart ? new FileStream(part, FileMode.Open, FileAccess.Read, FileShare.ReadWrite) : null;
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            requests++;
            if (requests == 1)
            {
                Assert.Equal("bytes=3-", request.Headers.Range?.ToString());
                return Task.FromResult(new HttpResponseMessage(HttpStatusCode.RequestedRangeNotSatisfiable));
            }
            Assert.Null(request.Headers.Range);
            Assert.Equal(lockPart, File.Exists(part));
            return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StreamContent(new UnseekableStream(Payload, () => lockedPart?.Dispose()))
            });
        }));

        await new PackageDownloader(client, attemptsPerMirror: 1).DownloadAsync([package], ["https://one.test"]);

        Assert.Equal(2, requests);
        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
    }

    [Fact]
    public async Task Repeated416DoesNotLoopIndefinitely()
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        File.WriteAllText(package.ZipPath + ".part", Payload[..3]);
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((_, _) =>
        {
            requests++;
            return Task.FromResult(new HttpResponseMessage(HttpStatusCode.RequestedRangeNotSatisfiable));
        }));

        await Assert.ThrowsAsync<IOException>(() => new PackageDownloader(client).DownloadAsync([package], ["https://one.test"]));

        Assert.Equal(2, requests);
        Assert.False(File.Exists(package.ZipPath + ".part"));
    }

    [Fact]
    public async Task ChecksumFailureResetsEvenWhenPartDeleteIsTemporarilyLocked()
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        string part = package.ZipPath + ".part";
        FileStream? lockedPart = null;
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            requests++;
            if (requests == 1)
            {
                return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
                {
                    Content = new StreamContent(new UnseekableStream("corrupt!-package", () =>
                        lockedPart = new FileStream(part, FileMode.Open, FileAccess.Read, FileShare.ReadWrite)))
                });
            }
            Assert.Null(request.Headers.Range);
            Assert.True(File.Exists(part));
            lockedPart?.Dispose();
            return Task.FromResult(MockUpdateHttp.Text(Payload));
        }));
        try
        {
            await new PackageDownloader(client).DownloadAsync([package], ["https://bad.test", "https://good.test"]);
        }
        finally
        {
            lockedPart?.Dispose();
        }

        Assert.Equal(2, requests);
        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
    }

    [Fact]
    public async Task CancellationIsNotMaskedByPartDeleteLock()
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        File.WriteAllText(package.ZipPath + ".part", Payload[..3]);
        using var lockedPart = new FileStream(package.ZipPath + ".part", FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
        using var cancellation = new CancellationTokenSource();
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp((_, token) =>
        {
            requests++;
            cancellation.Cancel();
            token.ThrowIfCancellationRequested();
            throw new InvalidOperationException("Unreachable.");
        }));

        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => new PackageDownloader(client).DownloadAsync(
            [package], ["https://one.test", "https://two.test"], cancellationToken: cancellation.Token));

        Assert.Equal(1, requests);
        Assert.True(File.Exists(package.ZipPath + ".part"));
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task UnknownSizePackagesDoNotInflateKnownTotalOrCompletion(bool cached)
    {
        using var workspace = new UpdateWorkspace();
        var unknown = Package(workspace, "unknown", knownSize: false);
        var known = Package(workspace, "known");
        if (cached)
        {
            File.WriteAllText(unknown.ZipPath, Payload);
        }
        using var client = new HttpClient(new MockUpdateHttp((_, _) => Task.FromResult(MockUpdateHttp.Text(Payload))));
        var samples = new List<UpdateDownloadProgress>();

        await new PackageDownloader(client).DownloadAsync([unknown, known], ["https://one.test"],
            new InlineProgress<UpdateDownloadProgress>(samples.Add));

        Assert.All(samples, sample =>
        {
            Assert.Equal(Payload.Length, sample.TotalBytes);
            Assert.InRange(sample.DownloadedBytes, 0, Payload.Length);
        });
        Assert.Equal(0, samples[1].DownloadedBytes);
        Assert.Equal(Payload.Length, samples[^1].DownloadedBytes);
        Assert.Equal(Payload.Length * (cached ? 1 : 2), samples[^1].BytesPerSecond * samples[^1].ElapsedSeconds, 6);
    }

    [Fact]
    public async Task HeaderStallPreservesPartAndResumesOnNextMirror()
    {
        using var workspace = new UpdateWorkspace();
        var package = Package(workspace);
        File.WriteAllText(package.ZipPath + ".part", Payload[..3]);
        int requests = 0;
        using var client = new HttpClient(new MockUpdateHttp(async (request, token) =>
        {
            requests++;
            Assert.Equal("bytes=3-", request.Headers.Range?.ToString());
            if (requests == 1)
            {
                await Task.Delay(Timeout.InfiniteTimeSpan, token);
            }
            return Partial(Payload[3..], 3, Payload.Length - 1, Payload.Length);
        }));

        await new PackageDownloader(client, readTimeout: TimeSpan.FromMilliseconds(50)).DownloadAsync(
            [package], ["https://stalled.test", "https://good.test"]);

        Assert.Equal(2, requests);
        Assert.Equal(Payload, File.ReadAllText(package.ZipPath));
    }

    private static AttachMeta Package(UpdateWorkspace workspace, string id = "test", bool knownSize = true) => new()
    {
        Package = EPackageType.Patch,
        PackageId = id,
        ZipPath = Path.Combine(workspace.Root, id + ".zip"),
        Size = knownSize ? Payload.Length : 0,
        Checksum = MockUpdateHttp.Md5(Payload)
    };

    private static HttpResponseMessage Partial(string body, long from, long to, long total)
    {
        var response = MockUpdateHttp.Text(body, HttpStatusCode.PartialContent);
        response.Content.Headers.ContentRange = new ContentRangeHeaderValue(from, to, total);
        return response;
    }

    private sealed class UnseekableStream(string payload, Action? onDispose = null) : Stream
    {
        private readonly MemoryStream _inner = new(Encoding.UTF8.GetBytes(payload));
        private bool _disposed;
        public override bool CanRead => true;
        public override bool CanSeek => false;
        public override bool CanWrite => false;
        public override long Length => throw new NotSupportedException();
        public override long Position { get => throw new NotSupportedException(); set => throw new NotSupportedException(); }
        public override void Flush() { }
        public override int Read(byte[] buffer, int offset, int count) => _inner.Read(buffer, offset, count);
        public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
        public override void SetLength(long value) => throw new NotSupportedException();
        public override void Write(byte[] buffer, int offset, int count) => throw new NotSupportedException();
        public override ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken cancellationToken = default)
            => _inner.ReadAsync(buffer, cancellationToken);

        protected override void Dispose(bool disposing)
        {
            if (disposing && !_disposed)
            {
                _disposed = true;
                _inner.Dispose();
                onDispose?.Invoke();
            }
            base.Dispose(disposing);
        }
    }
}
