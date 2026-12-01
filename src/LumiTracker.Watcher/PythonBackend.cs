using LumiTracker.Config;
using LumiTracker.Core.Abstractions;
using LumiTracker.Core.Protocol;
using Microsoft.Extensions.Logging;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Net.Sockets;
using System.Threading.Channels;
using Windows.Foundation.Metadata;

namespace LumiTracker.Watcher
{
    public sealed class PythonBackend : IBackend, IRecognitionBackend
    {
        private readonly Func<string, ProcessStartInfo>? startInfoFactory;
        private readonly SemaphoreSlim writeGate = new(1, 1);
        private readonly ConcurrentDictionary<string, TaskCompletionSource<AckPayload>> requests = new();
        private CancellationTokenSource? lifetime;
        private BoundedEventDispatcher? dispatcher;
        private TaskCompletionSource<ReadyPayload>? ready;
        private TaskCompletionSource? eventDelivery;
        private SessionProtocolTracker? tracker;
        private Process? process;
        private TcpClient? client;
        private Task[] workers = [];
        private InitConfig? init;
        private string? initFilePath;
        private int fatalNotified;
        public event OnMessageReceivedCallback? MessageReceived;
        public event Action<ulong, ulong>? SequenceGapDetected;
        public event Action? FatalErrorDetected;
        public long DroppedTelemetryCount => dispatcher?.DroppedTelemetryCount ?? 0;
        public long DroppedDiagnosticCount => dispatcher?.DroppedDiagnosticCount ?? 0;
        public long StaleSessionCount => tracker?.StaleSessionCount ?? 0;
        public bool TrackingIncomplete => tracker?.TrackingIncomplete ?? false;

        public PythonBackend(Func<string, ProcessStartInfo>? startInfoFactory = null)
        {
            this.startInfoFactory = startInfoFactory;
        }

        public bool Init(CaptureInfo info)
        {
            return Init(new InitConfig
            {
                SessionId = Guid.NewGuid().ToString("D"),
                Hwnd = info.hwnd.ToInt64(),
                ClientType = info.ClientType.ToString(),
                CaptureType = (EnumHelpers.BitBltUnavailable(info.ClientType)
                    ? ECaptureType.WindowsCapture : info.CaptureType).ToString(),
                CanHideBorder = ApiInformation.IsPropertyPresent(
                    "Windows.Graphics.Capture.GraphicsCaptureSession", "IsBorderRequired") ? 1 : 0,
                LogDir = Configuration.LogDir,
                UserConfigPath = Configuration.UserConfigPath,
                LogInterval = info.LogInterval is >= 0.1f and <= 3600f
                    ? info.LogInterval : ResolveLogInterval(),
            });
        }

        public bool Init(InitConfig customInit)
        {
            ArgumentNullException.ThrowIfNull(customInit);
            init = new InitConfig
            {
                ProtocolVersion = customInit.ProtocolVersion,
                SessionId = string.IsNullOrWhiteSpace(customInit.SessionId) ? Guid.NewGuid().ToString("D") : customInit.SessionId,
                Hwnd = customInit.Hwnd,
                ClientType = customInit.ClientType,
                CaptureType = customInit.CaptureType,
                CanHideBorder = customInit.CanHideBorder,
                Port = customInit.Port,
                LogDir = customInit.LogDir,
                TestOnResize = customInit.TestOnResize,
                UserConfigPath = customInit.UserConfigPath,
                SessionMode = customInit.SessionMode,
                LogInterval = customInit.LogInterval is float value ? NormalizeLogInterval(value) : null,
            };
            initFilePath = Path.Combine(Configuration.DocumentsDir, "init-" + init.SessionId + ".json");
            return Configuration.SaveJObject(JObject.FromObject(init), initFilePath);
        }

        public Task<bool> StartAsync() => StartAsync(CancellationToken.None);

        internal static float NormalizeLogInterval(float value) =>
            float.IsFinite(value) && value is >= 0.1f and <= 3600f ? value : 10f;

        internal static float ResolveLogInterval()
        {
            try
            {
                return NormalizeLogInterval(Configuration.Get<float>("LOG_INTERVAL"));
            }
            catch (Exception ex) when (ex is OverflowException or FormatException or InvalidCastException or JsonException)
            {
                return 10f;
            }
        }

        public async Task<bool> StartAsync(CancellationToken ct)
        {
            if (init == null || initFilePath == null)
            {
                throw new InvalidOperationException("Init must precede StartAsync.");
            }
            if (process != null && !process.HasExited)
            {
                throw new InvalidOperationException("Backend is already running.");
            }
            process?.Dispose();
            lifetime?.Dispose();
            dispatcher?.Dispose();
            init.SessionId = Guid.NewGuid().ToString("D");
            if (File.Exists(initFilePath))
            {
                File.Delete(initFilePath);
            }
            initFilePath = Path.Combine(Configuration.DocumentsDir, "init-" + init.SessionId + ".json");
            if (!Configuration.SaveJObject(JObject.FromObject(init), initFilePath))
            {
                return false;
            }
            lifetime = new CancellationTokenSource();
            dispatcher = new BoundedEventDispatcher();
            ready = new(TaskCreationOptions.RunContinuationsAsynchronously);
            eventDelivery = new(TaskCreationOptions.RunContinuationsAsynchronously);
            tracker = new(init.SessionId);
            Volatile.Write(ref fatalNotified, 0);
            tracker.SequenceGapDetected += (expected, actual) => SequenceGapDetected?.Invoke(expected, actual);
            Task gameplay = ConsumeAsync(dispatcher.Gameplay, isGameplay: true, lifetime.Token);
            Task telemetry = ConsumeAsync(dispatcher.Telemetry, isGameplay: false, lifetime.Token);
            workers = [gameplay, telemetry];
            try
            {
                process = new Process
                {
                    StartInfo = startInfoFactory?.Invoke(initFilePath) ?? new ProcessStartInfo
                    {
                        FileName = Path.Combine(Configuration.AppDir, "python", "python.exe"),
                        Arguments = $"-E -B -m {BackendEntrypoint.PythonModule} \"{initFilePath}\"",
                        UseShellExecute = false,
                        RedirectStandardError = true,
                        CreateNoWindow = true,
                        WorkingDirectory = Configuration.AppDir,
                    },
                };
                if (!process.Start())
                {
                    throw new IOException("Failed to launch backend.");
                }
                ChildProcessTracker.AddProcess(process);
                Task reader = ReadStderrAsync(process.StandardError.BaseStream, lifetime.Token);
                workers = [gameplay, telemetry, reader];
                var announcement = await ready.Task.WaitAsync(TimeSpan.FromSeconds(15), ct).ConfigureAwait(false);
                client = new TcpClient { NoDelay = true };
                using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
                timeout.CancelAfter(TimeSpan.FromSeconds(5));
                await client.ConnectAsync("127.0.0.1", announcement.Port, timeout.Token).ConfigureAwait(false);
                return true;
            }
            catch (Exception ex)
            {
                Configuration.Logger.LogError(ex, "Backend startup failed.");
                await StopAsync().ConfigureAwait(false);
                return false;
            }
        }

        public void ActivateEventDelivery() => eventDelivery?.TrySetResult();

        private async Task ReadStderrAsync(Stream stream, CancellationToken ct)
        {
            try
            {
                await foreach (var frame in new FramedNdjsonReader().ReadAsync(stream, ct).ConfigureAwait(false))
                {
                    if (frame.Error != null)
                    {
                        Configuration.Logger.LogWarning("{Code}: {Message}", frame.Error.Code, frame.Error.Message);
                        continue;
                    }
                    if (!EnvelopeCodec.TryDecode(frame.Line!, out var envelope, out var error))
                    {
                        // Older emitters wrap semantic events in level/data.
                        try
                        {
                            var legacy = JObject.Parse(frame.Line!);
                            if (legacy["protocol_version"] == null && legacy["data"] is JObject data)
                            {
                                envelope = new ProtocolEnvelope
                                {
                                    Kind = legacy.Value<string>("level") == "INFO" && data["type"] != null ? "event" : "diagnostic",
                                    Payload = data,
                                };
                                await dispatcher!.DispatchAsync(envelope, ct).ConfigureAwait(false);
                                continue;
                            }
                        }
                        catch (JsonException)
                        {
                        }
                        Configuration.Logger.LogWarning("[python] {Code}: {Line}", error?.Code, frame.Line);
                        continue;
                    }
                    if (!tracker!.Accept(envelope!, out error))
                    {
                        Configuration.Logger.LogWarning("{Code}: {Message}", error?.Code, error?.Message);
                        continue;
                    }
                    await dispatcher!.DispatchAsync(envelope!, ct).ConfigureAwait(false);
                }
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
            }
            catch (Exception ex)
            {
                ready!.TrySetException(ex);
                MessageReceived?.Invoke(null, ex);
                Kill();
            }
            finally
            {
                // Complete dispatch channels so queued terminal acks drain before EOF fails unanswered requests.
                dispatcher?.Dispose();
            }
        }

        private async Task ConsumeAsync(ChannelReader<ProtocolEnvelope> reader, bool isGameplay, CancellationToken ct)
        {
            try
            {
                await foreach (var envelope in reader.ReadAllAsync(ct).ConfigureAwait(false))
                {
                    if (envelope.Kind == "lifecycle" && envelope.Payload.Value<string>("event") == "ready")
                    {
                        ReadyPayload? payload;
                        try
                        {
                            payload = envelope.Payload.ToObject<ReadyPayload>();
                        }
                        catch (Exception ex) when (ex is JsonException or FormatException or InvalidCastException)
                        {
                            Configuration.Logger.LogWarning(ex, "Ignoring malformed ready payload.");
                            continue;
                        }
                        if (payload == null || payload.Port is < 1 or > 65535 || payload.Mode is not ("live" or "replay"))
                        {
                            ready!.TrySetException(new InvalidDataException("Invalid ready payload."));
                        }
                        else
                        {
                            ready!.TrySetResult(payload);
                        }
                    }
                    else if (envelope.Kind == "lifecycle" && envelope.Payload.Value<string>("event") == "error")
                    {
                        Configuration.Logger.LogError("[python] {Code}: {Message}", envelope.Error?.Code, envelope.Error?.Message);
                        if (envelope.Payload["fatal"]?.Type == JTokenType.Boolean && envelope.Payload.Value<bool>("fatal"))
                        {
                            var exception = new InvalidDataException(envelope.Error?.Message ?? "Fatal backend error.");
                            tracker!.MarkIncomplete();
                            ready!.TrySetException(exception);
                            if (Interlocked.Exchange(ref fatalNotified, 1) == 0)
                            {
                                FatalErrorDetected?.Invoke();
                            }
                            MessageReceived?.Invoke(null, exception);
                        }
                    }
                    else if (envelope.Kind == "ack")
                    {
                        AckPayload? ack;
                        try
                        {
                            ack = envelope.Payload.ToObject<AckPayload>();
                        }
                        catch (Exception ex) when (ex is JsonException or FormatException or InvalidCastException)
                        {
                            Configuration.Logger.LogWarning(ex, "Ignoring malformed ack payload for request {RequestId}.", envelope.RequestId);
                            continue;
                        }
                        if (ack == null)
                        {
                            continue;
                        }
                        ack.Error = envelope.Error;
                        if (ack.Stage is "applied" or "completed" or "rejected"
                            && requests.TryGetValue(envelope.RequestId!, out var request))
                        {
                            request.TrySetResult(ack);
                        }
                    }
                    else if (envelope.Kind is "event" or "telemetry")
                    {
                        await eventDelivery!.Task.WaitAsync(ct).ConfigureAwait(false);
                        MessageReceived?.Invoke(new JObject { ["level"] = "INFO", ["data"] = envelope.Payload }, null);
                    }
                    else if (envelope.Kind == "diagnostic")
                    {
                        Configuration.Logger.LogInformation("[python] {Diagnostic}", envelope.Payload.ToString(Formatting.None));
                    }
                }
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
            }
            catch (Exception ex)
            {
                ready!.TrySetException(ex);
                MessageReceived?.Invoke(null, ex);
                Kill();
            }
            finally
            {
                if (isGameplay)
                {
                    if (!ct.IsCancellationRequested && ready?.Task.IsCompletedSuccessfully == true && process != null)
                    {
                        try
                        {
                            if (process.HasExited || process.WaitForExit(200))
                            {
                                if (process.ExitCode != 0)
                                {
                                    NotifyAbnormalPostReadyExit(process.ExitCode);
                                }
                            }
                        }
                        catch (InvalidOperationException)
                        {
                        }
                    }
                    ready!.TrySetException(new EndOfStreamException("Backend exited before ready."));
                    foreach (var request in requests.Values)
                    {
                        request.TrySetException(new EndOfStreamException("Backend stream closed."));
                    }
                }
            }
        }

        private void NotifyAbnormalPostReadyExit(int exitCode)
        {
            if (ready?.Task.IsCompletedSuccessfully != true || Interlocked.Exchange(ref fatalNotified, 1) != 0)
            {
                return;
            }
            tracker?.MarkIncomplete();
            Configuration.Logger.LogWarning("Backend exited abnormally with code {ExitCode}.", exitCode);
            FatalErrorDetected?.Invoke();
        }

        public async Task<AckPayload> SendCommandAsync(string commandName, JObject? args = null,
            string? requestId = null, CancellationToken ct = default)
        {
            if (client == null || init == null)
            {
                throw new InvalidOperationException("Backend is not connected.");
            }
            requestId ??= Guid.NewGuid().ToString("D");
            var completion = new TaskCompletionSource<AckPayload>(TaskCreationOptions.RunContinuationsAsynchronously);
            if (!requests.TryAdd(requestId, completion))
            {
                throw new InvalidOperationException("Request is already pending.");
            }
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct, lifetime!.Token);
            timeout.CancelAfter(TimeSpan.FromSeconds(5));
            try
            {
                byte[] bytes = EnvelopeCodec.Encode(new ProtocolEnvelope
                {
                    SessionId = init.SessionId,
                    Kind = "command",
                    RequestId = requestId,
                    TimestampMs = Environment.TickCount64,
                    Payload = JObject.FromObject(new CommandPayload { Name = commandName, Args = args ?? new() }),
                });
                await writeGate.WaitAsync(timeout.Token).ConfigureAwait(false);
                try
                {
                    await client.GetStream().WriteAsync(bytes, timeout.Token).ConfigureAwait(false);
                }
                finally
                {
                    writeGate.Release();
                }
                return await completion.Task.WaitAsync(timeout.Token).ConfigureAwait(false);
            }
            finally
            {
                requests.TryRemove(requestId, out _);
            }
        }

        public async Task Send(object message_obj)
        {
            var message = JObject.FromObject(message_obj);
            await SendCommandAsync(message.Value<string>("input_type") ?? message.Value<string>("name")
                ?? throw new ArgumentException("Missing command name."), message["args"] as JObject).ConfigureAwait(false);
        }

        public bool HasExited() => process == null || process.HasExited;

        public void Kill()
        {
            lifetime?.Cancel();
            client?.Dispose();
            try
            {
                if (process != null && !process.HasExited)
                {
                    process.Kill(entireProcessTree: true);
                }
            }
            catch (InvalidOperationException)
            {
            }
        }

        public async Task StopAsync(CancellationToken ct = default)
        {
            bool stopAcknowledged = false;
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
            timeout.CancelAfter(TimeSpan.FromSeconds(2));
            try
            {
                if (client != null && !HasExited())
                {
                    var ack = await SendCommandAsync("stop", ct: timeout.Token).ConfigureAwait(false);
                    stopAcknowledged = ack.Ok && ack.Stage == "completed";
                }
                if (process != null)
                {
                    await process!.WaitForExitAsync(timeout.Token).ConfigureAwait(false);
                }
                // EOF completes the channels; drain terminal records before cancelling readers.
                await Task.WhenAll(workers).WaitAsync(timeout.Token).ConfigureAwait(false);
                if (process != null && process.HasExited && process.ExitCode != 0)
                {
                    NotifyAbnormalPostReadyExit(process.ExitCode);
                }
            }
            catch (Exception ex) when (ex is OperationCanceledException or IOException or SocketException or InvalidOperationException)
            {
                Configuration.Logger.LogDebug(ex, "Backend graceful stop fell back to termination.");
                if (!stopAcknowledged && ready?.Task.IsCompletedSuccessfully == true)
                {
                    tracker?.MarkIncomplete();
                    if (Interlocked.Exchange(ref fatalNotified, 1) == 0)
                    {
                        Configuration.Logger.LogWarning("Backend did not acknowledge completed stop; tracking may be incomplete.");
                        FatalErrorDetected?.Invoke();
                    }
                }
            }
            finally
            {
                Kill();
                dispatcher?.Dispose();
            }
            try
            {
                await Task.WhenAll(workers).WaitAsync(TimeSpan.FromSeconds(2)).ConfigureAwait(false);
            }
            catch (TimeoutException)
            {
                Configuration.Logger.LogWarning("Backend reader shutdown timed out.");
            }
            if (initFilePath != null && File.Exists(initFilePath))
            {
                File.Delete(initFilePath);
            }
        }

        public async ValueTask DisposeAsync()
        {
            await StopAsync().ConfigureAwait(false);
            process?.Dispose();
            lifetime?.Dispose();
            writeGate.Dispose();
        }
    }
}
