using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using LumiTracker.Config;
using LumiTracker.Core.Updating;
using Newtonsoft.Json;
using Xunit;

namespace LumiTracker.Tests.Updating;

public sealed class PreparedUpdateTests
{
    [Fact]
    public async Task PreparationReadsWithoutInstallLockAndRecordsAllDeclaredIds()
    {
        using var fixture = new ClosureFixture();
        byte[] ini = File.ReadAllBytes(fixture.Workspace.Paths.IniFilePath);
        using var held = UpdateInstallLock.TryAcquire(fixture.Workspace.Root);
        var prepared = await fixture.Coordinator.PreparePackagesAsync(AppVersion.Parse("1.3.14"), fixture.Release("1.3.15"), fixture.Cache);
        Assert.Null(prepared.AlreadyInstalled);
        Assert.NotNull(prepared.Plan);
        Assert.Equal(3, prepared.Plan.ExpectedPackageIds.Count);
        Assert.Equal("assets", prepared.Plan.ExpectedPackageIds["Assets"]);
        Assert.Equal("python", prepared.Plan.ExpectedPackageIds["Python"]);
        Assert.Single(prepared.Plan.DownloadedPackages);
        Assert.Equal(ini, File.ReadAllBytes(fixture.Workspace.Paths.IniFilePath));
        Assert.Empty(Directory.GetDirectories(fixture.Workspace.Root, ".staging-*"));
        await Assert.ThrowsAsync<IOException>(() => fixture.Coordinator.ApplyPreparedAsync(prepared.Plan));
    }

    [Fact]
    public async Task PreparationOfEqualVersionReturnsWithoutHttpOrCacheCreation()
    {
        using var fixture = new ClosureFixture();
        var prepared = await fixture.Coordinator.PreparePackagesAsync(AppVersion.Parse("1.3.14"), fixture.Release("1.3.14"), fixture.Cache);
        Assert.NotNull(prepared.AlreadyInstalled);
        Assert.Null(prepared.Plan);
        Assert.Empty(fixture.ZipRequests);
        Assert.False(Directory.Exists(fixture.Cache));
    }

    [Theory]
    [InlineData(EPackageType.Assets, false)]
    [InlineData(EPackageType.Assets, true)]
    [InlineData(EPackageType.Python, false)]
    [InlineData(EPackageType.Python, true)]
    public async Task ApplyRejectsReusedIdDriftOrMissingDirectoryBeforeStaging(EPackageType type, bool missing)
    {
        using var fixture = new ClosureFixture();
        var plan = (await fixture.Coordinator.PreparePackagesAsync(AppVersion.Parse("1.3.14"), fixture.Release("1.3.15"), fixture.Cache)).Plan!;
        if (missing)
        {
            Directory.Delete(Path.Combine(fixture.Workspace.Paths.AppDir, type == EPackageType.Assets ? "assets/images" : "python"), recursive: true);
        }
        else
        {
            string ini = File.ReadAllText(fixture.Workspace.Paths.IniFilePath);
            File.WriteAllText(fixture.Workspace.Paths.IniFilePath, ini.Replace(type + " = " + type.ToString().ToLowerInvariant(), type + " = changed", StringComparison.Ordinal));
        }
        byte[] before = File.ReadAllBytes(fixture.Workspace.Paths.IniFilePath);
        await Assert.ThrowsAsync<InvalidDataException>(() => fixture.Coordinator.ApplyPreparedAsync(plan));
        Assert.Equal(before, File.ReadAllBytes(fixture.Workspace.Paths.IniFilePath));
        Assert.Empty(Directory.GetDirectories(fixture.Workspace.Root, ".staging-*"));
    }

    [Theory]
    [InlineData("size")]
    [InlineData("checksum")]
    [InlineData("path")]
    [InlineData("expected-id")]
    public async Task ApplyRejectsInvalidArchiveAndMetadata(string defect)
    {
        using var fixture = new ClosureFixture();
        var plan = (await fixture.Coordinator.PreparePackagesAsync(AppVersion.Parse("1.3.14"), fixture.Release("1.3.15"), fixture.Cache)).Plan!;
        var package = Assert.Single(plan.DownloadedPackages);
        package = defect switch
        {
            "size" => package with { Size = package.Size + 1 },
            "checksum" => package with { Checksum = new string('0', 32) },
            "path" => package with { ZipName = "../" + package.ZipName },
            "expected-id" => package with { PackageId = "unexpected" },
            _ => throw new ArgumentOutOfRangeException(nameof(defect))
        };
        plan = plan with { DownloadedPackages = [package] };
        await Assert.ThrowsAsync<InvalidDataException>(() => fixture.Coordinator.ApplyPreparedAsync(plan));
        Assert.Contains("Version = 1.3.14", File.ReadAllText(fixture.Workspace.Paths.IniFilePath));
    }

    [Fact]
    public async Task ApplyPinsVerifiedArchiveUntilCommitAndRemovesAllOlderInactiveVersions()
    {
        using var fixture = new ClosureFixture();
        string predecessor = fixture.Workspace.AddInstallation("1.3.15");
        string obsolete = fixture.Workspace.AddInstallation("1.3.12");
        string future = fixture.Workspace.AddInstallation("1.3.18");
        File.WriteAllText(fixture.Workspace.Paths.IniFilePath, "[Application]\nVersion = 1.3.15\nPatch = previous\nAssets = assets\nPython = python\n");
        var plan = (await fixture.Coordinator.PreparePackagesAsync(AppVersion.Parse("1.3.14"), fixture.Release("1.3.16"), fixture.Cache)).Plan!;
        string zip = Path.Combine(plan.CacheDir, Assert.Single(plan.DownloadedPackages).ZipName);
        bool verifiedPin = false;
        var installer = new ReleaseInstaller(fixture.Workspace.Paths, beforeStep: step =>
        {
            if (step == "AfterMove")
            {
                Assert.Throws<IOException>(() => File.Open(zip, FileMode.Open, FileAccess.Write, FileShare.ReadWrite).Dispose());
                Assert.Throws<IOException>(() => File.Delete(zip));
                verifiedPin = true;
            }
        });
        var coordinator = new UpdateCoordinator(fixture.Feed, new HttpMirrorSelector(fixture.Client, MockUpdateHttp.Feeds),
            new PackageDownloader(fixture.Client), installer, fixture.Workspace.Paths);
        var result = await coordinator.ApplyPreparedAsync(plan);
        Assert.True(verifiedPin);
        Assert.Equal("1.3.16", result.ActivatedDirectoryToken);
        Assert.False(Directory.Exists(predecessor));
        Assert.True(Directory.Exists(fixture.Workspace.Paths.AppDir));
        Assert.True(Directory.Exists(future));
        Assert.False(Directory.Exists(obsolete));
        Assert.Equal("new-app", File.ReadAllText(Path.Combine(fixture.Workspace.Root, "LumiTrackerApp-1.3.16", "LumiTrackerApp.exe")));
        using var released = File.Open(zip, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
    }

    [Fact]
    public async Task ApplyRechecksNewerLiveIniWithoutOverwritingIt()
    {
        using var fixture = new ClosureFixture();
        var plan = (await fixture.Coordinator.PreparePackagesAsync(AppVersion.Parse("1.3.14"), fixture.Release("1.3.15"), fixture.Cache)).Plan!;
        fixture.Workspace.AddInstallation("1.3.16");
        File.WriteAllText(fixture.Workspace.Paths.IniFilePath, "[Application]\nVersion = 1.3.16\n");
        var result = await fixture.Coordinator.ApplyPreparedAsync(plan);
        Assert.True(result.AlreadyInstalledByAnotherProcess);
        Assert.Equal("1.3.16", result.ActivatedDirectoryToken);
        Assert.False(File.Exists(fixture.Workspace.Paths.IniFilePath + ".bak"));
    }

    [Fact]
    public void SharedCacheLockSerializesMainAndObAndWriteProbeLeavesNoFile()
    {
        using var workspace = new UpdateWorkspace();
        string cache = Path.Combine(workspace.Paths.UserDataRoot, "update-cache");
        Assert.True(InstallRootAccess.CanWrite(workspace.Root));
        Assert.Empty(Directory.GetFiles(workspace.Root, ".write-probe-*"));
        using (var parent = UpdateInstallLock.TryAcquire(cache))
        {
            Assert.NotNull(parent);
            Assert.Null(UpdateInstallLock.TryAcquire(cache));
            using var independentInstall = UpdateInstallLock.TryAcquire(workspace.Root);
            Assert.NotNull(independentInstall);
        }
        using var after = UpdateInstallLock.TryAcquire(cache);
        Assert.NotNull(after);
    }

    [Fact]
    public async Task ReadOnlyInstallUsesUserCacheAndCleanupSkipsWithoutThrowing()
    {
        using var fixture = new ClosureFixture();
        var directory = new DirectoryInfo(fixture.Workspace.Root);
        string original = directory.GetAccessControl(AccessControlSections.Access).GetSecurityDescriptorSddlForm(AccessControlSections.Access);
        var denied = directory.GetAccessControl(AccessControlSections.Access);
        var identity = WindowsIdentity.GetCurrent().User!;
        denied.AddAccessRule(new FileSystemAccessRule(identity, FileSystemRights.CreateFiles | FileSystemRights.CreateDirectories,
            InheritanceFlags.None, PropagationFlags.None, AccessControlType.Deny));
        try
        {
            Directory.CreateDirectory(fixture.Cache);
            string stalePart = Path.Combine(fixture.Cache, "stale.zip.part");
            File.WriteAllText(stalePart, "stale");
            directory.SetAccessControl(denied);
            Assert.False(InstallRootAccess.CanWrite(fixture.Workspace.Root));
            new ReleaseInstaller(fixture.Workspace.Paths).CleanupObsoleteVersions();
            Assert.False(File.Exists(stalePart));
            var plan = (await fixture.Coordinator.PreparePackagesAsync(AppVersion.Parse("1.3.14"), fixture.Release("1.3.15"), fixture.Cache)).Plan;
            Assert.NotNull(plan);
            Assert.True(File.Exists(Path.Combine(fixture.Cache, Assert.Single(plan.DownloadedPackages).ZipName)));
            Assert.Contains("Version = 1.3.14", File.ReadAllText(fixture.Workspace.Paths.IniFilePath));
        }
        finally
        {
            var restored = directory.GetAccessControl(AccessControlSections.Access);
            restored.SetSecurityDescriptorSddlForm(original, AccessControlSections.Access);
            directory.SetAccessControl(restored);
        }
    }

    [Theory]
    [InlineData(EAppFlavor.Main)]
    [InlineData(EAppFlavor.OB)]
    public async Task RunnerAppliesBoundManifestWithoutCreatingOrOpeningAppLogs(EAppFlavor flavor)
    {
        using var fixture = new ClosureFixture();
        var plan = (await fixture.Coordinator.PreparePackagesAsync(AppVersion.Parse("1.3.14"), fixture.Release("1.3.15"), fixture.Cache)).Plan!;
        var paths = new AppPaths(flavor, fixture.Workspace.Paths.UserDataRoot, fixture.Workspace.Paths.AppDir, fixture.Workspace.Root);
        UpdateWorkspace.Write(paths.LogFilePath, "parent-log");
        using var logLock = new FileStream(paths.LogFilePath, FileMode.Open, FileAccess.ReadWrite, FileShare.Read);
        var (planPath, resultPath, digest) = WriteManifest(plan);
        Assert.Equal(0, await ElevatedUpdateRunner.RunAsync(["--apply-update", planPath, resultPath, digest], paths));
        var result = JsonConvert.DeserializeObject<ElevatedUpdateResult>(File.ReadAllText(resultPath));
        Assert.True(result!.Success);
        Assert.Equal("1.3.15", result.Result!.ActivatedDirectoryToken);
        Assert.Null(result.Error);
        using var logReader = new StreamReader(logLock, leaveOpen: true);
        Assert.Equal("parent-log", logReader.ReadToEnd());
        if (flavor == EAppFlavor.OB)
        {
            Assert.False(File.Exists(Path.Combine(paths.LogDir, "LumiTracker.log")));
        }
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task RunnerRejectsManifestTamperingAndMalformedDigest(bool malformedDigest)
    {
        using var fixture = new ClosureFixture();
        var plan = (await fixture.Coordinator.PreparePackagesAsync(AppVersion.Parse("1.3.14"), fixture.Release("1.3.15"), fixture.Cache)).Plan!;
        var (planPath, resultPath, digest) = WriteManifest(plan);
        if (malformedDigest)
        {
            digest = "not-a-hash";
        }
        else
        {
            File.AppendAllText(planPath, " ");
        }
        Assert.Equal(1, await ElevatedUpdateRunner.RunAsync(["--apply-update", planPath, resultPath, digest], fixture.Workspace.Paths));
        var result = JsonConvert.DeserializeObject<ElevatedUpdateResult>(File.ReadAllText(resultPath));
        Assert.False(result!.Success);
        Assert.Contains("SHA-256", result.Error);
        Assert.Contains("Version = 1.3.14", File.ReadAllText(fixture.Workspace.Paths.IniFilePath));
        Assert.True(File.Exists(Path.Combine(plan.CacheDir, Assert.Single(plan.DownloadedPackages).ZipName)));
    }

    [Fact]
    public async Task RunnerRejectsResultOutsideManifestDirectory()
    {
        using var fixture = new ClosureFixture();
        var plan = (await fixture.Coordinator.PreparePackagesAsync(AppVersion.Parse("1.3.14"), fixture.Release("1.3.15"), fixture.Cache)).Plan!;
        var (planPath, _, digest) = WriteManifest(plan);
        string resultPath = Path.Combine(fixture.Workspace.Root, "result.json");
        Assert.Equal(1, await ElevatedUpdateRunner.RunAsync(["--apply-update", planPath, resultPath, digest], fixture.Workspace.Paths));
        Assert.False(File.Exists(resultPath));
    }

    private static (string Plan, string Result, string Digest) WriteManifest(PreparedUpdatePlan plan)
    {
        byte[] bytes = Encoding.UTF8.GetBytes(JsonConvert.SerializeObject(plan));
        string path = Path.Combine(plan.CacheDir, "plan.json");
        File.WriteAllBytes(path, bytes);
        return (path, Path.Combine(plan.CacheDir, "result.json"), Convert.ToHexString(SHA256.HashData(bytes)));
    }
}
