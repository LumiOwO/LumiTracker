using LumiTracker.Core.Protocol;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System.Text;
using System.Net;
using System.Net.Sockets;
using LumiTracker.Config;
using Xunit;

namespace LumiTracker.Tests
{
    public sealed class ProtocolVectorsTests
    {
        [Fact]
        public async Task OrderlyObCloseDeliversFinalEventsToLoopbackInOrder()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(10));
            var listener = new TcpListener(IPAddress.Loopback, 0);
            listener.Start();
            var client = new OBClientService("127.0.0.1", ((IPEndPoint)listener.LocalEndpoint).Port);
            async Task<List<EGameEvent>> ReceiveAsync()
            {
                using var accepted = await listener.AcceptTcpClientAsync(deadline.Token);
                using var stream = accepted.GetStream();
                await OBHandshake.ReadClientGuidExactAsync(stream, ct: deadline.Token);
                await OBHandshake.WriteAckAsync(stream, true, deadline.Token);
                var received = new List<EGameEvent>();
                await foreach (var message in OBTransportCodec.ReadEventsAsync(stream, ct: deadline.Token))
                {
                    received.Add(message.Event);
                }
                return received;
            }
            var receiver = ReceiveAsync();
            try
            {
                Assert.True(await client.ConnectAsync());
                client.Enqueue(new GameEventMessage { Event = EGameEvent.GameStart });
                for (int index = 0; index < 100; index++)
                {
                    client.Enqueue(new GameEventMessage { Event = EGameEvent.Round, Data = new() { ["round"] = index } });
                }
                client.Enqueue(new GameEventMessage { Event = EGameEvent.GameOver });
                Assert.True(await client.CloseGracefullyAsync(TimeSpan.FromSeconds(3)));
                Assert.True(await client.CloseGracefullyAsync(TimeSpan.FromSeconds(1)));
                var received = await receiver.WaitAsync(deadline.Token);
                Assert.Equal(102, received.Count);
                Assert.Equal(EGameEvent.GameStart, received[0]);
                Assert.All(received.Skip(1).Take(100), value => Assert.Equal(EGameEvent.Round, value));
                Assert.Equal(EGameEvent.GameOver, received[^1]);
                Assert.False(client.Connected());
            }
            finally
            {
                client.Close();
                listener.Stop();
            }
        }

        [Fact]
        public async Task ObCloseDuringHandshakeCancelsConnectionWithoutWaitingForAck()
        {
            using var workspace = new TestWorkspace();
            workspace.InitializeConfiguration();
            using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(5));
            var listener = new TcpListener(IPAddress.Loopback, 0);
            listener.Start();
            var client = new OBClientService("127.0.0.1", ((IPEndPoint)listener.LocalEndpoint).Port);
            try
            {
                var connect = client.ConnectAsync();
                using var accepted = await listener.AcceptTcpClientAsync(deadline.Token);
                await OBHandshake.ReadClientGuidExactAsync(accepted.GetStream(), ct: deadline.Token);
                Assert.False(await client.CloseGracefullyAsync(TimeSpan.FromMilliseconds(100)));
                Assert.False(await connect.WaitAsync(deadline.Token));
                Assert.False(client.Connected());
            }
            finally
            {
                client.Close();
                listener.Stop();
            }
        }

        private static JObject Vectors => JObject.Parse(File.ReadAllText(Path.Combine(
            TestWorkspace.RepoRoot, "tests", "fixtures", "protocol_vectors.json")));

        [Fact]
        public void AllValidGoldenEnvelopesDecodeAndRoundTrip()
        {
            foreach (var vector in Vectors["valid_envelopes"]!)
            {
                Assert.True(EnvelopeCodec.TryDecode(vector.Value<string>("line")!, out var envelope, out var error), error?.Message);
                Assert.Equal(vector.Value<string>("expected_kind"), envelope!.Kind);
                if (vector["expected_seq"] != null)
                {
                    Assert.Equal(vector.Value<ulong>("expected_seq"), envelope.Seq);
                }
                if (vector["expected_request_id"] != null)
                {
                    Assert.Equal(vector.Value<string>("expected_request_id"), envelope.RequestId);
                }
                if (vector["expected_command"] != null)
                {
                    Assert.Equal(vector.Value<string>("expected_command"), envelope.Payload.Value<string>("name"));
                }
                if (vector["expected_event"] != null)
                {
                    Assert.Equal(vector.Value<string>("expected_event"), envelope.Payload.Value<string>("type"));
                }
                Assert.True(JToken.DeepEquals(JObject.Parse(vector.Value<string>("line")!),
                    JObject.Parse(Encoding.UTF8.GetString(EnvelopeCodec.Encode(envelope)))));
            }
        }

        [Theory]
        [InlineData(false)]
        [InlineData(true)]
        public void AllGoldenChunkVectorsAndOneByteTorture(bool oneByte)
        {
            foreach (var vector in Vectors["chunk_framing_vectors"]!)
            {
                var reader = new FramedNdjsonReader();
                var frames = new List<FramedLine>();
                foreach (var hex in vector["chunks_hex"]!)
                {
                    byte[] bytes = Convert.FromHexString(hex.Value<string>()!);
                    if (oneByte)
                    {
                        foreach (byte b in bytes)
                        {
                            frames.AddRange(reader.Feed(new[] { b }));
                        }
                    }
                    else
                    {
                        frames.AddRange(reader.Feed(bytes));
                    }
                }
                if (vector["expected_frames"] != null)
                {
                    Assert.Equal(vector["expected_frames"]!.ToObject<string[]>(),
                        frames.Where(x => x.Line != null).Select(x => x.Line).ToArray());
                    Assert.Equal(vector["expected_errors"]!.ToObject<string[]>(),
                        frames.Where(x => x.Error != null).Select(x => x.Error!.Code).ToArray());
                }
                else
                {
                    Assert.Equal(vector["expected_raw_lines"]!.ToObject<string[]>(), frames.Select(x => x.Line).ToArray());
                    int good = 0;
                    int bad = 0;
                    foreach (var frame in frames)
                    {
                        try
                        {
                            JObject.Parse(frame.Line!);
                            good++;
                        }
                        catch (JsonException)
                        {
                            bad++;
                        }
                    }
                    Assert.Equal(vector.Value<int>("expected_valid_json_count"), good);
                    Assert.Equal(vector.Value<int>("expected_error_count"), bad);
                }
            }
        }

        [Fact]
        public void OversizedGoldenFrameIsDiscardedOnceAndRecovers()
        {
            var vector = Vectors["oversized_frame_vector"]!;
            var reader = new FramedNdjsonReader();
            var results = new List<FramedLine>();
            byte[] bytes = Encoding.UTF8.GetBytes(new string('x', vector.Value<int>("oversize_payload_bytes"))
                + "\n" + vector.Value<string>("trailing_valid_line") + "\n");
            for (int offset = 0; offset < bytes.Length; offset += 4096)
            {
                results.AddRange(reader.Feed(bytes.AsSpan(offset, Math.Min(4096, bytes.Length - offset))));
            }
            Assert.Equal(vector.Value<string>("expected_error"), Assert.Single(results, x => x.Error != null).Error!.Code);
            Assert.Equal(vector.Value<string>("trailing_valid_line"), Assert.Single(results, x => x.Line != null).Line);
            var exact = new FramedNdjsonReader().Feed(Encoding.UTF8.GetBytes(new string('x', 65536) + "\n"));
            Assert.Null(Assert.Single(exact).Error);
        }

        [Fact]
        public void GoldenStaleVersionGapAndRegressionRules()
        {
            var vectors = Vectors;
            var sequence = vectors["sequence_and_session_vectors"]!;
            var tracker = new SessionProtocolTracker(vectors.Value<string>("session_id")!);
            Assert.True(EnvelopeCodec.TryDecode(sequence.Value<string>("stale_session_line")!, out var stale, out _));
            Assert.False(tracker.Accept(stale!, out var error));
            Assert.Equal(ProtocolErrorCodes.StaleSession, error!.Code);
            Assert.Equal(1, tracker.StaleSessionCount);
            Assert.Equal(1UL, tracker.ExpectedSeq);
            Assert.False(EnvelopeCodec.TryDecode(sequence.Value<string>("unsupported_version_line")!, out _, out error));
            Assert.Equal(ProtocolErrorCodes.UnsupportedVersion, error!.Code);
            var gaps = new List<(ulong Expected, ulong Actual)>();
            tracker.SequenceGapDetected += (expected, actual) => gaps.Add((expected, actual));
            foreach (var line in sequence["seq_gap_lines"]!)
            {
                Assert.True(EnvelopeCodec.TryDecode(line.Value<string>()!, out var envelope, out _));
                Assert.True(tracker.Accept(envelope!, out _));
            }
            Assert.Equal((sequence["expected_gap"]!.Value<ulong>("expected_seq"),
                sequence["expected_gap"]!.Value<ulong>("actual_seq")), Assert.Single(gaps));
            Assert.True(tracker.TrackingIncomplete);
            Assert.Equal(5UL, tracker.ExpectedSeq);
            Assert.True(EnvelopeCodec.TryDecode(sequence["seq_gap_lines"]![0]!.Value<string>()!, out var duplicate, out _));
            Assert.False(tracker.Accept(duplicate!, out _));
            Assert.Equal(5UL, tracker.ExpectedSeq);
        }

        [Fact]
        public void PrettyPrintedDiagnosticsDoNotPoisonNextEnvelope()
        {
            string valid = Vectors["valid_envelopes"]![0]!.Value<string>("line")!;
            var frames = new FramedNdjsonReader().Feed(Encoding.UTF8.GetBytes("Traceback:\n{\n  \"info\": \"diagnostic\"\n}\n" + valid + "\n"));
            Assert.Equal(1, frames.Count(x => EnvelopeCodec.TryDecode(x.Line!, out _, out _)));
        }

        [Fact]
        public async Task GoldenObHandshakeFragmentsAckAndEventIsolation()
        {
            var vector = Vectors["ob_handshake_vectors"]!;
            byte[] guidBytes = Encoding.UTF8.GetBytes(string.Concat(vector["guid_chunks_utf8"]!.Values<string>()));
            using var fragmented = new FragmentStream(guidBytes, 1);
            Assert.Equal(Guid.Parse(vector.Value<string>("client_guid")!), await OBHandshake.ReadClientGuidExactAsync(fragmented));
            using var output = new MemoryStream();
            await OBHandshake.WriteClientGuidAsync(output, Guid.Parse(vector.Value<string>("client_guid")!));
            Assert.Equal(guidBytes, output.ToArray());
            foreach (bool accept in new[] { true, false })
            {
                using var ack = new MemoryStream();
                await OBHandshake.WriteAckAsync(ack, accept);
                Assert.Equal(Convert.FromHexString(vector.Value<string>(accept ? "accept_byte_hex" : "reject_byte_hex")!), ack.ToArray());
                ack.Position = 0;
                Assert.Equal(accept, await OBHandshake.ReadAckAsync(ack));
            }
            byte[] streamBytes = vector["stream_chunks_hex"]!.Values<string>().SelectMany(x => Convert.FromHexString(x!)).ToArray();
            using var stream = new FragmentStream(streamBytes, 1);
            var events = new List<string>();
            var errors = new List<ProtocolError>();
            await foreach (var message in OBTransportCodec.ReadEventsAsync(stream, errors.Add))
            {
                events.Add(message.Event.ToString());
                if (message.Data.TryGetValue("name", out var name))
                {
                    Assert.Equal("甘雨", name.Value<string>());
                }
            }
            Assert.Equal(vector["expected_valid_events"]!.ToObject<string[]>(), events);
            Assert.Equal(vector.Value<int>("expected_invalid_lines"), errors.Count);
        }

        [Fact]
        public async Task ObPartialGuidAndTimeoutFailCleanly()
        {
            using var partial = new FragmentStream(Encoding.ASCII.GetBytes("partial"), 1);
            await Assert.ThrowsAsync<EndOfStreamException>(() => OBHandshake.ReadClientGuidExactAsync(partial));
            using var invalid = new MemoryStream(Encoding.ASCII.GetBytes(new string('x', 36)));
            await Assert.ThrowsAsync<InvalidDataException>(() => OBHandshake.ReadClientGuidExactAsync(invalid));
            using var blocked = new BlockingStream();
            await Assert.ThrowsAnyAsync<OperationCanceledException>(() =>
                OBHandshake.ReadClientGuidExactAsync(blocked, TimeSpan.FromMilliseconds(20)));
        }

        internal sealed class FragmentStream(byte[] bytes, int size) : MemoryStream(bytes)
        {
            public override ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken cancellationToken = default)
                => base.ReadAsync(buffer[..Math.Min(buffer.Length, size)], cancellationToken);
        }

        private sealed class BlockingStream : MemoryStream
        {
            public override async ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken cancellationToken = default)
            {
                await Task.Delay(Timeout.Infinite, cancellationToken);
                return 0;
            }
        }
    }
}
