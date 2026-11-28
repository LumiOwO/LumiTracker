using LumiTracker.Core.State;
using Xunit;

namespace LumiTracker.Tests
{
    public sealed class CardCollectionTests
    {
        [Fact]
        public void UnknownFallbackExactPartialAndOverflow()
        {
            var cards = new CardCollection(comparison: (a, b) => a.CompareTo(b));
            int overflow = 0;
            cards.RemovalOverflow += n => overflow += n;
            cards.Reset([1, 1, -1, -1]);
            cards.Remove(1, 9);
            Assert.Equal(1, cards[1]);
            Assert.Equal(1, cards[-1]);
            Assert.Equal(2, cards.Count);
            cards.Remove(1, 9, 10);
            Assert.Equal(0, cards.Count);
            Assert.Empty(cards.Cards);
            Assert.Equal(1, overflow);
        }

        [Fact]
        public void KeepZeroPreservesKnownButUnknownFallbackIsRemoved()
        {
            var cards = new CardCollection(keepZero: true, comparison: (a, b) => a.CompareTo(b));
            cards.Add(1, 1, -1);
            cards.Remove(1, 1, 9);
            Assert.Equal(0, cards.Count);
            Assert.Equal(new KeyValuePair<int, int>(1, 0), Assert.Single(cards.Cards));
        }

        [Fact]
        public void DuplicateCountsAndTimestampTiesDoNotLoseCards()
        {
            var cards = new CardCollection(ECardSortType.TimestampDescending, comparison: (a, b) => a.CompareTo(b));
            cards.Add(3, 3, 2);
            Assert.Equal(new[] { 2, 3 }, cards.Cards.Select(x => x.Key));
            cards.Add(1);
            cards.Remove(3);
            Assert.Equal(new[] { 3, 1, 2 }, cards.Cards.Select(x => x.Key));
            Assert.Equal(3, cards.Count);
        }

        [Fact]
        public void DefaultSortingUsesActionCardOrdering()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            var cards = new CardCollection();
            cards.Add(-1, 20, 5, 0);
            var expected = new[] { -1, 20, 5, 0 };
            Array.Sort(expected, LumiTracker.Core.Decks.DeckCoreUtils.ActionCardCompare);
            Assert.Equal(expected, cards.Cards.Select(x => x.Key));
        }
    }
}
