using System.Text.RegularExpressions;
using System.Xml.Linq;
using Xunit;

namespace LumiTracker.Tests
{
    public sealed class ResourceUriAuditTests
    {
        private static readonly string[] SharedAssets = ["LumiTracker.png", "wechat.png", "alipay.png", "welcome@LEMP!KA.jpg"];

        [Theory]
        [InlineData("LumiTracker.Core", false, "LumiTracker.Config")]
        [InlineData("LumiTracker.UI", true, "LumiTracker.Config", "LumiTracker.Core")]
        [InlineData("LumiTracker.OB", true, "LumiTracker.Config", "LumiTracker.Core", "LumiTracker.UI")]
        public void ProjectReferencesRespectOwnership(string project, bool wpf, params string[] references)
        {
            string path = Path.Combine(TestWorkspace.RepoRoot, "src", project, project + ".csproj");
            var document = XDocument.Load(path);
            Assert.Equal(wpf ? "true" : "false", document.Descendants("UseWPF").Single().Value);
            var actual = document.Descendants("ProjectReference")
                .Select(x => Path.GetFileNameWithoutExtension(x.Attribute("Include")!.Value.Replace('\\', '/')))
                .Order(StringComparer.Ordinal).ToArray();
            Assert.Equal(references.Order(StringComparer.Ordinal), actual);
            if (!wpf)
            {
                foreach (string banned in new[] { "PresentationCore", "PresentationFramework", "WindowsBase", "CommunityToolkit.Mvvm", "Swordfish", "Watcher", "WPF-UI" })
                {
                    Assert.DoesNotContain(banned, document.ToString(), StringComparison.OrdinalIgnoreCase);
                }
                foreach (string file in Sources(project))
                {
                    string source = File.ReadAllText(file);
                    Assert.DoesNotContain("System.Windows", source, StringComparison.Ordinal);
                    Assert.DoesNotContain("CommunityToolkit.Mvvm", source, StringComparison.Ordinal);
                    Assert.DoesNotContain("Swordfish", source, StringComparison.Ordinal);
                    Assert.False(Regex.IsMatch(source, @"\bLumiTracker\.Watcher\b(?!\.dll)", RegexOptions.CultureInvariant),
                        $"Unexpected LumiTracker.Watcher code reference in {file}");
                }
            }
        }

        [Fact]
        public void TestsRemainNonWpf()
        {
            var document = XDocument.Load(Path.Combine(TestWorkspace.RepoRoot, "tests", "LumiTracker.Tests", "LumiTracker.Tests.csproj"));
            Assert.Equal("false", document.Descendants("UseWPF").Single().Value);
            Assert.All(document.Descendants("ProjectReference"), item =>
                Assert.DoesNotContain("LumiTracker.UI", item.Attribute("Include")!.Value, StringComparison.Ordinal));
        }

        [Fact]
        public void EmbeddedUrisResolveToTheSharedResourceOwner()
        {
            string ui = Path.Combine(TestWorkspace.RepoRoot, "src", "LumiTracker.UI");
            var project = XDocument.Load(Path.Combine(ui, "LumiTracker.UI.csproj"));
            var resources = project.Descendants("Resource").Select(x =>
                Uri.UnescapeDataString(x.Attribute("Include")!.Value).Replace('\\', '/')).ToHashSet(StringComparer.OrdinalIgnoreCase);
            Assert.All(SharedAssets, name => Assert.Contains("Assets/" + name, resources));
            Assert.All(resources, resource => Assert.True(File.Exists(Path.Combine(ui, resource)), resource));

            var uris = new Regex("pack://application:,,,/(?<path>[^\\\"'\\s<>]+)", RegexOptions.CultureInvariant);
            int sharedUriCount = 0;
            foreach (string owner in new[] { "LumiTracker", "LumiTracker.UI", "LumiTracker.OB" })
            {
                foreach (string file in Sources(owner))
                {
                    string source = File.ReadAllText(file);
                    if (owner != "LumiTracker")
                    {
                        Assert.DoesNotContain("assembly=LumiTrackerApp", source, StringComparison.OrdinalIgnoreCase);
                        Assert.DoesNotContain("LumiTracker.Watcher", source, StringComparison.Ordinal);
                    }
                    foreach (Match match in uris.Matches(source))
                    {
                        string path = Uri.UnescapeDataString(match.Groups["path"].Value);
                        const string prefix = "LumiTracker.UI;component/";
                        if (path.StartsWith(prefix, StringComparison.Ordinal))
                        {
                            sharedUriCount++;
                            Assert.Contains(path[prefix.Length..], resources);
                        }
                        else
                        {
                            Assert.DoesNotContain(SharedAssets, asset => path.EndsWith("/" + asset, StringComparison.OrdinalIgnoreCase));
                        }
                    }
                }
            }
            Assert.True(sharedUriCount >= SharedAssets.Length);
        }

        [Fact]
        public void RuntimeImagesAndLocalizationKeepTheirOwners()
        {
            string source = File.ReadAllText(Path.Combine(TestWorkspace.RepoRoot, "src", "LumiTracker.UI", "Helpers", "Converters", "ImageConverters.cs"));
            foreach (string category in new[] { "avatars", "snapshots", "costs" })
            {
                Assert.Contains("pack://siteoforigin:,,,/assets/images/" + category + "/", source, StringComparison.Ordinal);
            }
            Assert.DoesNotContain("pack://application:", source, StringComparison.Ordinal);
            string localization = File.ReadAllText(Path.Combine(TestWorkspace.RepoRoot, "src", "LumiTracker.UI", "Services", "LocalizationService.cs"));
            Assert.Contains("using LumiTracker.Config;", localization, StringComparison.Ordinal);
            Assert.Contains("Source = LocalizationSource.Instance", localization, StringComparison.Ordinal);
            string sourceOwner = File.ReadAllText(Path.Combine(TestWorkspace.RepoRoot, "src", "LumiTracker.Config", "Localization.cs"));
            Assert.Contains("Lang.ResourceManager", sourceOwner, StringComparison.Ordinal);
            Assert.True(File.Exists(Path.Combine(TestWorkspace.RepoRoot, "src", "LumiTracker", "Assets", "LumiTracker.ico")));
        }

        private static IEnumerable<string> Sources(string project) => Directory
            .EnumerateFiles(Path.Combine(TestWorkspace.RepoRoot, "src", project), "*", SearchOption.AllDirectories)
            .Where(path => Path.GetExtension(path) is ".cs" or ".xaml");
    }
}
