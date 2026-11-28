using LumiTracker.Config;
using LumiTracker.Core.Decks;
using Microsoft.Extensions.Logging;

namespace LumiTracker.Models
{
    public class DeckUtils
    {
        public static readonly string UnknownCharactersKey = DeckCoreUtils.UnknownCharactersKey;
        public static int[]? DecodeShareCode(string sharecode) => DeckCoreUtils.DecodeShareCode(sharecode);
        public static string EncodeShareCode(IReadOnlyList<int> cards) => DeckCoreUtils.EncodeShareCode(cards);
        public static int CharacterCompare(int a, int b, bool is_talent = false) => DeckCoreUtils.CharacterCompare(a, b, is_talent);
        public static int ActionCardCompare(int a, int b) => DeckCoreUtils.ActionCardCompare(a, b);
        public static int TalentCompare(int a, int b) => DeckCoreUtils.TalentCompare(a, b);
        public static int ArtifactCompare(int a, int b) => DeckCoreUtils.ArtifactCompare(a, b);
        public static int EventCompare(int a, int b) => DeckCoreUtils.EventCompare(a, b);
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
        public static void SortingTest()
        {
            // action cards
            {
                // Step 1: Generate the range of integers
                List<int> numbers = new List<int>();
                for (int i = 0; i < (int)EActionCard.NumSharables; i++)
                {
                    numbers.Add(i);
                }

                // Step 2: Shuffle the integers randomly
                Random rng = new Random();
                int n = numbers.Count;
                while (n > 1)
                {
                    n--;
                    int k = rng.Next(n + 1);
                    int value = numbers[k];
                    numbers[k] = numbers[n];
                    numbers[n] = value;
                }

                // Step 3: Sort the shuffled integers with a custom comparison function
                numbers.Sort((a, b) => ActionCardCompare(a, b));

                // Output the sorted list
                string output = "";
                var actions = Configuration.Database["actions"]!;
                foreach (var number in numbers)
                {
                    output += $"{number}, {actions[number]!["zh-HANS"]!}\n";
                }
                Configuration.Logger.LogError(output);
            }

            // characters
            {
                // Step 1: Generate the range of integers
                List<int> numbers = new List<int>();
                for (int i = 0; i < (int)ECharacterCard.NumCharacters; i++)
                {
                    numbers.Add(i);
                }

                // Step 2: Shuffle the integers randomly
                Random rng = new Random();
                int n = numbers.Count;
                while (n > 1)
                {
                    n--;
                    int k = rng.Next(n + 1);
                    int value = numbers[k];
                    numbers[k] = numbers[n];
                    numbers[n] = value;
                }

                // Step 3: Sort the shuffled integers with a custom comparison function
                numbers.Sort((a, b) => CharacterCompare(a, b));

                // Output the sorted list
                string output = "";
                var characters = Configuration.Database["characters"]!;
                foreach (var number in numbers)
                {
                    output += $"{number}, {characters[number]!["zh-HANS"]!}\n";
                }
                Configuration.Logger.LogError(output);
            }
        }

    }
}
