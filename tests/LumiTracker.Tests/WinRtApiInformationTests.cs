using LumiTracker.Watcher;
using System.Runtime.InteropServices;
using Xunit;

namespace LumiTracker.Tests
{
    public sealed class WinRtApiInformationTests
    {
        [Theory]
        [InlineData(ApartmentState.Unknown)]
        [InlineData(ApartmentState.STA)]
        [InlineData(ApartmentState.MTA)]
        public async Task PropertyQueriesPreserveTheCallingApartment(ApartmentState apartment)
        {
            var completion = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            var thread = new Thread(() =>
            {
                bool uninitialize = false;
                try
                {
                    if (apartment != ApartmentState.Unknown)
                    {
                        int result = CoInitializeEx(IntPtr.Zero, apartment == ApartmentState.STA ? 2u : 0u);
                        Assert.True(result >= 0);
                        uninitialize = true;
                    }

                    var before = GetApartment();
                    for (int repeat = 0; repeat < 3; repeat++)
                    {
                        Assert.True(WinRtApiInformation.IsPropertyPresent("Windows.Foundation.Uri", "AbsoluteUri"));
                        Assert.Equal(OperatingSystem.IsWindowsVersionAtLeast(10, 0, 20348),
                            WinRtApiInformation.IsPropertyPresent(
                                "Windows.Graphics.Capture.GraphicsCaptureSession", "IsBorderRequired"));
                        Assert.False(WinRtApiInformation.IsPropertyPresent(
                            "Windows.Graphics.Capture.GraphicsCaptureSession", "LumiTrackerMissingProperty"));
                        Assert.False(WinRtApiInformation.IsPropertyPresent("LumiTracker.MissingType", "IsBorderRequired"));
                        Assert.Equal(before, GetApartment());
                    }
                    completion.SetResult();
                }
                catch (Exception ex)
                {
                    completion.SetException(ex);
                }
                finally
                {
                    if (uninitialize)
                    {
                        CoUninitialize();
                    }
                }
            })
            { IsBackground = true };
            if (apartment != ApartmentState.Unknown)
            {
                thread.SetApartmentState(apartment);
            }
            thread.Start();
            await completion.Task.WaitAsync(TimeSpan.FromSeconds(10));
        }

        private static (int Result, int Apartment, int Qualifier) GetApartment()
        {
            int result = CoGetApartmentType(out int apartment, out int qualifier);
            return (result, apartment, qualifier);
        }

        [DllImport("ole32.dll", ExactSpelling = true)]
        private static extern int CoInitializeEx(IntPtr reserved, uint concurrencyModel);

        [DllImport("ole32.dll", ExactSpelling = true)]
        private static extern void CoUninitialize();

        [DllImport("ole32.dll", ExactSpelling = true)]
        private static extern int CoGetApartmentType(out int apartment, out int qualifier);
    }
}
