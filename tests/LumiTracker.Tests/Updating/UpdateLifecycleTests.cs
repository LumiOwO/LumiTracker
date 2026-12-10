using System.Net;
using LumiTracker.Config;
using LumiTracker.Core.Updating;
using Newtonsoft.Json;
using Xunit;

namespace LumiTracker.Tests.Updating;

public sealed class UpdateLifecycleTests
{
    [Theory]
    [InlineData("1.3.15", "1.3.15-Patch1", "1.3.15-Patch1")]
    [InlineData("1.3.15-Patch1", "1.3.15-Patch2", "1.3.15-Patch2")]
    [InlineData("1.3.15-Beta1", "1.3.15-Beta1-Patch1", "1.3.15-Beta1-Patch1")]
    [InlineData("1.3.15-Beta1-Patch1", "1.3.15-Beta1-Patch2", "1.3.15-Beta1-Patch2")]
    [InlineData("1.3.14", "1.3.15-Patch1", "1.3.15")]
    [InlineData("1.3.14", "1.3.15-Beta1-Patch1", "1.3.15-Beta1")]
    public async Task HotfixPreservesCommittedPredecessorAndIsIdempotent(string committed, string requested, string expected)
    {
        using var workspace = new UpdateWorkspace();
        string predecessor = workspace.AddInstallation(committed);
        string ini = "[Application]\nVersion = " + committed + "\nPatch = previous\nAssets = assets\nPython = python\n";
        File.WriteAllText(workspace.Paths.IniFilePath, ini);
        static IEnumerable<KeyValuePair<string, string>> SnapshotInstallFiles(string path, bool excludeCache) =>
            UpdateWorkspace.Snapshot(path)
                .Where(entry => !excludeCache || !entry.Key.StartsWith("cache" + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                .OrderBy(entry => entry.Key);

        var before = SnapshotInstallFiles(predecessor, excludeCache: false).ToArray();
        var runningBefore = SnapshotInstallFiles(workspace.Paths.AppDir, excludeCache: true).ToArray();
        var patch = workspace.Package();
        byte[] zip = File.ReadAllBytes(patch.ZipPath);
        int downloads = 0;
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            string path = request.RequestUri!.AbsolutePath;
            if (path == "/proxies") return Task.FromResult(MockUpdateHttp.Text(""));
            if (path.EndsWith("DownloadTest", StringComparison.Ordinal)) return Task.FromResult(MockUpdateHttp.Text("verified"));
            downloads++;
            return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK) { Content = new ByteArrayContent(zip) });
        }));
        var release = new ReleaseMeta
        {
            version = AppVersion.Parse(requested),
            assets =
            [
                new AttachMeta { name = FormattableString.Invariant($"Package-Patch-hotfix-{zip.Length}-{patch.Checksum}.txt") },
                new AttachMeta { name = "Package-Assets-assets-1-00000000000000000000000000000000.txt" },
                new AttachMeta { name = "Package-Python-python-1-00000000000000000000000000000000.txt" },
            ]
        };
        var installer = new ReleaseInstaller(workspace.Paths);
        var coordinator = new UpdateCoordinator(new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds),
            new HttpMirrorSelector(client, MockUpdateHttp.Feeds), new PackageDownloader(client), installer, workspace.Paths);
        var result = await coordinator.InstallAsync(AppVersion.Parse("1.3.14"), release, workspace.Ids);
        Assert.Equal(expected, result.ActivatedDirectoryToken);
        Assert.Equal(ini, File.ReadAllText(workspace.Paths.IniFilePath + ".bak"));
        bool predecessorIsRunning = string.Equals(Path.GetFullPath(predecessor), Path.GetFullPath(workspace.Paths.AppDir),
            StringComparison.OrdinalIgnoreCase);
        Assert.Equal(before, SnapshotInstallFiles(predecessor, excludeCache: predecessorIsRunning));
        Assert.Equal(runningBefore, SnapshotInstallFiles(workspace.Paths.AppDir, excludeCache: true));
        var second = await coordinator.InstallAsync(AppVersion.Parse("1.3.14"), release, workspace.Ids);
        Assert.True(second.AlreadyInstalledByAnotherProcess);
        Assert.Equal(expected, second.ActivatedDirectoryToken);
        Assert.Equal(1, downloads);
        Assert.Equal(ini, File.ReadAllText(workspace.Paths.IniFilePath + ".bak"));
        Assert.Equal(Path.Combine(workspace.Root, "LumiTrackerApp-" + expected, "LumiTrackerOB.exe"),
            UpdateRestartPlan.Build(EAppFlavor.OB, workspace.Root, expected).Executable);
        installer.CleanupObsoleteVersions();
        Assert.True(Directory.Exists(predecessor));
        Assert.True(Directory.Exists(workspace.Paths.AppDir));
    }

    [Theory]
    [InlineData("no-exe")]
    [InlineData("empty-python")]
    public async Task NonEmptyCommittedInstallationWithoutLegacyLayoutIsAlreadyInstalled(string defect)
    {
        using var workspace = new UpdateWorkspace();
        string live = workspace.AddInstallation("1.3.15-Patch1");
        if (defect == "no-exe")
        {
            foreach (string exe in Directory.EnumerateFiles(live, "*.exe"))
            {
                File.Delete(exe);
            }
        }
        else if (defect == "empty-python")
        {
            File.Delete(Path.Combine(live, "python", "python.exe"));
        }
        File.WriteAllText(workspace.Paths.IniFilePath, "[Application]\nVersion = 1.3.15-Patch1\n");
        using var client = new HttpClient(new MockUpdateHttp((_, _) => throw new InvalidOperationException("Unexpected HTTP.")));
        var coordinator = new UpdateCoordinator(new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds),
            new HttpMirrorSelector(client, MockUpdateHttp.Feeds), new PackageDownloader(client),
            new ReleaseInstaller(workspace.Paths), workspace.Paths);
        var result = await coordinator.InstallAsync(AppVersion.Parse("1.3.14"),
            new ReleaseMeta { version = AppVersion.Parse("1.3.15-Patch1"), assets = [] }, workspace.Ids);
        Assert.True(result.AlreadyInstalledByAnotherProcess);
    }

    [Theory]
    [InlineData("no-ob")]
    [InlineData("renamed-exe")]
    [InlineData("no-python")]
    public async Task ForwardCompatibleCommittedLayoutsWithoutLegacyFilesAreAccepted(string variant)
    {
        using var workspace = new UpdateWorkspace("1.3.14");
        string live = workspace.AddInstallation("1.4.0");
        if (variant == "no-ob")
        {
            File.Delete(Path.Combine(live, "LumiTrackerOB.exe"));
        }
        else if (variant == "renamed-exe")
        {
            File.Delete(Path.Combine(live, "LumiTrackerApp.exe"));
            File.Delete(Path.Combine(live, "LumiTrackerOB.exe"));
            UpdateWorkspace.Write(Path.Combine(live, "FutureTracker.exe"), "future");
        }
        else if (variant == "no-python")
        {
            Directory.Delete(Path.Combine(live, "python"), recursive: true);
        }
        File.WriteAllText(workspace.Paths.IniFilePath, "[Application]\nVersion = 1.4.0\nPatch = p14\nAssets = assets\nPython = python\n");
        using var client = new HttpClient(new MockUpdateHttp((_, _) => throw new InvalidOperationException("Unexpected HTTP.")));
        var coordinator = new UpdateCoordinator(new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds),
            new HttpMirrorSelector(client, MockUpdateHttp.Feeds), new PackageDownloader(client),
            new ReleaseInstaller(workspace.Paths), workspace.Paths);
        var result = await coordinator.InstallAsync(AppVersion.Parse("1.3.14"),
            new ReleaseMeta { version = AppVersion.Parse("1.4.0"), assets = [] }, workspace.Ids);
        Assert.True(result.AlreadyInstalledByAnotherProcess);
        Assert.Equal("1.4.0", result.ActivatedDirectoryToken);
    }

    [Fact]
    public async Task StaleRunningAppReusesResourcesFromTheInstallationWhoseIdsWerePlanned()
    {
        using var workspace = new UpdateWorkspace("1.3.14");
        string live = Path.Combine(workspace.Root, "LumiTrackerApp-1.3.15");
        workspace.AddInstallation("1.3.15");
        UpdateWorkspace.Write(Path.Combine(live, "assets", "images", "card.png"), "new-image");
        UpdateWorkspace.Write(Path.Combine(live, "python", "python.exe"), "new-python");
        File.WriteAllText(workspace.Paths.IniFilePath,
            "[Application]\nVersion = 1.3.15\nPatch = p15\nAssets = newassets\nPython = newpython\n");
        var patch = workspace.Package();
        byte[] zip = File.ReadAllBytes(patch.ZipPath);
        var downloads = new List<string>();
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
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
            downloads.Add(path);
            return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK) { Content = new ByteArrayContent(zip) });
        }));
        var release = new ReleaseMeta
        {
            version = AppVersion.Parse("1.3.16"),
            assets =
            [
                new AttachMeta { name = FormattableString.Invariant($"Package-Patch-p16-{zip.Length}-{patch.Checksum}.txt") },
                new AttachMeta { name = "Package-Assets-newassets-1-00000000000000000000000000000000.txt" },
                new AttachMeta { name = "Package-Python-newpython-1-00000000000000000000000000000000.txt" },
            ]
        };
        var coordinator = new UpdateCoordinator(new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds),
            new HttpMirrorSelector(client, MockUpdateHttp.Feeds), new PackageDownloader(client),
            new ReleaseInstaller(workspace.Paths), workspace.Paths);
        var result = await coordinator.InstallAsync(AppVersion.Parse("1.3.14"), release, workspace.Ids);
        string activated = Path.Combine(workspace.Root, "LumiTrackerApp-" + result.ActivatedDirectoryToken);
        Assert.EndsWith("Package-Patch-p16.zip", Assert.Single(downloads));
        Assert.Equal("new-image", File.ReadAllText(Path.Combine(activated, "assets", "images", "card.png")));
        Assert.Equal("new-python", File.ReadAllText(Path.Combine(activated, "python", "python.exe")));
        Assert.Equal("old-image", File.ReadAllText(Path.Combine(workspace.Paths.AppDir, "assets", "images", "card.png")));
        Assert.Contains("Assets = newassets", File.ReadAllText(workspace.Paths.IniFilePath));
    }

    [Fact]
    public void CleanupRemovesAllInactiveVersionsIniBackupAndSharedCache()
    {
        using var workspace = new UpdateWorkspace("1.3.15-Patch1");
        string previous = Path.Combine(workspace.Root, "LumiTrackerApp-1.3.15");
        string obsolete = Path.Combine(workspace.Root, "LumiTrackerApp-1.3.13");
        UpdateWorkspace.Write(Path.Combine(previous, "keep"), "previous");
        UpdateWorkspace.Write(Path.Combine(obsolete, "remove"), "obsolete");
        Directory.SetLastWriteTimeUtc(previous, new DateTime(2020, 1, 1));
        Directory.SetLastWriteTimeUtc(obsolete, new DateTime(2021, 1, 1));
        File.WriteAllText(workspace.Paths.IniFilePath + ".bak", "[Application]\nVersion = 1.3.15\n");
        UpdateWorkspace.Write(Path.Combine(workspace.Paths.CacheDir, "cached.zip"), "cache");
        string sharedCache = UpdateCoordinator.GetCacheDir(workspace.Paths);
        string stalePart = Path.Combine(sharedCache, "Package-Patch-old.zip.part");
        UpdateWorkspace.Write(stalePart, "partial");
        string staging = Path.Combine(workspace.Root, ".staging-leftover");
        UpdateWorkspace.Write(Path.Combine(staging, "partial"), "staging");
        var installer = new ReleaseInstaller(workspace.Paths);
        var before = UpdateWorkspace.Snapshot(workspace.Root);
        using (var held = UpdateInstallLock.TryAcquire(workspace.Root))
        {
            Assert.NotNull(held);
            installer.CleanupObsoleteVersions();
            // The held lock is intentionally excluded from the file snapshot.
            Assert.Equal(before.OrderBy(pair => pair.Key), SnapshotWithoutLock(workspace.Root).OrderBy(pair => pair.Key));
            Assert.True(File.Exists(stalePart));
        }
        using (var heldCache = UpdateInstallLock.TryAcquire(sharedCache))
        {
            Assert.NotNull(heldCache);
            installer.CleanupObsoleteVersions();
            Assert.True(File.Exists(stalePart));
        }
        installer.CleanupObsoleteVersions();
        Assert.True(Directory.Exists(workspace.Paths.AppDir));
        Assert.True(File.Exists(Path.Combine(workspace.Paths.AppDir, "LumiTrackerApp.exe")));
        Assert.False(Directory.Exists(previous));
        Assert.False(Directory.Exists(obsolete));
        Assert.False(Directory.Exists(staging));
        Assert.False(Directory.Exists(workspace.Paths.CacheDir));
        Assert.False(File.Exists(workspace.Paths.IniFilePath + ".bak"));
        Assert.False(File.Exists(stalePart));
        installer.CleanupObsoleteVersions();
        Assert.True(Directory.Exists(workspace.Paths.AppDir));
    }

    [Theory]
    [InlineData(null)]
    [InlineData("[Application]\nVersion = missing\n")]
    [InlineData("[Application]\nVersion = ../../outside\n")]
    [InlineData("[Application]\nVersion = 1.3.15\n")]
    [InlineData("[OtherSection]\nVersion = 1.3.13\n")]
    public void CleanupRemovesAllOlderVersionsRegardlessOfIniBackup(string? backup)
    {
        using var workspace = new UpdateWorkspace("1.3.15");
        string previous = Path.Combine(workspace.Root, "LumiTrackerApp-1.3.14");
        string obsolete = Path.Combine(workspace.Root, "LumiTrackerApp-1.3.13");
        Directory.CreateDirectory(previous);
        Directory.CreateDirectory(obsolete);
        Directory.SetLastWriteTimeUtc(previous, new DateTime(2022, 1, 1));
        Directory.SetLastWriteTimeUtc(obsolete, new DateTime(2021, 1, 1));
        if (backup != null)
        {
            File.WriteAllText(workspace.Paths.IniFilePath + ".bak", backup);
        }
        new ReleaseInstaller(workspace.Paths).CleanupObsoleteVersions();
        Assert.True(Directory.Exists(workspace.Paths.AppDir));
        Assert.False(Directory.Exists(previous));
        Assert.False(Directory.Exists(obsolete));
        Assert.False(File.Exists(workspace.Paths.IniFilePath + ".bak"));
    }

    [Fact]
    public async Task CoordinatorHoldsLockThroughDownloadAndActivationThenDefersCleanup()
    {
        using var workspace = new UpdateWorkspace();
        var patch = workspace.Package();
        byte[] zip = File.ReadAllBytes(patch.ZipPath);
        var beganDownload = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var continueDownload = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        string oldVersion = Path.Combine(workspace.Root, "LumiTrackerApp-1.3.12");
        Directory.CreateDirectory(oldVersion);
        string leftover = Path.Combine(workspace.Root, ".staging-old");
        Directory.CreateDirectory(leftover);
        using var client = new HttpClient(new MockUpdateHttp(async (request, token) =>
        {
            if (request.RequestUri!.AbsolutePath == "/stable")
            {
                return MockUpdateHttp.Text(JsonConvert.SerializeObject(new
                {
                    tag_name = "v1.3.15",
                    assets = new[] { new { name = FormattableString.Invariant($"Package-Patch-newid-{zip.Length}-{patch.Checksum}.txt"), browser_download_url = "https://feed.test/unused", size = 0 } }
                }));
            }
            if (request.RequestUri.AbsolutePath == "/proxies")
            {
                return MockUpdateHttp.Text("");
            }
            if (request.RequestUri.AbsolutePath.EndsWith("DownloadTest", StringComparison.Ordinal))
            {
                return MockUpdateHttp.Text("verified");
            }
            beganDownload.TrySetResult();
            await continueDownload.Task.WaitAsync(token);
            return new HttpResponseMessage(HttpStatusCode.OK) { Content = new ByteArrayContent(zip) };
        }));
        var installer = new ReleaseInstaller(workspace.Paths, beforeStep: _ => Assert.Null(UpdateInstallLock.TryAcquire(workspace.Root)));
        var coordinator = new UpdateCoordinator(new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds),
            new HttpMirrorSelector(client, MockUpdateHttp.Feeds), new PackageDownloader(client), installer, workspace.Paths);
        var release = await coordinator.DiscoverAsync(false, "fallback");
        var states = new List<EUpdateState>();
        var current = AppVersion.Parse("1.3.14");
        var pending = coordinator.InstallAsync(current, release, workspace.Ids, stages: new InlineProgress<EUpdateState>(states.Add));
        string sharedCache = UpdateCoordinator.GetCacheDir(workspace.Paths);
        await beganDownload.Task.WaitAsync(TimeSpan.FromSeconds(5));
        Assert.Null(UpdateInstallLock.TryAcquire(sharedCache));
        Assert.Null(UpdateInstallLock.TryAcquire(workspace.Root));
        await Assert.ThrowsAsync<IOException>(() => coordinator.InstallAsync(current, release, workspace.Ids));
        installer.CleanupObsoleteVersions();
        Assert.True(Directory.Exists(oldVersion));
        continueDownload.TrySetResult();
        var result = await pending;
        Assert.Equal("1.3.15", result.ActivatedDirectoryToken);
        Assert.Equal(new[] { EUpdateState.ProcessMetadata, EUpdateState.Download, EUpdateState.UnzipAndCopy, EUpdateState.UpdateLauncher, EUpdateState.ReadyToRestart }, states);
        Assert.True(Directory.Exists(oldVersion));
        Assert.True(Directory.Exists(leftover));
        Assert.False(Directory.Exists(workspace.Paths.CacheDir));
        Assert.True(Directory.Exists(sharedCache));
        Assert.Empty(Directory.GetFiles(sharedCache, "*.zip"));
        Assert.True(Directory.Exists(workspace.Paths.AppDir));
        using var releasedCache = UpdateInstallLock.TryAcquire(sharedCache);
        Assert.NotNull(releasedCache);
        using var released = UpdateInstallLock.TryAcquire(workspace.Root);
        Assert.NotNull(released);
    }

    [Fact]
    public async Task CoordinatorCancellationReleasesLockPreservesPartAndDoesNotActivate()
    {
        using var workspace = new UpdateWorkspace();
        var stream = new BlockingReadStream();
        var content = new StreamContent(stream);
        content.Headers.ContentLength = 2;
        using var cancellation = new CancellationTokenSource();
        using var client = new HttpClient(new MockUpdateHttp((request, _) => Task.FromResult(
            request.RequestUri!.AbsolutePath == "/proxies" ? MockUpdateHttp.Text("")
            : request.RequestUri.AbsolutePath.EndsWith("DownloadTest", StringComparison.Ordinal) ? MockUpdateHttp.Text("verified")
            : new HttpResponseMessage(HttpStatusCode.OK) { Content = content })));
        var coordinator = new UpdateCoordinator(new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds),
            new HttpMirrorSelector(client, MockUpdateHttp.Feeds), new PackageDownloader(client), new ReleaseInstaller(workspace.Paths), workspace.Paths);
        byte[] ini = File.ReadAllBytes(workspace.Paths.IniFilePath);
        var release = new ReleaseMeta
        {
            version = AppVersion.Parse("1.3.15"),
            assets = [new AttachMeta { name = "Package-Patch-id-2-00000000000000000000000000000000.txt" }]
        };
        var task = coordinator.InstallAsync(AppVersion.Parse("1.3.14"), release, workspace.Ids, cancellationToken: cancellation.Token);
        await stream.Blocked.Task.WaitAsync(TimeSpan.FromSeconds(5));
        cancellation.Cancel();
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => task);
        Assert.Equal(ini, File.ReadAllBytes(workspace.Paths.IniFilePath));
        Assert.Empty(Directory.GetDirectories(workspace.Root, ".staging-*"));
        Assert.False(Directory.Exists(workspace.Paths.CacheDir));
        string sharedCache = UpdateCoordinator.GetCacheDir(workspace.Paths);
        Assert.Single(Directory.GetFiles(sharedCache, "*.part"));
        using var releasedCache = UpdateInstallLock.TryAcquire(sharedCache);
        Assert.NotNull(releasedCache);
        using var released = UpdateInstallLock.TryAcquire(workspace.Root);
        Assert.NotNull(released);
    }

    [Fact]
    public async Task CoordinatorCancelThenRetrySameVersionResumesViaRangeAndCleansOwnedZip()
    {
        using var workspace = new UpdateWorkspace();
        var patch = workspace.Package();
        byte[] zip = File.ReadAllBytes(patch.ZipPath);
        int split = Math.Min(16, zip.Length / 2);
        var blocked = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var ranges = new List<string?>();
        using var client = new HttpClient(new MockUpdateHttp((request, _) =>
        {
            string path = request.RequestUri!.AbsolutePath;
            if (path == "/proxies") return Task.FromResult(MockUpdateHttp.Text(""));
            if (path.EndsWith("DownloadTest", StringComparison.Ordinal)) return Task.FromResult(MockUpdateHttp.Text("verified"));
            ranges.Add(request.Headers.Range?.ToString());
            if (ranges.Count == 1)
            {
                var response = new HttpResponseMessage(HttpStatusCode.OK)
                {
                    Content = new StreamContent(new SplitBlockingStream(zip[..split], blocked))
                };
                response.Content.Headers.ContentLength = zip.Length;
                return Task.FromResult(response);
            }
            var partial = new HttpResponseMessage(HttpStatusCode.PartialContent)
            {
                Content = new ByteArrayContent(zip[split..])
            };
            partial.Content.Headers.ContentRange = new System.Net.Http.Headers.ContentRangeHeaderValue(split, zip.Length - 1, zip.Length);
            return Task.FromResult(partial);
        }));
        var coordinator = new UpdateCoordinator(new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds),
            new HttpMirrorSelector(client, MockUpdateHttp.Feeds), new PackageDownloader(client), new ReleaseInstaller(workspace.Paths), workspace.Paths);
        var release = new ReleaseMeta
        {
            version = AppVersion.Parse("1.3.15"),
            assets =
            [
                new AttachMeta { name = FormattableString.Invariant($"Package-Patch-resume-{zip.Length}-{patch.Checksum}.txt") },
                new AttachMeta { name = "Package-Assets-assets-1-00000000000000000000000000000000.txt" },
                new AttachMeta { name = "Package-Python-python-1-00000000000000000000000000000000.txt" },
            ]
        };

        using var cancel = new CancellationTokenSource();
        var first = coordinator.InstallAsync(AppVersion.Parse("1.3.14"), release, workspace.Ids, cancellationToken: cancel.Token);
        await blocked.Task.WaitAsync(TimeSpan.FromSeconds(5));
        cancel.Cancel();
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => first);

        string sharedCache = UpdateCoordinator.GetCacheDir(workspace.Paths);
        string partFile = Path.Combine(sharedCache, "Package-Patch-resume.zip.part");
        Assert.True(File.Exists(partFile));
        Assert.Equal(split, new FileInfo(partFile).Length);

        var result = await coordinator.InstallAsync(AppVersion.Parse("1.3.14"), release, workspace.Ids);
        Assert.Equal("1.3.15", result.ActivatedDirectoryToken);
        Assert.Equal(new[] { null, FormattableString.Invariant($"bytes={split}-") }, ranges);
        Assert.False(File.Exists(partFile));
        Assert.Empty(Directory.GetFiles(sharedCache, "*.zip"));
    }

    [Fact]
    public void CleanupSkipsWhenLiveIniAlreadyPointsToNewerInstallation()
    {
        using var workspace = new UpdateWorkspace("1.3.14");
        string versionC = Path.Combine(workspace.Root, "LumiTrackerApp-1.3.15");
        string versionD = Path.Combine(workspace.Root, "LumiTrackerApp-1.3.16");
        UpdateWorkspace.Write(Path.Combine(versionC, "LumiTrackerApp.exe"), "c");
        UpdateWorkspace.Write(Path.Combine(versionD, "LumiTrackerApp.exe"), "d");
        File.WriteAllText(workspace.Paths.IniFilePath, "[Application]\r\nVersion = 1.3.16\r\n");
        File.WriteAllText(workspace.Paths.IniFilePath + ".bak", "[Application]\r\nVersion = 1.3.15\r\n");
        new ReleaseInstaller(workspace.Paths).CleanupObsoleteVersions();
        Assert.True(Directory.Exists(workspace.Paths.AppDir));
        Assert.True(Directory.Exists(versionC));
        Assert.True(Directory.Exists(versionD));
    }

    [Fact]
    public async Task CoordinatorRevalidatesLiveIniUnderLockAndAvoidsOverwritingPredecessorBackup()
    {
        using var workspace = new UpdateWorkspace("1.3.14");
        string installedNewer = Path.Combine(workspace.Root, "LumiTrackerApp-1.3.16");
        workspace.AddInstallation("1.3.16");
        UpdateWorkspace.Write(Path.Combine(installedNewer, "LumiTrackerApp.exe"), "newer");
        File.WriteAllText(workspace.Paths.IniFilePath, "[Application]\r\nVersion = 1.3.16\r\nPatch = p16\r\nAssets = assets\r\nPython = python\r\n");
        File.WriteAllText(workspace.Paths.IniFilePath + ".bak", "[Application]\r\nVersion = 1.3.14\r\n");
        int httpCalls = 0;
        using var client = new HttpClient(new MockUpdateHttp((_, _) =>
        {
            httpCalls++;
            throw new InvalidOperationException("HTTP must not be called when live INI already has equal or newer version.");
        }));
        var coordinator = new UpdateCoordinator(new GiteeGitHubLegacyFeedProvider(client, MockUpdateHttp.Feeds),
            new HttpMirrorSelector(client, MockUpdateHttp.Feeds), new PackageDownloader(client), new ReleaseInstaller(workspace.Paths), workspace.Paths);
        var staleRelease = new ReleaseMeta { version = AppVersion.Parse("1.3.15"), assets = [] };
        var result = await coordinator.InstallAsync(AppVersion.Parse("1.3.14"), staleRelease, workspace.Ids);
        Assert.True(result.AlreadyInstalledByAnotherProcess);
        Assert.Equal("1.3.16", result.ActivatedDirectoryToken);
        Assert.Equal(0, httpCalls);
        Assert.Contains("Version = 1.3.14", File.ReadAllText(workspace.Paths.IniFilePath + ".bak"));
    }

    private sealed class SplitBlockingStream(byte[] prefix, TaskCompletionSource blocked) : Stream
    {
        private bool _sent;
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
            blocked.TrySetResult();
            await Task.Delay(Timeout.InfiniteTimeSpan, cancellationToken).ConfigureAwait(false);
            return 0;
        }
    }

    private static Dictionary<string, string> SnapshotWithoutLock(string root) => Directory.GetFiles(root, "*", SearchOption.AllDirectories)
        .Where(path => Path.GetFileName(path) != ".update.lock")
        .ToDictionary(path => Path.GetRelativePath(root, path), path => Convert.ToBase64String(File.ReadAllBytes(path)));
}
