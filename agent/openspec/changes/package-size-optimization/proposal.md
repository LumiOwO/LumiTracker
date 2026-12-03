# Proposal: Release Package Size Optimization (`Package-Python`, `Package-Assets`, `Package-Patch`)

Status: Completed and verified on `develop`.

## Why

The recent `windows-capture 1.2.0` release wheel rewrite (`b4edf81`) guarantees that the next public release will deliver a new `Package-Python` archive to all existing clients. Shipping that update is the ideal opportunity to reduce download and install footprints across all three update packages (`Package-Python`, `Package-Assets`, `Package-Patch`) as well as the full portable `.7z` and Inno Setup installer, without altering recognition algorithms, wire protocols, or external update feed formats.

Measured `v1.3.14` baseline artifacts:

| Artifact | Compressed (ZIP/7z/EXE) | Uncompressed | Primary Bloat Drivers |
| --- | ---: | ---: | --- |
| `Package-Python` | 83.65 MB | 228.60 MB | Official `cv2.pyd` (24.95 MB zip / 70.78 MB raw), `opencv_videoio_ffmpeg4100_64.dll` (10.42 MB zip / 25.17 MB raw), `pywin32` suite (10.1 MB zip / 27.4 MB raw), `pip`/`setuptools`/`wheel`/`Scripts` + `numpy` tests/f2py (8-9 MB zip), unused `python/natapp.zip` (3.53 MB zip) |
| `Package-Assets` | 36.95 MB | 37.26 MB | 148 `256x256` RGBA PNG avatars (18.92 MB, ~131 KB each); 550 `396x150` JPEG q95 snapshots (18.19 MB, ~34 KB each) |
| `Package-Patch` | 10.23 MB | 32.90 MB | `Microsoft.Windows.SDK.NET.dll` + `WinRT.Runtime.dll` (5.35 MB zip / 20.01 MB raw) pulled solely for a single `ApiInformation.IsPropertyPresent` call; `watcher/test/` copied into publish output (~880 KB raw) |
| Full `.7z` / `Setup.exe` | 96.39 MB / 98.75 MB | — | Sum of the above |

## What Changes

1. **`Package-Python` Optimization (measured: 83.65 MB -> 37.86 MB zip, -54.7%):**
   - Replace the 12 Win32 GDI/window calls in `watcher/capture/{base,bit_blt}.py` (and corresponding unit tests) with a small stdlib `ctypes` wrapper (`watcher/capture/win32_gdi.py`) and remove `pywin32==306` from `requirements.txt`.
   - Build and bundle a minimal `opencv-python-headless==4.10.0.84` (OpenCV `4.10.0`, `opencv-python` tag `84`) Windows x64 `cp39` wheel in `cicd/wheels/` with a reproducible build script (`cicd/wheels/build_opencv_minimal.ps1`):
     - Keep `core`, `flann` (required by OpenCV 4.10.0 `features2d` Python `FlannBasedMatcher` bindings), `imgproc`, `imgcodecs` (PNG + libjpeg-turbo + libwebp for 12 legacy WebP-encoded `cards/` assets), `features2d` (for future Stage 4 local-feature work), and lightweight `videoio` (`WITH_FFMPEG=OFF`, `WITH_MSMF=ON`, built-in MJPG AVI).
     - Keep `WITH_IPP=ON` (and official SIMD/AVX2/AVX512_SKX dispatch) so SIMD hot paths (`resize`, `cvtColor`, `matchTemplate`, `dct`) preserve performance while MSVC linker dead-code elimination drops unused IPP symbols.
     - Disable `dnn`, `protobuf`, `calib3d`, `stitching`, `gapi`, `objdetect`, `ml`, `photo`, `video`, `highgui`, `TIFF`, `OpenEXR`, `JPEG2000`, `HDR`/`SUNRASTER`/`PXM`/`PFM`, `ITT`, `DSHOW`, and `FFMPEG`.
   - Remove the unused `python/natapp.zip` (verified zero references across C#, C++, Python, and packaging scripts).
   - Add safe staged-directory pruning in `cicd/packaging/package.py` (`prune_staged_python`) so non-runtime tooling and test artifacts (`pip`, `setuptools`, `wheel`, `pkg_resources`, `Scripts/`, `cv2/data/`, `numpy/**/tests`, `numpy/f2py`, `numpy/distutils`, `numpy/testing`, `*.pyi`, `*.lib`, `*.h`, `*.pxd`, `__pycache__`) are removed from staged `publish/.../python` prior to creating `Package-Python`, `.7z`, and `Setup.exe`, while leaving the developer checkout's `python/` intact for `pip check` and local maintenance.

2. **`Package-Assets` Optimization (measured: 36.95 MB -> 6.00 MB zip, -83.8%, "extreme" preset with visual review receipt):**
   - Preserve loose PNG/JPG runtime layout, WPF `pack://siteoforigin:,,,/` URIs, and lossless `cards/` source art untouched.
   - Update `agent/scripts/build_database.py` runtime image export:
     - `avatars/*.png`: downscale `256x256` -> `128x128` (premultiplied-alpha `INTER_AREA`) and encode as 256-color indexed RGBA PNG (`PLTE` + `tRNS`, zlib level 9) without adding any new runtime `requirements.txt` dependency.
     - `snapshots/*.jpg`: downscale `396x150` -> `264x100` (`INTER_AREA`) and encode as JPEG quality `82`.
     - Keep `costs/*.png` and `empty.png` unchanged (0.15 MB total).
   - Regenerate `assets/images/` and generate a local before/after visual comparison HTML report under `agent/temp/` for maintainer quality review (with trivial fallback to balanced preset if any visual artifacts are undesirable).

3. **`Package-Patch` Optimization (measured: 10.23 MB -> 5.07 MB zip, -50.4%):**
   - Replace `Windows.Foundation.Metadata.ApiInformation.IsPropertyPresent("Windows.Graphics.Capture.GraphicsCaptureSession", "IsBorderRequired")` in `LumiTracker.Watcher/PythonBackend.cs` with a pure managed `combase.dll` P/Invoke helper (`WinRtApiInformation.IsPropertyPresent`) that invokes the exact same OS `IApiInformationStatics::IsPropertyPresent` method across STA, MTA, and uninitialized threads, and safely returns `false` on Win7/Win8/older Win10 or any COM/WinRT error.
   - Switch `TargetFramework` in `Directory.Build.props` from `net8.0-windows10.0.17763.0` to `net8.0-windows`, removing `Microsoft.Windows.SDK.NET.dll` and `WinRT.Runtime.dll` (20.01 MB raw / 5.35 MB zip) with zero change to the `.NET 8.0 Desktop Runtime` prerequisite.
   - Exclude `watcher/test/` when publishing `LumiTracker.csproj` (`CopyFiles` target) while keeping `.pdb` files (0.22 MB zip) for crash diagnostics.

## Non-Goals

- No recognition algorithm, threshold, region, database schema, ANN index, wire protocol, or native C++ launcher changes.
- No `.pak` or sprite-atlas custom asset container.
- No NumPy/OpenBLAS custom build (keep official `numpy==1.26.4` for numerical stability).
- No WebP image migration in WPF (avoids missing WIC WebP codec failures on stripped Windows 10 systems).
- No update-feed protocol changes (Updater structural cleanup remains a separate track).

## Acceptance Criteria

- All automated checks pass: `cicd/verify.ps1 -Suite fast` (Debug & Release x64 0 errors / 0 warnings, all C# xUnit tests including STA/MTA/uninitialized WinRT probe tests, 4/4 `--smoke-resources`, all Python & `cicd` tests, Stage 1A 162/162 exact semantic parity).
- Stage 1A benchmark & `!test0.mp4` parity confirm zero semantic regression and no CV latency regression under minimal OpenCV (`WITH_IPP=ON`).
- Isolated Publish + `cicd/packaging/package.py` run under `agent/temp/` produces valid `Package-Python`, `Package-Assets`, `Package-Patch`, `.7z`, and `Setup.exe` with measured before/after size report and an offline before/after image-quality comparison HTML page.
