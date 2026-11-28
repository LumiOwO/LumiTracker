using LumiTracker.Config;
using LumiTracker.Core.Abstractions;
using LumiTracker.Core.Protocol;
using LumiTracker.Core.State;
using Newtonsoft.Json.Linq;
using Xunit;

namespace LumiTracker.Tests
{
    public sealed class MatchEventCoordinatorTests
    {
        private sealed class Decks : IDeckSummaryProvider
        {
            public DeckSummarySnapshot GetSnapshot() => new([new DeckSummary([0, 1, 2],
                Enumerable.Repeat(10, 2).Concat(Enumerable.Range(11, 28)), "fixture")]);
        }

        private static GameEventMessage Message(EGameEvent type, params int[] cards) => new()
        {
            Event = type,
            Data = new() { ["cards"] = JArray.FromObject(cards) },
        };

        [Fact]
        public void InitialDeckPrecedesQueuedDrawDespiteDelayedUiDispatch()
        {
            var coordinator = new MatchEventCoordinator(new MatchSessionState([]), new Decks());
            var events = new List<EGameEvent>();
            var uiQueue = new Queue<Action>();
            coordinator.EventReceived += message =>
            {
                events.Add(message.Event);
                uiQueue.Enqueue(() => { });
                if (message.Event == EGameEvent.MyCharacters)
                {
                    coordinator.Process(Message(EGameEvent.MyDrawn, 10));
                }
            };
            coordinator.Process(Message(EGameEvent.GameStart));
            coordinator.Process(Message(EGameEvent.MyCharacters, 0, 1, 2));
            Assert.Equal(new[] { EGameEvent.GameStart, EGameEvent.MyCharacters, EGameEvent.InitialDeck, EGameEvent.MyDrawn }, events);
            Assert.Equal(4, uiQueue.Count);
            Assert.Equal(29, coordinator.State.MyInDeck.Count);
            Assert.Equal(1, coordinator.State.MyInDeck[10]);
        }

        [Theory]
        [InlineData(3, 4, 5)]
        [InlineData(-1, 1, 2)]
        public void UnmatchedOrUnknownCharactersNeverHoldGameplay(int a, int b, int c)
        {
            var coordinator = new MatchEventCoordinator(new MatchSessionState([]), new Decks());
            coordinator.Process(Message(EGameEvent.GameStart));
            coordinator.Process(Message(EGameEvent.MyCharacters, a, b, c));
            coordinator.Process(Message(EGameEvent.MyDrawn, 10, 11));
            Assert.False(coordinator.State.InitialDeckApplied);
            Assert.Equal(28, coordinator.State.MyInDeck[-1]);
        }

        [Fact]
        public void DrawBeforeCharactersLateDeckAndDuplicatePreserveHistory()
        {
            var coordinator = new MatchEventCoordinator(new MatchSessionState([99]), new Decks());
            coordinator.Process(Message(EGameEvent.GameStart));
            coordinator.Process(Message(EGameEvent.MyDrawn, 10, 11));
            coordinator.Process(new GameEventMessage { Event = EGameEvent.MyPlayed, Data = new() { ["card_id"] = 10 } });
            coordinator.Process(Message(EGameEvent.MyCreateDeck, 99, 98));
            Assert.Equal(30, coordinator.State.MyInDeck.Count);
            coordinator.Process(Message(EGameEvent.MyCharacters, 0, 1, 2));
            Assert.Equal(30, coordinator.State.MyInDeck.Count);
            Assert.Equal(1, coordinator.State.MyInDeck[10]);
            Assert.Equal(0, coordinator.State.MyInDeck[11]);
            Assert.Equal(1, coordinator.State.MyPlayed[10]);
            Assert.Equal(1, coordinator.State.TrackedCards[99]);
            Assert.Equal(0, coordinator.State.TrackedCards[98]);
            coordinator.Process(Message(EGameEvent.InitialDeck, 1, 2, 3));
            Assert.Equal(30, coordinator.State.MyInDeck.Count);
            Assert.Equal(1, coordinator.State.MyPlayed.Count);
        }

        [Fact]
        public void Stage1ARepresentativeTracePreservesDeckPlayedAndTrackedCounts()
        {
            var state = new MatchSessionState([99]);
            var coordinator = new MatchEventCoordinator(state, new Decks());
            string[] trace =
            [
                """{"type":"GameStart"}""",
                """{"type":"MyCharacters","cards":[0,1,2]}""",
                """{"type":"OpCharacters","cards":[3,4,5,-1,-1,-1]}""",
                """{"type":"MyDrawn","cards":[10,11,12,13,14]}""",
                """{"type":"Round","round":1}""",
                """{"type":"MyPlayed","card_id":10}""",
                """{"type":"OpPlayed","card_id":21}""",
                """{"type":"MyCreateDeck","cards":[99,99,98]}""",
                """{"type":"GameOver","win":true,"duration":90.5,"rounds":1,"endtime":"2026/01/02 03:04:05","op":[3,4,5],"starting_hand":[10,11,12,13,14],"starts_first":true}""",
            ];
            foreach (string line in trace.SkipLast(1))
            {
                coordinator.Process(JObject.Parse(line).ToObject<GameEventMessage>()!);
            }
            Assert.True(state.GameStarted);
            Assert.Equal(1, state.Round);
            Assert.Equal(28, state.MyInDeck.Count);
            Assert.Equal(1, state.MyInDeck[10]);
            Assert.Equal(0, state.MyInDeck[11]);
            Assert.Equal(1, state.MyPlayed[10]);
            Assert.Equal(1, state.OpPlayed[21]);
            Assert.Equal(2, state.TrackedCards[99]);
            Assert.Equal(0, state.TrackedCards[98]);
            Assert.Equal(new[] { 3, 4, 5, -1, -1, -1 }, state.OpCharacters);
            coordinator.Process(JObject.Parse(trace[^1]).ToObject<GameEventMessage>()!);
            Assert.False(state.GameStarted);
            Assert.Equal(0, state.Round);
            Assert.Equal(0, state.MyInDeck.Count);
            Assert.Equal(0, state.MyPlayed.Count);
            Assert.Equal(0, state.OpPlayed.Count);
            Assert.Equal(0, state.TrackedCards.Count);
        }

        [Fact]
        public void SnapshotOwnsCopiesOfMutableInputAndNewMatchResetsState()
        {
            int[] characters = [0, 1, 2];
            int[] actions = [10, 11];
            var summary = new DeckSummary(characters, actions, "test");
            var snapshot = new DeckSummarySnapshot([summary]);
            characters[0] = -1;
            actions[0] = -1;
            Assert.Same(summary, snapshot.Match([0, 1, 2]));
            Assert.Equal(10, summary.ActionCards[0]);
            var state = new MatchSessionState([]);
            state.Apply(Message(EGameEvent.GameStart));
            state.TrackingIncomplete = true;
            state.Apply(Message(EGameEvent.GameStart));
            Assert.False(state.TrackingIncomplete);
            Assert.Equal(30, state.MyInDeck.Count);
        }
    }
}
