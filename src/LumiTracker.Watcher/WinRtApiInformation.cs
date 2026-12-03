using System.Runtime.InteropServices;

namespace LumiTracker.Watcher
{
    public static class WinRtApiInformation
    {
        private const int RpcEChangedMode = unchecked((int)0x80010106);
        private static readonly Guid ApiInformationStaticsId = new("997439FE-F681-4A11-B416-C13A47E8BA36");

        public static bool IsPropertyPresent(string typeName, string propertyName)
        {
            if (!OperatingSystem.IsWindows() || string.IsNullOrEmpty(typeName) || string.IsNullOrEmpty(propertyName))
            {
                return false;
            }

            try
            {
                return QueryProperty(typeName, propertyName);
            }
            catch (Exception ex) when (ex is DllNotFoundException or EntryPointNotFoundException
                or SEHException or COMException or BadImageFormatException)
            {
                return false;
            }
        }

        private static bool QueryProperty(string typeName, string propertyName)
        {
            bool uninitialize = false;
            IntPtr factory = IntPtr.Zero;
            IntPtr className = IntPtr.Zero;
            IntPtr type = IntPtr.Zero;
            IntPtr property = IntPtr.Zero;
            try
            {
                int result = RoInitialize(1);
                uninitialize = result >= 0;
                if (result < 0 && result != RpcEChangedMode)
                {
                    return false;
                }

                const string activationClass = "Windows.Foundation.Metadata.ApiInformation";
                if (WindowsCreateString(activationClass, (uint)activationClass.Length, out className) < 0
                    || RoGetActivationFactory(className, in ApiInformationStaticsId, out factory) < 0
                    || factory == IntPtr.Zero
                    || WindowsCreateString(typeName, (uint)typeName.Length, out type) < 0
                    || WindowsCreateString(propertyName, (uint)propertyName.Length, out property) < 0)
                {
                    return false;
                }

                // IInspectable occupies slots 0-5; IsPropertyPresent is the fifth static method.
                IntPtr vtable = Marshal.ReadIntPtr(factory);
                IntPtr method = Marshal.ReadIntPtr(vtable, 10 * IntPtr.Size);
                var isPropertyPresent = Marshal.GetDelegateForFunctionPointer<IsPropertyPresentDelegate>(method);
                return isPropertyPresent(factory, type, property, out byte present) >= 0 && present != 0;
            }
            finally
            {
                if (factory != IntPtr.Zero)
                {
                    Marshal.Release(factory);
                }
                if (property != IntPtr.Zero)
                {
                    WindowsDeleteString(property);
                }
                if (type != IntPtr.Zero)
                {
                    WindowsDeleteString(type);
                }
                if (className != IntPtr.Zero)
                {
                    WindowsDeleteString(className);
                }
                if (uninitialize)
                {
                    RoUninitialize();
                }
            }
        }

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int IsPropertyPresentDelegate(IntPtr instance, IntPtr typeName,
            IntPtr propertyName, out byte result);

        [DllImport("combase.dll", ExactSpelling = true)]
        private static extern int RoInitialize(uint initType);

        [DllImport("combase.dll", ExactSpelling = true)]
        private static extern void RoUninitialize();

        [DllImport("combase.dll", ExactSpelling = true, CharSet = CharSet.Unicode)]
        private static extern int WindowsCreateString(string source, uint length, out IntPtr value);

        [DllImport("combase.dll", ExactSpelling = true)]
        private static extern int WindowsDeleteString(IntPtr value);

        [DllImport("combase.dll", ExactSpelling = true)]
        private static extern int RoGetActivationFactory(IntPtr className, in Guid interfaceId, out IntPtr factory);
    }
}
