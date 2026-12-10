using System.Diagnostics;
using System.Net;
using System.Runtime.InteropServices;
using LumiTracker.Config;
using LumiTracker.Core.Updating;
using Microsoft.Win32.SafeHandles;
using Newtonsoft.Json;
using Xunit;

namespace LumiTracker.Tests.Updating;

public sealed class UpdaterClosureTests
{
    [Theory]
    [InlineData(false, false)]
    [InlineData(true, false)]
    [InlineData(false, true)]
    [InlineData(true, true)]
    public async Task OptionalOmissionRemovesDirectoriesAndIdsAcrossChainedUpgrades(bool assets, bool python)
    {
        using var fixture = new ClosureFixture();
        var release = fixture.Release("1.3.15", assets: assets ? "assets" : null, python: python ? "python" : null);
        var plan = fixture.Feed.PlanInstall(release, fixture.Workspace.Ids, fixture.Workspace.Paths.CacheDir);
        Assert.Single(plan.PackagesToDownload);
        Assert.Equal(assets, plan.DeclaredPackages.Contains(EPackageType.Assets));
        Assert.Equal(python, plan.ReusedPackages.Contains(EPackageType.Python));
        var result = await fixture.Coordinator.InstallAsync(AppVersion.Parse("1.3.14"), release, fixture.Workspace.Ids);
        AssertOptionalLayout(fixture, result, assets, python);
        var chained = fixture.Release("1.3.16", "next2", assets ? "assets" : null, python ? "python" : null);
        result = await fixture.Coordinator.InstallAsync(AppVersion.Parse("1.3.14"), chained, fixture.Workspace.Ids);
        AssertOptionalLayout(fixture, result, assets, python);
        Assert.Equal(2, fixture.ZipRequests.Count);
    }

    [Theory]
    [InlineData(EPackageType.Assets, false)]
    [InlineData(EPackageType.Assets, true)]
    [InlineData(EPackageType.Python, false)]
    [InlineData(EPackageType.Python, true)]
    public async Task AdvancingUpgradeDownloadsMissingOrEmptyMatchingReusableResources(EPackageType type, bool empty)
    {
        using var fixture = new ClosureFixture();
        string resource = Path.Combine(fixture.Workspace.Paths.AppDir, type == EPackageType.Assets ? "assets/images" : "python");
        Directory.Delete(resource, recursive: true);
        if (empty)
        {
            Directory.CreateDirectory(resource);
        }
        Assert.False(ReleaseInstaller.HasReusableResource(fixture.Workspace.Paths.AppDir, type));
        var result = await fixture.Coordinator.InstallAsync(AppVersion.Parse("1.3.14"), fixture.Release("1.3.15"), fixture.Workspace.Ids);
        string target = Path.Combine(fixture.Workspace.Root, "LumiTrackerApp-" + result.ActivatedDirectoryToken);
        Assert.True(ReleaseInstaller.HasReusableResource(target, type));
        Assert.Equal(2, fixture.ZipRequests.Count);
        Assert.Contains(fixture.ZipRequests, path => path.Contains("Package-" + type + "-", StringComparison.Ordinal));
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task MissingLiveDirectoryDownloadsDeclaredPackagesWithoutStaleSnapshotReuse(bool omitOptional)
    {
        using var fixture = new ClosureFixture();
        File.WriteAllText(fixture.Workspace.Paths.IniFilePath, "[Application]\nVersion = 1.3.15\nAssets = assets\nPython = python\n");
        var result = await fixture.Coordinator.InstallAsync(AppVersion.Parse("1.3.14"),
            fixture.Release("1.3.16", assets: omitOptional ? null : "assets", python: omitOptional ? null : "python"), fixture.Workspace.Ids);
        Assert.Equal(omitOptional ? 1 : 3, fixture.ZipRequests.Count);
        AssertOptionalLayout(fixture, result, !omitOptional, !omitOptional);
    }

    [Theory]
    [InlineData(EPackageType.Assets)]
    [InlineData(EPackageType.Python)]
    public async Task OmissionPreventsFalseSameBaseHotfixIdempotence(EPackageType omitted)
    {
        using var fixture = new ClosureFixture("1.3.15");
        File.WriteAllText(fixture.Workspace.Paths.IniFilePath, File.ReadAllText(fixture.Workspace.Paths.IniFilePath).Replace("old-patch", "same", StringComparison.Ordinal));
        var release = fixture.Release("1.3.15-Patch1", "same", omitted == EPackageType.Assets ? null : "assets",
            omitted == EPackageType.Python ? null : "python");
        var result = await fixture.Coordinator.InstallAsync(AppVersion.Parse("1.3.15"), release, fixture.Workspace.Ids);
        Assert.False(result.AlreadyInstalledByAnotherProcess);
        Assert.Equal("1.3.15-Patch1", result.ActivatedDirectoryToken);
        AssertOptionalLayout(fixture, result, omitted != EPackageType.Assets, omitted != EPackageType.Python);
        Assert.True((await fixture.Coordinator.InstallAsync(AppVersion.Parse("1.3.15"), release, fixture.Workspace.Ids))
            .AlreadyInstalledByAnotherProcess);
        Assert.Single(fixture.ZipRequests);
    }

    [Fact]
    public void PlanRejectsDuplicateDeclarationsEvenWhenOptionalWouldBeReused()
    {
        using var fixture = new ClosureFixture();
        var release = fixture.Release("1.3.15");
        release.assets = release.assets.Append(release.assets[1]).ToArray();
        Assert.Throws<InvalidDataException>(() => fixture.Feed.PlanInstall(release, fixture.Workspace.Ids, fixture.Workspace.Paths.CacheDir));
    }

    [Fact]
    public async Task EmptyStagingIsRejectedBeforeActivation()
    {
        using var workspace = new UpdateWorkspace();
        var package = workspace.Package(entries: []);
        var installer = new ReleaseInstaller(workspace.Paths);
        await Assert.ThrowsAsync<InvalidDataException>(() => installer.StageAsync(AppVersion.Parse("1.3.14"),
            AppVersion.Parse("1.3.15"), [package], reusedPackages: new HashSet<EPackageType>()));
        string empty = Path.Combine(workspace.Root, ".staging-empty");
        Directory.CreateDirectory(empty);
        Assert.Throws<InvalidDataException>(() => installer.Activate(empty, AppVersion.Parse("1.3.14"),
            AppVersion.Parse("1.3.15"), workspace.Ids));
        Assert.Empty(Directory.GetDirectories(workspace.Root, ".staging-*"));
        Assert.Contains("Version = 1.3.14", File.ReadAllText(workspace.Paths.IniFilePath));
    }

    [Theory]
    [InlineData("nested/content.bin")]
    [InlineData("FutureTracker.exe")]
    public async Task NonEmptyLayoutsWithNestedDataAndEmptyPythonAreAccepted(string entry)
    {
        using var workspace = new UpdateWorkspace();
        var installer = new ReleaseInstaller(workspace.Paths);
        var current = AppVersion.Parse("1.3.14");
        var target = AppVersion.Parse("1.3.15");
        string staging = await installer.StageAsync(current, target,
            [workspace.Package(entries: new() { [entry] = "future" }), workspace.Package(EPackageType.Python, [])],
            reusedPackages: new HashSet<EPackageType>());
        var result = installer.Activate(staging, current, target, workspace.Ids);
        Assert.Equal("future", File.ReadAllText(Path.Combine(workspace.Root, "LumiTrackerApp-" + result.ActivatedDirectoryToken, entry)));
    }

    [Fact]
    public async Task StagingExtractsPinnedStreamAndLeavesItOpenInsteadOfReopeningItsFilename()
    {
        using var workspace = new UpdateWorkspace();
        var package = workspace.Package(entries: new() { ["verified.bin"] = "verified" });
        using var pinned = new MemoryStream(File.ReadAllBytes(package.ZipPath));
        File.WriteAllText(package.ZipPath, "substituted invalid archive");
        string staging = await new ReleaseInstaller(workspace.Paths).StageAsync(AppVersion.Parse("1.3.14"), AppVersion.Parse("1.3.15"),
            [package], reusedPackages: new HashSet<EPackageType>(), pinnedPackageStreams: new Dictionary<EPackageType, Stream>
            {
                [EPackageType.Patch] = pinned
            });
        Assert.Equal("verified", File.ReadAllText(Path.Combine(staging, "verified.bin")));
        Assert.True(pinned.CanRead);
    }

    [Fact]
    public async Task ConcurrentPreparationAndDeleteSharingIniReaderAllowBeforeIniSwapCommit()
    {
        using var fixture = new ClosureFixture();
        FileStream? reader = null;
        var installer = new ReleaseInstaller(fixture.Workspace.Paths, beforeStep: step =>
        {
            if (step == "BeforeIniSwap")
            {
                var handle = OpenDeleteAccess(fixture.Workspace.Paths.IniFilePath, 0x80010000, 7, IntPtr.Zero, 3, 0x80, IntPtr.Zero);
                Assert.False(handle.IsInvalid);
                reader = new FileStream(handle, FileAccess.Read);
                var prepared = fixture.Coordinator.PreparePackagesAsync(AppVersion.Parse("1.3.14"),
                    fixture.Release("1.3.14"), fixture.Cache).GetAwaiter().GetResult();
                Assert.NotNull(prepared.AlreadyInstalled);
                reader.Dispose();
                reader = new FileStream(fixture.Workspace.Paths.IniFilePath, FileMode.Open, FileAccess.Read,
                    FileShare.ReadWrite | FileShare.Delete);
            }
        });
        try
        {
            string staging = await installer.StageAsync(AppVersion.Parse("1.3.14"), AppVersion.Parse("1.3.15"),
                [fixture.Patch], reusedPackages: new HashSet<EPackageType>());
            var result = installer.Activate(staging, AppVersion.Parse("1.3.14"), AppVersion.Parse("1.3.15"), fixture.Workspace.Ids);
            Assert.Equal("1.3.15", result.ActivatedDirectoryToken);
            using var oldReader = new StreamReader(reader!, leaveOpen: true);
            Assert.Contains("Version = 1.3.14", oldReader.ReadToEnd());
            Assert.Contains("Version = 1.3.15", File.ReadAllText(fixture.Workspace.Paths.IniFilePath));
        }
        finally
        {
            reader?.Dispose();
        }
    }

    [Fact]
    public async Task DiscoveryIsFreshRetriesWithBackoffAndPropagatesExhaustion()
    {
        using var workspace = new UpdateWorkspace();
        int attempts = 0;
        using var client = new HttpClient(new MockUpdateHttp((_, _) =>
        {
            attempts++;
            if (attempts == 1 || attempts >= 4)
            {
                throw new HttpRequestException("temporary");
            }
            return Task.FromResult(MockUpdateHttp.Text(JsonConvert.SerializeObject(new
            {
                tag_name = attempts == 2 ? "1.3.15" : "1.3.16",
                assets = Array.Empty<object>()
            })));
        }));
        var coordinator = new UpdateCoordinator(new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds),
            new HttpMirrorSelector(client, MockUpdateHttp.Feeds), new PackageDownloader(client), new ReleaseInstaller(workspace.Paths), workspace.Paths);
        var elapsed = Stopwatch.StartNew();
        Assert.Equal("1.3.15", (await coordinator.DiscoverWithRetryAsync(false, "fallback")).version.InfoName);
        Assert.True(elapsed.ElapsedMilliseconds >= 450);
        Assert.Equal("1.3.16", (await coordinator.DiscoverWithRetryAsync(false, "fallback")).version.InfoName);
        await Assert.ThrowsAsync<HttpRequestException>(() => coordinator.DiscoverWithRetryAsync(false, "fallback", attempts: 2));
        Assert.Equal(5, attempts);
    }

    [Fact]
    public async Task DiscoveryBackoffIsCancellableBeforeNextAttempt()
    {
        using var workspace = new UpdateWorkspace();
        using var cancel = new CancellationTokenSource();
        int attempts = 0;
        using var client = new HttpClient(new MockUpdateHttp((_, _) =>
        {
            attempts++;
            cancel.CancelAfter(20);
            throw new HttpRequestException("temporary");
        }));
        var coordinator = new UpdateCoordinator(new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds),
            new HttpMirrorSelector(client, MockUpdateHttp.Feeds), new PackageDownloader(client), new ReleaseInstaller(workspace.Paths), workspace.Paths);
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => coordinator.DiscoverWithRetryAsync(false, "fallback", cancel.Token));
        Assert.Equal(1, attempts);
    }

    private static void AssertOptionalLayout(ClosureFixture fixture, UpdateInstallResult result, bool assets, bool python)
    {
        string target = Path.Combine(fixture.Workspace.Root, "LumiTrackerApp-" + result.ActivatedDirectoryToken);
        Assert.Equal(assets, Directory.Exists(Path.Combine(target, "assets", "images")));
        Assert.Equal(python, Directory.Exists(Path.Combine(target, "python")));
        string ini = File.ReadAllText(fixture.Workspace.Paths.IniFilePath);
        Assert.Contains("Assets = " + (assets ? "assets" : "") + Environment.NewLine, ini);
        Assert.Contains("Python = " + (python ? "python" : "") + Environment.NewLine, ini);
    }

    [DllImport("kernel32.dll", EntryPoint = "CreateFileW", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern SafeFileHandle OpenDeleteAccess(string path, uint access, uint share, IntPtr security,
        uint creation, uint attributes, IntPtr template);
}

internal sealed class ClosureFixture : IDisposable
{
    public UpdateWorkspace Workspace { get; }
    public HttpClient Client { get; }
    public GiteeGitHubLegacyFeedProvider Feed { get; }
    public UpdateCoordinator Coordinator { get; }
    public AttachMeta Patch { get; }
    public List<string> ZipRequests { get; } = [];
    public string Cache => Path.Combine(Workspace.Paths.UserDataRoot, "update-cache");
    private readonly Dictionary<EPackageType, AttachMeta> _packages;

    public ClosureFixture(string version = "1.3.14")
    {
        Workspace = new UpdateWorkspace(version);
        Patch = Workspace.Package();
        _packages = new()
        {
            [EPackageType.Patch] = Patch,
            [EPackageType.Assets] = Workspace.Package(EPackageType.Assets, new() { ["images/card.png"] = "fresh-image" }),
            [EPackageType.Python] = Workspace.Package(EPackageType.Python, new() { ["python.exe"] = "fresh-python" })
        };
        Client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            string path = request.RequestUri!.AbsolutePath;
            if (path == "/proxies")
            {
                return Task.FromResult(MockUpdateHttp.Text(""));
            }
            if (path.EndsWith("DownloadTest", StringComparison.Ordinal))
            {
                return Task.FromResult(MockUpdateHttp.Text("verified"));
            }
            ZipRequests.Add(path);
            var type = _packages.Keys.Single(type => path.Contains("Package-" + type + "-", StringComparison.Ordinal));
            return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new ByteArrayContent(File.ReadAllBytes(_packages[type].ZipPath))
            });
        }));
        Feed = new GiteeGitHubLegacyFeedProvider(Client, MockUpdateHttp.Feeds);
        Coordinator = new UpdateCoordinator(Feed, new HttpMirrorSelector(Client, MockUpdateHttp.Feeds),
            new PackageDownloader(Client), new ReleaseInstaller(Workspace.Paths), Workspace.Paths);
    }

    public ReleaseMeta Release(string version, string patch = "next", string? assets = "assets", string? python = "python")
    {
        var ids = new Dictionary<EPackageType, string?> { [EPackageType.Patch] = patch, [EPackageType.Assets] = assets, [EPackageType.Python] = python };
        return new ReleaseMeta
        {
            version = AppVersion.Parse(version),
            assets = ids.Where(entry => entry.Value != null).Select(entry => new AttachMeta
            {
                name = FormattableString.Invariant($"Package-{entry.Key}-{entry.Value}-{_packages[entry.Key].Size}-{_packages[entry.Key].Checksum}.txt")
            }).ToArray()
        };
    }

    public void Dispose()
    {
        Client.Dispose();
        Workspace.Dispose();
    }
}
