using System.Diagnostics;
using System.IO;
using LumiTracker.Config;
using Microsoft.Extensions.Logging;

namespace LumiTracker.UI.Services
{
    public static class ShellHelper
    {
        public static async Task RevealInExplorerAsync(string path)
        {
            if (Directory.Exists(path))
            {
                // If it's a directory, open it
                var dirInfo = new DirectoryInfo(path);
                await Task.Run(() => Process.Start("explorer.exe", dirInfo.FullName));
            }
            else if (File.Exists(path))
            {
                // If it's a file, open the directory containing the file and select the file
                var fileInfo = new FileInfo(path);
                await Task.Run(() => Process.Start("explorer.exe", $"/select,\"{fileInfo.FullName}\""));
            }
            else
            {
                Configuration.Logger.LogError("[RevealInExplorer] Path not found.");
            }
        }

    }
}
