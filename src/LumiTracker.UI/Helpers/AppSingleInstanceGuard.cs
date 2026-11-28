using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using LumiTracker.Config;

namespace LumiTracker
{
    public class AppSingleInstanceGuard
    {
        private static string InstanceName
        {
            get
            {
                string? id = Environment.GetEnvironmentVariable("LUMITRACKER_INSTANCE_ID");
                return Configuration.AppName + (string.IsNullOrEmpty(id) ? "" : "_" + id);
            }
        }

        private Mutex? mutex = null;

        private CancellationTokenSource? _pipeCts = null;

        private Application? App = null;

        public bool IsAppRunning { get; private set; } = false;

        public void Init(Application app)
        {
            App = app;

            bool createdNew;
            mutex = new Mutex(true, InstanceName, out createdNew);
            if (!createdNew)
            {
                // Application is already running
                SignalFirstInstance();
                Application.Current.Shutdown();
                return;
            }

            _pipeCts = new CancellationTokenSource();
            // Start listening for pipe messages asynchronously
            Task.Run(() => ListenForPipeMessagesAsync(_pipeCts.Token));
            IsAppRunning = true;
        }

        public void Release()
        {
            IsAppRunning = false;
            if (_pipeCts != null)
            {
                try
                {
                    _pipeCts.Cancel();
                }
                catch
                {
                }
                _pipeCts.Dispose();
                _pipeCts = null;
            }
            if (mutex != null)
            {
                try
                {
                    mutex.ReleaseMutex();
                }
                catch
                {
                }
                mutex.Dispose();
                mutex = null;
            }
        }

        private void SignalFirstInstance()
        {
            try
            {
                using (NamedPipeClientStream client = new NamedPipeClientStream(".", "Pipe_" + InstanceName, PipeDirection.Out))
                {
                    client.Connect(1000); // Try to connect for 1 second
                    using (StreamWriter writer = new StreamWriter(client))
                    {
                        writer.WriteLine("Activate");
                    }
                }
            }
            catch (Exception)
            {
                // Just exit
            }
        }

        private async Task ListenForPipeMessagesAsync(CancellationToken cancellationToken)
        {
            while (!cancellationToken.IsCancellationRequested)
            {
                try
                {
                    using (NamedPipeServerStream server = new NamedPipeServerStream("Pipe_" + InstanceName, PipeDirection.In))
                    {
                        await server.WaitForConnectionAsync(cancellationToken);

                        using (StreamReader reader = new StreamReader(server))
                        {
                            string? message = await reader.ReadLineAsync(cancellationToken);
                            if (message != null && message == "Activate")
                            {
                                App!.Dispatcher.Invoke(() => BringToFront());
                            }
                        }
                    }
                }
                catch (OperationCanceledException)
                {
                    break;
                }
                catch
                {
                    if (cancellationToken.IsCancellationRequested)
                    {
                        break;
                    }
                }
            }
        }

        [DllImport("user32.dll")]
        private static extern bool SetForegroundWindow(IntPtr hWnd);

        [DllImport("kernel32.dll")]
        private static extern IntPtr GetConsoleWindow();

        [DllImport("user32.dll")]
        private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        private void BringToFront()
        {
            var mainWindow = Application.Current.MainWindow;
            if (mainWindow != null)
            {
                if (mainWindow.WindowState == WindowState.Minimized)
                {
                    mainWindow.WindowState = WindowState.Normal;
                }
                mainWindow.Activate();
                mainWindow.Topmost = true;  // set topmost
                mainWindow.Topmost = false; // remove topmost
                mainWindow.Focus();         // set focus
            }
            else
            {
                IntPtr consoleWindow = GetConsoleWindow();
                if (consoleWindow != IntPtr.Zero)
                {
                    // Show and restore the console window if minimized
                    const int SW_RESTORE = 9;    // Restore window
                    ShowWindow(consoleWindow, SW_RESTORE);
                    // Give a moment for the console window to show
                    Thread.Sleep(100);

                    bool success = SetForegroundWindow(consoleWindow);
                }
            }
        }
    }
}
