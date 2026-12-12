using System.Globalization;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using Microsoft.Extensions.Logging;

namespace LumiTracker.Config
{
    public sealed class AppEnvironment : IDisposable
    {
        private const int MaxArchivedLogs = 200;

        private readonly JObject _defaultConfig;
        private readonly JObject _userConfig;
        private readonly ILoggerFactory _loggerFactory;
        private readonly StreamWriter _errorWriter;
        private DateTime? _minTime;
        private bool _disposed;

        public IAppPaths Paths { get; }
        public string DefaultConfigPath { get; }
        public string UserConfigPath { get; }
        public string LogFilePath { get; }
        public string GuidFilePath => Paths.GuidFilePath;
        public JObject Database { get; }
        public IniSection Ini { get; }
        public ILogger Logger { get; }
        public AppConstants Constants { get; }
        public RegionTable Regions { get; }

        public AppEnvironment(IAppPaths? paths = null, string? defaultConfigPath = null,
            string? userConfigPath = null, string? logFilePath = null)
        {
            Paths = paths ?? new AppPaths();
            DefaultConfigPath = defaultConfigPath ?? Paths.DefaultConfigPath;
            UserConfigPath = userConfigPath ?? Paths.UserConfigPath;
            LogFilePath = logFilePath ?? Paths.LogFilePath;
            _defaultConfig = LoadJObject(DefaultConfigPath);
            _userConfig = LoadJObject(UserConfigPath);
            bool debug = ReadDebug(_userConfig["DEBUG"]) ?? ReadDebug(_defaultConfig["DEBUG"]) ?? false;

            Constants = AppConstants.Load(LoadJObject(Paths.SharedConstantsConfigPath));
            var ini = LoadIniSettings(Paths.IniFilePath);
            Ini = ini.TryGetValue("Application", out var application) ? application : new IniSection();
            Database = LoadJObject(Paths.DbFilePath);
            ArchiveExistingLog(LogFilePath);
            // Stamp CreationTime before opening with FileShare.Read to defeat NTFS 15-second tunneling.
            using (new FileStream(LogFilePath, FileMode.Create, FileAccess.Write, FileShare.ReadWrite))
            {
            }
            try
            {
                File.SetCreationTime(LogFilePath, DateTime.Now);
            }
            catch (IOException)
            {
            }
            catch (UnauthorizedAccessException)
            {
            }
            _errorWriter = new StreamWriter(new FileStream(LogFilePath, FileMode.Create, FileAccess.Write, FileShare.Read)) { AutoFlush = true };
            LogLevel minLevel = debug ? LogLevel.Debug : LogLevel.Information;
            try
            {
                _loggerFactory = LoggerFactory.Create(builder => builder
                    .AddConsole(options => options.FormatterName = "custom")
                    .AddConsoleFormatter<CustomConsoleFormatter, CustomConsoleFormatterOptions>()
                    .AddProvider(new FileLoggerProvider(_errorWriter, minLevel))
                    .SetMinimumLevel(minLevel));
                Logger = _loggerFactory.CreateLogger<AppEnvironment>();
                Regions = new RegionTable(Paths.AssetsDir, Logger);
            }
            catch
            {
                _loggerFactory?.Dispose();
                _errorWriter.Dispose();
                throw;
            }
        }

        private static void ArchiveExistingLog(string logFilePath)
        {
            string fullPath = Path.GetFullPath(logFilePath);
            string? directory = Path.GetDirectoryName(fullPath);
            if (string.IsNullOrEmpty(directory))
            {
                return;
            }
            Directory.CreateDirectory(directory);
            if (!File.Exists(fullPath))
            {
                return;
            }

            string stem = Path.GetFileNameWithoutExtension(fullPath);
            string ext = Path.GetExtension(fullPath);
            try
            {
                DateTime created = File.GetCreationTime(fullPath);
                string stamp = created.ToString("yyyy-MM-dd_HH-mm-ss_fff", CultureInfo.InvariantCulture);
                string archivePath = Path.Combine(directory, $"{stem}_{stamp}{ext}");
                int suffix = 1;
                while (File.Exists(archivePath))
                {
                    archivePath = Path.Combine(directory, $"{stem}_{stamp}_{suffix.ToString(CultureInfo.InvariantCulture)}{ext}");
                    suffix++;
                }
                File.Move(fullPath, archivePath);
            }
            catch (IOException)
            {
                return;
            }
            catch (UnauthorizedAccessException)
            {
                return;
            }

            PruneArchivedLogs(directory, stem, ext, MaxArchivedLogs);
        }

        private static void PruneArchivedLogs(string directory, string stem, string ext, int maxArchivedLogs)
        {
            try
            {
                string pattern = $"{stem}_*{ext}";
                var obsolete = new DirectoryInfo(directory)
                    .GetFiles(pattern)
                    .OrderByDescending(file => file.Name, StringComparer.OrdinalIgnoreCase)
                    .Skip(maxArchivedLogs)
                    .ToList();
                foreach (var oldLog in obsolete)
                {
                    try
                    {
                        oldLog.Delete();
                    }
                    catch (IOException)
                    {
                    }
                    catch (UnauthorizedAccessException)
                    {
                    }
                }
            }
            catch (IOException)
            {
            }
            catch (UnauthorizedAccessException)
            {
            }
        }

        private static bool? ReadDebug(JToken? token)
        {
            return token?.Type == JTokenType.Boolean ? token.Value<bool>() : null;
        }

        public DateTime GetMinTime()
        {
            return _minTime ??= File.Exists(GuidFilePath)
                ? File.GetCreationTime(GuidFilePath) : new DateTime(2024, 10, 31);
        }

        public void Dispose()
        {
            if (_disposed) return;
            _disposed = true;
            try
            {
                _loggerFactory.Dispose();
            }
            finally
            {
                _errorWriter.Dispose();
            }
        }

        private static IniSettings LoadIniSettings(string path)
        {
            var sections = new IniSettings();

            if (!File.Exists(path))
            {
                return sections;
            }

            string? currentSection = null;
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            using var reader = new StreamReader(stream);
            while (reader.ReadLine() is string line)
            {
                var trimmedLine = line.Trim();
                if (string.IsNullOrEmpty(trimmedLine) || trimmedLine.StartsWith(";")) // Skip empty lines and comments
                    continue;

                if (trimmedLine.StartsWith("[") && trimmedLine.EndsWith("]")) // Section header
                {
                    currentSection = trimmedLine.Trim('[', ']').Trim();
                    if (!sections.ContainsKey(currentSection))
                    {
                        sections[currentSection] = new Dictionary<string, string>();
                    }
                }
                else if (currentSection != null) // Key-value pair
                {
                    var parts = trimmedLine.Split(['='], 2);
                    if (parts.Length != 2) continue;
                    var key = parts[0].Trim();
                    var value = parts[1].Trim();
                    sections[currentSection][key] = value;
                }
            }

            return sections;
        }

        public JObject LoadJObject(string path)
        {
            try
            {
                string jsonString = File.ReadAllText(path);
                return JObject.Parse(jsonString, new JsonLoadSettings
                {
                    CommentHandling = CommentHandling.Ignore,
                    LineInfoHandling = LineInfoHandling.Load
                });
            }
            catch (Exception ex)
            {
                Logger?.LogError($"Error when loading json from {path}: {ex.Message}");
                return new JObject();
            }
        }

        public bool SaveJObject(JObject jObject, string path)
        {
            try
            {
                string directoryPath = Path.GetDirectoryName(path)!;
                if (!Directory.Exists(directoryPath))
                {
                    Directory.CreateDirectory(directoryPath);
                }

                using (var stringWriter = new StringWriter())
                {
                    var customWriter = new CustomJsonTextWriter(stringWriter, indented: true);
                    var serializer = JsonSerializer.CreateDefault();
                    serializer.Serialize(customWriter, jObject);

                    File.WriteAllText(path, stringWriter.ToString());
                }

                return true;
            }
            catch (Exception ex)
            {
                Logger.LogError($"Error occurred while saving to {path} \n{ex.ToString()}");
                return false;
            }
        }

        public JToken? GetToken(string key)
        {
            if (key == "DEBUG")
            {
                return new JValue(ReadDebug(_userConfig[key]) ?? ReadDebug(_defaultConfig[key]) ?? false);
            }
            JToken? value;
            if (!_userConfig.TryGetValue(key, out value) && !_defaultConfig.TryGetValue(key, out value))
            {
                return default;
            }
            return value;
        }

        public T Get<T>(string key)
        {
            JToken? token = GetToken(key);
            if (token == null)
            {
                return default!;
            }
            try
            {
                return token.ToObject<T>()!;
            }
            catch
            {
                return default!;
            }
        }

        public void Set<T>(string key, T value, bool auto_save = true)
        {
            _userConfig[key] = value == null ? JValue.CreateNull() : JToken.FromObject(value);
            if (auto_save)
            {
                Save();
            }
        }

        public void SetTemporal<T>(string key, T value)
        {
            _defaultConfig[key] = value == null ? JValue.CreateNull() : JToken.FromObject(value);
        }

        public void RemoveTemporal(string key)
        {
            if (_defaultConfig.ContainsKey(key))
            {
                _defaultConfig.Remove(key);
            }
        }

        public bool Save()
        {
            if (_userConfig.Count == 0)
            {
                return true;
            }

            return SaveJObject(_userConfig, UserConfigPath);
        }

        private Guid _guid = Guid.Empty;
        public Guid GetOrCreateGuid(out bool isNewlyCreated)
        {
            isNewlyCreated = false;
            if (_guid == Guid.Empty)
            {
                try
                {
                    if (File.Exists(GuidFilePath))
                    {
                        string guidStr = File.ReadAllText(GuidFilePath);
                        if (!Guid.TryParse(guidStr, out _guid))
                        {
                            Logger.LogError("[GetOrCreateGuid] Failed to parse guid.");
                        }
                    }
                }
                catch (Exception ex)
                {
                    Logger.LogError($"[GetOrCreateGuid] Unexpected Exception: {ex.Message}");
                }

                // Create a new guid if failed to load
                if (_guid == Guid.Empty)
                {
                    isNewlyCreated = true;
                    _guid = Guid.NewGuid();
                    Directory.CreateDirectory(Paths.UserDataRoot);
                    File.WriteAllText(GuidFilePath, _guid.ToString());
                }
            }

            return _guid;
        }
    }
}
