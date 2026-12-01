using LumiTracker.Config;
using LumiTracker.Core.Updating;
using Xunit;

namespace LumiTracker.Tests.Updating;

public sealed class ReleaseInstallerTests
{
    [Theory]
    [InlineData("AfterMove")]
    [InlineData("BeforeLauncherCopy")]
    [InlineData("BeforeIniSwap")]
    public async Task FailedStaleProcessHotfixPreservesCommittedAndRunningInstallations(string failureStep)
    {
        using var workspace = new UpdateWorkspace("1.3.14");
        workspace.AddInstallation("1.3.15");
        File.WriteAllText(workspace.Paths.IniFilePath,
            "[Application]\nVersion = 1.3.15\nPatch = previous\nAssets = assets\nPython = python\n");
        File.WriteAllText(workspace.Paths.IniFilePath + ".bak", "[Application]\nVersion = 1.3.14\n");
        var package = workspace.Package();
        var before = UpdateWorkspace.Snapshot(workspace.Root);
        var installer = new ReleaseInstaller(workspace.Paths, beforeStep: step =>
        {
            if (step == failureStep) throw new IOException("Injected hotfix activation failure.");
        });
        var committed = AppVersion.Parse("1.3.15");
        var target = AppVersion.Parse("1.3.15-Patch1");
        string staging = await installer.StageAsync(committed, target, [package],
            reuseAppDir: Path.Combine(workspace.Root, "LumiTrackerApp-1.3.15"));
        Assert.Throws<IOException>(() => installer.Activate(staging, committed, target, workspace.Ids));
        Assert.Equal(before.OrderBy(x => x.Key), UpdateWorkspace.Snapshot(workspace.Root).OrderBy(x => x.Key));
        Assert.False(Directory.Exists(Path.Combine(workspace.Root, "LumiTrackerApp-1.3.15-Patch1")));
    }

    [Theory]
    [InlineData("1.3.14", "1.3.15", "1.3.15")]
    [InlineData("1.3.14", "1.3.15-Beta1", "1.3.15-Beta1")]
    [InlineData("1.3.14", "1.3.15-Patch1", "1.3.15")]
    [InlineData("1.3.15", "1.3.15-Patch1", "1.3.15-Patch1")]
    [InlineData("1.3.15-Patch1", "1.3.15-Patch2", "1.3.15-Patch2")]
    [InlineData("1.3.15-Beta1", "1.3.15-Beta1-Patch2", "1.3.15-Beta1-Patch2")]
    public async Task ActivationPreservesCurrentVersionAndRestartsIntoExactCommittedToken(string current, string next, string expected)
    {
        using var workspace = new UpdateWorkspace(current);
        var currentVersion = AppVersion.Parse(current);
        var version = AppVersion.Parse(next);
        Assert.Equal(expected, ReleaseInstaller.GetActivatedDirectoryToken(currentVersion, version));
        var original = UpdateWorkspace.Snapshot(workspace.Paths.AppDir);
        byte[] originalIni = File.ReadAllBytes(workspace.Paths.IniFilePath);
        File.WriteAllText(workspace.Paths.IniFilePath + ".bak", "older backup");
        var installer = new ReleaseInstaller(workspace.Paths);
        string staging = await installer.StageAsync(currentVersion, version, [workspace.Package()]);
        Assert.StartsWith(Path.Combine(workspace.Root, ".staging-" + expected + "-"), staging);
        Assert.Equal("old-launcher", File.ReadAllText(Path.Combine(workspace.Root, "LumiTracker.exe")));
        Assert.Equal(originalIni, File.ReadAllBytes(workspace.Paths.IniFilePath));
        workspace.Ids["Patch"] = "newid";
        var result = installer.Activate(staging, currentVersion, version, workspace.Ids);
        Assert.Equal(expected, result.ActivatedDirectoryToken);
        Assert.Equal(originalIni, File.ReadAllBytes(workspace.Paths.IniFilePath + ".bak"));
        string ini = File.ReadAllText(workspace.Paths.IniFilePath);
        Assert.Contains("Version = " + expected + Environment.NewLine, ini);
        Assert.Contains("Console = 0", ini);
        Assert.Contains("Patch = newid", ini);
        Assert.Contains("Assets = assets", ini);
        Assert.Contains("Python = python", ini);
        Assert.Equal(original.OrderBy(pair => pair.Key), UpdateWorkspace.Snapshot(workspace.Paths.AppDir).OrderBy(pair => pair.Key));
        Assert.Equal("new-launcher", File.ReadAllText(Path.Combine(workspace.Root, "LumiTracker.exe")));
        Assert.Equal("new-utils", File.ReadAllText(Path.Combine(workspace.Root, "Utils.bat")));
        string target = Path.Combine(workspace.Root, "LumiTrackerApp-" + expected);
        Assert.Equal("new-app", File.ReadAllText(Path.Combine(target, "LumiTrackerApp.exe")));
        Assert.Equal("old-image", File.ReadAllText(Path.Combine(target, "assets", "images", "card.png")));
        Assert.Equal("old-python", File.ReadAllText(Path.Combine(target, "python", "python.exe")));
        Assert.False(Directory.Exists(staging));
        AssertNoAbortedFiles(workspace, retainIniBackup: true);
        var main = UpdateRestartPlan.Build(EAppFlavor.Main, workspace.Root, result.ActivatedDirectoryToken);
        Assert.Equal(Path.Combine(workspace.Root, "LumiTracker.exe"), main.Executable);
        Assert.Equal("--delay=1.5 --just_updated", main.Arguments);
        Assert.Equal(workspace.Root, main.WorkingDirectory);
        var ob = UpdateRestartPlan.Build(EAppFlavor.OB, workspace.Root, result.ActivatedDirectoryToken);
        Assert.Equal(Path.Combine(target, "LumiTrackerOB.exe"), ob.Executable);
        Assert.Equal("just_updated", ob.Arguments);
        Assert.Equal(target, ob.WorkingDirectory);
    }

    [Theory]
    [InlineData("AfterMove", false, false)]
    [InlineData("BeforeLauncherCopy", false, false)]
    [InlineData("BeforeUtilsCopy", false, false)]
    [InlineData("BeforeIniSwap", false, false)]
    [InlineData("BeforeIniSwap", true, false)]
    [InlineData("BeforeIniSwap", false, true)]
    [InlineData("BeforeLauncherCopy", true, true)]
    [InlineData("BeforeUtilsCopy", true, true)]
    [InlineData("BeforeIniSwap", true, true)]
    public async Task EveryPreCommitFailureRestoresRootBackupsAndDisplacedTarget(string failureStep, bool priorBackups, bool missingRootFiles)
    {
        using var workspace = new UpdateWorkspace();
        var version = AppVersion.Parse("1.3.15");
        if (missingRootFiles)
        {
            File.Delete(Path.Combine(workspace.Root, "LumiTracker.exe"));
            File.Delete(Path.Combine(workspace.Root, "Utils.bat"));
        }
        if (priorBackups)
        {
            foreach (string name in new[] { "LumiTracker.exe", "Utils.bat", "LumiTracker.ini" })
            {
                File.WriteAllText(Path.Combine(workspace.Root, name + ".bak"), "prior backup: " + name);
            }
        }
        string target = Path.Combine(workspace.Root, "LumiTrackerApp-1.3.15");
        UpdateWorkspace.Write(Path.Combine(target, "previous-target"), "preserve me");
        var package = workspace.Package();
        var before = UpdateWorkspace.Snapshot(workspace.Root);
        var installer = new ReleaseInstaller(workspace.Paths, beforeStep: step =>
        {
            if (step == failureStep)
            {
                throw new IOException("Injected pre-commit failure.");
            }
        });
        var current = AppVersion.Parse("1.3.14");
        string staging = await installer.StageAsync(current, version, [package]);
        Assert.Throws<IOException>(() => installer.Activate(staging, current, version, workspace.Ids));
        Assert.Equal(before.OrderBy(pair => pair.Key), UpdateWorkspace.Snapshot(workspace.Root).OrderBy(pair => pair.Key));
        Assert.Empty(Directory.GetDirectories(workspace.Root, ".staging-*"));
        Assert.Empty(Directory.GetDirectories(workspace.Root, "*.replaced-*"));
        Assert.Empty(Directory.GetFiles(workspace.Root, "*.tmp"));
        Assert.Empty(Directory.GetFiles(workspace.Root, "*.saved-*"));
        if (!priorBackups)
        {
            AssertNoAbortedFiles(workspace);
        }
    }

    [Theory]
    [InlineData("BeforeLauncherCopy", "VersionSelector.exe", "LumiTracker.exe")]
    [InlineData("BeforeUtilsCopy", "Utils.bat", "Utils.bat")]
    public async Task ActualCopyErrorsRestoreFilesAfterPartialDestinationWrite(string step, string source, string destination)
    {
        using var workspace = new UpdateWorkspace();
        var package = workspace.Package();
        var before = UpdateWorkspace.Snapshot(workspace.Root);
        string target = Path.Combine(workspace.Root, "LumiTrackerApp-1.3.15");
        var installer = new ReleaseInstaller(workspace.Paths, beforeStep: currentStep =>
        {
            if (currentStep == step)
            {
                // Simulate a partial destination write, then force File.Copy itself to fail.
                File.WriteAllText(Path.Combine(workspace.Root, destination), "partial write");
                File.Delete(Path.Combine(target, source));
            }
        });
        var current = AppVersion.Parse("1.3.14");
        var version = AppVersion.Parse("1.3.15");
        string staging = await installer.StageAsync(current, version, [package]);
        Assert.Throws<FileNotFoundException>(() => installer.Activate(staging, current, version, workspace.Ids));
        Assert.Equal(before.OrderBy(pair => pair.Key), UpdateWorkspace.Snapshot(workspace.Root).OrderBy(pair => pair.Key));
        Assert.True(File.Exists(Path.Combine(workspace.Root, destination)));
        AssertNoAbortedFiles(workspace);
    }

    [Fact]
    public async Task FailedAtomicIniMoveRestoresRootFilesAndPreviousIniBackup()
    {
        using var workspace = new UpdateWorkspace();
        File.WriteAllText(workspace.Paths.IniFilePath + ".bak", "prior backup");
        var package = workspace.Package();
        var before = UpdateWorkspace.Snapshot(workspace.Root);
        FileStream? lockedIni = null;
        var installer = new ReleaseInstaller(workspace.Paths, beforeStep: step =>
        {
            if (step == "BeforeIniSwap")
            {
                lockedIni = new FileStream(workspace.Paths.IniFilePath, FileMode.Open, FileAccess.Read, FileShare.Read);
            }
        });
        var current = AppVersion.Parse("1.3.14");
        var version = AppVersion.Parse("1.3.15");
        string staging = await installer.StageAsync(current, version, [package]);
        try
        {
            var error = Record.Exception(() => installer.Activate(staging, current, version, workspace.Ids));
            Assert.True(error is IOException or UnauthorizedAccessException);
        }
        finally
        {
            lockedIni?.Dispose();
        }
        Assert.Equal(before.OrderBy(pair => pair.Key), UpdateWorkspace.Snapshot(workspace.Root).OrderBy(pair => pair.Key));
        AssertNoAbortedFiles(workspace, retainIniBackup: true);
    }

    [Theory]
    [InlineData("empty-patch")]
    [InlineData("nested-patch")]
    [InlineData("empty-python")]
    public async Task InvalidLayoutFailsBeforeTouchingLiveFilesInStageAndActivate(string layout)
    {
        using var workspace = new UpdateWorkspace();
        Dictionary<string, string> entries = layout switch
        {
            "empty-patch" => [],
            "nested-patch" => new() { ["nested/FutureTracker.exe"] = "new-app" },
            "empty-python" => new() { ["FutureTracker.exe"] = "new-app" },
            _ => throw new ArgumentOutOfRangeException(nameof(layout))
        };
        List<AttachMeta> packages = [workspace.Package(entries: entries)];
        if (layout == "empty-python")
        {
            packages.Add(workspace.Package(EPackageType.Python, []));
        }
        var before = UpdateWorkspace.Snapshot(workspace.Root);
        var installer = new ReleaseInstaller(workspace.Paths);
        var current = AppVersion.Parse("1.3.14");
        var version = AppVersion.Parse("1.3.15");
        await Assert.ThrowsAsync<InvalidDataException>(() => installer.StageAsync(current, version, packages));
        Assert.Equal(before.OrderBy(pair => pair.Key), UpdateWorkspace.Snapshot(workspace.Root).OrderBy(pair => pair.Key));
        AssertNoAbortedFiles(workspace);

        string staging = Path.Combine(workspace.Root, ".staging-invalid");
        Directory.CreateDirectory(staging);
        foreach (var (name, contents) in entries)
        {
            UpdateWorkspace.Write(Path.Combine(staging, name), contents);
        }
        Directory.CreateDirectory(Path.Combine(staging, "python"));
        if (layout != "empty-python")
        {
            UpdateWorkspace.Write(Path.Combine(staging, "python", "python.exe"), "old-python");
        }
        Assert.Throws<InvalidDataException>(() => installer.Activate(staging, current, version, workspace.Ids));
        Assert.Equal(before.OrderBy(pair => pair.Key), UpdateWorkspace.Snapshot(workspace.Root).OrderBy(pair => pair.Key));
        AssertNoAbortedFiles(workspace);
    }

    [Fact]
    public async Task RenamedApplicationWithoutLegacyFilesStagesAndActivatesPreservingRootFiles()
    {
        using var workspace = new UpdateWorkspace();
        var original = UpdateWorkspace.Snapshot(workspace.Paths.AppDir);
        var installer = new ReleaseInstaller(workspace.Paths);
        var current = AppVersion.Parse("1.3.14");
        var version = AppVersion.Parse("1.3.15");
        var package = workspace.Package(entries: new() { ["FutureTracker.exe"] = "new-app" });
        string staging = await installer.StageAsync(current, version, [package]);
        var expectedFiles = new[]
        {
            "FutureTracker.exe",
            Path.Combine("assets", "images", "card.png"),
            Path.Combine("python", "python.exe")
        };
        Assert.Equal(expectedFiles.Order(), UpdateWorkspace.Snapshot(staging).Keys.Order());

        var result = installer.Activate(staging, current, version, workspace.Ids);

        Assert.Equal("1.3.15", result.ActivatedDirectoryToken);
        string target = Path.Combine(workspace.Root, "LumiTrackerApp-" + result.ActivatedDirectoryToken);
        Assert.Equal(expectedFiles.Order(), UpdateWorkspace.Snapshot(target).Keys.Order());
        Assert.Equal("new-app", File.ReadAllText(Path.Combine(target, "FutureTracker.exe")));
        Assert.Equal("old-launcher", File.ReadAllText(Path.Combine(workspace.Root, "LumiTracker.exe")));
        Assert.Equal("old-utils", File.ReadAllText(Path.Combine(workspace.Root, "Utils.bat")));
        Assert.Contains("Version = 1.3.15", File.ReadAllText(workspace.Paths.IniFilePath));
        Assert.Equal(original.OrderBy(pair => pair.Key), UpdateWorkspace.Snapshot(workspace.Paths.AppDir).OrderBy(pair => pair.Key));
        AssertNoAbortedFiles(workspace, retainIniBackup: true);
    }

    [Theory]
    [InlineData("../evil.txt")]
    [InlineData("..\\evil.txt")]
    [InlineData("/absolute.txt")]
    [InlineData("assets/file:stream")]
    public async Task ZipSlipIsRejectedAndStagingIsRemoved(string entry)
    {
        using var workspace = new UpdateWorkspace();
        var package = workspace.Package(entries: new() { [entry] = "evil" });
        var before = UpdateWorkspace.Snapshot(workspace.Root);
        await Assert.ThrowsAsync<InvalidDataException>(
            () => new ReleaseInstaller(workspace.Paths).StageAsync(AppVersion.Parse("1.3.14"), AppVersion.Parse("1.3.15"), [package]));
        Assert.Equal(before.OrderBy(pair => pair.Key), UpdateWorkspace.Snapshot(workspace.Root).OrderBy(pair => pair.Key));
        AssertNoAbortedFiles(workspace);
    }

    [Fact]
    public async Task ReplacingRunningVersionIsRefusedWithNormalizedPathComparison()
    {
        using var workspace = new UpdateWorkspace("1.3.15");
        var paths = new AppPaths(EAppFlavor.Test, workspace.Paths.UserDataRoot, workspace.Paths.AppDir.ToUpperInvariant() + Path.DirectorySeparatorChar, workspace.Root);
        var installer = new ReleaseInstaller(paths);
        var current = AppVersion.Parse("1.3.15");
        var version = AppVersion.Parse("1.3.15");
        var package = workspace.Package();
        var before = UpdateWorkspace.Snapshot(workspace.Root);
        string staging = await installer.StageAsync(current, version, [package]);
        Assert.Throws<InvalidOperationException>(() => installer.Activate(staging, current, version, workspace.Ids));
        Assert.Equal(before.OrderBy(pair => pair.Key), UpdateWorkspace.Snapshot(workspace.Root).OrderBy(pair => pair.Key));
        AssertNoAbortedFiles(workspace);
    }

    [Fact]
    public async Task CancellationBeforeCommitRollsBackAndDuringStageRemovesStaging()
    {
        using var workspace = new UpdateWorkspace();
        var package = workspace.Package();
        var before = UpdateWorkspace.Snapshot(workspace.Root);
        using var cancellation = new CancellationTokenSource();
        var installer = new ReleaseInstaller(workspace.Paths, beforeStep: step =>
        {
            if (step == "BeforeIniSwap")
            {
                cancellation.Cancel();
            }
        });
        var current = AppVersion.Parse("1.3.14");
        var version = AppVersion.Parse("1.3.15");
        string staging = await installer.StageAsync(current, version, [package]);
        Assert.Throws<OperationCanceledException>(() => installer.Activate(staging, current, version, workspace.Ids, cancellation.Token));
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => installer.StageAsync(current, version, [package], cancellation.Token));
        Assert.Equal(before.OrderBy(pair => pair.Key), UpdateWorkspace.Snapshot(workspace.Root).OrderBy(pair => pair.Key));
        AssertNoAbortedFiles(workspace);
    }

    [Fact]
    public async Task ChangedAssetsAndPythonAreExtractedInsteadOfReused()
    {
        using var workspace = new UpdateWorkspace();
        var installer = new ReleaseInstaller(workspace.Paths);
        string staging = await installer.StageAsync(AppVersion.Parse("1.3.14"), AppVersion.Parse("1.3.15"),
        [
            workspace.Package(),
            workspace.Package(EPackageType.Assets, new() { ["images/new.png"] = "new-image" }),
            workspace.Package(EPackageType.Python, new() { ["python.exe"] = "new-python" })
        ]);
        Assert.Equal("new-image", File.ReadAllText(Path.Combine(staging, "assets", "images", "new.png")));
        Assert.False(File.Exists(Path.Combine(staging, "assets", "images", "card.png")));
        Assert.Equal("new-python", File.ReadAllText(Path.Combine(staging, "python", "python.exe")));
    }

    [Fact]
    public async Task SuccessfulReplacementRemovesDisplacedTargetAndTemporaryBackups()
    {
        using var workspace = new UpdateWorkspace();
        string target = Path.Combine(workspace.Root, "LumiTrackerApp-1.3.15");
        UpdateWorkspace.Write(Path.Combine(target, "old-target"), "old");
        var installer = new ReleaseInstaller(workspace.Paths);
        var current = AppVersion.Parse("1.3.14");
        var version = AppVersion.Parse("1.3.15");
        string staging = await installer.StageAsync(current, version, [workspace.Package()]);
        installer.Activate(staging, current, version, workspace.Ids);
        Assert.False(File.Exists(Path.Combine(target, "old-target")));
        Assert.Empty(Directory.GetDirectories(workspace.Root, "*.replaced-*"));
        Assert.True(Directory.Exists(workspace.Paths.AppDir));
        AssertNoAbortedFiles(workspace, retainIniBackup: true);
    }

    private static void AssertNoAbortedFiles(UpdateWorkspace workspace, bool retainIniBackup = false)
    {
        Assert.Empty(Directory.GetDirectories(workspace.Root, ".staging-*"));
        Assert.Empty(Directory.GetFiles(workspace.Root, "*.tmp"));
        Assert.Empty(Directory.GetFiles(workspace.Root, "*.saved-*"));
        Assert.Equal(retainIniBackup ? new[] { workspace.Paths.IniFilePath + ".bak" } : [], Directory.GetFiles(workspace.Root, "*.bak"));
    }
}
