# Tasks: Release Package Size Optimization

Status: Completed and independently verified on `develop`.

## 0. OpenSpec Checkpoint
- [x] Author `.openspec.yaml`, `proposal.md`, `design.md`, `tasks.md`, and `specs/package-size-optimization/spec.md` under `agent/openspec/changes/package-size-optimization/`.
- [x] Maintainer approved plan, confirmed OpenCV 4.10.0 on official `setup.py` base flags, direct build in local `opencv-python` reusing `opencv` 4.10.0, tracking wheel in `cicd/wheels/`, deleting `python/natapp.zip`, and extreme Assets preset.
- [x] Run Astra (`gpt-6-astra`, `ultra`, `--fast`, read-only) OpenSpec stability review, perform strict fact-based accept/reject triage rejecting over-engineering/over-defensiveness, and finalize OpenSpec docs.
  - Accepted (#1): preflight internal descendant junctions (`python/Lib`) in `prune_staged_python()` before any deletion + unit test.
  - Accepted (#2): allow minimal packaging-only omission of the Windows FFmpeg DLL matcher in `opencv-python` tag `84` `setup.py` when `WITH_FFMPEG=OFF`.
  - Accepted (#3): premultiply BGR by alpha before `INTER_AREA` avatar downscale and unpremultiply before palette encoding + 256x256 edge-halo unit test.
  - Rejected wheel repack / Accepted gate wording (#4): do NOT hand-edit `windows_capture-1.2.0` wheel metadata (out of scope, breaks fork reproducibility); verify runtime imports + `cv2.getBuildInformation()` and confirm `pip check` introduces zero new errors beyond the pre-existing `windows-capture -> opencv-python` headless substitution notice.

## 1. Remove `pywin32` & `natapp.zip` (Python Runtime Prep)
- [x] Add `src/LumiTracker.Watcher/watcher/capture/win32_gdi.py` implementing 64-bit-safe `ctypes` wrappers for the 12 Win32 APIs used by capture (`user32` / `gdi32`) and `Win32Error(OSError)`.
- [x] Migrate `src/LumiTracker.Watcher/watcher/capture/base.py` and `src/LumiTracker.Watcher/watcher/capture/bit_blt.py` from `win32gui`/`win32api`/`win32con` to `win32_gdi`.
- [x] Migrate `src/LumiTracker.Watcher/watcher/test/test_triple_buffer.py` and `src/LumiTracker.Watcher/watcher/test/test_backend_runtime.py` off `win32gui` onto `win32_gdi` helpers; add unit checks for `Win32Error` and handle safety.
- [x] Delete unused `python/natapp.zip` and remove `pywin32==306` from `requirements.txt`.

## 2. Build & Integrate Minimal `opencv-python-headless 4.10.0.84` Wheel
- [x] Add reproducible wheel build script `cicd/wheels/build_opencv_minimal.ps1` (parameterized `-OpenCvPythonDir` / `-OpenCvDir`, zero hardcoded machine paths, strictly overriding only the 3 approved flag groups on top of official `ENABLE_HEADLESS=1` `setup.py`).
- [x] Build minimal `opencv-python-headless` 4.10.0.84 wheel directly in the local `opencv-python` checkout (tag `84`, reusing local `opencv` `4.10.0`) with official SIMD / `WITH_IPP=ON` / `Concurrency` / `OpenCL` / `ZLib` / `libpng` / `libjpeg-turbo` / `libwebp` preserved, `BUILD_LIST=core,flann,imgproc,imgcodecs,videoio,features2d,python3`, `WITH_FFMPEG=OFF`, `WITH_MSMF=ON`, and unused codecs/subsystems disabled (`18,606,600` bytes).
- [x] Copy verified minimal wheel into `cicd/wheels/` (tracked in Git) and update `requirements.txt` to reference it in place of the PyPI OpenCV wheel.
- [x] Reinstall `develop/python/` via `cicd/setup_python.bat`, verify imports (`cv2`, `numpy`, `annoy`, `windows_capture`, `overrides`, `cv2.ORB_create`, `cv2.FlannBasedMatcher`), verify `cv2.getBuildInformation()`, and verify `pip check` reports zero new dependency errors beyond the pre-existing `windows-capture -> opencv-python` headless substitution notice.
- [x] Add `OpenVideoCapture` (`.avi` `CAP_OPENCV_MJPEG` preference) and MSMF EOF-rewind reopen in `watcher/capture/video_file.py`; verify MSMF video reading (68/68 `test_backend_runtime.py` + 8/8 Stage 1A `.mp4` videos) and benchmark `!test0.mp4` + Stage 1A latency vs pre-change baseline (23/23 exact events, CV mean `-14.9%`, p95 `-15.5%`, `compare_runs.py` 162/162 PASS).

## 3. Staged Python Pruning in `cicd/packaging/package.py`
- [x] Implement `prune_staged_python(python_dir)` in `cicd/packaging/package.py` with ancestor + descendant reparse-point/`_shared` preflight safety guard, removing non-runtime tooling/tests/headers/stubs/caches (`pip`, `setuptools`, `wheel`, `pkg_resources`, `Scripts`, `cv2/data`, `numpy/**/tests`, `f2py`, `distutils`, `*.pyi`, `*.lib`, `*.h`, `*.pxd`, `__pycache__`) from staged publish directories before `Package-Python`, `.7z`, and Inno Setup packaging.
- [x] Add unit tests in `cicd/tests/test_packaging.py` covering pruning completeness, runtime file preservation, and both root-level and internal (`python/Lib`) junction/reparse-point refusal.

## 4. `Package-Assets` Extreme Compression & Visual Comparison Report
- [x] Update `agent/scripts/build_database.py` with configurable export constants (`AVATAR_MAX_SIZE = 128`, `AVATAR_QUANTIZE_COLORS = 256`, `SNAPSHOT_SIZE = (264, 100)`, `SNAPSHOT_JPEG_QUALITY = 82`), premultiplied-alpha `INTER_AREA` avatar downscaling, deterministic dependency-free indexed RGBA PNG quantization (`PLTE` + `tRNS`, zlib level 9), and `INTER_AREA` JPEG q82 snapshot export.
- [x] Update `src/LumiTracker.Watcher/watcher/test/test_database_builder.py` to verify compressed avatar PNG validity (palette/alpha/dimensions, including a 256x256 straight-alpha dark-edge halo regression check) and snapshot JPEG dimensions/decoding without mutating source fixtures.
- [x] Snapshot original sample avatars/snapshots under `agent/temp/package-size-baseline/`, regenerate live `assets/images/` via `.\python\python.exe -E -B -m watcher.database image` (`39,073,669 -> 6,296,394` bytes, `-83.9%`), preserve `assets/database/` untouched (737/737 source-art match), verify WPF/OpenCV decoding, and embed full interactive visual comparison in `agent/temp/package-size-upgrade-report.html`.

## 5. `Package-Patch` WinRT Removal & Publish Cleanup
- [x] Add `src/LumiTracker.Watcher/WinRtApiInformation.cs` implementing native `combase.dll` `IApiInformationStatics::IsPropertyPresent` P/Invoke with full STA/MTA/uninitialized apartment handling and safe fallback to `false`.
- [x] Switch `src/LumiTracker.Watcher/PythonBackend.cs` to `WinRtApiInformation.IsPropertyPresent` and remove `using Windows.Foundation.Metadata;`.
- [x] Change `<TargetFramework>` in `Directory.Build.props` from `net8.0-windows10.0.17763.0` to `net8.0-windows`.
- [x] Add xUnit tests in `tests/LumiTracker.Tests/WinRtApiInformationTests.cs` verifying `WinRtApiInformation.IsPropertyPresent` on STA, MTA, and fresh threads for both present (`IsBorderRequired`) and absent types/properties.
- [x] Update `src/LumiTracker/LumiTracker.csproj` `CopyFiles` target to remove `$(PublishDir)watcher\test` after copying `watcher`.

## 6. Full Verification, Isolated Packaging Benchmark, Docs Sync & Commit
- [x] Run `cicd/verify.ps1 -Suite fast` (EXIT 0: MSBuild Debug+Release x64 0 errors / 0 warnings across all 8 projects, 177/177 isolated C# xUnit tests, 4/4 `--smoke-resources`, all Python & `cicd` tests, Stage 1A `validate --all` 171/171 + `fast` 149 PASS / 8 XFAIL / 5 OBSERVED).
- [x] Run real video parity & timing check (`!test0.mp4` 4,754 frames: 23/23 identical events, CV mean `5.580 -> 4.749 ms` (`-14.9%`), p95 `8.991 -> 7.594 ms` (`-15.5%`), max FPS `179.2 -> 210.6 FPS`; idle-host Stage 1A `fast --benchmark --repeat 3` + `cicd/compare_runs.py` 162/162 PASS).
- [x] Run isolated Release Publish + `cicd/packaging/package.py` under `agent/temp/package-size-smoke/` (leaving `develop/publish/` untouched) and verify exact sizes (`Package-Python` `83.65 -> 37.86 MB`, `Package-Assets` `36.95 -> 6.00 MB`, `Package-Patch` `10.23 -> 5.07 MB`, 3-Zip total `130.82 -> 48.94 MB` `-62.6%`, `.7z` `96.39 -> 31.49 MB` `-67.3%`, `Setup.exe` `98.75 -> 33.38 MB` `-66.2%`), published Main/OB `--smoke-resources`, and pruned staged `python.exe` imports.
- [x] Update `agent/README.md` (remove `win32api` from setup import check, update `TargetFramework` doc note, sync wheel/size notes) and verify zero machine-local paths, zero personal identities, and clean `git diff --check`.
- [x] Generate self-contained offline acceptance report `agent/temp/package-size-upgrade-report.html` (before/after size charts & breakdowns, test & WinRT matrix, CV benchmark & semantic parity, interactive 1x/1.3x/2x/3x avatar & simulated card-row snapshot visual comparison, and Astra review triage + Leader field catches).
- [x] Commit all verified changes cleanly on `develop` following project commit conventions and report full results + visual comparison HTML path for maintainer review.

## Final Verification Evidence
- `cicd/verify.ps1 -Suite fast`: `Milestone verification: PASS` (EXIT 0).
- `cicd/compare_runs.py` (idle-host Stage 1A `fast --benchmark --repeat 3`): `Comparison PASS: 162 cases; exact statuses and semantics; p95 within tolerance.` (EXIT 0).
- `!test0.mp4` (`video-test0`, 4,754 frames): `23/23` exact event/payload match; backend CV speed `+14.9%` (`4.749 ms` mean vs `5.580 ms` official VS 2015 wheel).
- Acceptance HTML report: `agent/temp/package-size-upgrade-report.html`.
