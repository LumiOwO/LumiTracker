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
        public CardCollection MyHand { get; } = new(ECardSortType.Default);
        public CardCollection MyTuned { get; } = new(ECardSortType.TimestampDescending);
        public CardCollection MyDiscarded { get; } = new(ECardSortType.TimestampDescending);
        public CardCollection MyTunedAndDiscarded { get; } = new(ECardSortType.TimestampDescending);
        public int UnknownHandConsumed { get; private set; }
        public int MyHandCount => Math.Max(0, MyHand.Count - UnknownHandConsumed);
        public int UnknownDeckConsumed { get; private set; }
        public int MyInDeckCount => Math.Max(0, MyInDeck.Count - UnknownDeckConsumed);
        public CardCollection OpInDeck { get; } = new();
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
            MyHand.Reset();
            MyTuned.Reset();
            MyDiscarded.Reset();
            MyTunedAndDiscarded.Reset();
            UnknownHandConsumed = 0;
            UnknownDeckConsumed = 0;
            MyInDeck.Reset(started ? Enumerable.Repeat(-1, 30) : []);
            OpInDeck.Reset();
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
                    if (message.Data.TryGetValue("mid_match", out var midMatch)
                        && midMatch.Type == JTokenType.Boolean && midMatch.Value<bool>())
                    {
                        TrackingIncomplete = true;
                    }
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
                    ConsumeFromHand([message.Data["card_id"].Value<int>()]);
                    break;
                case EGameEvent.OpPlayed:
                    OpPlayed.Add(message.Data["card_id"].Value<int>());
                    break;
                case EGameEvent.OpCreateDeck:
                    OpInDeck.Add(Cards());
                    break;
                case EGameEvent.MyDrawn:
                    var drawn = Cards();
                    deckChanges.Add((false, drawn));
                    RemoveFromDeck(drawn);
                    TrackedCards.Remove(drawn.Where(tracked.Contains));
                    MyHand.Add(drawn);
                    break;
                case EGameEvent.MyCreateHand:
                    MyHand.Add(Cards());
                    break;
                case EGameEvent.MyDiscard:
                    var discarded = Cards();
                    string reason = message.Data.TryGetValue("reason", out var r) ? r.Value<string>() ?? "effect" : "effect";
                    ConsumeFromHand(discarded);
                    (string.Equals(reason, "tuned", StringComparison.OrdinalIgnoreCase) ? MyTuned : MyDiscarded).Add(discarded);
                    MyTunedAndDiscarded.Add(discarded);
                    break;
                case EGameEvent.MyCreateDeck:
                    var created = Cards();
                    deckChanges.Add((true, created));
                    MyInDeck.Add(created);
                    TrackedCards.Add(created.Where(tracked.Contains));
                    if (message.Data.TryGetValue("from_hand", out var fromHand) && fromHand.Value<bool>())
                    {
                        ConsumeFromHand(created);
                    }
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
                    UnknownDeckConsumed = 0;
                    foreach (var change in deckChanges)
                    {
                        if (change.Created)
                        {
                            MyInDeck.Add(change.Cards);
                        }
                        else
                        {
                            RemoveFromDeck(change.Cards);
                        }
                    }
                    InitialDeckApplied = true;
                    break;
            }
        }

        private void RemoveFromDeck(IEnumerable<int> cards)
        {
            foreach (int card in cards)
            {
                if (card >= 0 || MyInDeck[-1] > 0)
                {
                    MyInDeck.Remove(card);
                }
                else if (MyInDeckCount > 0)
                {
                    UnknownDeckConsumed++;
                    TrackingIncomplete = true;
                }
                if (UnknownDeckConsumed > 0 && MyInDeck.Count <= UnknownDeckConsumed)
                {
                    MyInDeck.Reset();
                    UnknownDeckConsumed = 0;
                }
            }
        }

        public void ConsumeFromHand(IEnumerable<int> cards)
        {
            foreach (int card in cards)
            {
                if (card >= 0 || MyHand[-1] > 0)
                {
                    MyHand.Remove(card);
                }
                else if (MyHand.Count == 1 && UnknownHandConsumed == 0)
                {
                    MyHand.Remove(MyHand.Cards[0].Key);
                }
                else if (MyHandCount > 0)
                {
                    UnknownHandConsumed++;
                    TrackingIncomplete = true;
                }
                if (UnknownHandConsumed > 0 && MyHand.Count <= UnknownHandConsumed)
                {
                    MyHand.Reset();
                    UnknownHandConsumed = 0;
                }
            }
        }
    }
}
