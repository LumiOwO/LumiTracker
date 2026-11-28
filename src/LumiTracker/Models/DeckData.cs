using LumiTracker.Config;
using LumiTracker.Core.Decks;
using Microsoft.Extensions.Logging;
using System.Collections.ObjectModel;
using Newtonsoft.Json;
using Swordfish.NET.Collections;
using System.ComponentModel;
using System.Diagnostics;

namespace LumiTracker.Models
{
    public partial class BuildEdit : ObservableObject
    {
        [JsonProperty("sharecode")]
        [ObservableProperty]
        [property: JsonIgnore]
        private string _shareCode = "";

        [JsonProperty("name")]
        [ObservableProperty]
        [property: JsonIgnore]
        private string? _name = null;

        [JsonProperty("created_at")]
        [ObservableProperty]
        [property: JsonIgnore]
        [JsonConverter(typeof(CustomDateTimeConverter), "yyyy/MM/dd HH:mm:ss")]
        private DateTime _createdAt = CustomDateTimeConverter.MinTime;

        [property: JsonIgnore]
        public DeckInfo? Info { get; set; } = null;

        public BuildEdit(DeckInfo? info)
        {
            Info = info;
            // Subscribe to the PropertyChanged event
            PropertyChanged += OnPropertyChanged;
        }

        private void OnPropertyChanged(object? sender, PropertyChangedEventArgs e)
        {
            Info?.NotifyEditChanged();
        }
    }

    public partial class DeckInfo : ObservableObject
    {
        // Should be compatible with old format
        [ObservableProperty]
        [property: JsonIgnore]
        private BuildEdit _edit;

        [JsonProperty("last_modified")]
        [ObservableProperty]
        [property: JsonIgnore]
        [JsonConverter(typeof(CustomDateTimeConverter), "yyyy/MM/dd HH:mm:ss")]
        private DateTime _lastModified = CustomDateTimeConverter.MinTime;

        [JsonProperty("edits")]
        [ObservableProperty]
        [property: JsonIgnore]
        private ObservableCollection<BuildEdit>? _editVersions = null;

        [JsonProperty("current")]
        [ObservableProperty]
        [property: JsonIgnore]
        private int? _currentVersionIndex = null;

        [JsonProperty("all_versions")]
        [ObservableProperty]
        [property: JsonIgnore]
        private bool? _includeAllBuildVersions = null;

        [JsonProperty("hide_expired")]
        [ObservableProperty]
        [property: JsonIgnore]
        private bool? _hideRecordsBeforeImport = null;

        public DeckInfo()
        {
            _edit = new BuildEdit(this);
        }

        public void NotifyEditChanged()
        {
            OnPropertyChanged(nameof(Edit));
        }
    }

    public partial class MatchupStats : ObservableObject
    {
        [ObservableProperty]
        private int _wins = 0;
        [ObservableProperty]
        private int _totals = 0;
        [ObservableProperty]
        private double _avgRounds = 0;
        [ObservableProperty]
        private double _avgDuration = 0; // seconds
        [ObservableProperty]
        private List<int> _opCharacters = [-1, -1, -1];

        public string Key => DeckUtils.CharacterIdsToKey(OpCharacters, ignoreOrder: true);

        public MatchupStats(int cid0, int cid1, int cid2)
        {
            _opCharacters = [cid0, cid1, cid2];
        }

        /////////////////////
        // UI
        public double AvgDurationInMinutes => AvgDuration / 60.0; // Minutes

        public double WinRate => Math.Max(Wins, 0.0) / Math.Max(Totals, 1.0);

        partial void OnAvgDurationChanged(double oldValue, double newValue)
        {
            OnPropertyChanged(nameof(AvgDurationInMinutes));
        }

        partial void OnWinsChanged(int oldValue, int newValue)
        {
            OnPropertyChanged(nameof(WinRate));
        }

        partial void OnTotalsChanged(int oldValue, int newValue)
        {
            OnPropertyChanged(nameof(WinRate));
        }

        partial void OnOpCharactersChanged(List<int>? oldValue, List<int> newValue)
        {
            OnPropertyChanged(nameof(Key));
        }

        public void AddStats(MatchupStats other)
        {
            // For reference: Brute-force way
            // AvgRounds = ((AvgRounds * Totals) + (other.AvgRounds * other.Totals)) / (Totals + other.Totals);
            int totals      = Totals;
            int otherTotals = other.Totals;
            if (totals + otherTotals > 0)
            {
                double wAll     = 1.0 * totals      / (totals + otherTotals);
                double wOther   = 1.0 * otherTotals / (totals + otherTotals);
                AvgRounds   = AvgRounds   * wAll + other.AvgRounds   * wOther;
                AvgDuration = AvgDuration * wAll + other.AvgDuration * wOther;
            }
            else
            {
                AvgRounds   = 0;
                AvgDuration = 0;
            }

            Wins   += other.Wins;
            Totals += otherTotals;
        }

        public void RemoveStats(MatchupStats other)
        {
            // For reference: Brute-force way
            // AvgRounds = ((AvgRounds * Totals) - (other.AvgRounds * other.Totals)) / (Totals - other.Totals);
            int totals      = Totals;
            int otherTotals = other.Totals;
            if (totals - otherTotals > 0)
            {
                double wAll     = 1.0 * totals      / (totals - otherTotals);
                double wOther   = 1.0 * otherTotals / (totals - otherTotals);
                AvgRounds   = Math.Max(AvgRounds   * wAll - other.AvgRounds   * wOther, 0);
                AvgDuration = Math.Max(AvgDuration * wAll - other.AvgDuration * wOther, 0);
            }
            else
            {
                AvgRounds   = 0;
                AvgDuration = 0;
            }

            Wins   = Math.Max(Wins   - other.Wins , 0);
            Totals = Math.Max(totals - otherTotals, 0);
        }
    }

    public partial class DuelRecord : ObservableObject
    {
        [JsonProperty("win")]
        [ObservableProperty]
        [property: JsonIgnore]
        private bool _isWin = false;

        [JsonProperty("duration")]
        [ObservableProperty]
        [property: JsonIgnore]
        private double _duration = 0; // seconds

        [JsonProperty("rounds")]
        [ObservableProperty]
        [property: JsonIgnore]
        private int _rounds = 0;

        [JsonProperty("endtime")]
        [ObservableProperty]
        [property: JsonIgnore]
        [JsonConverter(typeof(CustomDateTimeConverter), "yyyy/MM/dd HH:mm:ss")]
        private DateTime _endTime = CustomDateTimeConverter.MinTime;

        [JsonProperty("op")]
        [ObservableProperty]
        [property: JsonIgnore]
        private List<int> _opCharacters = [-1, -1, -1];

        // TODO: add the following two fields into statistics
        [JsonProperty("starting_hand")]
        [ObservableProperty]
        [property: JsonIgnore]
        private List<int> _startingHand = [];

        [JsonProperty("starts_first")]
        [ObservableProperty]
        [property: JsonIgnore]
        private bool? _startsFirst = null;

        public DuelRecord(int cid0, int cid1, int cid2)
        {
            _opCharacters = [cid0, cid1, cid2];
        }

        /////////////////////
        // UI
        [property: JsonIgnore]
        public double DurationInMinutes => Duration / 60.0; // Minutes

        [ObservableProperty]
        [property: JsonIgnore]
        private bool _expired = false;

        partial void OnDurationChanged(double oldValue, double newValue)
        {
            OnPropertyChanged(nameof(DurationInMinutes));
        }

        public MatchupStats GetStats()
        {
            var cids = OpCharacters;
            return new MatchupStats(cids[0], cids[1], cids[2])
            {
                Wins         = IsWin ? 1 : 0,
                Totals       = 1,
                AvgRounds    = Rounds,
                AvgDuration  = Duration,
            };
        }
    }

    public enum ELoadState : int
    {
        NotLoaded,
        Loading,
        Loaded
    }

    public partial class BuildStats : ObservableObject
    {
        [ObservableProperty]
        public ELoadState _loadState = ELoadState.NotLoaded;
        public SemaphoreSlim LoadGate { get; } = new(1, 1);
        private readonly DeckRepository repository;
        public bool IsLoading => (LoadState == ELoadState.Loading);
        public bool IsLoaded => (LoadState == ELoadState.Loaded);

        partial void OnLoadStateChanged(ELoadState oldValue, ELoadState newValue)
        {
            OnPropertyChanged(nameof(IsLoading));
            OnPropertyChanged(nameof(IsLoaded));
        }

        /////////////////////////
        // These will be loaded when LoadState == ELoadState.Loaded
        public Guid Guid { get; set; } = Guid.Empty;

        public BuildEdit Edit { get; set; } // Must be init in constructor

        [ObservableProperty]
        private ObservableCollection<ActionCardView> _actionCards = [];

        [ObservableProperty]
        private List<int> _characterIds = [-1, -1, -1];

        public int[] Cards { get; set; } = [];

        [ObservableProperty]
        private ObservableCollection<DuelRecord> _duelRecords = [];

        private static readonly Comparer<MatchupStats> MatchupStatsComparer
            = Comparer<MatchupStats>.Create((x, y) =>
            {
                string x_key = x.Key;
                string y_key = y.Key;
                if (x_key == y_key) return 0;
                // Unknown matchup will be at the bottom
                if (x_key == DeckUtils.UnknownCharactersKey) return 1;
                if (y_key == DeckUtils.UnknownCharactersKey) return -1;

                if (x.Totals != y.Totals)
                {
                    // Descending
                    return -x.Totals.CompareTo(y.Totals);
                }
                else
                {
                    return x_key.CompareTo(y_key);
                }
            });

        [ObservableProperty]
        private ConcurrentObservableSortedSet<MatchupStats> _allMatchupStats = new (MatchupStatsComparer);

        [ObservableProperty]
        private MatchupStats _summary = new(-1, -1, -1);

        [ObservableProperty]
        private ConcurrentObservableSortedSet<MatchupStats> _matchupStatsAfterImport = new (MatchupStatsComparer);

        [ObservableProperty]
        private MatchupStats _summaryAfterImport = new(-1, -1, -1);

        private BuildStats(BuildEdit edit, Guid guid, int[] cards, DeckRepository repository)
        {
            this.repository = repository;
            Edit = edit;
            Guid = guid;
            Cards = cards;
            CharacterIds = new List<int>(cards[..3]);
        }

        private BuildStats(DeckRepository repository)
        {
            this.repository = repository;
            Edit = new BuildEdit(null) { ShareCode = "", CreatedAt = DateTime.MinValue };
        }

        public static BuildStats Create(BuildEdit? edit, DeckRepository repository)
        {
            if (edit == null)
            {
                // Empty BuildStats should not occupy guid
                return new BuildStats(repository);
            }

            Guid guid = Guid.Empty;
            int[]? cards = DeckUtils.DecodeShareCode(edit.ShareCode);
            if (cards == null)
            {
                Configuration.Logger.LogWarning($"[BuildStats::Create] Invalid share code: {edit.ShareCode}");
                cards = Enumerable.Repeat(-1, 33).ToArray();
                guid = new Guid("ffffffff-ffff-ffff-ffff-ffffffffffff");
            }
            else
            {
                guid = DeckUtils.DeckBuildGuid(cards);
                // Sort the cards into default order
                Array.Sort(cards, 3, 30,
                    Comparer<int>.Create((x, y) => DeckUtils.ActionCardCompare(x, y)));
            }
            Debug.Assert(guid != Guid.Empty);

            return new BuildStats(edit, guid, cards, repository);
        }

        public async Task LoadDataAsync()
        {
            // To column major
            ActionCardView[] views = new ActionCardView[30];
            for (int x = 0; x < 2; x++)
            {
                for (int y = 0; y < 15; y++)
                {
                    // transpose
                    int srcIdx = 3 + x * 15 + y;
                    int dstIdx = y * 2 + x;
                    views[dstIdx] = new ActionCardView(null, Cards[srcIdx], inGame: false);
                }
            }
            ActionCards = new ObservableCollection<ActionCardView>(views);

            var build = await repository.LoadBuildAsync(Guid);
            var records = build?.Records.Select(DeckPresentationMapper.ToRecord).ToList() ?? [];

            foreach (var record in records)
            {
                record.Expired = (record.EndTime <= Edit.CreatedAt);
            }
            SetRecords(records);
        }

        public void AddRecord(DuelRecord record)
        {
            DuelRecords.Insert(0, record);
            Recalculate();
        }

        public void RemoveRecord(DuelRecord record)
        {
            DuelRecords.Remove(record);
            Recalculate();
        }

        public void SetRecords(List<DuelRecord> records)
        {
            DuelRecords = new ObservableCollection<DuelRecord>(records.OrderByDescending(x => x.EndTime));
            Recalculate();
        }

        private void Recalculate()
        {
            var result = DeckStatsCalculator.Calculate(DuelRecords.Select(DeckPresentationMapper.ToData), Edit.CreatedAt);
            var all = new ConcurrentObservableSortedSet<MatchupStats>(MatchupStatsComparer);
            foreach (var stats in result.All)
            {
                all.Add(DeckPresentationMapper.ToStats(stats));
            }
            var after = new ConcurrentObservableSortedSet<MatchupStats>(MatchupStatsComparer);
            foreach (var stats in result.AfterImport)
            {
                after.Add(DeckPresentationMapper.ToStats(stats));
            }
            AllMatchupStats = all;
            MatchupStatsAfterImport = after;
            Summary = DeckPresentationMapper.ToStats(result.Summary);
            SummaryAfterImport = DeckPresentationMapper.ToStats(result.SummaryAfterImport);
        }
    }
}
