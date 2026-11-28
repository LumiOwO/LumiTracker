using System.Globalization;
using System.Security.Cryptography;

namespace LumiTracker.Core.Updating;

public static class UpdateFormatting
{
    public static string FormatBytes(double bytes)
    {
        bytes = double.IsFinite(bytes) ? Math.Max(0, bytes) : 0;
        (double divisor, string unit) = bytes >= 1024 * 1024 * 1024
            ? (1024d * 1024 * 1024, "GB") : bytes >= 1024 * 1024 ? (1024d * 1024, "MB") : (1024d, "KB");
        return (bytes / divisor).ToString("0.00", CultureInfo.InvariantCulture) + " " + unit;
    }

    public static string FormatTime(double seconds)
    {
        int value = double.IsNaN(seconds) ? 0 : (int)Math.Clamp(seconds, 0, 5999);
        return (value / 60).ToString("D2", CultureInfo.InvariantCulture) + ":"
            + (value % 60).ToString("D2", CultureInfo.InvariantCulture);
    }

    public static async Task<string> ComputeFileMd5Async(string path, CancellationToken cancellationToken = default)
    {
        await using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 81920, true);
        return HashBytesToString(await MD5.HashDataAsync(stream, cancellationToken).ConfigureAwait(false));
    }

    public static string HashBytesToString(byte[]? bytes) => bytes == null ? "" : Convert.ToHexString(bytes).ToLowerInvariant();
}

public sealed record UpdateDownloadProgress(long DownloadedBytes, long TotalBytes, double BytesPerSecond, double ElapsedSeconds)
{
    public double RemainingSeconds => BytesPerSecond > 0 ? Math.Max(0, TotalBytes - DownloadedBytes) / BytesPerSecond : 0;
    public double Progress => TotalBytes > 0 ? Math.Clamp((double)DownloadedBytes / TotalBytes, 0, 1) : 0;
}
