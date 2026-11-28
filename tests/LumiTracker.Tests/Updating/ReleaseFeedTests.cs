using System.Globalization;
using System.Net;
using LumiTracker.Core.Updating;
using Newtonsoft.Json;
using Xunit;

namespace LumiTracker.Tests.Updating;

public sealed class ReleaseFeedTests
{
    [Fact]
    public void TemporalReleaseCachePreservesParsedVersionAndPatchLog()
    {
        var original = new ReleaseMeta
        {
            tag = "v1.3.15-Beta1",
            version = LumiTracker.Config.AppVersion.Parse("1.3.15-Beta1-Patch2"),
            patch_log = "hotfix notes"
        };
        var restored = JsonConvert.DeserializeObject<ReleaseMeta>(JsonConvert.SerializeObject(original));
        Assert.NotNull(restored);
        Assert.Equal(original.version, restored.version);
        Assert.Equal(original.patch_log, restored.patch_log);
    }

    [Theory]
    [InlineData(false, "v1.3.16-Beta1", "1.3.15")]
    [InlineData(true, "v1.3.16-Beta1", "1.3.16-Beta1")]
    [InlineData(true, "v1.3.15-Beta1", "1.3.15")]
    public async Task SelectsStableOrNewerSubscribedBeta(bool subscribe, string beta, string expected)
    {
        var requests = new List<string>();
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            string path = request.RequestUri!.AbsolutePath;
            requests.Add(path);
            return Task.FromResult(MockUpdateHttp.Text(JsonConvert.SerializeObject(new
            {
                id = 123,
                tag_name = path == "/stable" ? "v1.3.15" : beta,
                body = "release notes",
                assets = Array.Empty<object>()
            })));
        }));
        var release = await new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds).DiscoverAsync(subscribe, "fallback");
        Assert.Equal(expected, release.version.InfoName);
        Assert.Equal("123", release.id);
        Assert.Equal("release notes", release.body);
        Assert.Equal(subscribe ? 2 : 1, requests.Count);
    }

    [Theory]
    [InlineData("patch notes", false, "patch notes")]
    [InlineData("  ", false, "fallback")]
    [InlineData("failed", true, "fallback")]
    public async Task UsesHighestPatchAndFallbackLog(string log, bool fail, string expected)
    {
        var urls = new List<string>();
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            string path = request.RequestUri!.AbsolutePath;
            urls.Add(path);
            return Task.FromResult(path == "/stable" ? MockUpdateHttp.Text(JsonConvert.SerializeObject(new
            {
                tag_name = "v1.3.15-Beta1",
                assets = new[] { "Patch1.md", "pAtCh2.MD", "Patch0.md", "Patchbad.md", "Patch9.txt", "Patch-1.md" }
                    .Select(name => new { name, browser_download_url = "https://feed.test/" + name, size = 3 })
            })) : MockUpdateHttp.Text(log, fail ? HttpStatusCode.InternalServerError : HttpStatusCode.OK));
        }));
        var release = await new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds).DiscoverAsync(false, "fallback");
        Assert.Equal("1.3.15-Beta1-Patch2", release.version.FullName);
        Assert.Equal(expected, release.patch_log);
        Assert.Equal(new[] { "/stable", "/pAtCh2.MD" }, urls);
        Assert.Equal(3, release.assets[0].size);
    }

    [Fact]
    public async Task PatchFetchCancellationPropagates()
    {
        using var cancellation = new CancellationTokenSource();
        using var client = new HttpClient(new MockUpdateHttp((request, token) =>
        {
            if (request.RequestUri!.AbsolutePath == "/stable")
            {
                return Task.FromResult(MockUpdateHttp.Text("{\"tag_name\":\"1.3.15\",\"assets\":[{\"name\":\"Patch1.md\",\"browser_download_url\":\"https://feed.test/patch\"}]}"));
            }
            cancellation.Cancel();
            return Task.FromCanceled<HttpResponseMessage>(token);
        }));
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds)
            .DiscoverAsync(false, "fallback", cancellation.Token));
    }

    [Theory]
    [InlineData("ASSETS", "python", 1)]
    [InlineData("old", "python", 2)]
    [InlineData("old", "old", 3)]
    public void PlansPatchAlwaysAndOnlyChangedOptionalPackages(string assets, string python, int count)
    {
        using var workspace = new UpdateWorkspace();
        using var client = new HttpClient(new MockUpdateHttp((_, _) => throw new InvalidOperationException("No HTTP expected.")));
        var meta = new ReleaseMeta
        {
            assets = new[] { "Patch", "Assets", "Python" }.Select(type => new AttachMeta
            {
                name = "Package-" + type + "-" + type.ToLowerInvariant() + "-123-" + MockUpdateHttp.Md5("zip") + ".txt"
            }).Append(new AttachMeta { name = "Package-Patch-patch.zip" }).ToArray()
        };
        var installed = new Dictionary<string, string> { ["Patch"] = "patch", ["Assets"] = assets, ["Python"] = python };
        var provider = new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds);
        var planned = provider.PlanPackages(meta, installed, workspace.Paths.CacheDir);
        Assert.Equal(count, planned.Count);
        Assert.Contains(planned, item => item.Package == EPackageType.Patch);
        Assert.All(planned, item =>
        {
            Assert.True(item.NeedUpdate);
            Assert.Equal(123, item.Size);
            Assert.Equal(MockUpdateHttp.Md5("zip"), item.Checksum);
            Assert.Equal(Path.Combine(workspace.Paths.CacheDir, item.ZipName), item.ZipPath);
            Assert.EndsWith(".txt", item.name);
        });
        Assert.Equal(count, provider.PlanPackages(meta, installed, workspace.Paths.CacheDir).Count);
    }

    [Theory]
    [InlineData("Package-Patch-id-123.txt")]
    [InlineData("Package-Unknown-id-123-00000000000000000000000000000000.txt")]
    [InlineData("Package-NumPackages-id-123-00000000000000000000000000000000.txt")]
    [InlineData("Package-0-id-123-00000000000000000000000000000000.txt")]
    [InlineData("Package-Patch-id-1,000-00000000000000000000000000000000.txt")]
    [InlineData("Package-Patch-id-9999999999999999999999-00000000000000000000000000000000.txt")]
    [InlineData("Package-Patch-../escape-123-00000000000000000000000000000000.txt")]
    [InlineData("Package-Patch-id-123-bad.txt")]
    [InlineData("Package-Patch-id-123-00000000000000000000000000000000.zip")]
    public void RejectsMalformedOrMissingPatchMetadata(string name)
    {
        using var client = new HttpClient();
        var previous = CultureInfo.CurrentCulture;
        try
        {
            CultureInfo.CurrentCulture = CultureInfo.GetCultureInfo("de-DE");
            Assert.Throws<InvalidDataException>(() => new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds)
                .PlanPackages(new ReleaseMeta { assets = [new AttachMeta { name = name }] }, new Dictionary<string, string>(), "cache"));
        }
        finally
        {
            CultureInfo.CurrentCulture = previous;
        }
    }
}
