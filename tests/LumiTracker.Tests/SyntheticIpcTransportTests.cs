using LumiTracker.Config;
using LumiTracker.Core.Protocol;
using Newtonsoft.Json.Linq;
using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using Xunit;
using Xunit.Abstractions;

namespace LumiTracker.Tests
{
    public sealed class SyntheticIpcTransportTests(ITestOutputHelper output)
    {
        [Fact]
        public async Task GameplayBackpressureWaitsAndStallRaisesExplicitFault()
        {
            using var dispatcher = new BoundedEventDispatcher(1, 1) { OverflowTimeout = TimeSpan.FromMilliseconds(200) };
            await dispatcher.DispatchAsync(new() { Kind = "event" });
            Task pending = dispatcher.DispatchAsync(new() { Kind = "ack" }).AsTask();
            Assert.False(pending.IsCompleted);
            Assert.Equal("event", (await dispatcher.Gameplay.ReadAsync()).Kind);
            await pending;
            Assert.Equal("ack", (await dispatcher.Gameplay.ReadAsync()).Kind);
            await dispatcher.DispatchAsync(new() { Kind = "lifecycle" });
            var ex = await Assert.ThrowsAsync<IOException>(() => dispatcher.DispatchAsync(new() { Kind = "event" }).AsTask());
            Assert.Equal(ProtocolErrorCodes.QueueOverflow, ex.Message);
        }

        [Fact]
        public async Task DisposableDropCountersCountEvictedKindAtomically()
        {
            using var dispatcher = new BoundedEventDispatcher();
            for (int i = 0; i < 256; i++)
            {
                await dispatcher.DispatchAsync(new() { Kind = i % 2 == 0 ? "telemetry" : "diagnostic" });
            }
            await Task.WhenAll(Enumerable.Range(0, 512).Select(_ =>
                dispatcher.DispatchAsync(new() { Kind = "telemetry" }).AsTask()));
            Assert.Equal(384, dispatcher.DroppedTelemetryCount);
            Assert.Equal(128, dispatcher.DroppedDiagnosticCount);
            Assert.Equal(256, dispatcher.Telemetry.Count);
            Assert.Equal(0, dispatcher.Gameplay.Count);
        }

        [Fact]
        public async Task SyntheticLoopbackTransport100RttAnd500EventBurst()
        {
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(15));
            using var listener = new TcpListener(IPAddress.Loopback, 0);
            listener.Start();
            using var host = new TcpClient { NoDelay = true };
            Task<TcpClient> accepting = listener.AcceptTcpClientAsync();
            await host.ConnectAsync(IPAddress.Loopback, ((IPEndPoint)listener.LocalEndpoint).Port, timeout.Token);
            using var mock = await accepting;
            mock.NoDelay = true;
            string session = Guid.NewGuid().ToString("D");
            Task endpoint = Task.Run(async () =>
            {
                ulong seq = 0;
                await foreach (var frame in new FramedNdjsonReader().ReadAsync(mock.GetStream(), timeout.Token))
                {
                    Assert.True(EnvelopeCodec.TryDecode(frame.Line!, out var command, out _));
                    string name = command!.Payload.Value<string>("name")!;
                    if (name == "burst")
                    {
                        for (int i = 0; i < 500; i++)
                        {
                            await mock.GetStream().WriteAsync(EnvelopeCodec.Encode(new()
                            {
                                SessionId = session,
                                Kind = "event",
                                Seq = ++seq,
                                TimestampMs = 1,
                                Payload = new JObject { ["type"] = "Round", ["round"] = i },
                            }), timeout.Token);
                        }
                        break;
                    }
                    await mock.GetStream().WriteAsync(EnvelopeCodec.Encode(new()
                    {
                        SessionId = session,
                        Kind = "ack",
                        Seq = ++seq,
                        RequestId = command.RequestId,
                        TimestampMs = 1,
                        Payload = JObject.FromObject(new AckPayload { Command = name, Stage = "completed", Ok = true, State = "paused", Mode = "replay" }),
                    }), timeout.Token);
                }
            }, timeout.Token);
            await using var responses = new FramedNdjsonReader().ReadAsync(host.GetStream(), timeout.Token).GetAsyncEnumerator();
            var rtt = new List<double>();
            var tracker = new SessionProtocolTracker(session);
            for (int i = 0; i < 100; i++)
            {
                string request = Guid.NewGuid().ToString("D");
                long start = Stopwatch.GetTimestamp();
                await host.GetStream().WriteAsync(EnvelopeCodec.Encode(new()
                {
                    SessionId = session,
                    Kind = "command",
                    RequestId = request,
                    TimestampMs = 1,
                    Payload = JObject.FromObject(new CommandPayload { Name = "status" }),
                }), timeout.Token);
                Assert.True(await responses.MoveNextAsync());
                rtt.Add(Stopwatch.GetElapsedTime(start).TotalMilliseconds);
                Assert.True(EnvelopeCodec.TryDecode(responses.Current.Line!, out var ack, out _));
                Assert.Equal(request, ack!.RequestId);
                Assert.True(tracker.Accept(ack, out _));
            }
            long burstStart = Stopwatch.GetTimestamp();
            await host.GetStream().WriteAsync(EnvelopeCodec.Encode(new()
            {
                SessionId = session,
                Kind = "command",
                RequestId = Guid.NewGuid().ToString("D"),
                TimestampMs = 1,
                Payload = JObject.FromObject(new CommandPayload { Name = "burst" }),
            }), timeout.Token);
            for (int i = 0; i < 500; i++)
            {
                Assert.True(await responses.MoveNextAsync());
                Assert.True(EnvelopeCodec.TryDecode(responses.Current.Line!, out var message, out _));
                Assert.True(tracker.Accept(message!, out _));
                Assert.Equal(i, message!.Payload.Value<int>("round"));
            }
            double burstMs = Stopwatch.GetElapsedTime(burstStart).TotalMilliseconds;
            await endpoint;
            double p95 = rtt.Order().ElementAt(94);
            output.WriteLine($"Synthetic transport coverage only: 100 RTT p95={p95:F3} ms; 500 events={burstMs:F3} ms, throughput={500000 / Math.Max(burstMs, 0.001):F0}/s.");
            // Frozen M2.0 synthetic baseline; allow Windows scheduling and different framing overhead.
            const double baselineP95 = 0.1217;
            const double baselineBurst = 2.471;
            output.WriteLine($"Pre-M2 synthetic baseline: p95={baselineP95} ms; burst={baselineBurst} ms. Different endpoints; this is not a recognition benchmark.");
            Assert.True(p95 < Math.Max(10, baselineP95 * 40), $"Synthetic RTT p95 exceeded budget: {p95}");
            Assert.True(burstMs < Math.Max(100, baselineBurst * 40), $"Synthetic burst exceeded budget: {burstMs}");
            Assert.False(tracker.TrackingIncomplete);
        }
    }
}
