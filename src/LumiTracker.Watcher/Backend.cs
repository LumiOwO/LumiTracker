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
        CSharpEmbedded,
        CSharpDetached,
    }

    public class BackendFactory
    {
        public static IBackend Create(EBackend type)
        {
            return type switch
            {
                EBackend.Python => new PythonBackend(),
                EBackend.CSharpEmbedded => new PythonBackend(),
                EBackend.CSharpDetached => new PythonBackend(),
                _ => new PythonBackend(),
            };
        }
    }

}
