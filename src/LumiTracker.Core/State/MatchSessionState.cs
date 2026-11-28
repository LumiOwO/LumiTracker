using LumiTracker.Config;
using LumiTracker.Core.Decks;
using LumiTracker.Core.Protocol;
using Newtonsoft.Json.Linq;

namespace LumiTracker.Core.State
{
    public sealed class MatchSessionState
    {
        private readonly HashSet<int> tracked;
        private readonly List<(bool Created, int[] Cards)> deckChanges = [];
        public CardCollection MyPlayed { get; } = new(ECardSortType.TimestampDescending);
        public CardCollection MyInDeck { get; } = new();
        public CardCollection OpPlayed { get; } = new(ECardSortType.TimestampDescending);
        public CardCollection TrackedCards { get; } = new(ECardSortType.TimestampDescending);
        public int Round { get; private set; }
        public bool GameStarted { get; private set; }
        public IReadOnlyList<int> MyCharacters { get; private set; } = [];
        public IReadOnlyList<int> OpCharacters { get; private set; } = [];
        public bool InitialDeckApplied { get; private set; }
        public bool TrackingIncomplete { get; set; }

        public MatchSessionState(AppConstants constants) : this(constants.TrackedCards.Select(x => (int)x))
        {
        }

        public MatchSessionState(IEnumerable<int> trackedCards)
        {
            tracked = trackedCards.ToHashSet();
        }

        public void Reset(bool started)
        {
            MyPlayed.Reset();
            MyInDeck.Reset(started ? Enumerable.Repeat(-1, 30) : []);
            OpPlayed.Reset();
            TrackedCards.Reset();
            deckChanges.Clear();
            MyCharacters = [];
            OpCharacters = [];
            Round = 0;
            GameStarted = started;
            InitialDeckApplied = false;
            TrackingIncomplete = false;
        }

        public void Apply(GameEventMessage message)
        {
            int[] Cards() => message.Data.TryGetValue("cards", out var value) ? value.ToObject<int[]>() ?? [] : [];
            switch (message.Event)
            {
                case EGameEvent.GameStart:
                    Reset(true);
                    break;
                case EGameEvent.GameOver:
                    Reset(false);
                    break;
                case EGameEvent.Round:
                    Round = message.Data["round"].Value<int>();
                    break;
                case EGameEvent.MyCharacters:
                    MyCharacters = Array.AsReadOnly(Cards());
                    break;
                case EGameEvent.OpCharacters:
                    OpCharacters = Array.AsReadOnly(Cards());
                    break;
                case EGameEvent.MyPlayed:
                    MyPlayed.Add(message.Data["card_id"].Value<int>());
                    break;
                case EGameEvent.OpPlayed:
                    OpPlayed.Add(message.Data["card_id"].Value<int>());
                    break;
                case EGameEvent.MyDrawn:
                    var drawn = Cards();
                    deckChanges.Add((false, drawn));
                    MyInDeck.Remove(drawn);
                    TrackedCards.Remove(drawn.Where(tracked.Contains));
                    break;
                case EGameEvent.MyCreateDeck:
                    var created = Cards();
                    deckChanges.Add((true, created));
                    MyInDeck.Add(created);
                    TrackedCards.Add(created.Where(tracked.Contains));
                    break;
                case EGameEvent.InitialDeck:
                    if (InitialDeckApplied)
                    {
                        break;
                    }
                    int[] initial = Cards();
                    if (initial.Length == 0 && message.Data.TryGetValue("sharecode", out var code))
                    {
                        initial = DeckCoreUtils.DecodeShareCode(code.Value<string>() ?? "")?.Skip(3).ToArray() ?? [];
                    }
                    if (initial.Length == 0)
                    {
                        break;
                    }
                    MyInDeck.Reset(initial);
                    foreach (var change in deckChanges)
                    {
                        if (change.Created)
                        {
                            MyInDeck.Add(change.Cards);
                        }
                        else
                        {
                            MyInDeck.Remove(change.Cards);
                        }
                    }
                    InitialDeckApplied = true;
                    break;
            }
        }
    }
}
