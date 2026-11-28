using LumiTracker.Config;
using System.Globalization;
using Newtonsoft.Json.Linq;
using System.Security.Cryptography;

namespace LumiTracker.Core.Decks
{
    public static class DeckCoreUtils
    {
        public static int[]? DecodeShareCode(string sharecode)
        {
            try
            {
                return DecodeShareCodeCore(sharecode);
            }
            catch (FormatException)
            {
                return null;
            }
        }
        private static int[]? DecodeShareCodeCore(string sharecode)
        {

            byte[]? code = null;
            code = Convert.FromBase64String(sharecode);
            if (code.Length != 51)
            {
                return null;
            }
            const int LENGTH = 50;
            byte key = code[LENGTH];
            for (int i = 0; i < LENGTH; i++)
            {
                code[i] -= key;
            }
            byte[] swapped = new byte[LENGTH];
            for (int i = 0; i < LENGTH; i++)
            {
                int idx = i / 2 + (((i & 0x1) != 0) ? (LENGTH / 2) : 0);
                swapped[idx] = code[i];
            }
            const int NUM_CARDS = 33;
            int[] ids = new int[NUM_CARDS];
            var shareToInternal = Configuration.Database["share_to_internal"]!;

            int bitIndex = 0;
            for (int i = 0; i < NUM_CARDS; i++, bitIndex += 12)
            {
                int byteIndex = bitIndex >> 3;  // bitIndex / 8;
                int bitOffset = bitIndex & 0x7; // bitIndex % 8;
                int curByte = swapped[byteIndex];
                int nextByte = swapped[byteIndex + 1];

                int shareId = 0;
                if (bitOffset == 0)
                {
                    shareId = (curByte << 4 | nextByte >> 4) & 0xfff;
                }
                else
                {
                    shareId = ((curByte & 0x0f) << 8 | nextByte) & 0xfff;
                }
                ids[i] = shareId;
            }
            for (int i = 0; i < NUM_CARDS; i++)
            {
                int shareId = ids[i];
                if (shareId < 0 || shareId >= shareToInternal.Count())
                {
                    continue;
                }
                JToken? jId = shareToInternal[ids[i]];
                if (jId == null)
                {
                    continue;
                }

                int id = jId.ToObject<int>();
                if (id < 0)
                {
                    id = (-id) - 1;
                }
                else
                {
                    id = id - 1;
                }
                ids[i] = id;
            }

            return ids;
        }

        public static int CharacterCompare(int aCharacterId, int bCharacterId, bool isTalent = false)
        {
            bool aInvalid = (aCharacterId < 0 || aCharacterId >= (int)ECharacterCard.NumCharacters);
            bool bInvalid = (bCharacterId < 0 || bCharacterId >= (int)ECharacterCard.NumCharacters);
            if (aInvalid && bInvalid)
            {
                return aCharacterId.CompareTo(bCharacterId);
            }
            else if (aInvalid)
            {
                return 1;
            }
            else if (bInvalid)
            {
                return -1;
            }

            var characters = Configuration.Database["characters"]!;
            var aInfo = characters[aCharacterId]!;
            var bInfo = characters[bCharacterId]!;
            bool aIsMonster = aInfo["is_monster"]!.ToObject<bool>();
            bool bIsMonster = bInfo["is_monster"]!.ToObject<bool>();
            if (aIsMonster != bIsMonster)
            {
                return aIsMonster.CompareTo(bIsMonster);
            }
            EElementType aElement = aInfo["element"]!.ToObject<EElementType>();
            EElementType bElement = bInfo["element"]!.ToObject<EElementType>();
            if (aElement != bElement)
            {
                return aElement.CompareTo(bElement);
            }
            if (isTalent)
            {
                if (aCharacterId == (int)ECharacterCard.Lynette && bCharacterId == (int)ECharacterCard.Wanderer)
                {
                    return -1;
                }
                else if (aCharacterId == (int)ECharacterCard.Wanderer && bCharacterId == (int)ECharacterCard.Lynette)
                {
                    return 1;
                }
            }
            else
            {
                if (aCharacterId == (int)ECharacterCard.Sayu && bCharacterId == (int)ECharacterCard.Lynette)
                {
                    return -1;
                }
                else if (aCharacterId == (int)ECharacterCard.Lynette && bCharacterId == (int)ECharacterCard.Sayu)
                {
                    return 1;
                }
            }
            return aCharacterId.CompareTo(bCharacterId);
        }

        public static int ActionCardCompare(int aCardId, int bCardId)
        {
            bool aInvalid = (aCardId < 0 || aCardId >= (int)EActionCard.NumActions);
            bool bInvalid = (bCardId < 0 || bCardId >= (int)EActionCard.NumActions);
            if (aInvalid && bInvalid)
            {
                return aCardId.CompareTo(bCardId);
            }
            else if (aInvalid)
            {
                return 1;
            }
            else if (bInvalid)
            {
                return -1;
            }

            var actions = Configuration.Database["actions"]!;
            var aInfo = actions[aCardId]!;
            var bInfo = actions[bCardId]!;
            EActionCardType aType = aInfo["type"]!.ToObject<EActionCardType>();
            EActionCardType bType = bInfo["type"]!.ToObject<EActionCardType>();
            if (aType != bType)
            {
                return aType.CompareTo(bType);
            }
            if (aType == EActionCardType.Talent)
            {
                return TalentCompare(aCardId, bCardId);
            }
            else if (aType == EActionCardType.Artifact)
            {
                return ArtifactCompare(aCardId, bCardId);
            }
            else if (aType == EActionCardType.Event)
            {
                return EventCompare(aCardId, bCardId);
            }
            else
            {
                return aCardId.CompareTo(bCardId);
            }
        }

        public static int TalentCompare(int aCardId, int bCardId)
        {
            var talentToCharacter = Configuration.Database["talent_to_character"]!;
            int aCharacterId = talentToCharacter[$"{aCardId}"]!.ToObject<int>();
            int bCharacterId = talentToCharacter[$"{bCardId}"]!.ToObject<int>();
            int result = CharacterCompare(aCharacterId, bCharacterId, isTalent: true);
            if (result != 0)
            {
                return result;
            }
            else
            {
                return aCardId.CompareTo(bCardId);
            }
        }

        public static int ArtifactCompare(int aCardId, int bCardId)
        {
            var artifactsOrder = Configuration.Database["artifacts_order"]!;
            int a = artifactsOrder[$"{aCardId}"]!.ToObject<int>();
            int b = artifactsOrder[$"{bCardId}"]!.ToObject<int>();
            return a.CompareTo(b);
        }

        public static int EventCompare(int aCardId, int bCardId)
        {
            float a = RemapEventTypeCardId(aCardId);
            float b = RemapEventTypeCardId(bCardId);
            return a.CompareTo(b);
        }

        private static float RemapEventTypeCardId(int id)
        {
            return (EActionCard)id switch
            {
                EActionCard.CountdownToTheShow2 => (float)EActionCard.CountdownToTheShow3 + 0.1f,
                EActionCard.CountdownToTheShow1 => (float)EActionCard.CountdownToTheShow3 + 0.2f,
                EActionCard.TheShowBegins       => (float)EActionCard.CountdownToTheShow3 + 0.3f,
                _ => (float)id,
            };
        }

        public static readonly string UnknownCharactersKey = "#Unknown";
        public static string CharacterIdsToKey(List<int> ids, bool ignoreOrder = true)
        {
            if (ids.Count != 3) return UnknownCharactersKey;
            foreach (var id in ids)
            {
                if (id < 0 || id >= (int)ECharacterCard.NumCharacters)
                {
                    return UnknownCharactersKey;
                }
            }

            if (ignoreOrder)
            {
                return "#" + string.Join(",", ids.OrderBy(x => x));
            }
            else
            {
                return "#" + string.Join(",", ids);
            }
        }

        public static string CharacterIdsToKey(int cid0, int cid1, int cid2, bool ignoreOrder = true)
        {
            return CharacterIdsToKey([cid0, cid1, cid2], ignoreOrder);
        }

        public static Guid DeckBuildGuid(int[]? cards, bool shouldSort = true)
        {
            if (cards == null || cards.Length != 33) return Guid.Empty;

            if (shouldSort)
            {
                cards = (int[])cards.Clone();
                Array.Sort(cards, 3, cards.Length - 3);
            }

            byte[] byteArray = cards.SelectMany(BitConverter.GetBytes).ToArray();
            using (MD5 md5 = MD5.Create())
            {
                byte[] hash = md5.ComputeHash(byteArray);
                return new Guid(hash);
            }
        }

        public static string GetActualDeckName(IReadOnlyList<int> characterIds, string? customName, Func<int, string> characterNameLookup)
        {
            return string.IsNullOrWhiteSpace(customName) ? string.Join("+", characterIds.Select(characterNameLookup)) : customName;
        }

        public static string EncodeShareCode(IReadOnlyList<int> cards, byte key = 0)
        {
            if (cards.Count != 33)
            {
                throw new ArgumentException("A deck must have 33 cards.", nameof(cards));
            }
            var mapping = Configuration.Database["share_to_internal"]!;
            byte[] packed = new byte[50];
            for (int i = 0; i < 33; i++)
            {
                int internalId = i < 3 ? -(cards[i] + 1) : cards[i] + 1;
                int shareId = Enumerable.Range(0, mapping.Count()).First(x => mapping[x]!.Value<int>() == internalId);
                int offset = i * 12 / 8;
                if ((i & 1) == 0)
                {
                    packed[offset] = (byte)(shareId >> 4);
                    packed[offset + 1] = (byte)((shareId & 15) << 4);
                }
                else
                {
                    packed[offset] |= (byte)(shareId >> 8);
                    packed[offset + 1] = (byte)shareId;
                }
            }
            byte[] encoded = new byte[51];
            for (int i = 0; i < 50; i++)
            {
                encoded[i] = unchecked((byte)(packed[i / 2 + ((i & 1) != 0 ? 25 : 0)] + key));
            }
            encoded[50] = key;
            return Convert.ToBase64String(encoded);
        }
    }
}
