using LumiTracker.Config;
using Newtonsoft.Json;
using System.Globalization;

namespace LumiTracker.Core.Decks
{
    public sealed class DeckDateTimeConverter : JsonConverter<DateTime>
    {
        public static DateTime MinTime => new(2024, 10, 31);

        public override void WriteJson(JsonWriter writer, DateTime value, JsonSerializer serializer)
        {
            writer.WriteValue(value.ToString("yyyy/MM/dd HH:mm:ss", CultureInfo.InvariantCulture));
        }

        public override DateTime ReadJson(JsonReader reader, Type objectType, DateTime existingValue,
            bool hasExistingValue, JsonSerializer serializer)
        {
            DateTime fallback = hasExistingValue ? existingValue : MinTime;
            return reader.Value != null && DateTime.TryParseExact(reader.Value.ToString(),
                "yyyy/MM/dd HH:mm:ss", CultureInfo.InvariantCulture, DateTimeStyles.None, out var date)
                ? date : fallback;
        }
    }

    [JsonObject(MemberSerialization.OptIn)]
    public class BuildEditData
    {
        [JsonProperty("sharecode", Order = 0)] public string ShareCode { get; set; } = "";
        [JsonProperty("name", Order = 1, NullValueHandling = NullValueHandling.Ignore)] public string? Name { get; set; }
        [JsonProperty("created_at", Order = 2)]
        [JsonConverter(typeof(DeckDateTimeConverter))]
        public DateTime CreatedAt { get; set; } = DeckDateTimeConverter.MinTime;
    }

    [JsonObject(MemberSerialization.OptIn)]
    public sealed class DeckInfoData : BuildEditData
    {
        [JsonProperty("last_modified", Order = 3)]
        [JsonConverter(typeof(DeckDateTimeConverter))]
        public DateTime LastModified { get; set; } = DeckDateTimeConverter.MinTime;
        [JsonProperty("edits", Order = 4, NullValueHandling = NullValueHandling.Ignore)] public List<BuildEditData>? EditVersions { get; set; }
        [JsonProperty("current", Order = 5, NullValueHandling = NullValueHandling.Ignore)] public int? CurrentVersionIndex { get; set; }
        [JsonProperty("all_versions", Order = 6, NullValueHandling = NullValueHandling.Ignore)] public bool? IncludeAllBuildVersions { get; set; }
        [JsonProperty("hide_expired", Order = 7, NullValueHandling = NullValueHandling.Ignore)] public bool? HideRecordsBeforeImport { get; set; }
    }

    [JsonObject(MemberSerialization.OptIn)]
    public sealed class DuelRecordData
    {
        [JsonProperty("win")] public bool IsWin { get; set; }
        [JsonProperty("duration")] public double Duration { get; set; }
        [JsonProperty("rounds")] public int Rounds { get; set; }
        [JsonProperty("endtime")]
        [JsonConverter(typeof(DeckDateTimeConverter))]
        public DateTime EndTime { get; set; } = DeckDateTimeConverter.MinTime;
        [JsonProperty("op")] public List<int> OpCharacters { get; set; } = [-1, -1, -1];
        [JsonProperty("starting_hand")] public List<int> StartingHand { get; set; } = [];
        [JsonProperty("starts_first", NullValueHandling = NullValueHandling.Ignore)] public bool? StartsFirst { get; set; }
        public bool Expired { get; set; }
    }

    [JsonObject(MemberSerialization.OptIn)]
    public sealed class DeckBuildData
    {
        [JsonProperty("sharecode")] public string ShareCode { get; set; } = "";
        [JsonProperty("guid")] public Guid Guid { get; set; }
        public int[] Cards { get; set; } = [];
        public List<DuelRecordData> Records { get; set; } = [];
    }

    public sealed record MatchupStatsData(int Wins, int Totals, double AvgRounds, double AvgDuration,
        IReadOnlyList<int> OpCharacters)
    {
        public double WinRate => (double)Wins / Math.Max(Totals, 1);
        public string Key => DeckCoreUtils.CharacterIdsToKey(OpCharacters.ToList());
    }

    public sealed record DeckStatsResult(IReadOnlyList<MatchupStatsData> All,
        IReadOnlyList<MatchupStatsData> AfterImport, MatchupStatsData Summary, MatchupStatsData SummaryAfterImport);

    public static class DeckStatsCalculator
    {
        public static DeckStatsResult Calculate(IEnumerable<DuelRecordData> records, DateTime importedAt)
        {
            var all = records.ToArray();
            var after = all.Where(x => x.EndTime > importedAt && !x.Expired).ToArray();
            return new(Group(all), Group(after), Summarize(all, [-1, -1, -1]), Summarize(after, [-1, -1, -1]));
        }

        private static MatchupStatsData Summarize(DuelRecordData[] records, IReadOnlyList<int> characters)
        {
            return new(records.Count(x => x.IsWin), records.Length,
                records.Length == 0 ? 0 : records.Average(x => x.Rounds),
                records.Length == 0 ? 0 : records.Average(x => x.Duration), characters);
        }

        private static IReadOnlyList<MatchupStatsData> Group(DuelRecordData[] records)
        {
            return records.GroupBy(x => DeckCoreUtils.CharacterIdsToKey(x.OpCharacters))
                .Select(x => Summarize(x.ToArray(), x.First().OpCharacters.ToArray()))
                .OrderBy(x => x.Key == DeckCoreUtils.UnknownCharactersKey)
                .ThenByDescending(x => x.Totals).ThenBy(x => x.Key, StringComparer.Ordinal).ToArray();
        }
    }
}
