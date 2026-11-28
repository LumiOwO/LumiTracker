using LumiTracker.Core.Decks;

namespace LumiTracker.Models
{
    public sealed class DeckPresentationStore(DeckRepository repository)
    {
        private readonly Dictionary<Guid, BuildStats> builds = [];
        public DeckRepository Repository { get; } = repository;

        public BuildStats Create(BuildEdit? edit)
        {
            var candidate = BuildStats.Create(edit, Repository);
            if (edit == null)
            {
                return candidate;
            }
            if (builds.TryGetValue(candidate.Guid, out var existing))
            {
                return existing;
            }
            builds.Add(candidate.Guid, candidate);
            return candidate;
        }
    }

    internal static class DeckPresentationMapper
    {
        public static BuildEdit ToEdit(BuildEditData data, DeckInfo owner) => new(owner)
        {
            ShareCode = data.ShareCode,
            Name = data.Name,
            CreatedAt = data.CreatedAt,
        };

        public static DeckInfo ToInfo(DeckInfoData data)
        {
            var info = new DeckInfo
            {
                LastModified = data.LastModified,
                CurrentVersionIndex = data.CurrentVersionIndex,
                IncludeAllBuildVersions = data.IncludeAllBuildVersions,
                HideRecordsBeforeImport = data.HideRecordsBeforeImport,
            };
            info.Edit = ToEdit(data, info);
            info.EditVersions = data.EditVersions == null ? null : new(data.EditVersions.Select(x => ToEdit(x, info)));
            return info;
        }

        public static DeckInfoData ToData(DeckInfo info) => new()
        {
            ShareCode = info.Edit.ShareCode,
            Name = info.Edit.Name,
            CreatedAt = info.Edit.CreatedAt,
            LastModified = info.LastModified,
            CurrentVersionIndex = info.CurrentVersionIndex,
            IncludeAllBuildVersions = info.IncludeAllBuildVersions,
            HideRecordsBeforeImport = info.HideRecordsBeforeImport,
            EditVersions = info.EditVersions?.Select(x => new BuildEditData
            {
                ShareCode = x.ShareCode,
                Name = x.Name,
                CreatedAt = x.CreatedAt,
            }).ToList(),
        };

        public static DuelRecordData ToData(DuelRecord record) => new()
        {
            IsWin = record.IsWin,
            Duration = record.Duration,
            Rounds = record.Rounds,
            EndTime = record.EndTime,
            OpCharacters = record.OpCharacters.ToList(),
            StartingHand = record.StartingHand.ToList(),
            StartsFirst = record.StartsFirst,
            Expired = record.Expired,
        };

        public static DuelRecord ToRecord(DuelRecordData record) => new(-1, -1, -1)
        {
            IsWin = record.IsWin,
            Duration = record.Duration,
            Rounds = record.Rounds,
            EndTime = record.EndTime,
            OpCharacters = record.OpCharacters.ToList(),
            StartingHand = record.StartingHand.ToList(),
            StartsFirst = record.StartsFirst,
            Expired = record.Expired,
        };

        public static MatchupStats ToStats(MatchupStatsData stats) => new(-1, -1, -1)
        {
            Wins = stats.Wins,
            Totals = stats.Totals,
            AvgRounds = stats.AvgRounds,
            AvgDuration = stats.AvgDuration,
            OpCharacters = stats.OpCharacters.ToList(),
        };
    }
}
