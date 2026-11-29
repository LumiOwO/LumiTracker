using LumiTracker.Config;
using Microsoft.Extensions.Logging;
using Newtonsoft.Json.Linq;
using Xunit;

namespace LumiTracker.Tests
{
    public class AppEnvironmentIsolationTests
    {
        [Fact]
        public void EnvironmentOverrideAndInjectedPathsStayIsolatedAndReleaseHandles()
        {
            using var workspace = new TestWorkspace();
            string documents = Path.GetFullPath(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "LumiTracker"));
            string[] Snapshot() => Directory.Exists(documents)
                ? Directory.GetFileSystemEntries(documents, "*", SearchOption.AllDirectories)
                    .Order()
                    .Select(entry =>
                    {
                        if (File.Exists(entry))
                        {
                            var info = new FileInfo(entry);
                            return $"F|{entry}|{info.Length}|{info.LastWriteTimeUtc.Ticks}";
                        }
                        return $"D|{entry}";
                    })
                    .ToArray()
                : [];
            string[] before = Snapshot();
            string? previous = Environment.GetEnvironmentVariable("LUMITRACKER_DATA_ROOT");
            try
            {
                Environment.SetEnvironmentVariable("LUMITRACKER_DATA_ROOT", workspace.UserDataRoot);
                var paths = new AppPaths(EAppFlavor.Test, assetsDir: workspace.AssetsDir);
                Assert.Equal(Path.GetFullPath(AppContext.BaseDirectory), paths.AppDir);
                Assert.Equal(workspace.UserDataRoot, paths.UserDataRoot);
                string expectedPrefix = workspace.UserDataRoot + Path.DirectorySeparatorChar;
                foreach (string userPath in new[]
                {
                    paths.ConfigDir,
                    paths.LogDir,
                    paths.ChangeLogDir,
                    paths.OBWorkingDir,
                    paths.DeckBuildsDir,
                    paths.GuidFilePath,
                    paths.UserConfigPath,
                    paths.LogFilePath,
                })
                {
                    Assert.StartsWith(expectedPrefix, Path.GetFullPath(userPath), StringComparison.OrdinalIgnoreCase);
                }
                using (var environment = new AppEnvironment(paths))
                {
                    Assert.Empty(environment.Ini);
                    Assert.Empty(environment.Database);
                    environment.GetOrCreateGuid(out bool created);
                    Assert.True(created);
                    environment.Set("test_key", 42);
                    environment.Logger.LogError("Isolated test log.");
                }
                using (File.Open(paths.LogFilePath, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
                {
                }
                var injected = workspace.Paths();
                Assert.Equal(workspace.UserDataRoot, injected.UserDataRoot);
                string explicitRoot = Path.Combine(workspace.Root, "explicit-user");
                Assert.Equal(explicitRoot, new AppPaths(userDataRoot: explicitRoot).UserDataRoot);
                Directory.Delete(workspace.UserDataRoot, true);
                Assert.False(Directory.Exists(workspace.UserDataRoot));
                Assert.Equal(before, Snapshot());
            }
            finally
            {
                Environment.SetEnvironmentVariable("LUMITRACKER_DATA_ROOT", previous);
            }
        }

        [Fact]
        public void SequentialEnvironmentsHaveIndependentGuidRegionsAndMinTime()
        {
            Guid? firstGuid = null;
            RegionTable? firstRegions = null;
            try
            {
                for (int index = 0; index < 2; index++)
                {
                    using var workspace = new TestWorkspace();
                    var expectedGuid = Guid.NewGuid();
                    Directory.CreateDirectory(workspace.UserDataRoot);
                    File.WriteAllText(workspace.Paths().GuidFilePath, expectedGuid.ToString());
                    File.SetCreationTime(workspace.Paths().GuidFilePath, new DateTime(2020 + index, 1, 1));
                    var expectedTime = File.GetCreationTime(workspace.Paths().GuidFilePath);
                    TestWorkspace.WriteJson(Path.Combine(workspace.AssetsDir, "regions.json"), new JObject
                    {
                        ["E16_9"] = new JObject { ["GameStart"] = new JArray(index + 1, 2, 3, 4) },
                    });
                    using var environment = new AppEnvironment(workspace.Paths());
                    Configuration.Initialize(environment);
                    Assert.Equal(expectedGuid, Configuration.GetOrCreateGuid(out bool created));
                    Assert.False(created);
                    Assert.Equal(expectedTime, CustomDateTimeConverter.MinTime);
                    Assert.True(RegionUtils.Loaded);
                    Assert.Equal(index + 1, RegionUtils.Get(ERatioType.E16_9, ERegionType.GameStart).x);
                    Assert.NotEqual(firstGuid, expectedGuid);
                    Assert.NotSame(firstRegions, environment.Regions);
                    firstGuid = expectedGuid;
                    firstRegions = environment.Regions;
                }
            }
            finally
            {
                Configuration.ResetForTesting();
            }
        }

        [Fact]
        public void LegacyPathsCanBeSetWithoutInitializingTheFacade()
        {
            using var workspace = new TestWorkspace();
            Configuration.ResetForTesting();
            string? previous = Environment.GetEnvironmentVariable("LUMITRACKER_DATA_ROOT");
            try
            {
                Environment.SetEnvironmentVariable("LUMITRACKER_DATA_ROOT", workspace.UserDataRoot);
                Configuration.DefaultConfigPath = Path.Combine(workspace.AssetsDir, "obconfig.json");
                Configuration.UserConfigPath = Path.Combine(workspace.UserDataRoot, "custom", "config.json");
                Configuration.LogFilePath = Path.Combine(workspace.UserDataRoot, "custom", "LumiTracker.log");
                TestWorkspace.WriteJson(Configuration.DefaultConfigPath, new JObject { ["answer"] = 42 });
                Assert.Equal(42, Configuration.Get<int>("answer"));
                Configuration.Set("saved", true);
                Assert.True(File.Exists(Configuration.UserConfigPath));
                Assert.True(File.Exists(Configuration.LogFilePath));
            }
            finally
            {
                Configuration.ResetForTesting();
                Environment.SetEnvironmentVariable("LUMITRACKER_DATA_ROOT", previous);
            }
        }

        [Fact]
        public void DebugConfigEnablesFileDebugLogsAndArchivesPreviousLogByCreationTime()
        {
            using var workspace = new TestWorkspace();
            var paths = workspace.Paths();
            Assert.Equal(Path.Combine(workspace.UserDataRoot, "log", "LumiTracker.log"), paths.LogFilePath);

            TestWorkspace.WriteJson(paths.UserConfigPath, new JObject { ["DEBUG"] = false });
            using (var first = new AppEnvironment(paths))
            {
                first.Logger.LogDebug("hidden debug line");
                first.Logger.LogInformation("first session info");
            }
            string firstContent = File.ReadAllText(paths.LogFilePath);
            Assert.DoesNotContain("hidden debug line", firstContent);
            Assert.Contains("first session info", firstContent);

            var expectedCreated = new DateTime(2025, 4, 5, 6, 7, 8, 123, DateTimeKind.Local);
            File.SetCreationTime(paths.LogFilePath, expectedCreated);

            TestWorkspace.WriteJson(paths.UserConfigPath, new JObject { ["DEBUG"] = true });
            using (var second = new AppEnvironment(paths))
            {
                second.Logger.LogDebug("visible debug line");
                second.Logger.LogInformation("second session info");
            }

            string expectedArchive = Path.Combine(paths.LogDir, "LumiTracker_2025-04-05_06-07-08_123.log");
            Assert.True(File.Exists(expectedArchive));
            Assert.Contains("first session info", File.ReadAllText(expectedArchive));

            string secondContent = File.ReadAllText(paths.LogFilePath);
            Assert.Contains("[DEBUG]", secondContent);
            Assert.Contains("visible debug line", secondContent);
            Assert.Contains("second session info", secondContent);
        }
    }
}
