# Design: Release Package Size Optimization

## 1. Architecture Overview

This change optimizes all three distribution packages at their respective boundaries without changing runtime recognition logic, IPC contracts, or WPF image URIs:

```text
Package-Python : stdlib ctypes GDI (drop pywin32) + minimal OpenCV 4.10.0 wheel (WITH_IPP=ON, WITH_FFMPEG=OFF, WITH_MSMF=ON, +features2d)
                 + remove unused python/natapp.zip + staged publish pruning in package.py
Package-Assets : lossless cards/ -> build_database.py compressed runtime export (128x128 indexed RGBA PNG avatars, 264x100 q82 JPG snapshots)
Package-Patch  : combase.dll WinRT IsPropertyPresent P/Invoke -> net8.0-windows (drop 20 MB Windows.SDK.NET) + exclude watcher/test on Publish
```

## 2. Detailed Design by Component

### 2.1 Replacing `pywin32` with `watcher/capture/win32_gdi.py`

Runtime code in `src/LumiTracker.Watcher/watcher/` uses only 12 Win32 APIs across `capture/base.py` and `capture/bit_blt.py`:

- `user32.dll`: `GetWindowRect`, `GetClientRect`, `ClientToScreen`, `MonitorFromWindow`, `GetMonitorInfoW`, `GetWindowDC`, `ReleaseDC`
- `gdi32.dll`: `CreateCompatibleDC`, `CreateDIBSection`, `SelectObject`, `BitBlt`, `DeleteObject`, `DeleteDC`

Design requirements:
- Define explicit 64-bit-safe `argtypes` and `restype` (`wintypes.HWND`, `wintypes.HDC`, `wintypes.HBITMAP`, `wintypes.HMONITOR`, `wintypes.HGDIOBJ`, `ctypes.c_void_p`) on private `ctypes.WinDLL(..., use_last_error=True)` instances so handles are never truncated to 32-bit `c_int`.
- Define a module exception class `Win32Error(OSError)` (inheriting `OSError`) and raise `Win32Error` via `ctypes.get_last_error()` on API failure, preserving exact `BitBlt.CaptureWindow()` / `OnClosed()` error-handling semantics.
- Expose thin helper functions (`GetWindowRect`, `GetClientRect`, `ClientToScreen`, `MonitorFromWindow`, `GetMonitorInfo`, `GetWindowDC`, `CreateCompatibleDC`, `SelectObject`, `BitBlt`, `DeleteObject`, `DeleteDC`, `ReleaseDC`, constants `BI_RGB = 0`, `DIB_RGB_COLORS = 0`, `SRCCOPY = 0x00CC0020`, `MONITOR_DEFAULTTONEAREST = 0x00000002`) so both production code and unit tests (`test_triple_buffer.py`, `test_backend_runtime.py`) remain concise and patchable.
- Verify `GetMonitorScale()` continues to work with raw `HMONITOR` handle passed to `shcore.GetDpiForMonitor`.

### 2.2 Minimal `opencv-python-headless 4.10.0.84` Wheel

- **Sources:** Official `opencv/opencv-python` at tag `84` wrapping official `opencv/opencv` at tag `4.10.0` (`71d3237a09`), matching the exact currently shipped OpenCV 4.10.0 numerical behavior and `numpy==1.26.4` ABI on Python 3.9 x64.
- **Build strategy (strict minimal subtraction from official `setup.py`):**
  - Build directly inside the local `opencv-python` checkout (at tag `84`, reusing the local `opencv` `4.10.0` source tree) with `ENABLE_HEADLESS=1`, inheriting **100% of official `setup.py` base defaults**: `BUILD_SHARED_LIBS=OFF`, `PYTHON3_LIMITED_API=ON`, `INSTALL_CREATE_DISTRIB=ON`, `BUILD_TESTS=OFF`, `BUILD_PERF_TESTS=OFF`, `BUILD_DOCS=OFF`, `BUILD_opencv_apps=OFF`, `WITH_WIN32UI=OFF`, `WITH_QT=OFF`, `WITH_GTK=OFF`, `CPU_BASELINE=SSE3`, `CPU_DISPATCH=SSE4_1;SSE4_2;AVX;FP16;AVX2;AVX512_SKX`, `WITH_IPP=ON`, `BUILD_IPP_IW=ON`, `Parallel=Concurrency`, `OpenCL=Dynamic`, `ZLib`, `libpng` (SSE), and `libjpeg-turbo`.
  - Apply **only three clean override groups** via `CMAKE_ARGS` (appended after official `setup.py` `cmake_args` by `scikit-build`):
    1. Module selection: `-DBUILD_LIST=core,flann,imgproc,imgcodecs,videoio,features2d,python3` (includes `flann` because OpenCV 4.10.0's Python binding generator emits `FlannBasedMatcher` wrappers whenever `features2d` is enabled; drops the 9 unused modules: `calib3d`, `dnn`, `gapi`, `highgui`, `ml`, `objdetect`, `photo`, `stitching`, `video`).
    2. Video I/O & profiling: `-DWITH_FFMPEG=OFF -DWITH_MSMF=ON -DWITH_DSHOW=OFF -DWITH_PROTOBUF=OFF -DBUILD_PROTOBUF=OFF -DWITH_ITT=OFF` (eliminates the 25.17 MB raw / 10.42 MB zip `opencv_videoio_ffmpeg4100_64.dll` while enabling native Windows Media Foundation + built-in MJPG AVI).
    3. Unused image codecs: `-DBUILD_OPENEXR=OFF -DWITH_OPENEXR=OFF -DWITH_TIFF=OFF -DWITH_OPENJPEG=OFF -DWITH_JASPER=OFF -DWITH_IMGCODEC_HDR=OFF -DWITH_IMGCODEC_SUNRASTER=OFF -DWITH_IMGCODEC_PXM=OFF -DWITH_IMGCODEC_PFM=OFF` (`BUILD_OPENEXR=OFF` explicitly overrides `setup.py`'s `-DBUILD_OPENEXR=ON`; `WEBP` is intentionally kept alongside `PNG` and `JPEG` because 12 historical `cards/` source files are WebP-encoded `.png` images read by `build_database.py` and Stage 1A `audit-runtime`).
  - **Packaging-only `setup.py` accommodation:** Upstream tag `84` `setup.py` unconditionally requires `bin/opencv_videoio_ffmpeg*.dll` on Windows and `python/cv2/py.typed` (skipped when `gapi` is disabled). `build_opencv_minimal.ps1` applies a minimal temporary packaging-only guard in `setup.py` (restored in `finally`) for omitted FFmpeg DLLs and `gapi`/`typing`/`py.typed` entries while keeping strict missing-output checks for all required `cv2` artifacts and making zero changes to OpenCV C++ source.
- **Reproducible build script:** `cicd/wheels/build_opencv_minimal.ps1` accepts explicit `-OpenCvPythonDir` and optional `-OpenCvDir` parameters (zero hardcoded machine-local paths in tracked files), invokes official `opencv-python` `setup.py` wheel build with the exact override flags above, and copies the resulting wheel into `cicd/wheels/` (tracked in Git).
- **MSMF compatibility adjustments (`watcher/capture/video_file.py`):**
  - `OpenVideoCapture(path)` prefers `cv2.CAP_OPENCV_MJPEG` for `.avi` files (falling back to `cv2.VideoCapture(path)`), avoiding Windows MSMF studio-range `[16..235]` YUV color distortion on lossless/MJPEG test `.avi` fixtures while keeping `.mp4` decoding on native MSMF.
  - `VideoFileCapture._ReadFrame()` reopens file-backed captures on EOF rewind when `set(CAP_PROP_POS_FRAMES, 0)` does not yield a readable frame under MSMF.
- **Verification of `WITH_MSMF=ON` and `WITH_IPP=ON`:**
  - Verify `cv2.getBuildInformation()` confirms `WITH_IPP=ON`, AVX2/AVX512_SKX dispatch, `FFMPEG: NO`, `MSMF: YES`, and only the 7 requested modules (`core`, `flann`, `imgproc`, `imgcodecs`, `videoio`, `features2d`, `python3`).
  - Benchmark Stage 1A `--suite fast --benchmark --repeat 3` and `!test0.mp4` against the pre-change official `4.10.0.84` baseline to confirm 0 semantic diffs and no CV latency regression.
  - Exercise `test_backend_runtime.py` (`VideoFileCapture` + `.avi`/MJPG & `.mp4` fixtures) and all 8 real Stage 1A `.mp4` recordings under native MSMF.

### 2.3 Staged Python Pruning & `natapp.zip` Removal

- Delete tracked `python/natapp.zip` (3.53 MB zip, zero codebase references).
- Add `prune_staged_python(python_dir)` in `cicd/packaging/package.py`:
  - Operates **only** on the staged `publish/LumiTracker/LumiTrackerApp-<ver>/python` directory.
  - **Preflight safety guard (before any deletion):** Reject if `python_dir` or any ancestor is a reparse point / junction or resolves into `_shared`, AND walk `python_dir` with `followlinks=False` checking every descendant directory for reparse points/junctions (so an internal `python/Lib` junction can never be traversed to delete files outside the staging directory). Verify every resolved deletion target stays strictly inside `python_dir.resolve()`.
  - Removes strictly non-runtime files/directories before `package_python()`, `package_full()`, and Inno Setup run, so `Package-Python-*.zip`, `.7z`, and `Setup.exe` all benefit identically:
    - `Scripts/`
    - `Lib/site-packages/pip/`, `pip-*.dist-info/`
    - `Lib/site-packages/setuptools/`, `setuptools-*.dist-info/`
    - `Lib/site-packages/wheel/`, `wheel-*.dist-info/`
    - `Lib/site-packages/pkg_resources/`
    - `Lib/site-packages/_distutils_hack/`, `distutils-precedence.pth`
    - `Lib/site-packages/cv2/data/`
    - `Lib/site-packages/numpy/tests/`, `numpy/*/tests/`, `numpy/testing/`, `numpy/f2py/`, `numpy/distutils/`, `numpy/doc/`, `numpy/_core/include/`, `numpy/core/include/`, `numpy/core/lib/`, `numpy/random/lib/`
    - `*.pyi`, `*.lib`, `*.a`, `*.h`, `*.hpp`, `*.pxd`, `*.c`, `*.cpp`, `*.chm` under `Lib/site-packages/`
    - All `__pycache__/` directories and regenerable `.pyc`/`.pyo` files.
  - Preserves `python.exe`, `python39.dll`, `python39.zip`, `python39._pth`, standard DLLs/PYDs, `cv2`, `numpy`, `numpy.libs`, `annoy`, `windows_capture`, `overrides`, and runtime `.dist-info` metadata.
  - Developer checkout `python/` keeps `pip` intact after `cicd/setup_python.bat` so `python -m pip check` continues to work.

### 2.4 `Package-Assets` Extreme Compression Preset

Source art under `cards/` remains 100% lossless and untouched. Only runtime exports in `agent/scripts/build_database.py` (when `--images` / `image` is passed) change:

- **Avatars (`assets/images/avatars/{id}.png`):**
  - Read `cards/avatars/avatar_{id}_{zh}.png` via `LoadImage`.
  - Downscale to `128x128` using **premultiplied-alpha `cv2.INTER_AREA`** when `max(height, width) > 128` (premultiply BGR by `alpha / 255.0`, resize premultiplied BGR + alpha with `INTER_AREA`, then unpremultiply nonzero-alpha pixels — prevents white/bright fringes from straight-alpha transparent pixels bleeding onto dark UI edges; leaves smaller synthetic test fixtures such as `100x100` unmodified in dimensions).
  - Encode as 8-bit indexed RGBA PNG (`color_type = 3`, `PLTE` + `tRNS` chunks, `zlib` compression level `9`):
    - Use `PIL.Image.quantize(colors=256, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)` when Pillow is available, OR implement a single deterministic dependency-free encoder so bundled `python/python.exe` (which has no Pillow) and tooling `python` produce identical bytes!
    - **Chosen approach for 100% determinism across both interpreters:** Implement a clean, deterministic ~60-line helper in `agent/scripts/build_database.py` using `cv2.kmeans` (seeded via `cv2.setRNGSeed(0)` on normalized BGRA pixels, preserving exact transparent pixels as index 0) + stdlib `struct`/`zlib` PNG writer (`IHDR`, `PLTE`, `tRNS`, `IDAT` level 9, `IEND`). Zero extra runtime dependencies, identical output under both bundled Python 3.9 and tooling Python, verified decodable by both OpenCV and WPF/WIC (`BitmapDecoder`).
    - Provide explicit constants (`AVATAR_MAX_SIZE = 128`, `AVATAR_QUANTIZE_COLORS = 256`, `SNAPSHOT_SIZE = (264, 100)`, `SNAPSHOT_JPEG_QUALITY = 82`) at the top of `build_database.py` so switching back to a balanced preset (e.g., non-quantized `128x128` PNG or `396x150 q80` JPG) is a 1-line edit.
- **Snapshots (`assets/images/snapshots/{id}.jpg`):**
  - Crop `396x150` from the `420x720` card image at `snapshot_top` as before, downscale to `264x100` (`cv2.INTER_AREA`), and encode via `cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 82])`.
- **Visual review report:** Generate an offline comparison and acceptance HTML file under `agent/temp/package-size-upgrade-report.html` showing side-by-side original vs extreme-compressed avatars (both at actual UI display size and 1.3x/2x/3x zoom across dark/light/checker backdrops) and snapshots (both raw and inside a simulated LumiTracker gradient-masked card row) across a diverse sample of cards.

### 2.5 `Package-Patch` WinRT Removal & `net8.0-windows`

- **New helper `src/LumiTracker.Watcher/WinRtApiInformation.cs`:**
  - Pure managed C# using `LibraryImport`/`DllImport("combase.dll")` (`RoInitialize`, `RoUninitialize`, `WindowsCreateString`, `WindowsDeleteString`, `RoGetActivationFactory`) and `Marshal.GetDelegateForFunctionPointer` (zero `<AllowUnsafeBlocks>` required).
  - Handles all COM apartment states cleanly:
    - `RoInitialize(RO_INIT_MULTITHREADED = 1)`:
      - `S_OK (0)` or `S_FALSE (1)`: call `RoUninitialize()` in `finally`.
      - `RPC_E_CHANGED_MODE (unchecked((int)0x80010106))` (e.g. WPF STA UI thread): do **not** call `RoUninitialize()`, continue to `RoGetActivationFactory` (verified live on STA threads).
      - Any other negative HRESULT: return `false`.
  - Queries `IApiInformationStatics` (IID `997439FE-F681-4A11-B416-C13A47E8BA36`) vtable slot `10` (`IsPropertyPresent(HSTRING typeName, HSTRING propertyName, out byte result)`).
  - Always deletes HSTRINGs and releases the COM factory pointer in `finally`.
  - Catches `DllNotFoundException`, `EntryPointNotFoundException`, `SEHException`, `COMException`, and `BadImageFormatException` and safely returns `false` (guaranteed crash-free on Windows 7, Windows 8, older Windows 10 builds, and non-Windows environments).
- **TargetFramework update in `Directory.Build.props`:**
  - Change `<TargetFramework>net8.0-windows10.0.17763.0</TargetFramework>` -> `<TargetFramework>net8.0-windows</TargetFramework>`.
  - Remove `using Windows.Foundation.Metadata;` from `src/LumiTracker.Watcher/PythonBackend.cs` and call `WinRtApiInformation.IsPropertyPresent("Windows.Graphics.Capture.GraphicsCaptureSession", "IsBorderRequired")`.
  - Confirmed all NuGet dependencies (`WPF-UI 3.0.5`, `WPF-UI.Tray 3.0.4`, `Microsoft.Web.WebView2 1.0.2592.51`, `Microsoft.Xaml.Behaviors.Wpf 1.1.77`, `Swordfish.NET.CollectionsV3 3.3.12`) target `net8.0-windows7.0` or lower; user `.NET 8.0 Desktop Runtime` prerequisite is unchanged.
- **Exclude `watcher/test/` from Publish (`src/LumiTracker/LumiTracker.csproj`):**
  - In `CopyFiles`, remove `$(PublishDir)watcher\test` immediately after copying `watcher` so `Package-Patch`, `.7z`, and `Setup.exe` exclude test scripts and HTML templates (~880 KB raw) while preserving `bin/x64/.../watcher` junctions for development and testing.
  - Keep `.pdb` files (0.22 MB zip) for crash stack traces.
