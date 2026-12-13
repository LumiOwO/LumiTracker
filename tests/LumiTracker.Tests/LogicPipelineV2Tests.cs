using LumiTracker.Config;
using LumiTracker.Core.Layout;
using LumiTracker.Core.Protocol;
using LumiTracker.Core.State;
using LumiTracker.Watcher;
using Newtonsoft.Json.Linq;
using Xunit;

namespace LumiTracker.Tests
{
    public sealed class LogicPipelineV2Tests
    {
        private static GameEventMessage Cards(EGameEvent type, params int[] cards) => new()
        {
            Event = type,
            Data = new() { ["cards"] = JArray.FromObject(cards) },
        };

        [Fact]
        public void MidMatchStartMarksTrackingIncompleteAndNormalStartClearsIt()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            var state = new MatchSessionState([]);
            state.Apply(new() { Event = EGameEvent.GameStart, Data = new() { ["mid_match"] = true } });
            Assert.True(state.TrackingIncomplete);
            foreach (JToken value in new JToken[] { false, "true", 1, JValue.CreateNull() })
            {
                state.Apply(new() { Event = EGameEvent.GameStart, Data = new() { ["mid_match"] = value } });
                Assert.False(state.TrackingIncomplete);
            }
            state.Apply(new() { Event = EGameEvent.GameStart, Data = new() { ["mid_match"] = true } });
            state.Apply(new() { Event = EGameEvent.GameStart });
            Assert.False(state.TrackingIncomplete);
        }

        [Fact]
        public void HandTransitionsKeepDeckAndConsumedZonesSeparate()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            var state = new MatchSessionState([]);
            state.Reset(true);
            state.Apply(Cards(EGameEvent.MyDrawn, 0, 1, -1, -1, -1));
            Assert.Equal(25, state.MyInDeck.Count);
            Assert.Equal(5, state.MyHandCount);
            state.Apply(Cards(EGameEvent.MyCreateHand, 2));
            Assert.Equal(25, state.MyInDeck.Count);
            var returned = Cards(EGameEvent.MyCreateDeck, 1);
            returned.Data["from_hand"] = true;
            state.Apply(returned);
            state.Apply(Cards(EGameEvent.MyCreateDeck, 3));
            Assert.Equal(27, state.MyInDeck.Count);
            Assert.Equal(5, state.MyHandCount);
            state.Apply(new() { Event = EGameEvent.MyPlayed, Data = new() { ["card_id"] = 0 } });
            var tuning = Cards(EGameEvent.MyDiscard, -1);
            tuning.Data["reason"] = "TUNED";
            state.Apply(tuning);
            state.Apply(Cards(EGameEvent.MyDiscard, 2));
            Assert.Equal(2, state.MyHandCount);
            Assert.Equal(1, state.MyPlayed.Count);
            Assert.Equal(1, state.MyTuned.Count);
            Assert.Equal(1, state.MyDiscarded.Count);
            Assert.Equal(2, state.MyTunedAndDiscarded.Count);
            Assert.Equal(0, state.UnknownHandConsumed);
            state.Apply(new() { Event = EGameEvent.GameOver });
            Assert.Equal(0, state.MyHandCount);
            Assert.Equal(0, state.MyTuned.Count);
            Assert.Equal(0, state.MyDiscarded.Count);
            Assert.Equal(0, state.MyTunedAndDiscarded.Count);
        }

        [Fact]
        public void OpCreateDeckPopulatesOpInDeckWithoutDefaultThirtyUnknowns()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            var state = new MatchSessionState([]);
            state.Apply(new() { Event = EGameEvent.GameStart });
            Assert.Equal(30, state.MyInDeck.Count);
            Assert.Equal(0, state.OpInDeck.Count);
            state.Apply(Cards(EGameEvent.OpCreateDeck, 494, 494, 496));
            Assert.Equal(3, state.OpInDeck.Count);
            Assert.Equal(2, state.OpInDeck[494]);
            Assert.Equal(1, state.OpInDeck[496]);
            Assert.Equal(0, state.OpPlayed.Count);
            state.Apply(new() { Event = EGameEvent.OpPlayed, Data = new() { ["card_id"] = 494 } });
            Assert.Equal(3, state.OpInDeck.Count);
            Assert.Equal(1, state.OpPlayed.Count);
            state.Apply(new() { Event = EGameEvent.GameOver });
            Assert.Equal(0, state.OpInDeck.Count);
            Assert.Equal(0, state.OpPlayed.Count);
        }

        [Theory]
        [InlineData(true)]
        [InlineData(false)]
        public void UnknownStartingHandConsumesKnownDeckInEitherEventOrder(bool initialDeckFirst)
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            var state = new MatchSessionState([]);
            state.Reset(true);
            var initial = Cards(EGameEvent.InitialDeck, Enumerable.Range(0, 30).ToArray());
            if (initialDeckFirst)
            {
                state.Apply(initial);
            }
            state.Apply(Cards(EGameEvent.MyDrawn, 0, 1, -1, -1, -1));
            if (!initialDeckFirst)
            {
                state.Apply(initial);
            }
            Assert.Equal(25, state.MyInDeckCount);
            Assert.Equal(5, state.MyHandCount);
            Assert.Equal(3, state.UnknownDeckConsumed);
            Assert.True(state.TrackingIncomplete);
            state.Reset(true);
            Assert.Equal(30, state.MyInDeckCount);
            Assert.Equal(0, state.UnknownDeckConsumed);
            Assert.False(state.TrackingIncomplete);
        }

        [Fact]
        public void UnknownDeckConsumptionReplaysOnceAndReconcilesAtEmpty()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            var state = new MatchSessionState([]);
            state.Apply(Cards(EGameEvent.MyCreateDeck, 0, 1));
            state.Apply(Cards(EGameEvent.MyDrawn, -1));
            Assert.Equal(1, state.UnknownDeckConsumed);
            state.Apply(Cards(EGameEvent.InitialDeck, 2));
            Assert.Equal(2, state.MyInDeckCount);
            Assert.Equal(1, state.UnknownDeckConsumed);
            state.Apply(Cards(EGameEvent.MyDrawn, 0, 1));
            Assert.Equal(0, state.MyInDeckCount);
            Assert.Equal(0, state.MyInDeck.Count);
            Assert.Equal(0, state.UnknownDeckConsumed);
            state.Apply(Cards(EGameEvent.MyDrawn, -1));
            Assert.Equal(0, state.MyInDeckCount);
            Assert.Equal(0, state.UnknownDeckConsumed);
        }

        [Fact]
        public void UnknownConsumptionReconcilesWithoutGuessingAmongKnownCards()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            var state = new MatchSessionState([]);
            state.Apply(Cards(EGameEvent.MyCreateHand, 0, 1, 2));
            state.ConsumeFromHand([-1]);
            Assert.Equal(1, state.UnknownHandConsumed);
            Assert.Equal(2, state.MyHandCount);
            Assert.True(state.TrackingIncomplete);
            state.ConsumeFromHand([0, 1]);
            Assert.Equal(0, state.MyHandCount);
            Assert.Equal(0, state.MyHand.Count);
            Assert.Equal(0, state.UnknownHandConsumed);
            state.Apply(Cards(EGameEvent.MyCreateHand, 2));
            state.ConsumeFromHand([-1, -1]);
            Assert.Equal(0, state.MyHandCount);
            Assert.Equal(0, state.UnknownHandConsumed);
        }

        [Fact]
        public void NewTypedHooksForwardAndDetachWithDefaultDiscardReason()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            var backend = new GameEventHook();
            var hook = new GameEventHook();
            var discarded = new List<(int Card, string Reason)>();
            var created = new List<int>();
            hook.MyCardsDiscarded += (cards, reason) => discarded.Add((cards[0], reason));
            hook.MyCardsCreateHand += cards => created.AddRange(cards);
            hook.HookTo(backend);
            backend.ParseGameEventMessage(Cards(EGameEvent.MyDiscard, -1));
            var tuning = Cards(EGameEvent.MyDiscard, 1);
            tuning.Data["reason"] = "tuned";
            backend.ParseGameEventMessage(tuning);
            backend.ParseGameEventMessage(Cards(EGameEvent.MyCreateHand, 2));
            hook.UnhookFrom(backend);
            backend.ParseGameEventMessage(tuning);
            backend.ParseGameEventMessage(Cards(EGameEvent.MyCreateHand, 3));
            Assert.Equal(new[] { (-1, "effect"), (1, "tuned") }, discarded);
            Assert.Equal(new[] { 2 }, created);
        }

        [Fact]
        public void WaterFillingRedistributesSurplusAcrossAllExpandedZones()
        {
            Assert.Equal(new double[] { 10, 40, 40, 0, 10 },
                ExpandableListLayout.AllocateMaxHeights(100, 10, [true, true, true, false, true], [1, 20, 20, 50, 1]));
            Assert.Equal(new double[] { 0, 20, 0 },
                ExpandableListLayout.AllocateMaxHeights(100, 10, [true, true, false], [0, 2, 10]));
            Assert.Equal(new double[] { 0, 0 },
                ExpandableListLayout.AllocateMaxHeights(-10, 10, [true, true], [2, 3]));
            Assert.Empty(ExpandableListLayout.AllocateMaxHeights(100, 10, [], []));
            Assert.Throws<ArgumentException>(() => ExpandableListLayout.AllocateMaxHeights(100, 10, [true], []));
        }
    }
}
