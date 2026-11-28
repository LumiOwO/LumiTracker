namespace LumiTracker.Config
{
    public interface IAppPaths
    {
        EAppFlavor AppFlavor { get; }
        string UserDataRoot { get; }
        string AppDir { get; }
        string InstallRoot { get; }
        string AssetsDir { get; }
        string DefaultConfigPath { get; }
        string SharedConstantsConfigPath { get; }
        string UserConfigPath { get; }
        string LogFilePath { get; }
        string IniFilePath { get; }
        string DbFilePath { get; }
        string GuidFilePath { get; }
        string CacheDir { get; }
        string ConfigDir { get; }
        string LogDir { get; }
        string ChangeLogDir { get; }
        string OBWorkingDir { get; }
        string DeckBuildsDir { get; }
    }
}
