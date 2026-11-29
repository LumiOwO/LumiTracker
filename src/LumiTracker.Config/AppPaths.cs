namespace LumiTracker.Config
{
    public sealed class AppPaths : IAppPaths
    {
        public const string DataRootEnvVar = "LUMITRACKER_DATA_ROOT";

        public AppPaths(EAppFlavor appFlavor = EAppFlavor.Main, string? userDataRoot = null,
            string? appDir = null, string? installRoot = null, string? assetsDir = null)
        {
            AppFlavor = appFlavor;
            string? environmentRoot = Environment.GetEnvironmentVariable(DataRootEnvVar);
            UserDataRoot = Path.GetFullPath(userDataRoot ?? (!string.IsNullOrWhiteSpace(environmentRoot)
                ? environmentRoot : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "LumiTracker")));
            AppDir = Path.GetFullPath(appDir ?? AppContext.BaseDirectory);
            InstallRoot = Path.GetFullPath(installRoot ?? Path.Combine(AppDir, ".."));
            AssetsDir = Path.GetFullPath(assetsDir ?? Path.Combine(AppDir, "assets"));
        }

        public EAppFlavor AppFlavor { get; }
        public string UserDataRoot { get; }
        public string AppDir { get; }
        public string InstallRoot { get; }
        public string AssetsDir { get; }
        public string DefaultConfigPath => Path.Combine(AssetsDir, AppFlavor == EAppFlavor.OB ? "obconfig.json" : "config.json");
        public string SharedConstantsConfigPath => Path.Combine(AssetsDir, "config.json");
        public string UserConfigPath => Path.Combine(AppFlavor == EAppFlavor.OB ? OBWorkingDir : ConfigDir,
            AppFlavor == EAppFlavor.OB ? "obconfig.json" : "config.json");
        public string LogFilePath => Path.Combine(AppFlavor == EAppFlavor.OB ? OBWorkingDir : LogDir,
            AppFlavor == EAppFlavor.OB ? "LumiTrackerOB.log" : "LumiTracker.log");
        public string IniFilePath => Path.Combine(InstallRoot, "LumiTracker.ini");
        public string DbFilePath => Path.Combine(AssetsDir, "database", "db.json");
        public string GuidFilePath => Path.Combine(UserDataRoot, "GUID.txt");
        public string CacheDir => Path.Combine(AppDir, "cache");
        public string ConfigDir => Path.Combine(UserDataRoot, "config");
        public string LogDir => Path.Combine(UserDataRoot, "log");
        public string ChangeLogDir => Path.Combine(UserDataRoot, "changelog");
        public string OBWorkingDir => Path.Combine(UserDataRoot, "ob");
        public string DeckBuildsDir => Path.Combine(UserDataRoot, "builds");
    }
}
