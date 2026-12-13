# Specification: Release Package Size Optimization

## Requirements

### R1. Zero-`pywin32` Native Win32 Capture Helpers
- `watcher/capture/base.py` and `watcher/capture/bit_blt.py` SHALL NOT import `win32gui`, `win32api`, or `win32con`.
- All 12 Win32 calls (`GetWindowRect`, `GetClientRect`, `ClientToScreen`, `MonitorFromWindow`, `GetMonitorInfoW`, `GetWindowDC`, `ReleaseDC`, `CreateCompatibleDC`, `CreateDIBSection`, `SelectObject`, `BitBlt`, `DeleteObject`, `DeleteDC`) SHALL be wrapped with explicit 64-bit-safe `ctypes` `argtypes`/`restype` declarations and raise `Win32Error(OSError)` on API failure.
- `requirements.txt` SHALL NOT list `pywin32`, and tracked `python/natapp.zip` SHALL be removed.

### R2. Minimal OpenCV 4.10.0 Wheel with Preserved SIMD and Parity
- `requirements.txt` SHALL install a bundled minimal `opencv-python-headless==4.10.0.84` (`cp39`, `win_amd64`) wheel from `cicd/wheels/`.
- The wheel SHALL include `core`, `flann`, `imgproc`, `imgcodecs` (PNG + JPEG + WebP for legacy source art), `features2d`, and lightweight `videoio` (`WITH_FFMPEG=OFF`, `WITH_MSMF=ON`, built-in MJPG AVI), with `WITH_IPP=ON` and AVX2 CPU dispatch enabled.
- The wheel SHALL NOT bundle `opencv_videoio_ffmpeg*.dll`, `dnn`, `protobuf`, `calib3d`, `stitching`, `gapi`, `objdetect`, `ml`, `photo`, `video`, or `highgui`.
- Recognition feature extraction (`ExtractCardFeatures`, `ExtractFeature_Control`, `ExtractFeature_Digit`) and Stage 1A semantic outputs SHALL match the pre-optimization baseline with zero event differences and no CV latency regression.

### R3. Safe Staged Python Pruning in Packaging
- `cicd/packaging/package.py` SHALL prune non-runtime tooling, tests, headers, type stubs, and bytecode caches (`Scripts/`, `pip`, `setuptools`, `wheel`, `pkg_resources`, `numpy/**/tests`, `f2py`, `distutils`, `*.pyi`, `*.lib`, `*.h`, `*.pxd`, `__pycache__`) from the staged `publish/.../python` directory prior to generating `Package-Python`, `.7z`, and `Setup.exe`.
- Pruning SHALL preflight `python_dir`, its ancestors, AND all descendant directories (`followlinks=False`) to refuse any junction/reparse point or path resolving into `_shared` (including internal `python/Lib` junctions) before deleting any file, and SHALL NOT touch the repository's working `python/` directory.
- The pruned Python runtime SHALL import `cv2`, `numpy`, `annoy`, `windows_capture`, `overrides`, and `watcher.main` cleanly.

### R4. Compressed Runtime Image Assets with Lossless Source Preservation
- `cards/` source images SHALL remain unmodified.
- `agent/scripts/build_database.py` (when exporting images) SHALL downscale avatars larger than `128x128` to `128x128` using premultiplied-alpha `INTER_AREA` (unpremultiplying nonzero-alpha pixels afterward to prevent straight-alpha edge halos) and save them as valid 8-bit indexed RGBA PNG (`PLTE` + `tRNS`, zlib level 9) without introducing new dependencies to runtime `requirements.txt`.
- `agent/scripts/build_database.py` SHALL export action/token snapshots at `264x100` JPEG quality `82`.
- Exported avatars and snapshots SHALL preserve existing relative paths (`assets/images/avatars/{id}.png`, `assets/images/snapshots/{id}.jpg`) and decode cleanly in both OpenCV and WPF.

### R5. WinRT SDK Removal and Cross-Windows `IsBorderRequired` Detection
- `Directory.Build.props` SHALL target `net8.0-windows` without referencing `Microsoft.Windows.SDK.NET.dll` or `WinRT.Runtime.dll`.
- `LumiTracker.Watcher` SHALL detect `Windows.Graphics.Capture.GraphicsCaptureSession.IsBorderRequired` via native `combase.dll` `RoGetActivationFactory` + `IApiInformationStatics::IsPropertyPresent` P/Invoke.
- The detector SHALL operate identically on STA (WPF UI), MTA, and uninitialized threads (correctly handling `S_OK`, `S_FALSE`, and `RPC_E_CHANGED_MODE`), release all COM pointers and HSTRINGs, and return `false` without throwing on Windows 7, Windows 8, older Windows 10 builds, or any WinRT error.
- Publishing `LumiTracker.csproj` SHALL exclude `watcher/test/` from `$(PublishDir)watcher/` while retaining `.pdb` files.
