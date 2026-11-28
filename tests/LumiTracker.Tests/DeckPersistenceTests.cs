using LumiTracker.Config;
using LumiTracker.Core.Decks;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System.Globalization;
using System.Security.Cryptography;
using Xunit;

namespace LumiTracker.Tests
{
    public sealed class DeckPersistenceTests
    {
        private const string DecksJson = """
            {"decks":[{"sharecode":"legacy-code","name":"Legacy deck","created_at":"2025/02/03 04:05:06",
            "last_modified":"2025/03/04 05:06:07","edits":[{"sharecode":"version-code","created_at":"2025/02/04 05:06:07"}],
            "current":1,"all_versions":true,"hide_expired":false}]}
            """;
        private const string MetaJson = """{"sharecode":"legacy-code","guid":"11111111-2222-4333-8444-555555555555"}""";
        private const string RecordsJson = """
            [{"win":true,"duration":125.5,"rounds":5,"endtime":"2025/02/04 05:06:07","op":[0,1,2],
            "starting_hand":[3,4,5,6,7]}]
            """;

        [Fact]
        public async Task LegacyFlattenedDeckMetaAndMonthlyHistoryRoundTrip()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            var paths = workspace.Paths();
            Directory.CreateDirectory(paths.ConfigDir);
            await File.WriteAllTextAsync(Path.Combine(paths.ConfigDir, "decks.json"), DecksJson);
            Guid guid = Guid.Parse("11111111-2222-4333-8444-555555555555");
            string dir = Path.Combine(paths.DeckBuildsDir, guid.ToString());
            Directory.CreateDirectory(dir);
            await File.WriteAllTextAsync(Path.Combine(dir, "meta.json"), MetaJson);
            await File.WriteAllTextAsync(Path.Combine(dir, "202502.json"), RecordsJson);
            await File.WriteAllTextAsync(Path.Combine(dir, "20250204.json"), "not monthly history");
            using var repository = new DeckRepository(paths);
            var decks = await repository.LoadDecksAsync();
            var deck = Assert.Single(decks);
            Assert.Equal("legacy-code", deck.ShareCode);
            Assert.Equal("version-code", Assert.Single(deck.EditVersions!).ShareCode);
            await repository.SaveDecksAsync(decks);
            string saved = await File.ReadAllTextAsync(Path.Combine(paths.ConfigDir, "decks.json"));
            Assert.True(JToken.DeepEquals(JObject.Parse(DecksJson),
                JObject.Parse(saved)), saved);
            var build = await repository.LoadBuildAsync(guid);
            Assert.NotNull(build);
            Assert.True(JToken.DeepEquals(JObject.Parse(MetaJson), JObject.Parse(JsonConvert.SerializeObject(build))));
            Assert.True(JToken.DeepEquals(JArray.Parse(RecordsJson), JArray.FromObject(build.Records)));
            var record = Assert.Single(build.Records);
            await repository.SaveRecordAsync(build, record);
            Assert.Equal(2, (await repository.LoadBuildAsync(guid))!.Records.Count);
            Assert.True(File.Exists(Path.Combine(dir, "202502.json")));
            Assert.True(JToken.DeepEquals(JObject.Parse(MetaJson), JObject.Parse(await File.ReadAllTextAsync(Path.Combine(dir, "meta.json")))));
        }

        [Fact]
        public async Task LegacyEmptyMonthAndMissingMetadataStillLoadAndAcceptRecords()
        {
            using var workspace = new TestWorkspace();
            using var repository = new DeckRepository(workspace.Paths());
            var build = new DeckBuildData { Guid = Guid.NewGuid(), ShareCode = "fixture" };
            string dir = Path.Combine(workspace.Paths().DeckBuildsDir, build.Guid.ToString("D"));
            Directory.CreateDirectory(dir);
            await File.WriteAllTextAsync(Path.Combine(dir, "202501.json"), "");
            await File.WriteAllTextAsync(Path.Combine(dir, "202502.json"), RecordsJson);
            await File.WriteAllTextAsync(Path.Combine(dir, "202503.json"), "invalid legacy month");
            var failures = new List<string>();
            repository.ReadFailed += (path, _) => failures.Add(Path.GetFileName(path));
            Assert.Single((await repository.LoadBuildAsync(build.Guid))!.Records);
            Assert.Equal(new[] { "202503.json" }, failures);
            await repository.SaveRecordAsync(build, new DuelRecordData { EndTime = new DateTime(2025, 1, 1) });
            Assert.Equal(2, (await repository.LoadBuildAsync(build.Guid))!.Records.Count);
        }

        [Fact]
        public async Task RemovingLastMonthlyRecordWritesAnEmptyArrayAndKeepsOtherMonths()
        {
            using var workspace = new TestWorkspace();
            using var repository = new DeckRepository(workspace.Paths());
            var build = new DeckBuildData { Guid = Guid.NewGuid(), ShareCode = "fixture" };
            var january = new DuelRecordData { EndTime = new DateTime(2025, 1, 31, 23, 59, 59) };
            var february = new DuelRecordData { EndTime = new DateTime(2025, 2, 1) };
            await repository.SaveRecordAsync(build, january);
            await repository.SaveRecordAsync(build, february);
            await repository.RemoveRecordAsync(build.Guid, january.EndTime);
            string month = Path.Combine(workspace.Paths().DeckBuildsDir, build.Guid.ToString("D"), "202501.json");
            Assert.Empty(JArray.Parse(await File.ReadAllTextAsync(month)));
            Assert.Equal(february.EndTime, Assert.Single((await repository.LoadBuildAsync(build.Guid))!.Records).EndTime);
            await repository.RemoveRecordAsync(build.Guid, january.EndTime);
            Assert.Single((await repository.LoadBuildAsync(build.Guid))!.Records);
        }

        [Fact]
        public async Task RepositoryDateDefaultsUseInjectedPathsWithoutGlobalEnvironment()
        {
            using var workspace = new TestWorkspace();
            Configuration.ResetForTesting();
            var paths = workspace.Paths();
            Directory.CreateDirectory(paths.ConfigDir);
            await File.WriteAllTextAsync(paths.GuidFilePath, Guid.NewGuid().ToString("D"));
            DateTime minimum = File.GetCreationTime(paths.GuidFilePath);
            await File.WriteAllTextAsync(Path.Combine(paths.ConfigDir, "decks.json"),
                """{"decks":[{"sharecode":"a","created_at":"bad","edits":[{"sharecode":"b"}]}]}""");
            using var repository = new DeckRepository(paths);
            var deck = Assert.Single(await repository.LoadDecksAsync());
            Assert.Equal(minimum, deck.CreatedAt);
            Assert.Equal(minimum, deck.LastModified);
            Assert.Equal(minimum, Assert.Single(deck.EditVersions!).CreatedAt);
            Assert.False(File.Exists(paths.LogFilePath));
        }

        [Fact]
        public void LegacyDateConverterExactFormatNullAndMalformedFallback()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            var edit = JsonConvert.DeserializeObject<BuildEditData>("""{"created_at":"2025/02/03 04:05:06"}""")!;
            Assert.Equal(new DateTime(2025, 2, 3, 4, 5, 6), edit.CreatedAt);
            Assert.Equal("2025/02/03 04:05:06", JObject.FromObject(edit).Value<string>("created_at"));
            var existing = edit.CreatedAt;
            JsonConvert.PopulateObject("""{"created_at":null}""", edit);
            Assert.Equal(existing, edit.CreatedAt);
            var legacySettings = new JsonSerializerSettings
            {
                Converters = { new CustomDateTimeConverter("yyyy/MM/dd HH:mm:ss") },
            };
            Assert.Equal(JsonConvert.SerializeObject(existing, legacySettings), JsonConvert.SerializeObject(existing,
                new JsonSerializerSettings { Converters = { new DeckDateTimeConverter() } }));
            JsonConvert.PopulateObject("""{"created_at":"bad"}""", edit);
            Assert.Equal(existing, edit.CreatedAt);
        }

        [Fact]
        public void GuidHashMatchesLegacySortAndByteOrderAndShareCodeRoundTrip()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            int[] cards = new[] { 0, 1, 2 }.Concat(Enumerable.Range(0, 30).Reverse()).ToArray();
            byte[] legacyBytes = cards.Take(3).Concat(cards.Skip(3).Order()).SelectMany(BitConverter.GetBytes).ToArray();
            Guid legacy = new(MD5.HashData(legacyBytes));
            Assert.Equal(legacy, DeckCoreUtils.DeckBuildGuid((int[])cards.Clone()));
            Assert.Equal(Guid.Empty, DeckCoreUtils.DeckBuildGuid([1, 2]));
            string code = DeckCoreUtils.EncodeShareCode(cards, 173);
            Assert.Equal(cards, DeckCoreUtils.DecodeShareCode(code));
            Assert.Equal("0+1+2", DeckCoreUtils.GetActualDeckName([0, 1, 2], null, x => x.ToString(CultureInfo.InvariantCulture)));
            Assert.Equal("custom", DeckCoreUtils.GetActualDeckName([0, 1, 2], "custom", _ => throw new Exception()));
        }

        [Fact]
        public async Task RepositorySerializesConcurrentAppendsAndStatsFilterExpired()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            using var repository = new DeckRepository(workspace.Paths());
            var build = new DeckBuildData { Guid = Guid.NewGuid(), ShareCode = "fixture" };
            DateTime imported = new(2025, 2, 3);
            var before = new DuelRecordData { EndTime = imported, IsWin = false, Rounds = 2, Duration = 60, OpCharacters = [0, 1, 2] };
            var after = new DuelRecordData { EndTime = imported.AddDays(1), IsWin = true, Rounds = 4, Duration = 120, OpCharacters = [2, 0, 1] };
            await Task.WhenAll(repository.SaveRecordAsync(build, before), repository.SaveRecordAsync(build, after));
            var loaded = await repository.LoadBuildAsync(build.Guid);
            var stats = DeckStatsCalculator.Calculate(loaded!.Records, imported);
            Assert.Equal(2, stats.Summary.Totals);
            Assert.Equal(1, stats.Summary.Wins);
            Assert.Equal(3, stats.Summary.AvgRounds);
            Assert.Equal(90, stats.Summary.AvgDuration);
            Assert.Equal(1, Assert.Single(stats.AfterImport).Totals);
            Assert.Equal(2, Assert.Single(stats.All).Totals);
            Assert.Equal(1, stats.SummaryAfterImport.WinRate);
            after.Expired = true;
            Assert.Equal(0, DeckStatsCalculator.Calculate([before, after], imported).SummaryAfterImport.Totals);
            using var independent = new DeckRepository(new AppPaths(EAppFlavor.Test, Path.Combine(workspace.Root, "other")));
            Assert.Empty(await independent.LoadDecksAsync());
            Assert.Null(await independent.LoadBuildAsync(build.Guid));
        }
    }
}
