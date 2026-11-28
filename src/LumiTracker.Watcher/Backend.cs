using Newtonsoft.Json.Linq;

namespace LumiTracker.Watcher
{
    public delegate void OnMessageReceivedCallback(JObject? message, Exception? exception);

    public interface IBackend
    {
        bool Init(CaptureInfo info);

        Task<bool> StartAsync();

        bool HasExited();

        void Kill();

        Task Send(object message_obj);

        event OnMessageReceivedCallback? MessageReceived;
    }

    public enum EBackend : int
    {
        Python,
        CSharp, // TODO: public class CoreSystem
    }

    public class BackendFactory
    {
        public static IBackend Create(EBackend type)
        {
            return type switch
            {
                EBackend.Python => new PythonBackend(),
                EBackend.CSharp => new PythonBackend(),
                _ => new PythonBackend(),
            };
        }
    }

}
