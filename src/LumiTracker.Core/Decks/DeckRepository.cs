using LumiTracker.Config;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using Newtonsoft.Json.Serialization;
using System.Globalization;

namespace LumiTracker.Core.Decks
{
    public sealed class DeckRepository(IAppPaths paths) : IDisposable
    {
        public event Action<string, Exception>? ReadFailed;
        private readonly SemaphoreSlim gate = new(1, 1);
        private readonly JsonSerializerSettings settings = new()
        {
            NullValueHandling = NullValueHandling.Ignore,
            ObjectCreationHandling = ObjectCreationHandling.Replace,
            ContractResolver = new DeckContractResolver(File.Exists(paths.GuidFilePath)
                ? File.GetCreationTime(paths.GuidFilePath) : DeckDateTimeConverter.MinTime),
        };

        private sealed class DeckContractResolver(DateTime minimum) : DefaultContractResolver
        {
            protected override JsonObjectContract CreateObjectContract(Type type)
            {
                var contract = base.CreateObjectContract(type);
                if (type == typeof(DeckInfoData))
                {
                    contract.DefaultCreator = () => new DeckInfoData { CreatedAt = minimum, LastModified = minimum };
                }
                else if (type == typeof(BuildEditData))
                {
                    contract.DefaultCreator = () => new BuildEditData { CreatedAt = minimum };
                }
                else if (type == typeof(DuelRecordData))
                {
                    contract.DefaultCreator = () => new DuelRecordData { EndTime = minimum };
                }
                return contract;
            }
        }
        public DeckRepository(AppEnvironment environment) : this(environment.Paths)
        {
        }

        public async Task<IReadOnlyList<DeckInfoData>> LoadDecksAsync(CancellationToken ct = default)
        {
            await gate.WaitAsync(ct).ConfigureAwait(false);
            try
            {
                string path = Path.Combine(paths.ConfigDir, "decks.json");
                if (!File.Exists(path))
                {
                    return [];
                }
                var root = JObject.Parse(await File.ReadAllTextAsync(path, ct).ConfigureAwait(false));
                return root["decks"]?.ToObject<List<DeckInfoData>>(JsonSerializer.Create(settings)) ?? [];
            }
            finally
            {
                gate.Release();
            }
        }

        public async Task SaveDecksAsync(IEnumerable<DeckInfoData> decks, CancellationToken ct = default)
        {
            string json = JsonConvert.SerializeObject(new { decks }, Formatting.Indented, settings);
            await gate.WaitAsync(ct).ConfigureAwait(false);
            try
            {
                await WriteAtomicAsync(Path.Combine(paths.ConfigDir, "decks.json"), json, ct).ConfigureAwait(false);
            }
            finally
            {
                gate.Release();
            }
        }

        public async Task<DeckBuildData?> LoadBuildAsync(Guid guid, CancellationToken ct = default)
        {
            await gate.WaitAsync(ct).ConfigureAwait(false);
            try
            {
                string dir = Path.Combine(paths.DeckBuildsDir, guid.ToString("D"));
                string meta = Path.Combine(dir, "meta.json");
                if (!Directory.Exists(dir))
                {
                    return null;
                }
                var build = new DeckBuildData { Guid = guid };
                if (File.Exists(meta))
                {
                    try
                    {
                        build = JsonConvert.DeserializeObject<DeckBuildData>(await File.ReadAllTextAsync(meta, ct).ConfigureAwait(false), settings)
                            ?? throw new JsonException("Invalid build metadata.");
                    }
                    catch (Exception ex) when (ex is JsonException or IOException or UnauthorizedAccessException)
                    {
                        ReadFailed?.Invoke(meta, ex);
                    }
                }
                foreach (string path in Directory.EnumerateFiles(dir, "*.json").Order(StringComparer.Ordinal))
                {
                    string name = Path.GetFileName(path);
                    if (name.Length != 11 || !name.AsSpan(0, 6).ToArray().All(x => x >= '0' && x <= '9'))
                    {
                        continue;
                    }
                    try
                    {
                        string json = await File.ReadAllTextAsync(path, ct).ConfigureAwait(false);
                        var records = string.IsNullOrWhiteSpace(json) ? []
                            : JsonConvert.DeserializeObject<List<DuelRecordData>>(json, settings);
                        build.Records.AddRange(records ?? []);
                    }
                    catch (Exception ex) when (ex is JsonException or IOException or UnauthorizedAccessException)
                    {
                        ReadFailed?.Invoke(path, ex);
                    }
                }
                build.Records = build.Records.OrderByDescending(x => x.EndTime).ToList();
                return build;
            }
            finally
            {
                gate.Release();
            }
        }

        public async Task SaveRecordAsync(DeckBuildData build, DuelRecordData record, CancellationToken ct = default)
        {
            await gate.WaitAsync(ct).ConfigureAwait(false);
            try
            {
                string dir = Path.Combine(paths.DeckBuildsDir, build.Guid.ToString("D"));
                await WriteAtomicAsync(Path.Combine(dir, "meta.json"), JsonConvert.SerializeObject(build, Formatting.Indented, settings), ct).ConfigureAwait(false);
                string path = Path.Combine(dir, record.EndTime.ToString("yyyyMM", CultureInfo.InvariantCulture) + ".json");
                string json = File.Exists(path) ? await File.ReadAllTextAsync(path, ct).ConfigureAwait(false) : "";
                var records = string.IsNullOrWhiteSpace(json) ? []
                    : JsonConvert.DeserializeObject<List<DuelRecordData>>(json, settings) ?? [];
                records.Add(record);
                await WriteAtomicAsync(path, JsonConvert.SerializeObject(records, Formatting.Indented, settings), ct).ConfigureAwait(false);
            }
            finally
            {
                gate.Release();
            }
        }

        public async Task RemoveRecordAsync(Guid guid, DateTime endTime, CancellationToken ct = default)
        {
            await gate.WaitAsync(ct).ConfigureAwait(false);
            try
            {
                string path = Path.Combine(paths.DeckBuildsDir, guid.ToString("D"),
                    endTime.ToString("yyyyMM", CultureInfo.InvariantCulture) + ".json");
                if (!File.Exists(path))
                {
                    return;
                }
                string json = await File.ReadAllTextAsync(path, ct).ConfigureAwait(false);
                var records = string.IsNullOrWhiteSpace(json) ? []
                    : JsonConvert.DeserializeObject<List<DuelRecordData>>(json, settings) ?? [];
                int index = records.FindIndex(x => x.EndTime == endTime);
                if (index >= 0)
                {
                    records.RemoveAt(index);
                    await WriteAtomicAsync(path, JsonConvert.SerializeObject(records, Formatting.Indented, settings), ct)
                        .ConfigureAwait(false);
                }
            }
            finally
            {
                gate.Release();
            }
        }

        private static async Task WriteAtomicAsync(string path, string json, CancellationToken ct)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path)!);
            string pending = path + ".pending";
            try
            {
                await File.WriteAllTextAsync(pending, json, ct).ConfigureAwait(false);
                File.Move(pending, path, overwrite: true);
            }
            finally
            {
                if (File.Exists(pending))
                {
                    File.Delete(pending);
                }
            }
        }

        public void Dispose() => gate.Dispose();
    }
}
