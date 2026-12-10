namespace LumiTracker.Core.Updating;

public static class InstallRootAccess
{
    public static bool CanWrite(string directory)
    {
        try
        {
            using var probe = new FileStream(Path.Combine(directory, $".write-probe-{Guid.NewGuid():N}.tmp"),
                FileMode.CreateNew, FileAccess.Write, FileShare.None, 1, FileOptions.DeleteOnClose);
            return true;
        }
        catch (UnauthorizedAccessException)
        {
            return false;
        }
        catch (IOException ex) when ((ex.HResult & 0xffff) == 5)
        {
            return false;
        }
    }
}
