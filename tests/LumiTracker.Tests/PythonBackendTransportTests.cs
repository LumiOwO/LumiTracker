using LumiTracker.Config;
using LumiTracker.Watcher;
using Newtonsoft.Json.Linq;
using System.Diagnostics;
using Xunit;

namespace LumiTracker.Tests
{
    public sealed class PythonBackendTransportTests
    {
        [Fact]
        public async Task SyntheticProcessHandshakeCorrelationPauseDuplicateAndGracefulStop()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            string script = Path.Combine(workspace.Root, "mock-framed-endpoint.ps1");
            await File.WriteAllTextAsync(script, MockEndpoint);
            await using var backend = new PythonBackend(initPath =>
            {
                var start = new ProcessStartInfo
                {
                    FileName = "powershell.exe",
                    UseShellExecute = false,
                    RedirectStandardError = true,
                    CreateNoWindow = true,
                };
                foreach (string arg in new[] { "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script, initPath })
                {
                    start.ArgumentList.Add(arg);
                }
                return start;
            });
            var received = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            var legacyReceived = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            var gap = new TaskCompletionSource<(ulong Expected, ulong Actual)>(TaskCreationOptions.RunContinuationsAsynchronously);
            backend.SequenceGapDetected += (expected, actual) => gap.TrySetResult((expected, actual));
            int events = 0;
            backend.MessageReceived += (message, exception) =>
            {
                if (exception != null)
                {
                    received.TrySetException(exception);
                }
                else if (message?["data"]?["type"]?.Value<string>() == "GameStart")
                {
                    Interlocked.Increment(ref events);
                    received.TrySetResult();
                }
                else if (message?["data"]?["type"]?.Value<string>() == "MyPlayed")
                {
                    legacyReceived.TrySetResult();
                }
            };
            Assert.True(backend.Init(new CaptureInfo { ClientType = EClientType.YuanShen, CaptureType = ECaptureType.BitBlt }));
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(20));
            Assert.True(await backend.StartAsync(timeout.Token));
            Assert.Equal(0, Volatile.Read(ref events));
            backend.ActivateEventDelivery();
            await received.Task.WaitAsync(timeout.Token);
            await legacyReceived.Task.WaitAsync(timeout.Token);
            Assert.Equal((2UL, 4UL), await gap.Task.WaitAsync(timeout.Token));
            Assert.True(backend.TrackingIncomplete);
            Assert.Equal(1, backend.StaleSessionCount);
            string id = Guid.NewGuid().ToString("D");
            var pause = await backend.SendCommandAsync("pause", requestId: id, ct: timeout.Token);
            Assert.True(pause.Ok);
            Assert.Equal("paused", pause.State);
            var duplicate = await backend.SendCommandAsync("pause", requestId: id, ct: timeout.Token);
            Assert.True(duplicate.Duplicate);
            Assert.Equal("completed", duplicate.Stage);
            long statusStart = Stopwatch.GetTimestamp();
            var status = await backend.SendCommandAsync("status", ct: timeout.Token);
            Assert.True(Stopwatch.GetElapsedTime(statusStart) < TimeSpan.FromMilliseconds(200));
            Assert.Equal("paused", status.State);
            Assert.Equal(1, status.Status!.Value<int>("pause_count"));
            Assert.Equal(Configuration.UserConfigPath, status.Status.Value<string>("user_config_path"));
            Assert.Equal(1, status.Status.Value<int>("protocol_version"));
            Assert.Equal("live", status.Mode);
            string firstSession = status.Status.Value<string>("session_id")!;
            await Task.WhenAll(Enumerable.Range(0, 12).Select(async _ =>
            {
                string requestId = Guid.NewGuid().ToString("D");
                var response = await backend.SendCommandAsync("status", requestId: requestId, ct: timeout.Token);
                Assert.Equal(requestId, response.Status!.Value<string>("request_id"));
            }));
            await backend.Send(new { input_type = "CaptureTest" });
            await backend.StopAsync(timeout.Token);
            Assert.True(backend.HasExited());
            Assert.True(await backend.StartAsync(timeout.Token));
            backend.ActivateEventDelivery();
            var second = await backend.SendCommandAsync("status", ct: timeout.Token);
            Assert.NotEqual(firstSession, second.Status!.Value<string>("session_id"));
            await backend.StopAsync(new CancellationToken(canceled: true));
            Assert.Empty(Directory.EnumerateFiles(workspace.UserDataRoot, "init-*.json"));
        }

        private const string MockEndpoint = """
            param([string]$InitPath)
            $ErrorActionPreference = 'Stop'
            $init = Get-Content -LiteralPath $InitPath -Raw | ConvertFrom-Json
            $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
            $listener.Start()
            $script:sequence = 0
            function Emit($kind, $payload, $request) {
                $script:sequence++
                $frame = @{
                    protocol_version = 1
                    session_id = $init.session_id
                    kind = $kind
                    seq = $script:sequence
                    ts_ms = 1
                    payload = $payload
                }
                if ($request) { $frame.request_id = $request }
                [Console]::Error.WriteLine(($frame | ConvertTo-Json -Compress -Depth 12))
            }
            [Console]::Error.WriteLine('early non-JSON diagnostic')
            [Console]::Error.WriteLine((@{
                protocol_version = 1; session_id = '99999999-8888-4777-8666-555555555555'
                kind = 'event'; seq = 1; ts_ms = 1; payload = @{ type = 'GameStart' }
            } | ConvertTo-Json -Compress))
            Emit 'lifecycle' @{ event = 'ready'; port = $listener.LocalEndpoint.Port; mode = 'live'; capabilities = @('pause','status','stop') } $null
            $client = $listener.AcceptTcpClient()
            $reader = [IO.StreamReader]::new($client.GetStream(), [Text.UTF8Encoding]::new($false, $true))
            $script:sequence = 3
            Emit 'event' @{ type = 'GameStart' } $null
            [Console]::Error.WriteLine('{"level":"INFO","data":{"type":"MyPlayed","card_id":10}}')
            $state = 'running'
            $pauseCount = 0
            $seen = @{}
            try {
                while ($line = $reader.ReadLine()) {
                    $command = $line | ConvertFrom-Json
                    $name = $command.payload.name
                    $id = $command.request_id
                    $duplicate = $seen.ContainsKey($id)
                    if (-not $duplicate) {
                        Emit 'ack' @{ command = $name; stage = 'accepted'; ok = $true; state = $state; mode = 'live'; last_frame = 0; duplicate = $false } $id
                        if ($name -eq 'pause') { $state = 'paused'; $pauseCount++ }
                        if ($name -eq 'stop') { $state = 'stopped' }
                        $seen[$id] = $true
                    }
                    Emit 'ack' @{
                        command = $name; stage = 'completed'; ok = $true; state = $state
                        mode = 'live'; last_frame = 0; duplicate = $duplicate
                        status = @{
                            pause_count = $pauseCount; user_config_path = $init.user_config_path
                            protocol_version = $init.protocol_version; session_id = $init.session_id; request_id = $id
                        }
                    } $id
                    if ($name -eq 'stop') { break }
                }
            }
            finally {
                $reader.Dispose()
                $client.Dispose()
                $listener.Stop()
            }
            """;
    }
}
