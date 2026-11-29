namespace LumiTracker.Core.Protocol
{
    public sealed class SessionProtocolTracker(string sessionId)
    {
        public string SessionId { get; } = sessionId;
        public ulong ExpectedSeq { get; private set; } = 1;
        public long StaleSessionCount { get; private set; }
        public long SeqGapCount { get; private set; }
        public bool TrackingIncomplete { get; private set; }
        public event Action<ulong, ulong>? SequenceGapDetected;

        public void MarkIncomplete() => TrackingIncomplete = true;

        public bool Accept(ProtocolEnvelope envelope, out ProtocolError? error)
        {
            error = null;
            if (envelope.ProtocolVersion != 1)
            {
                error = new(ProtocolErrorCodes.UnsupportedVersion, "Unsupported version.");
                return false;
            }
            if (envelope.SessionId != SessionId)
            {
                StaleSessionCount++;
                error = new(ProtocolErrorCodes.StaleSession, "Inactive session.");
                return false;
            }
            ulong actual = envelope.Seq ?? 0;
            if (actual != ExpectedSeq)
            {
                SeqGapCount++;
                TrackingIncomplete = true;
                error = new(ProtocolErrorCodes.SeqGap, "Sequence gap or regression.");
                SequenceGapDetected?.Invoke(ExpectedSeq, actual);
                if (actual < ExpectedSeq)
                {
                    return false;
                }
            }
            if (actual == ulong.MaxValue)
            {
                TrackingIncomplete = true;
                return false;
            }
            ExpectedSeq = actual + 1;
            return true;
        }
    }
}
