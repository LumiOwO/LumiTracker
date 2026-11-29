using LumiTracker.Config;
using Microsoft.Extensions.Logging;
using Newtonsoft.Json.Linq;
using Xunit;

namespace LumiTracker.Tests
{
    public class ConfigOverlayTests
    {
        [Theory]
        [InlineData(EClientType.Video, null, ECaptureType.WindowsCapture)]
        [InlineData(EClientType.Video, "invalid", ECaptureType.WindowsCapture)]
        [InlineData(EClientType.Video, "NumCaptureTypes", ECaptureType.WindowsCapture)]
        [InlineData(EClientType.Video, "BitBlt", ECaptureType.BitBlt)]
        [InlineData(EClientType.Video, "WindowsCapture", ECaptureType.WindowsCapture)]
        [InlineData(EClientType.YuanShen, null, ECaptureType.BitBlt)]
        [InlineData(EClientType.YuanShen, "WindowsCapture", ECaptureType.WindowsCapture)]
        [InlineData(EClientType.Global, "BitBlt", ECaptureType.BitBlt)]
        [InlineData(EClientType.CloudPC, "BitBlt", ECaptureType.WindowsCapture)]
        [InlineData(EClientType.CloudWeb, "BitBlt", ECaptureType.WindowsCapture)]
        public void CaptureDefaultsAndExplicitChoicesRespectClientCapabilities(
            EClientType client, string? preference, ECaptureType expected)
        {
            Assert.Equal(expected, EnumHelpers.ResolveCaptureType(client, preference));
        }

        [Fact]
        public void VideoPreferenceDoesNotReplaceGamePreference()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            Configuration.Set(EnumHelpers.GetCapturePreferenceKey(EClientType.YuanShen), "BitBlt");
            Assert.Equal(ECaptureType.WindowsCapture, EnumHelpers.ResolveCaptureType(EClientType.Video,
                Configuration.GetToken(EnumHelpers.GetCapturePreferenceKey(EClientType.Video))?.ToString()));
            Configuration.Set(EnumHelpers.GetCapturePreferenceKey(EClientType.Video), "WindowsCapture");
            Assert.Equal("BitBlt", Configuration.Get<string>("capture_type"));
            Assert.False(EnumHelpers.BitBltUnavailable(EClientType.Video));
        }

        [Fact]
        public void ShippedConfigurationContainsPublishedDefaultsOnly()
        {
            foreach (string name in new[] { "config.json", "obconfig.json" })
            {
                var config = JObject.Parse(File.ReadAllText(Path.Combine(TestWorkspace.RepoRoot, "assets", name)));
                Assert.Equal("Minimize", config.Value<string>("closing_behavior"));
                foreach (string key in new[] { "DEBUG", "DEBUG_SAVE", "debug_dir", "cards_dir" })
                {
                    Assert.False(config.ContainsKey(key), $"{name} contains development key {key}");
                }
                if (name == "config.json") Assert.False(config.Value<bool>("show_ui_outside"));
            }
        }

        [Theory]
        [InlineData("{}")]
        [InlineData("{\"DEBUG\":null}")]
        [InlineData("{\"DEBUG\":\"true\"}")]
        [InlineData("{\"DEBUG\":1}")]
        [InlineData("{\"DEBUG\":{}}")]
        public void DebugDefaultsToFalseForMissingOrMalformedValues(string json)
        {
            using var workspace = new TestWorkspace();
            TestWorkspace.WriteJson(workspace.Paths().DefaultConfigPath, JObject.Parse(json));
            using var environment = new AppEnvironment(workspace.Paths());
            Assert.False(environment.Logger.IsEnabled(LogLevel.Debug));
            Assert.False(environment.Get<bool>("DEBUG"));
        }

        [Theory]
        [InlineData(true, false, true)]
        [InlineData(false, true, false)]
        [InlineData(null, true, true)]
        public void UserDebugLoadsBeforeLoggerLevelSelection(bool? userDebug, bool defaultDebug, bool expected)
        {
            using var workspace = new TestWorkspace();
            TestWorkspace.WriteJson(workspace.Paths().DefaultConfigPath, new JObject { ["DEBUG"] = defaultDebug });
            TestWorkspace.WriteJson(workspace.Paths().UserConfigPath, new JObject { ["DEBUG"] = userDebug });
            using var environment = new AppEnvironment(workspace.Paths());
            Assert.Equal(expected, environment.Logger.IsEnabled(LogLevel.Debug));
            Assert.Equal(expected, environment.Get<bool>("DEBUG"));
        }

        [Fact]
        public void SavePreservesUnknownUserKeysAndDoesNotRewriteDefaults()
        {
            using var workspace = new TestWorkspace();
            var unknown = JObject.Parse("{\"nested\":[1,true,null,{\"future\":\"value\"}]}");
            TestWorkspace.WriteJson(workspace.Paths().UserConfigPath, new JObject { ["unknown"] = unknown });
            string defaults = File.ReadAllText(workspace.Paths().DefaultConfigPath);
            using var environment = new AppEnvironment(workspace.Paths());
            environment.Set("theme", "Light", auto_save: false);
            Assert.True(environment.Save());
            var saved = JObject.Parse(File.ReadAllText(workspace.Paths().UserConfigPath));
            Assert.True(JToken.DeepEquals(unknown, saved["unknown"]));
            Assert.Equal("Light", saved.Value<string>("theme"));
            Assert.Equal(defaults, File.ReadAllText(workspace.Paths().DefaultConfigPath));
        }

        [Fact]
        public void ObUsesMainSharedConstantsAndFlavorSpecificPaths()
        {
            using var workspace = new TestWorkspace();
            var shared = JObject.Parse(File.ReadAllText(Path.Combine(TestWorkspace.RepoRoot, "assets", "config.json")));
            TestWorkspace.WriteJson(workspace.Paths().SharedConstantsConfigPath, shared);
            TestWorkspace.WriteJson(workspace.Paths(EAppFlavor.OB).DefaultConfigPath,
                new JObject { ["notices_url"] = "https://example.invalid/ob-must-not-override" });
            using var main = new AppEnvironment(workspace.Paths());
            using var observer = new AppEnvironment(workspace.Paths(EAppFlavor.OB));
            Assert.Equal(Path.Combine(workspace.UserDataRoot, "ob", "obconfig.json"), observer.UserConfigPath);
            Assert.Equal(Path.Combine(workspace.UserDataRoot, "ob", "LumiTrackerOB.log"), observer.LogFilePath);
            Assert.Equal(main.Paths.ConfigDir, observer.Paths.ConfigDir);
            Assert.Equal(main.Paths.DeckBuildsDir, observer.Paths.DeckBuildsDir);
            Assert.Equal(shared["update_feeds"]!["release_meta_url"]!.Value<string>(), observer.Constants.UpdateFeeds.ReleaseMetaUrl);
            Assert.Equal(main.Constants.NoticesUrl, observer.Constants.NoticesUrl);
            Assert.Equal(main.Constants.TrackedCards, observer.Constants.TrackedCards);
            var fallback = AppConstants.Load(new JObject());
            Assert.Equal(fallback.NoticesUrl, main.Constants.NoticesUrl);
            Assert.Equal(fallback.TrackedCards, main.Constants.TrackedCards);
            Assert.Equal(fallback.UpdateFeeds.ReleaseMetaUrl, main.Constants.UpdateFeeds.ReleaseMetaUrl);
            Assert.Equal(fallback.UpdateFeeds.ReleasePackagesUrl, main.Constants.UpdateFeeds.ReleasePackagesUrl);
            Assert.Equal(fallback.UpdateFeeds.BetaMetaUrl, main.Constants.UpdateFeeds.BetaMetaUrl);
            Assert.Equal(fallback.UpdateFeeds.BetaPackagesUrl, main.Constants.UpdateFeeds.BetaPackagesUrl);
            Assert.Equal(fallback.UpdateFeeds.GhproxyUrl, main.Constants.UpdateFeeds.GhproxyUrl);
            Assert.Equal(fallback.UpdateFeeds.DownloadTestMd5, main.Constants.UpdateFeeds.DownloadTestMd5);
        }
    }
}
