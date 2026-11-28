using Newtonsoft.Json.Linq;

namespace LumiTracker.Config
{
    public sealed class AppConstants
    {
        public UpdateFeedConstants UpdateFeeds { get; }
        public string NoticesUrl { get; }
        public IReadOnlyList<EActionCard> TrackedCards { get; }

        private AppConstants(JObject data)
        {
            UpdateFeeds = new UpdateFeedConstants(data["update_feeds"] as JObject);
            NoticesUrl = ReadString(data["notices_url"], "https://gitee.com/LumiOwO/LumiTracker-Beta/raw/master/notices.md");
            EActionCard[] defaults =
            [
                EActionCard.CalledInForCleanup,
                EActionCard.UnderseaTreasure,
                EActionCard.AwakenMyKindred,
                EActionCard.ForbiddenKnowledge,
                EActionCard.BonecrunchersEnergyBlock,
                EActionCard.TaroumarusSavings,
            ];
            var cards = new List<EActionCard>();
            if (data["tracked_cards"] is JArray entries)
            {
                foreach (var entry in entries)
                {
                    if (entry.Type != JTokenType.String || !Enum.TryParse<EActionCard>(entry.Value<string>(), out var card)
                        || !Enum.IsDefined(card))
                    {
                        TrackedCards = Array.AsReadOnly(defaults);
                        return;
                    }
                    cards.Add(card);
                }
                TrackedCards = cards.AsReadOnly();
            }
            else
            {
                TrackedCards = Array.AsReadOnly(defaults);
            }
        }

        internal static string ReadString(JToken? token, string fallback)
        {
            return token?.Type == JTokenType.String && !string.IsNullOrWhiteSpace(token.Value<string>())
                ? token.Value<string>()! : fallback;
        }

        public static AppConstants Load(JObject data) => new(data);
    }
}
