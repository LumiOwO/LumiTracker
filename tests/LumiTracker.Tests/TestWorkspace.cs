using LumiTracker.Config;
using Newtonsoft.Json.Linq;
using Xunit;

[assembly: CollectionBehavior(DisableTestParallelization = true)]

namespace LumiTracker.Tests
{
    internal sealed class TestWorkspace : IDisposable
    {
        public static string RepoRoot
        {
            get
            {
                for (var directory = new DirectoryInfo(AppContext.BaseDirectory); directory != null; directory = directory.Parent)
                {
                    if (File.Exists(Path.Combine(directory.FullName, "LumiTracker.sln"))) return directory.FullName;
                }
                throw new DirectoryNotFoundException("Cannot locate the repository from the test output.");
            }
        }

        public string Root { get; } = Path.Combine(RepoRoot, "agent", "temp", "config-tests", Guid.NewGuid().ToString("N"));
        public string AssetsDir => Path.Combine(Root, "app", "assets");
        public string UserDataRoot => Path.Combine(Root, "user");

        public TestWorkspace()
        {
            Directory.CreateDirectory(AssetsDir);
            WriteJson(Path.Combine(AssetsDir, "config.json"), new JObject());
            WriteJson(Path.Combine(AssetsDir, "obconfig.json"), new JObject());
            WriteJson(Path.Combine(AssetsDir, "regions.json"), new JObject());
        }

        public AppPaths Paths(EAppFlavor flavor = EAppFlavor.Test) => new(flavor, UserDataRoot, Path.Combine(Root, "app"));

        public void InitializeConfiguration()
        {
            string databaseDir = Path.Combine(AssetsDir, "database");
            Directory.CreateDirectory(databaseDir);
            File.Copy(Path.Combine(RepoRoot, "assets", "database", "db.json"), Path.Combine(databaseDir, "db.json"));
            Configuration.Initialize(new AppEnvironment(Paths()));
        }

        public static void WriteJson(string path, JObject data)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path)!);
            File.WriteAllText(path, data.ToString());
        }

        public void Dispose()
        {
            Configuration.ResetForTesting();
            Directory.Delete(Root, true);
        }
    }
}
