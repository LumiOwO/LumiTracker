using LumiTracker.Config;
using LumiTracker.Core.Protocol;
using LumiTracker.Core.State;
using LumiTracker.Watcher;
using Newtonsoft.Json.Linq;
using System.Diagnostics;
using System.Reflection;
using Xunit;

namespace LumiTracker.Tests
{
    public sealed class BackendThreadingConfigTests
    {
        [Fact]
        public async Task ProcessWatcherDisposesWithoutPumpingTheStartingContext()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            var watcher = new ProcessWatcher(() => new InspectBackend());
            var context = new QueuedContext();
            var previous = SynchronizationContext.Current;
            try
            {
                SynchronizationContext.SetSynchronizationContext(context);
                watcher.Start(new CaptureInfo());
            }
            finally
            {
                SynchronizationContext.SetSynchronizationContext(previous);
            }
            Task disposal = watcher.DisposeAsync().AsTask();
            try
            {
                await disposal.WaitAsync(TimeSpan.FromSeconds(3));
                Assert.Empty(context.Pending);
            }
            finally
            {
                context.Drain();
                await disposal.WaitAsync(TimeSpan.FromSeconds(3));
            }
        }

        private sealed class QueuedContext : SynchronizationContext
        {
            public System.Collections.Concurrent.ConcurrentQueue<(SendOrPostCallback Callback, object? State)> Pending { get; } = new();

            public override void Post(SendOrPostCallback callback, object? state)
            {
                Pending.Enqueue((callback, state));
            }

            public void Drain()
            {
                while (Pending.TryDequeue(out var item))
                {
                    item.Callback(item.State);
                }
            }
        }

        [Theory]
        [InlineData(null, null)]
        [InlineData(0.1f, 0.1f)]
        [InlineData(7.5f, 7.5f)]
        [InlineData(3600f, 3600f)]
        [InlineData(0f, 10f)]
        [InlineData(float.Epsilon, 10f)]
        [InlineData(3601f, 10f)]
        [InlineData(float.NaN, 10f)]
        [InlineData(float.PositiveInfinity, 10f)]
        [InlineData(float.NegativeInfinity, 10f)]
        public async Task InitIntervalIsOptionalAndNormalizedBeforeSerialization(float? interval, float? expected)
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            await using var backend = new PythonBackend();
            Assert.True(backend.Init(new InitConfig
            {
                ClientType = "YuanShen",
                CaptureType = "Synthetic",
                LogInterval = interval,
            }));
            string path = Assert.Single(Directory.EnumerateFiles(workspace.UserDataRoot, "init-*.json"));
            var actual = JObject.Parse(File.ReadAllText(path));
            if (expected == null)
            {
                Assert.Null(actual["log_interval"]);
                Assert.Null(JObject.FromObject(new InitConfig())["log_interval"]);
            }
            else
            {
                Assert.Equal(expected, actual.Value<float?>("log_interval"));
            }
        }

        [Fact]
        public async Task ProcessWatcherUsesOneSnapshotResetsAndAveragesReceivedSamples()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            Configuration.Set("LOG_INTERVAL", 3f, auto_save: false);
            var backend = new InspectBackend();
            await using var watcher = new ProcessWatcher(() => backend);
            var info = new CaptureInfo();
            backend.OnInit = captured =>
            {
                Assert.Equal(3f, captured.LogInterval);
                Assert.Null(GetField(watcher, "_last_fps_time"));
                Assert.Equal(0d, GetField(watcher, "_fps_sum"));
                Assert.Equal(0, GetField(watcher, "_fps_count"));
                return false;
            };
            await watcher.RunBackend(info, 1);
            Configuration.Set("LOG_INTERVAL", 200f, auto_save: false);
            EmitFps(watcher, 24);
            EmitFps(watcher, 48);
            SetField(watcher, "_last_fps_time", Stopwatch.GetTimestamp() - 4 * Stopwatch.Frequency);
            EmitFps(watcher, 36);
            Assert.Equal(0, GetField(watcher, "_fps_count"));
            Assert.Equal(0d, GetField(watcher, "_fps_sum"));
            Assert.Contains("FPS = 36", ReadLog(workspace));
            EmitFps(watcher, 99);
            Configuration.Set("LOG_INTERVAL", float.NaN, auto_save: false);
            backend.OnInit = captured =>
            {
                Assert.Equal(10f, captured.LogInterval);
                Assert.Null(GetField(watcher, "_last_fps_time"));
                Assert.Equal(0d, GetField(watcher, "_fps_sum"));
                Assert.Equal(0, GetField(watcher, "_fps_count"));
                return false;
            };
            await watcher.RunBackend(info, 1);
            Configuration.Set("LOG_INTERVAL", 123f);
            Configuration.Set("LOG_INTERVAL", float.NaN, auto_save: false);
            await using var python = new PythonBackend();
            Assert.True(python.Init(info));
            string path = Assert.Single(Directory.EnumerateFiles(workspace.UserDataRoot, "init-*.json"));
            Assert.Equal(10f, JObject.Parse(File.ReadAllText(path)).Value<float>("log_interval"));
            await python.StopAsync();
            Assert.True(python.Init(new CaptureInfo { LogInterval = 7.5f }));
            path = Assert.Single(Directory.EnumerateFiles(workspace.UserDataRoot, "init-*.json"));
            Assert.Equal(7.5f, JObject.Parse(File.ReadAllText(path)).Value<float>("log_interval"));
        }

        [Fact]
        public void MarkIncompleteDoesNotFabricateSequenceGapAndBindingDisposes()
        {
            var tracker = new SessionProtocolTracker("session");
            tracker.MarkIncomplete();
            Assert.True(tracker.TrackingIncomplete);
            Assert.Equal(0, tracker.SeqGapCount);
            Assert.Equal(1UL, tracker.ExpectedSeq);
            var watcher = new FaultHook();
            var coordinator = new MatchEventCoordinator(new MatchSessionState([]));
            var binding = coordinator.ObserveIntegrity(watcher);
            watcher.Fail();
            Assert.True(coordinator.State.TrackingIncomplete);
            binding.Dispose();
            binding.Dispose();
            coordinator.Reset();
            watcher.Fail();
            Assert.False(coordinator.State.TrackingIncomplete);
        }

        [Fact]
        public void DisposingOldIntegritySubscriptionTwicePreservesLaterSubscription()
        {
            var watcher = new FaultHook();
            var coordinator = new MatchEventCoordinator(new MatchSessionState([]));
            using var first = coordinator.ObserveIntegrity(watcher);
            first.Dispose();
            using var second = coordinator.ObserveIntegrity(watcher);
            first.Dispose();

            watcher.Fail();
            Assert.True(coordinator.State.TrackingIncomplete);
            coordinator.Reset();
            watcher.Gap();
            Assert.True(coordinator.State.TrackingIncomplete);

            second.Dispose();
            coordinator.Reset();
            watcher.Fail();
            watcher.Gap();
            Assert.False(coordinator.State.TrackingIncomplete);
        }

        [Fact]
        public void ObserveIntegrityRejectsNullSource()
        {
            var coordinator = new MatchEventCoordinator(new MatchSessionState([]));
            Assert.Throws<ArgumentNullException>(() => coordinator.ObserveIntegrity(null!));
        }

        [Theory]
        [InlineData(false)]
        [InlineData(true)]
        public async Task ForcedStopDistinguishesHungRecognitionFromAcknowledgedIdleCapture(bool acknowledgeStop)
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            string script = Path.Combine(workspace.Root, "blocked_stop.py");
            await File.WriteAllTextAsync(script,
                "acknowledge_stop = " + (acknowledgeStop ? "True" : "False") + "\n" + BlockedStopEndpoint);
            await using var backend = CreateBackend(script);
            Assert.True(backend.Init(new InitConfig { ClientType = "YuanShen", CaptureType = "Synthetic" }));
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(15));
            int fatal = 0;
            backend.FatalErrorDetected += () => Interlocked.Increment(ref fatal);
            Assert.True(await backend.StartAsync(timeout.Token));
            backend.ActivateEventDelivery();
            await backend.StopAsync(timeout.Token);
            Assert.Equal(!acknowledgeStop, backend.TrackingIncomplete);
            Assert.Equal(acknowledgeStop ? 0 : 1, fatal);
            Assert.True(backend.HasExited());
            Assert.Empty(Directory.EnumerateFiles(workspace.UserDataRoot, "init-*.json"));
        }

        [Fact]
        public async Task StopDrainsBufferedFatalAndTerminalRecordsBeforeCancellation()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            string script = Path.Combine(workspace.Root, "terminal.py");
            await File.WriteAllTextAsync(script, Endpoint);
            await using var backend = CreateBackend(script);
            Assert.True(backend.Init(new InitConfig { ClientType = "YuanShen", CaptureType = "Synthetic" }));
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(15));
            using var release = new ManualResetEventSlim();
            var entered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            int fatal = 0;
            int errors = 0;
            backend.FatalErrorDetected += () => Interlocked.Increment(ref fatal);
            backend.MessageReceived += (message, error) =>
            {
                if (message != null)
                {
                    entered.TrySetResult();
                    Assert.True(release.Wait(TimeSpan.FromSeconds(2)));
                }
                if (error != null)
                {
                    Interlocked.Increment(ref errors);
                }
            };
            Assert.True(await backend.StartAsync(timeout.Token));
            backend.ActivateEventDelivery();
            Task stopping = backend.StopAsync(timeout.Token);
            try
            {
                await entered.Task.WaitAsync(timeout.Token);
                while (!backend.HasExited())
                {
                    await Task.Delay(10, timeout.Token);
                }
                Assert.False(stopping.IsCompleted);
            }
            finally
            {
                release.Set();
            }
            await stopping;
            Assert.Equal(1, fatal);
            Assert.Equal(1, errors);
            Assert.True(backend.TrackingIncomplete);
            Assert.True(backend.HasExited());
            Assert.Empty(Directory.EnumerateFiles(workspace.UserDataRoot, "init-*.json"));
        }

        [Fact]
        public async Task PostReadyFatalPropagatesThroughProcessWatcherAndMainMatchBinding()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            string script = Path.Combine(workspace.Root, "fatal.py");
            await File.WriteAllTextAsync(script, Endpoint);
            var backend = CreateBackend(script);
            await using var watcher = new ProcessWatcher(() => backend);
            var frontend = new GameEventHook();
            frontend.HookTo(watcher);
            var coordinator = new MatchEventCoordinator(new MatchSessionState([]));
            frontend.EventReceived += coordinator.Process;
            using var binding = coordinator.ObserveIntegrity(frontend);
            var started = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            watcher.WindowWatcherStart += _ => started.TrySetResult();
            int gaps = 0;
            watcher.SequenceGapDetected += (_, _) => gaps++;
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(15));
            Task running = watcher.RunBackend(new CaptureInfo(), 10);
            try
            {
                await started.Task.WaitAsync(timeout.Token);
                Assert.False(coordinator.State.TrackingIncomplete);
                await watcher.DumpToBackend(new { input_type = "stop" });
                await running.WaitAsync(timeout.Token);
                Assert.True(backend.TrackingIncomplete);
                Assert.True(watcher.TrackingIncomplete);
                Assert.True(frontend.TrackingIncomplete);
                Assert.True(coordinator.State.TrackingIncomplete);
                Assert.Equal(0, gaps);
            }
            finally
            {
                frontend.UnhookFrom(watcher);
                frontend.EventReceived -= coordinator.Process;
                if (!running.IsCompleted)
                {
                    backend.Kill();
                    await running.WaitAsync(TimeSpan.FromSeconds(5));
                }
            }
        }

        [Fact]
        public async Task PostReadyNonZeroExitWithoutFatalEnvelopeMarksTrackingIncomplete()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            string script = Path.Combine(workspace.Root, "abnormal_exit.py");
            await File.WriteAllTextAsync(script, AbnormalExitEndpoint);
            var backend = CreateBackend(script);
            await using var watcher = new ProcessWatcher(() => backend);
            var frontend = new GameEventHook();
            frontend.HookTo(watcher);
            var coordinator = new MatchEventCoordinator(new MatchSessionState([]));
            frontend.EventReceived += coordinator.Process;
            using var binding = coordinator.ObserveIntegrity(frontend);
            var started = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            watcher.WindowWatcherStart += _ => started.TrySetResult();
            int gaps = 0;
            watcher.SequenceGapDetected += (_, _) => gaps++;
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(15));
            Task running = watcher.RunBackend(new CaptureInfo(), 10);
            try
            {
                await started.Task.WaitAsync(timeout.Token);
                await running.WaitAsync(timeout.Token);
                Assert.True(backend.TrackingIncomplete);
                Assert.True(watcher.TrackingIncomplete);
                Assert.True(frontend.TrackingIncomplete);
                Assert.True(coordinator.State.TrackingIncomplete);
                Assert.Equal(0, gaps);
            }
            finally
            {
                frontend.UnhookFrom(watcher);
                frontend.EventReceived -= coordinator.Process;
                if (!running.IsCompleted)
                {
                    backend.Kill();
                    await running.WaitAsync(TimeSpan.FromSeconds(5));
                }
            }
        }

        private static PythonBackend CreateBackend(string script) => new(init =>
        {
            var start = new ProcessStartInfo
            {
                FileName = Path.Combine(TestWorkspace.RepoRoot, "python", "python.exe"),
                UseShellExecute = false,
                RedirectStandardError = true,
                CreateNoWindow = true,
                WorkingDirectory = TestWorkspace.RepoRoot,
            };
            foreach (string arg in new[] { "-E", "-B", script, init })
            {
                start.ArgumentList.Add(arg);
            }
            return start;
        });

        private static object? GetField(object value, string name) =>
            value.GetType().GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(value);

        private static void SetField(object value, string name, object data) =>
            value.GetType().GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.SetValue(value, data);

        private static void EmitFps(ProcessWatcher watcher, float fps) => watcher.ParseGameEventMessage(new GameEventMessage
        {
            Event = EGameEvent.LogFps,
            Data = new() { ["fps"] = fps },
        });

        private static string ReadLog(TestWorkspace workspace)
        {
            using var stream = File.Open(workspace.Paths().LogFilePath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            using var reader = new StreamReader(stream);
            return reader.ReadToEnd();
        }

        private sealed class InspectBackend : IBackend
        {
            public Func<CaptureInfo, bool> OnInit { get; set; } = _ => false;
            public event OnMessageReceivedCallback? MessageReceived
            {
                add { }
                remove { }
            }
            public bool Init(CaptureInfo info) => OnInit(info);
            public Task<bool> StartAsync() => Task.FromResult(true);
            public bool HasExited() => true;
            public void Kill()
            {
            }
            public Task Send(object message) => Task.CompletedTask;
        }

        private sealed class FaultHook : GameEventHook
        {
            public void Fail() => InvokeTrackingIncomplete();
            public void Gap() => InvokeSequenceGapDetected(1, 2);
        }

        private const string Endpoint = """
            import json, socket, sys
            with open(sys.argv[1], encoding='utf-8') as stream:
                init = json.load(stream)
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            sequence = 0
            def emit(kind, payload, request_id=None, error=None):
                global sequence
                sequence += 1
                frame = dict(protocol_version=1, session_id=init['session_id'], kind=kind,
                             seq=sequence, ts_ms=1, payload=payload)
                if request_id is not None:
                    frame['request_id'] = request_id
                if error is not None:
                    frame['error'] = error
                sys.stderr.write(json.dumps(frame, separators=(',', ':')) + '\n')
                sys.stderr.flush()
            emit('lifecycle', dict(event='ready', port=listener.getsockname()[1], mode='live', capabilities=['stop']))
            conn, address = listener.accept()
            with conn.makefile('rb') as reader:
                request = json.loads(reader.readline())
                emit('ack', dict(command='stop', stage='completed', ok=True, state='stopped', mode='live', last_frame=1, duplicate=False), request['request_id'])
                emit('event', dict(type='GameStart'))
                emit('lifecycle', dict(event='error', fatal=True, last_frame=1), error=dict(code='INTERNAL_ERROR', message='Test capture failure'))
                emit('lifecycle', dict(event='stopped', reason='capture_error', last_frame=1))
            conn.close()
            listener.close()
            """;

        private const string BlockedStopEndpoint = """
            import json, socket, sys, time
            with open(sys.argv[1], encoding='utf-8') as stream:
                init = json.load(stream)
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            sequence = 0
            def emit(kind, payload, request_id=None):
                global sequence
                sequence += 1
                frame = dict(protocol_version=1, session_id=init['session_id'], kind=kind,
                             seq=sequence, ts_ms=1, payload=payload)
                if request_id is not None:
                    frame['request_id'] = request_id
                sys.stderr.write(json.dumps(frame, separators=(',', ':')) + '\n')
                sys.stderr.flush()
            emit('lifecycle', dict(event='ready', port=listener.getsockname()[1], mode='live', capabilities=['stop']))
            conn, _ = listener.accept()
            with conn.makefile('rb') as reader:
                request = json.loads(reader.readline())
                if acknowledge_stop:
                    emit('ack', dict(command='stop', stage='completed', ok=True, state='stopped',
                                     mode='live', last_frame=0, duplicate=False), request['request_id'])
                time.sleep(30)
            """;

        private const string AbnormalExitEndpoint = """
            import json, socket, sys
            with open(sys.argv[1], encoding='utf-8') as stream:
                init = json.load(stream)
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            sequence = 0
            def emit(kind, payload):
                global sequence
                sequence += 1
                frame = dict(protocol_version=1, session_id=init['session_id'], kind=kind,
                             seq=sequence, ts_ms=1, payload=payload)
                sys.stderr.write(json.dumps(frame, separators=(',', ':')) + '\n')
                sys.stderr.flush()
            emit('lifecycle', dict(event='ready', port=listener.getsockname()[1], mode='live', capabilities=['stop']))
            conn, _ = listener.accept()
            emit('event', dict(type='GameStart'))
            conn.close()
            listener.close()
            sys.exit(1)
            """;
    }
}
