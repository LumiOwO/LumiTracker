using LumiTracker.Config;
using LumiTracker.Core.Decks;

namespace LumiTracker.Models
{
    public class DeckUtils
    {
        public static readonly string UnknownCharactersKey = DeckCoreUtils.UnknownCharactersKey;
        public static int[]? DecodeShareCode(string sharecode) => DeckCoreUtils.DecodeShareCode(sharecode);
        public static int ActionCardCompare(int a, int b) => DeckCoreUtils.ActionCardCompare(a, b);
        public static string CharacterIdsToKey(List<int> ids, bool ignoreOrder = true) => DeckCoreUtils.CharacterIdsToKey(ids, ignoreOrder);
        public static string CharacterIdsToKey(int a, int b, int c, bool ignoreOrder = true) => DeckCoreUtils.CharacterIdsToKey(a, b, c, ignoreOrder);

        public static Guid DeckBuildGuid(int[]? cards, bool should_sort = true)
        {
            if (cards?.Length == 33 && should_sort)
            {
                Array.Sort(cards, 3, 30);
            }
            return DeckCoreUtils.DeckBuildGuid(cards, false);
        }

        public static string GetActualDeckName(BuildStats stats)
        {
            return DeckCoreUtils.GetActualDeckName(stats.CharacterIds, stats.Edit.Name,
                id => Configuration.GetCharacterName(id, is_short: true));
        }
    }
}
