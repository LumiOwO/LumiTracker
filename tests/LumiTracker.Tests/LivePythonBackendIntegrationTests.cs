using LumiTracker.Config;
using LumiTracker.Core.Protocol;
using LumiTracker.Watcher;
using Newtonsoft.Json.Linq;
using System.Diagnostics;
using Xunit;

namespace LumiTracker.Tests
{
    public sealed class LivePythonBackendIntegrationTests
    {
        private static string FindRepoRoot()
        {
            string? dir = Path.GetFullPath(AppContext.BaseDirectory);
            while (!string.IsNullOrEmpty(dir))
            {
                if (File.Exists(Path.Combine(dir, "LumiTracker.sln")))
                {
                    return dir;
                }
                dir = Path.GetDirectoryName(dir);
            }
            throw new DirectoryNotFoundException("Could not locate repository root containing LumiTracker.sln.");
        }

        [Fact]
        public async Task RealPythonBackendRuntimeHandshakeControlIdempotencyAndStop()
        {
            string repoRoot = FindRepoRoot();
            string pythonExe = Path.Combine(repoRoot, "python", "python.exe");
            Assert.True(File.Exists(pythonExe), "Bundled python.exe must exist.");

            using var workspace = new TestWorkspace();
            TestWorkspace.WriteJson(Path.Combine(workspace.UserDataRoot, "config", "config.json"), new JObject
            {
                ["DEBUG"] = true,
                ["custom_user_key"] = "keep-me",
            });
            workspace.InitializeConfiguration();

            string watcherSourceRoot = Path.Combine(repoRoot, "src", "LumiTracker.Watcher");
            await using var backend = new PythonBackend(initPath =>
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = pythonExe,
                    UseShellExecute = false,
                    RedirectStandardError = true,
                    CreateNoWindow = true,
                    WorkingDirectory = repoRoot,
                };
                // Bootstrap canonical source path so tests work on fresh checkouts without the root watcher junction.
                string bootstrap = $"import runpy, sys; sys.path.insert(0, sys.argv[1]); sys.argv = ['{BackendEntrypoint.PythonModule}', sys.argv[2]]; runpy.run_module('{BackendEntrypoint.PythonModule}', run_name='__main__')";
                foreach (string arg in new[] { "-E", "-B", "-c", bootstrap, watcherSourceRoot, initPath })
                {
                    startInfo.ArgumentList.Add(arg);
                }
                return startInfo;
            });

            bool initialized = backend.Init(new InitConfig
            {
                Hwnd = 0,
                ClientType = EClientType.YuanShen.ToString(),
                CaptureType = "Synthetic",
                CanHideBorder = 0,
                Port = 0,
                LogDir = Configuration.LogDir,
                TestOnResize = 0,
                UserConfigPath = Configuration.UserConfigPath,
                SessionMode = "live",
            });
            Assert.True(initialized);

            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(25));
            Assert.True(await backend.StartAsync(timeout.Token));
            backend.ActivateEventDelivery();

            var initialStatus = await backend.SendCommandAsync("status", ct: timeout.Token);
            Assert.True(initialStatus.Ok);
            Assert.Equal("completed", initialStatus.Stage);
            Assert.Equal("running", initialStatus.State);
            Assert.Equal("live", initialStatus.Mode);
            Assert.False(initialStatus.Duplicate);
            Assert.NotNull(initialStatus.Status);

            string pauseReqId = Guid.NewGuid().ToString("D");
            var pauseAck = await backend.SendCommandAsync("pause", requestId: pauseReqId, ct: timeout.Token);
            Assert.True(pauseAck.Ok);
            Assert.Equal("applied", pauseAck.Stage);
            Assert.Equal("paused", pauseAck.State);
            Assert.False(pauseAck.Duplicate);

            // Idempotent retry with identical request_id returns cached completion
            var duplicatePause = await backend.SendCommandAsync("pause", requestId: pauseReqId, ct: timeout.Token);
            Assert.True(duplicatePause.Ok);
            Assert.Equal("completed", duplicatePause.Stage);
            Assert.True(duplicatePause.Duplicate);

            // Status must respond quickly while paused with zero incoming frames
            long statusStart = Stopwatch.GetTimestamp();
            var pausedStatus = await backend.SendCommandAsync("status", ct: timeout.Token);
            Assert.True(Stopwatch.GetElapsedTime(statusStart) < TimeSpan.FromMilliseconds(500));
            Assert.True(pausedStatus.Ok);
            Assert.Equal("paused", pausedStatus.State);

            var resumeAck = await backend.SendCommandAsync("resume", ct: timeout.Token);
            Assert.True(resumeAck.Ok);
            Assert.Equal("running", resumeAck.State);

            var captureAck = await backend.SendCommandAsync("CaptureTest", ct: timeout.Token);
            Assert.True(captureAck.Ok);
            Assert.Equal("applied", captureAck.Stage);

            // Pause again and verify graceful stop produces completed ack and clean natural exit with zero frames
            var pauseAgain = await backend.SendCommandAsync("pause", ct: timeout.Token);
            Assert.True(pauseAgain.Ok);
            Assert.Equal("paused", pauseAgain.State);

            var stopAck = await backend.SendCommandAsync("stop", ct: timeout.Token);
            Assert.True(stopAck.Ok);
            Assert.Equal("completed", stopAck.Stage);
            Assert.Equal("stopped", stopAck.State);

            long exitDeadline = Stopwatch.GetTimestamp();
            while (!backend.HasExited() && Stopwatch.GetElapsedTime(exitDeadline) < TimeSpan.FromSeconds(5))
            {
                await Task.Delay(25, timeout.Token);
            }
            Assert.True(backend.HasExited(), "Python process should exit cleanly after stop ack without Kill().");

            await backend.StopAsync(timeout.Token);
            Assert.True(backend.HasExited());
            Assert.False(backend.TrackingIncomplete);
            Assert.Equal(0, backend.StaleSessionCount);
            Assert.Empty(Directory.EnumerateFiles(workspace.UserDataRoot, "init-*.json"));
        }
    }
}
