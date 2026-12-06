using System.Globalization;
using LumiTracker.Config;
using Newtonsoft.Json.Linq;
using Xunit;

namespace LumiTracker.Tests
{
    public class GameVersionLocalizationTests
    {
        [Fact]
        public void GameVersionResourceExistsAndLocalizesAcrossAllCultures()
        {
            string? en = Lang.ResourceManager.GetString("GameVersion", CultureInfo.GetCultureInfo("en-US"));
            string? zh = Lang.ResourceManager.GetString("GameVersion", CultureInfo.GetCultureInfo("zh-HANS"));
            string? ja = Lang.ResourceManager.GetString("GameVersion", CultureInfo.GetCultureInfo("ja-JP"));

            Assert.False(string.IsNullOrWhiteSpace(en));
            Assert.False(string.IsNullOrWhiteSpace(zh));
            Assert.False(string.IsNullOrWhiteSpace(ja));
            Assert.NotEqual(en, zh);
            Assert.NotEqual(en, ja);
        }

        [Theory]
        [InlineData("7.2", "v7.2")]
        [InlineData("v7.2", "v7.2")]
        [InlineData("月之八", "月之八")]
        [InlineData(null, "")]
        public void FormatGameVersionHandlesNumericAndNamedVersions(string? raw, string expected)
        {
            Assert.Equal(expected, Configuration.FormatGameVersion(raw));
        }

        [Fact]
        public void GetDatabaseGameVersionHandlesPresentAndAbsentKeys()
        {
            var withVersion = new JObject { ["game_version"] = "7.2" };
            var withoutVersion = new JObject { ["characters"] = new JArray() };

            Assert.Equal("v7.2", Configuration.GetDatabaseGameVersion(withVersion));
            Assert.Equal(string.Empty, Configuration.GetDatabaseGameVersion(withoutVersion));
            Assert.Equal(string.Empty, Configuration.GetDatabaseGameVersion(null));
        }
    }
}
