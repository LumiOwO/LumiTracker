using Newtonsoft.Json.Linq;

namespace LumiTracker.Config
{
    public sealed class UpdateFeedConstants
    {
        public string ReleaseMetaUrl { get; }
        public string ReleasePackagesUrl { get; }
        public string BetaMetaUrl { get; }
        public string BetaPackagesUrl { get; }
        public string GhproxyUrl { get; }
        public string DownloadTestMd5 { get; }

        internal UpdateFeedConstants(JObject? data)
        {
            ReleaseMetaUrl = AppConstants.ReadString(data?["release_meta_url"], "https://gitee.com/api/v5/repos/LumiOwO/LumiTracker/releases/latest");
            ReleasePackagesUrl = AppConstants.ReadString(data?["release_packages_url"], "https://github.com/LumiOwO/LumiTracker/releases/download/Packages");
            BetaMetaUrl = AppConstants.ReadString(data?["beta_meta_url"], "https://gitee.com/api/v5/repos/LumiOwO/LumiTracker-Beta/releases/latest");
            BetaPackagesUrl = AppConstants.ReadString(data?["beta_packages_url"], "https://github.com/LumiOwO/LumiTracker/releases/download/Packages-Beta");
            GhproxyUrl = AppConstants.ReadString(data?["ghproxy_url"], "https://gitee.com/LumiOwO/LumiTracker-Beta/raw/master/ghproxy.txt");
            DownloadTestMd5 = AppConstants.ReadString(data?["download_test_md5"], "18b5491df4f3abef7dfc25f52f508d58");
        }
    }
}
