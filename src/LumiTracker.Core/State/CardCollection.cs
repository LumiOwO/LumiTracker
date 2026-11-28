using LumiTracker.Core.Decks;

namespace LumiTracker.Core.State
{
    public enum ECardSortType
    {
        Default,
        TimestampDescending,
    }

    public sealed class CardCollection
    {
        private readonly Dictionary<int, int> counts = [];
        private readonly Dictionary<int, long> timestamps = [];
        private readonly Comparison<int> comparison;
        private long operation;
        public bool KeepZero { get; }
        public ECardSortType SortType { get; }
        public int Count => counts.Values.Sum();
        public int this[int card] => counts.GetValueOrDefault(card);
        public event Action<int>? RemovalOverflow;
        public IReadOnlyList<KeyValuePair<int, int>> Cards => counts.OrderBy(x => x.Key,
            Comparer<int>.Create((a, b) => SortType == ECardSortType.Default ? comparison(a, b)
                : timestamps[b] != timestamps[a] ? timestamps[b].CompareTo(timestamps[a]) : comparison(a, b))).ToArray();

        public CardCollection(ECardSortType sortType = ECardSortType.Default, bool keepZero = false,
            Comparison<int>? comparison = null)
        {
            SortType = sortType;
            KeepZero = keepZero;
            this.comparison = comparison ?? DeckCoreUtils.ActionCardCompare;
        }

        public void Reset(IEnumerable<int>? cards = null)
        {
            counts.Clear();
            timestamps.Clear();
            Add(cards ?? []);
        }

        public void Add(params int[] cards) => Add((IEnumerable<int>)cards);

        public void Add(IEnumerable<int> cards)
        {
            operation++;
            foreach (int card in cards)
            {
                counts[card] = this[card] + 1;
                timestamps[card] = operation;
            }
        }

        public void Remove(params int[] cards) => Remove((IEnumerable<int>)cards);

        public void Remove(IEnumerable<int> cards)
        {
            operation++;
            int missing = 0;
            foreach (int card in cards)
            {
                if (this[card] > 0)
                {
                    Decrement(card, forceRemoveZero: false);
                }
                else
                {
                    missing++;
                }
            }
            while (missing > 0 && this[-1] > 0)
            {
                Decrement(-1, forceRemoveZero: true);
                missing--;
            }
            if (missing > 0)
            {
                RemovalOverflow?.Invoke(missing);
            }
        }

        private void Decrement(int card, bool forceRemoveZero)
        {
            counts[card]--;
            timestamps[card] = operation;
            if (counts[card] == 0 && (!KeepZero || forceRemoveZero))
            {
                counts.Remove(card);
                timestamps.Remove(card);
            }
        }
    }
}
