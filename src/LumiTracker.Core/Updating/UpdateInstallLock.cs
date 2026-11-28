namespace LumiTracker.Core.Updating;

public sealed class UpdateInstallLock : IDisposable
{
    private readonly FileStream _stream;

    private UpdateInstallLock(FileStream stream)
    {
        _stream = stream;
    }

    public static UpdateInstallLock? TryAcquire(string installRoot)
    {
        Directory.CreateDirectory(installRoot);
        try
        {
            return new(new FileStream(Path.Combine(installRoot, ".update.lock"),
                FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None));
        }
        catch (IOException ex) when ((ex.HResult & 0xffff) is 32 or 33)
        {
            return null;
        }
    }

    public void Dispose() => _stream.Dispose();
}
