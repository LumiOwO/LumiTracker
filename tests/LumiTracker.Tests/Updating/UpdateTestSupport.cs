using System.IO.Compression;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using LumiTracker.Config;
using LumiTracker.Core.Updating;
using Newtonsoft.Json.Linq;

namespace LumiTracker.Tests.Updating;

internal sealed class UpdateWorkspace : IDisposable
{
    public string Root { get; } = Path.Combine(TestWorkspace.RepoRoot, "agent", "temp", "updater-tests", Guid.NewGuid().ToString("N"));
    public AppPaths Paths { get; }
    public Dictionary<string, string> Ids { get; } = new() { ["Patch"] = "old-patch", ["Assets"] = "assets", ["Python"] = "python" };

    public UpdateWorkspace(string current = "1.3.14")
    {
        Paths = new AppPaths(EAppFlavor.Test, Path.Combine(Root, "user"), Path.Combine(Root, "LumiTrackerApp-" + current), Root);
        Write(Path.Combine(Paths.AppDir, "LumiTrackerApp.exe"), "old-app");
        Write(Path.Combine(Paths.AppDir, "LumiTrackerOB.exe"), "old-ob");
        Write(Path.Combine(Paths.AppDir, "assets", "images", "card.png"), "old-image");
        Write(Path.Combine(Paths.AppDir, "python", "python.exe"), "old-python");
        Write(Paths.IniFilePath, "[Application]\r\nVersion = " + current + "\r\nConsole = 1\r\nPatch = old-patch\r\nAssets = assets\r\nPython = python\r\n");
        Write(Path.Combine(Root, "LumiTracker.exe"), "old-launcher");
        Write(Path.Combine(Root, "Utils.bat"), "old-utils");
    }

    public AttachMeta Package(EPackageType type = EPackageType.Patch, Dictionary<string, string>? entries = null)
    {
        entries ??= DefaultPatchEntries();
        string path = Path.Combine(Root, type + ".zip");
        using (var zip = ZipFile.Open(path, ZipArchiveMode.Create))
        {
            foreach (var (name, content) in entries)
            {
                using var writer = new StreamWriter(zip.CreateEntry(name).Open());
                writer.Write(content);
            }
        }
        return new AttachMeta
        {
            Package = type,
            PackageId = "newid",
            NeedUpdate = true,
            ZipPath = path,
            Size = new FileInfo(path).Length,
            Checksum = UpdateFormatting.HashBytesToString(MD5.HashData(File.ReadAllBytes(path)))
        };
    }

    public string AddInstallation(string version)
    {
        string directory = Path.Combine(Root, "LumiTrackerApp-" + version);
        foreach (var (name, contents) in DefaultPatchEntries())
        {
            Write(Path.Combine(directory, name), contents);
        }
        Write(Path.Combine(directory, "assets", "images", "card.png"), "installed-image");
        Write(Path.Combine(directory, "python", "python.exe"), "installed-python");
        return directory;
    }

    public static Dictionary<string, string> DefaultPatchEntries() => new()
    {
        ["LumiTrackerApp.exe"] = "new-app",
        ["LumiTrackerApp.dll"] = "app-dll",
        ["LumiTrackerApp.deps.json"] = "{}",
        ["LumiTrackerApp.runtimeconfig.json"] = "{}",
        ["LumiTrackerOB.exe"] = "new-ob",
        ["LumiTrackerOB.dll"] = "ob-dll",
        ["LumiTrackerOB.deps.json"] = "{}",
        ["LumiTrackerOB.runtimeconfig.json"] = "{}",
        ["LumiTracker.Config.dll"] = "config-dll",
        ["LumiTracker.Core.dll"] = "core-dll",
        ["LumiTracker.UI.dll"] = "ui-dll",
        ["LumiTracker.Watcher.dll"] = "watcher-dll",
        ["zh-HANS/LumiTracker.Config.resources.dll"] = "zh-res",
        ["ja-JP/LumiTracker.Config.resources.dll"] = "ja-res",
        ["VersionSelector.exe"] = "new-launcher",
        ["Utils.bat"] = "new-utils",
        ["assets/config.json"] = "{}",
        ["assets/obconfig.json"] = "{}",
        ["assets/regions.json"] = "{}",
        ["assets/database/db.json"] = "{}",
        ["watcher/window_watcher.py"] = "# watcher",
    };

    public static void Write(string path, string contents)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllText(path, contents);
    }

    public static Dictionary<string, string> Snapshot(string path) => Directory.GetFiles(path, "*", SearchOption.AllDirectories)
        .ToDictionary(file => Path.GetRelativePath(path, file), file => Convert.ToBase64String(File.ReadAllBytes(file)));

    public void Dispose() => Directory.Delete(Root, recursive: true);
}

internal sealed class MockUpdateHttp(Func<HttpRequestMessage, CancellationToken, Task<HttpResponseMessage>> handler) : HttpMessageHandler
{
    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
        => handler(request, cancellationToken);

    public static HttpResponseMessage Text(string text, HttpStatusCode status = HttpStatusCode.OK)
        => new(status) { Content = new StringContent(text) };

    public static string Md5(string text) => UpdateFormatting.HashBytesToString(MD5.HashData(Encoding.UTF8.GetBytes(text)));

    public static UpdateFeedConstants Feeds => AppConstants.Load(new JObject
    {
        ["update_feeds"] = new JObject
        {
            ["release_meta_url"] = "https://feed.test/stable",
            ["beta_meta_url"] = "https://feed.test/beta",
            ["release_packages_url"] = "https://packages.test/stable",
            ["beta_packages_url"] = "https://packages.test/beta",
            ["ghproxy_url"] = "https://feed.test/proxies",
            ["download_test_md5"] = Md5("verified").ToUpperInvariant()
        }
    }).UpdateFeeds;
}

internal sealed class InlineProgress<T>(Action<T> action) : IProgress<T>
{
    public void Report(T value) => action(value);
}

internal sealed class BlockingReadStream : MemoryStream
{
    private bool _read;
    public TaskCompletionSource Blocked { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
    public CancellationToken ReadToken { get; private set; }

    public override async ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken cancellationToken = default)
    {
        if (!_read)
        {
            _read = true;
            buffer.Span[0] = 1;
            return 1;
        }
        ReadToken = cancellationToken;
        Blocked.TrySetResult();
        await Task.Delay(Timeout.InfiniteTimeSpan, cancellationToken);
        return 0;
    }
}
