namespace LumiTracker.Core.Layout
{
    public static class ExpandableListLayout
    {
        public static double[] AllocateMaxHeights(double remainHeight, double cardItemHeight,
            ReadOnlySpan<bool> isExpanded, ReadOnlySpan<int> itemCounts)
        {
            if (isExpanded.Length != itemCounts.Length)
            {
                throw new ArgumentException("List dimensions must agree.");
            }
            ArgumentOutOfRangeException.ThrowIfNegative(cardItemHeight);
            if (!double.IsFinite(remainHeight) || !double.IsFinite(cardItemHeight))
            {
                throw new ArgumentOutOfRangeException(nameof(remainHeight));
            }
            double[] heights = new double[itemCounts.Length];
            var active = new List<int>();
            for (int i = 0; i < itemCounts.Length; i++)
            {
                ArgumentOutOfRangeException.ThrowIfNegative(itemCounts[i]);
                if (isExpanded[i])
                {
                    active.Add(i);
                }
            }
            double pool = Math.Max(0, remainHeight);
            while (active.Count > 0)
            {
                double fairShare = pool / active.Count;
                bool allocated = false;
                for (int i = active.Count - 1; i >= 0; i--)
                {
                    int index = active[i];
                    double needed = itemCounts[index] * cardItemHeight;
                    if (needed <= fairShare)
                    {
                        heights[index] = needed;
                        pool -= needed;
                        active.RemoveAt(i);
                        allocated = true;
                    }
                }
                if (!allocated)
                {
                    foreach (int index in active)
                    {
                        heights[index] = fairShare;
                    }
                    break;
                }
            }
            return heights;
        }
    }
}
