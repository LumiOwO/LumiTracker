global using IniSection = System.Collections.Generic.Dictionary<string, string>;
global using IniSettings = System.Collections.Generic.Dictionary<string, System.Collections.Generic.Dictionary<string, string>>;

using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using Microsoft.Extensions.Logging;
using System.Reflection;
using System.Globalization;

namespace LumiTracker.Config
{
    public class Configuration
    {
        private static readonly object _syncRoot = new();
        private static AppEnvironment? _current;
        private static string? _defaultConfigPath;
        private static string? _userConfigPath;
        private static string? _logFilePath;
        private static IAppPaths Paths => _current?.Paths ?? new AppPaths();

        private Configuration()
        {
        }

        static Configuration()
        {
            JsonConvert.DefaultSettings = () => new JsonSerializerSettings
            {
                ObjectCreationHandling = ObjectCreationHandling.Replace,
                NullValueHandling = NullValueHandling.Ignore,
            };
        }

        public static AppEnvironment Current
        {
            get
            {
                lock (_syncRoot)
                {
                    return _current ??= new AppEnvironment(new AppPaths(), _defaultConfigPath, _userConfigPath, _logFilePath);
                }
            }
        }

        public static void Initialize(AppEnvironment env)
        {
            ArgumentNullException.ThrowIfNull(env);
            lock (_syncRoot)
            {
                if (ReferenceEquals(_current, env)) return;
                _current?.Dispose();
                _current = env;
            }
        }

        public static void ResetForTesting()
        {
            lock (_syncRoot)
            {
                _current?.Dispose();
                _current = null;
                _defaultConfigPath = null;
                _userConfigPath = null;
                _logFilePath = null;
            }
        }

        private static void SetLegacyPath(ref string? field, string value)
        {
            lock (_syncRoot)
            {
                if (_current != null) throw new InvalidOperationException("Configure paths before initialization.");
                field = value;
            }
        }

        public static string AppName => Assembly.GetEntryAssembly()?.GetName().Name ?? "LumiTracker";
        public static AppVersion AppVersion { get; } = GetAppVersion();
        public static string GameVersion => GetDatabaseGameVersion(Database);
        public static AppConstants Constants => Current.Constants;
        public static JObject Database => Current.Database;
        public static ILogger Logger => Current.Logger;
        public static IniSection Ini => Current.Ini;
        public static string AppDir => Paths.AppDir;
        public static string RootDir => Paths.InstallRoot;
        public static string CacheDir => Paths.CacheDir;
        public static string AssetsDir => Paths.AssetsDir;
        public static string DocumentsDir => Paths.UserDataRoot;
        public static string ConfigDir => Paths.ConfigDir;
        public static string LogDir => Paths.LogDir;
        public static string ChangeLogDir => Paths.ChangeLogDir;
        public static string OBWorkingDir => Paths.OBWorkingDir;
        public static string DeckBuildsDir => Paths.DeckBuildsDir;
        public static string IniFilePath => Paths.IniFilePath;
        public static string DbFilePath => Paths.DbFilePath;
        public static string GuidFilePath => Paths.GuidFilePath;
        public static string DefaultConfigPath
        {
            get => _current?.DefaultConfigPath ?? _defaultConfigPath ?? Paths.DefaultConfigPath;
            set => SetLegacyPath(ref _defaultConfigPath, value);
        }
        public static string UserConfigPath
        {
            get => _current?.UserConfigPath ?? _userConfigPath ?? Paths.UserConfigPath;
            set => SetLegacyPath(ref _userConfigPath, value);
        }
        public static string LogFilePath
        {
            get => _current?.LogFilePath ?? _logFilePath ?? Paths.LogFilePath;
            set => SetLegacyPath(ref _logFilePath, value);
        }

        public static JObject LoadJObject(string path) => Current.LoadJObject(path);
        public static bool SaveJObject(JObject value, string path) => Current.SaveJObject(value, path);
        public static JToken? GetToken(string key) => Current.GetToken(key);
        public static T Get<T>(string key) => Current.Get<T>(key);
        public static void Set<T>(string key, T value, bool auto_save = true) => Current.Set(key, value, auto_save);
        public static void SetTemporal<T>(string key, T value) => Current.SetTemporal(key, value);
        public static void RemoveTemporal(string key) => Current.RemoveTemporal(key);
        public static bool Save() => Current.Save();
        public static Guid GetOrCreateGuid(out bool isNewlyCreated) => Current.GetOrCreateGuid(out isNewlyCreated);

        public static string FormatGameVersion(string? raw)
        {
            string trimmed = (raw ?? string.Empty).Trim();
            if (string.IsNullOrEmpty(trimmed))
            {
                return string.Empty;
            }
            if (trimmed[0] >= '0' && trimmed[0] <= '9')
            {
                return $"v{trimmed}";
            }
            return trimmed;
        }

        public static string GetDatabaseGameVersion(JObject? database)
        {
            if (database == null)
            {
                return string.Empty;
            }
            return FormatGameVersion(database["game_version"]?.ToString());
        }

        private static AppVersion GetAppVersion()
        {
            var assembly = Assembly.GetEntryAssembly() ?? typeof(Configuration).Assembly;
            if (assembly.GetName().Name is not ("LumiTrackerApp" or "LumiTrackerOB"))
            {
                assembly = typeof(Configuration).Assembly;
            }

            Version? version = assembly.GetName().Version;
            int major = version?.Major ?? 0;
            int minor = version?.Minor ?? 0;
            int build = version?.Build ?? 0;

            var attributes = assembly.GetCustomAttributes<AssemblyMetadataAttribute>();
            var betaAttr = attributes.FirstOrDefault(a => a.Key == "BetaNumber");
            if (!int.TryParse(betaAttr?.Value, NumberStyles.Integer, CultureInfo.InvariantCulture, out int beta))
            {
                beta = 0;
            }
            var patchAttr = attributes.FirstOrDefault(a => a.Key == "PatchNumber");
            if (!int.TryParse(patchAttr?.Value, NumberStyles.Integer, CultureInfo.InvariantCulture, out int patch))
            {
                patch = 0;
            }

            return new AppVersion(major, minor, build, beta, patch);
        }

        public static bool IsLanguageFollowSystem()
        {
            ELanguage curLang = Get<string>("lang")?.ToELanguage() ?? ELanguage.FollowSystem;
            return curLang == ELanguage.FollowSystem;
        }

        public static string GetLanguageName()
        {
            // Ensures that no invalid name will be returned
            return EnumHelpers.ParseLanguageName(Get<string>("lang"));
        }

        public static ELanguage GetELanguage()
        {
            // Ensures that no invalid ELanguage will be returned
            // And ELanguage.FollowSystem will not be returned
            return GetLanguageName().ToELanguage();
        }

        public static string GetCharacterName(int c_id, bool is_short)
        {
            if (c_id < 0 || c_id >= (int)ECharacterCard.NumCharacters)
                return Lang.UnknownCard;

            string key = GetLanguageName();
            if (is_short) key += "_short";
            return Database["characters"]![c_id]![key]!.ToString();
        }

        public static string GetActionCardName(int card_id)
        {
            if (card_id < 0 || card_id >= (int)EActionCard.NumActions)
                return Lang.UnknownCard;

            return Database["actions"]![card_id]![GetLanguageName()]!.ToString();
        }

    }
}
