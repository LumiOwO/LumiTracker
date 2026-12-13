# Agent Working Guide

Start with [AGENTS.md](../AGENTS.md) for project rules. Paths and PowerShell commands below are relative to the repository root unless stated otherwise. Read only the sections relevant to the task.

## Architecture and Entry Points

Card Studio uses `cicd/card_studio/` for its shared CLI/core and `web/` for its
stdlib server and zero-build modular web UI. Launch it with `cicd/card_studio.bat`; a worktree
reuses its existing instance or preferred loopback port. Runtime files belong in
`temp/card_studio/` (gitignored by `/temp`): `updates/<version>/` for batches,
images, review hints and `.rollback/`, `logs/` for flushed/archived session logs,
and `instance.json` for instance discovery. Workbook verification also stages
under this runtime root. `agent/temp/` remains Agent scratch space and the home
of disposable isolated test fixtures. CLI/API path overrides keep tests isolated.

Open the [Architecture & Runtime Dataflow Map](architecture.html) for interactive runtime,
project/module, thread, configuration, and milestone views. Update `agent/architecture.html`
only on structural/milestone changes, never routine card updates or small bug fixes.

LumiTracker tracks Genshin Impact TCG gameplay using screen capture and image recognition. The main WPF application manages decks, match history, overlays, settings, and updates. The OB application receives game events for observer display.

The runtime flow is:

```text
Game window -> Python capture -> FrameManager -> sensors (Layer 1) -> logic (Layer 2: trackers/substates) -> JSON events
            -> C# PythonBackend/ProcessWatcher -> GameWatcher -> WPF view models
                                                           -> OB client/server
```

Live capture, black-box video simulation (`VideoFileCapture`), and synthetic replay (`SyntheticFrameSource`) all run through one unified `BackendRuntime` (`watcher/main.py`) owning a `BackendThreadHost` (`watcher/engine/threading_utils.py`, sole production `threading.Thread` creation site) that binds the entry thread once via `BindMainThread()` (`MAIN_ROLE = "logic"`, with re-entrant `ScopedThreadName` deduplication and Windows `SetThreadDescription`), pre-creates three one-shot named background OS thread slots (`message-out`, `message-in`, `capture`), and executes the logic loop inline via `RunInline("logic", ...)`. `ProtocolWriter`, `CommandServer`, and `CapturePipeline` are pure business components accepting optional injected `BackendThreadSlot`s. All capture drivers share one `CaptureBase` hierarchy (`PullCaptureBase` for `BitBlt`, `PushCaptureBase` for `WindowsCapture` and `VideoFileCapture`) wired to the `FrameMailbox` 3-slot SwapChain (`_write_slot`, `_ready_slot`, `_read_slot`, supporting both non-blocking Live and backpressured `lossless=True` + `Finish()` EOF drain) and stateful `IPacer` (`FramePacer` cross-frame `_next_frame` deadline with oversleep re-anchoring, or zero-lease `NoOpPacer`; `clock.py` stays separate and pure stdlib). Warmed ordinary Live capture uses zero locks in `AcquireWriteSlot` and one mailbox lock in `CommitWriteSlot`: `BitBlt` writes directly into 3 reusable `CreateDIBSection` slots, and `WindowsCapture` uses the rebuilt release `windows-capture 1.2.0` abi3 wheel (`direct_slot=True`, 3 persistent owner-thread D3D11 staging textures, 2-buffer WGC frame pool with early `frame.close()` before `Pace()`, GIL released via `allow_threads`, and idempotent `external_stop_supported = True` via `capture.stop()`). Both `BitBlt` and `WindowsCapture` achieve zero steady-state full-frame buffer allocations, zero `np.copyto` CPU pixel copies, and zero per-frame `BackendThreadHost` locks.

The default `frame_limit = 60` targets 60 FPS. INFO-level `PipelineFps` reports `capture_fps`, `capture_low_1pct_fps`, `logic_fps`, `logic_low_1pct_fps`, `logic_p99_ms`, `logic_max_ms`, and `dropped`. The C# frontend displays only average FPS.

`IPacer` paces `frame_limit` on the capture slot (subclasses contain no manual pacing or `perf_counter()` loops). Event-driven inline `logic` (`RunInline`) runs `CapturePipeline.RunLogicLoop -> SessionController -> FrameManager`, using fused single-lock `CompleteAndPop(active_slot, timeout=fps_interval)` (zero per-frame lambdas), `VirtualClock` PTS advancement on admitted `fast_forward` frames (with single-domain wall-time stall detection), replay pause-retention with exact step-permit accounting, and idle `LogFps("0.0")` while running; steady-state FPS/stall bookkeeping runs inside `SessionController`'s exit lock via `on_completed`. `fps_interval` is configurable via `LOG_INTERVAL / 10`; only fresh frames run recognition. Stop closes mailbox admission, `CapturePipeline._OnCaptureExit()` drains `Finish()` on clean lossless EOF before closing the source and releasing owned slots (`BackendThreadSlot.finished` publishes only after all exit hooks finish), and `BackendRuntime` reserves `0.3 s` from the `1.2 s` shared shutdown deadline for terminal stop/writer flushing while `ShutdownUnmounted()` cleans any unused pre-spawned slots. The C# subprocess timeout remains the escape for hung native capture or recognition. Termination without a completed stop acknowledgement marks tracking incomplete; an acknowledged stop followed by idle native teardown does not create a false fatal.

`python -m watcher.main <init.json>` (and `python -m watcher <init.json>` via `watcher/__main__.py`) is the sole CLI entrypoint (zero extra CLI flags; C# references compiled `LumiTracker.Config.BackendEntrypoint.PythonModule = "watcher.main"`, never stored in `assets/config.json`). Additive `capture_type: "VideoFile"` + validated `video` config inside `init.json` supports black-box `realtime` (`pull` with exact rational FPS ratio / `push`, explicit `resolution`, `source_fps`, `callback_gap_ms`, `resize_at`, `stall_at`, `preload_frames`, `duration_s`, `loop` with exact EOF discovery) and lossless `fast_forward` runs.

Form I messaging uses `message-out` for two-lane stderr NDJSON and one daemon
`message-in` for strict UUID-validated loopback TCP commands dispatched inline.
The listener closes immediately after the first accept; `status` preserves
`command_queue_depth: 0`. The brief ready-to-first-accept window remains a loopback
first-arrival limitation. Unexpected EOF/reset initiates `Stop("closed")` outside
the socket lock; cooperative live capture teardown then promotes the terminal
reason to `source_closed`. Disconnect after stop preserves `command`. Headless
execution needs no TCP client and emits events/logs directly to stderr until its
source closes. `CSharpEmbedded` and `CSharpDetached` reserve future hosting modes;
all backend factory variants currently select Python.

Set `DEBUG` in the user config to log `LiveCaptureStart` (reporting the effective capture
adapter; Video mode defaults to WGC) and detailed backend diagnostics.

On application exit, GameWatcher prevents new sessions, retains event/integrity
forwarding through backend drain, then detaches and drains OB within the same
bounded watcher shutdown budget. App takes persistence flush snapshots afterward,
before disposing services and logging. Client switching detaches the retired
session immediately. OB drain confirms transport writes, not remote processing.
Main's resource smoke runner (`Services/ResourceSmokeRunner.cs`) includes the real
watcher-to-record-sink path; the non-WPF tests include loopback OB receipt and updater
hotfix regression cases. The production Python writer defers bounded startup diagnostics
until ready is serialized; initialization failures can still emit fatal output without
ready.

Final-review fixes require a fresh maintainer build and verification. Run the
comprehensive gate with `-Suite all -Benchmark -Repeat 3 -Jobs 1 -BaselineReport`
and the verified, input-compatible develop report path. Preserve separate
PASS/XFAIL/OBSERVED counts and report measured latency changes. Installer/package
and human upgrade/rollback acceptance remain separate release gates.

`App.xaml.cs` registers the main app's services and view models. `Models/GameWatcher.cs` manages the watcher lifecycle. `LumiTracker.Watcher/PythonBackend.cs` launches bundled Python with `-m {BackendEntrypoint.PythonModule}` (`watcher.main`): Python emits framed NDJSON through stderr, while C# sends commands through a loopback TCP socket. `GameEventHook.cs` dispatches recognized events and implements Core's `ITrackingIntegritySource`; `MainMatchService` binds integrity signals through `MatchEventCoordinator.ObserveIntegrity`. Keep event names and payloads compatible across both languages.

| Task | Start with |
| --- | --- |
| UI or navigation | `src/LumiTracker/Views/`, `ViewModels/`, `Controls/`, and `App.xaml.cs` |
| Deck import, tracking, history | `src/LumiTracker.Core/Decks/`, `State/`; `src/LumiTracker.UI/Models/CardList.cs`; `src/LumiTracker/Models/DeckData.cs`, `ViewModels/Pages/DeckViewModel.cs` |
| Game detection or backend lifecycle | `src/LumiTracker/Models/GameWatcher.cs`; `src/LumiTracker.Watcher/ProcessWatcher.cs`, `Backend.cs`, `src/LumiTracker.Config/BackendEntrypoint.cs` |
| Recognition or capture | `src/LumiTracker.Watcher/watcher/main.py`, `__main__.py`, `capture/`, `cv/` (`feature.py`, `recognition.py`, `text.py`, `regions.py`), `db/`, `sensors/`, `logic/` (`state_machine.py`, `trackers/`, `substates/`), `engine/` (`frame_manager.py`, `context.py`, `clock.py`, `mailbox.py`, `pacer.py`, `threading_utils.py`) (when upgrading feature extraction to distinguish color/art variants, review `cards/metadata.json` `obc_triage.deferred_variants` per [card-update.md](card-update.md#4-triage-persistence-rollback--cli-reference)) |
| Backend messaging and session control | `src/LumiTracker.Watcher/watcher/protocol/{schema,framing,mailer,command_server,session}.py` |
| Recognition regions | `src/LumiTracker.Watcher/watcher/cv/regions.py`, `src/LumiTracker.Config/Regions.cs`, `assets/regions.json` |
| Events shared across languages | `src/LumiTracker.Watcher/GameEventHook.cs`, `src/LumiTracker.Config/Enums.cs`, `src/LumiTracker.Watcher/watcher/enums.py` |
| Configuration or localization | `src/LumiTracker.Config/Configuration.cs`, `Localization.cs`, `Lang*.resx`; `assets/config.json`, `assets/obconfig.json` |
| Observer connections | `src/LumiTracker.Core/Protocol/OBClientService.cs`; `src/LumiTracker.OB/Services/OBServerService.cs`, `Models/OBGameWatcherProxy.cs` |
| Card data and generated enums | [Card-update runbook](card-update.md) (Agent), [Card Studio guide](../cicd/card_studio/README.md) (Human UI); `cicd/card_studio/`; `src/LumiTracker.Watcher/watcher/database.py` |
| Updates, launcher, release | [Release pipeline and current boundaries](release.md); `src/LumiTracker.Core/Updating/`, `src/LumiTracker.UI/Services/UpdateService.cs`, `src/LumiTracker.Launcher/`, `Directory.Build.props`, `cicd/` |

## Fresh-Clone Setup

Clone [LumiTracker](https://github.com/LumiOwO/LumiTracker) into a local Windows directory. Managed build and Publish hooks quote paths; the unchanged native launcher still requires the existing Visual Studio toolchain. All commands below run from that checkout's root unless explicitly stated otherwise; no maintainer-local files are assumed.

| Goal | Setup needed |
| --- | --- |
| Edit source and compile | Steps 1 and 5; tracked database/indexes and generated enums can be used as-is |
| Run/debug the frontend and existing tracker | Steps 1-3 and 5; private card inputs and the root junction are not needed for this path |
| Run Python modules from the repository root | Steps 2 and 4, plus the inputs required by the chosen module |
| Rebuild template databases or update/test feature extraction | Contact the author for source data, then follow the relevant setup and card workflow |
| Maintain cards or package releases | Relevant runtime setup plus optional tooling below; see the card/release guides |

### 1. Install Build Tools

Use 64-bit Windows 10/11, the .NET 8 SDK, and Visual Studio 2022 or its Build Tools with .NET desktop/WPF and Desktop development with C++ components, the MSVC v143 toolset, and a Windows SDK compatible with the target. Managed projects target `net8.0-windows`.

The .NET runtime alone is insufficient for compilation. The main app references the native `LumiTracker.Launcher.vcxproj`, so use Visual Studio MSBuild rather than assuming `dotnet build` alone can build the solution. NuGet dependencies are declared in the project files and restored during step 5.

In Visual Studio Developer PowerShell, change to the repository root and check:

```powershell
dotnet --list-sdks
Get-Command msbuild
```

Expect an 8.x SDK and an MSBuild executable from VS 2022. The IDE window need not be open. If MSBuild is missing from an ordinary shell, use Developer PowerShell or the installed VS 2022 executable directly.

### 2. Initialize the Bundled Python Runtime

The clone includes `python/python.exe`, the Python 3.9 standard library, and the two local wheels referenced by [requirements.txt](../requirements.txt). Installed packages under `python/Lib` are absent. This requirements file covers the backend runtime, not all development/maintenance tools; its wheels require Windows x64/Python 3.9.

From the repository root, use the existing setup script:

```powershell
& '.\cicd\setup_python.bat'
```

It first removes `python/Scripts` and `python/Lib`, then bootstraps pip and installs the runtime requirements with `--no-deps`. `requirements.txt` lists two local wheels (`opencv-python-headless` and `windows-capture`) plus pinned `numpy` and `overrides`. It is suitable for initialization, but rerunning it resets an existing bundled environment, including extra packages. It rejects junction/reparse paths or paths into `_shared` unless explicitly authorized with `--allow-shared-write`, and returns a non-zero code on failure. Read its output and verify imports afterward:

```powershell
.\python\python.exe --version
.\python\python.exe -E -B -c "import cv2, numpy, windows_capture, overrides; print(cv2.__version__)"
.\python\python.exe -E -B -m pip check
```

Expect Python 3.9 and successful imports. The custom `windows-capture` wheel declares `opencv-python`, while this runtime intentionally supplies `opencv-python-headless`; `pip check` currently reports that one missing-distribution notice. Investigate any additional dependency errors. Initial installation normally requires internet access. The checked-in `python/pip.ini` selects the Tsinghua PyPI mirror; if downloads fail, inspect pip's active configuration and that mirror's reachability. The bootstrap also clears Python environment variables in its local batch environment.

To rebuild the minimal OpenCV wheel, use the official `opencv-python` tag `84` and OpenCV `4.10.0` source with a full Python 3.9 x64 build interpreter (including headers/import libraries). Install `scikit-build==0.18.1`, `setuptools==59.2.0`, `wheel==0.43.0`, and `numpy==1.26.4` in that interpreter, then run `cicd/wheels/build_opencv_minimal.ps1 -OpenCvPythonDir <checkout> -OpenCvDir <opencv-source> -PythonExe <build-python>`. The script uses VS 2022 and restores its temporary FFmpeg packaging-matcher adjustment after the build. It does not edit OpenCV C++ source. The output wheel filename must match the local reference in `requirements.txt`.

### 3. Obtain Runtime Images

The `cards/` source dataset is not public for now; it may be made public in the future. For frontend development/testing, download the latest full release package from [GitHub Releases](https://github.com/LumiOwO/LumiTracker/releases), extract it, and copy its runtime images into the corresponding repository directory:

```text
Extracted release: LumiTrackerApp-<version>/assets/images/
Repository:       assets/images/
```

Preserve the contents and layout, including `avatars/`, `snapshots/`, `costs/` and `empty.png`. For agent work, place downloaded/extracted temporary files under `agent/temp/`. The destination `assets/images/` is an ignored runtime directory, not a new tracked source directory. Check the copied layout:

```powershell
Get-ChildItem .\assets\images
Test-Path .\assets\images\empty.png
```

Use the corresponding release source tag when a matching code/resource baseline is needed. Newer development code may refer to cards absent from an older package. The clone already includes `assets/database/` and generated enums; frontend testing does not require regenerating them or copying release configuration over source configuration.

For rebuilding template databases (`db.json` and `templates.npz`) or updating/testing feature-extraction algorithms, contact the author through the [project repository](https://github.com/LumiOwO/LumiTracker) for the necessary source data. Runtime images from a release are not a replacement for the complete `cards/` inputs. Access to the maintainer's dataset checkout is separate from cloning this public repository.

### 4. Create the Root Junction Only If Needed

Root `watcher/` is an ignored local helper and is absent from a fresh clone. The bundled interpreter's `python39._pth` includes the repository/output root, so the documented root-level `-m watcher...` commands need this link to the tracked source. Compilation and normal app startup use separate output-directory junctions created by build hooks.

From the repository root, inspect any existing path first. If none exists, create the helper:

```powershell
Get-Item -LiteralPath .\watcher -Force -ErrorAction SilentlyContinue | Format-List FullName,LinkType,Target
if (-not (Get-Item -LiteralPath .\watcher -Force -ErrorAction SilentlyContinue)) {
    New-Item -ItemType Junction -Path .\watcher -Target (Resolve-Path .\src\LumiTracker.Watcher\watcher).Path
}
.\python\python.exe -E -B -c "import watcher; print(watcher.__file__)"
```

Expect the imported package to resolve through the junction to `src/LumiTracker.Watcher/watcher/`. Do not replace an existing directory or broken link blindly. The junction does not install packages or supply card data. Python runtime defaults live in `watcher/config.py` and never read `assets/config.json` by default. The latter contains 19 frontend/app defaults; offline template database build settings live in `cicd/card_studio/build_database.py`. Live sessions overlay an explicit user config and the host's validated per-session `log_interval` (0.1 through 3600 seconds). Explicit test-only `base_config_path` precedes user overrides; Stage 1A uses internal defaults without user overlays. Launching `watcher.main` directly also requires live initialization parameters; use the app for normal capture testing.

### 5. Restore, Build and Run

From the repository root in Developer PowerShell:

```powershell
msbuild .\LumiTracker.sln /restore /m /p:Configuration=Debug /p:Platform=x64
```

This restores NuGet packages and builds all projects. Use `Release` when release behavior matters. `Directory.Build.props` supplies `RepoRoot` independently of solution invocation for managed projects; the unchanged native launcher is built through the solution. `Directory.Build.props` determines the output at `bin/x64/Debug/LumiTrackerApp-<InformationalVersion>/`; a nonempty `BetaNumber` adds a beta suffix.

Check the versioned output for `LumiTrackerApp.exe`, `LumiTrackerOB.exe`, and the `assets`, `python` and `watcher` junctions. The launcher hook also creates the parent `LumiTracker.ini` and launcher files. These are generated during the build, not inputs to copy from the maintainer's machine. Changing files through output junctions changes their targets.

After steps 2-3, run `LumiTrackerApp.exe` or `LumiTrackerOB.exe` from that output directory. Alternatively, open `LumiTracker.sln` in Visual Studio and select the desired startup project with Debug/x64. Live recognition requires a supported game/client window. User configuration, deck builds and logs are created under the Windows Documents special folder's `LumiTracker` directory; see `AppPaths.cs` and `AppEnvironment.cs`. `LUMITRACKER_DATA_ROOT` overrides this root for isolated runs; `LUMITRACKER_INSTANCE_ID` adds a mutex/pipe suffix. Main logs use `log/LumiTracker.log` (including Python `watcher` logs forwarded via IPC/stderr); OB uses `ob/LumiTrackerOB.log` (existing logs are archived on launch as `<name>_yyyy-MM-dd_HH-mm-ss_fff.log`, retaining the latest 200).

### Without Internet

Building/publishing offline requires installed tools, restored packages valid for the selected configuration, and the runtime/assets needed for that operation. With a valid restore, omit `/restore` from the build command. Local card generation and packaging can also use local inputs; API fetching, missing dependency downloads and upload require network access. See [release verification limits](release.md#internet-and-verification-limits): this guide has not been validated by a complete clean-machine installation/build/publish run.

## Isolated Milestone Verification

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\cicd\scripts\verify.ps1
dotnet test tests/LumiTracker.Tests/LumiTracker.Tests.csproj -p:Configuration=Debug -p:Platform=x64 -p:LumiTestBuild=true
```

`cicd/scripts/verify.ps1` discovers VS 2022 MSBuild, builds Debug/Release x64, checks test output isolation, runs both EXEs with `--smoke-resources` in both configurations, then runs the backend unit suites, tooling Python card-script tests and `cicd/tests/`, Stage 1A `validate --all`, and the selected suite (default `fast`). Any unit-test failure fails verification. Smoke mode initializes resources/configuration and exercises Main shutdown with injected backends, without opening windows or launching capture processes. Temporary user roots are created and removed under `agent/temp/smoke-resources/`.

Use `-Suite all -Benchmark -Repeat 3 -BaselineReport <report.json>` for benchmark comparison. `cicd/scripts/compare_runs.py` enforces identical case sets unless `--allow-subset` is explicit, preserves PASS/XFAIL/OBSERVED status and normalized semantics, and limits p95 regression to the larger of 25% or 2 ms. Verification enables subset comparison for `fast` (or `-CompareSubset`) and skips latency unless `-Benchmark` is set. `-SkipBuild` reuses existing EXEs; `-CheckClean` requires an empty Git status.

`-Jobs N` accepts 1 through 61 (default 1) and forwards `--jobs N` to non-benchmark
Stage 1A runs when N is greater than 1. `-Benchmark` requires `-Jobs 1`; conflicting
options fail before MSBuild. Parallel runs verify semantics and do not establish latency baselines.
Tooling `python` must be available on PATH for the card-script, database synthesis, and `cicd/tests/` gates, with `Pillow`, `numpy`, `opencv-python-headless`, `tqdm`, `py7zr`, and `sortedcontainers` installed (install with `python -m pip install Pillow numpy opencv-python-headless tqdm py7zr sortedcontainers`).

Three shortcuts work from Explorer or any working directory, including paths with spaces:

| Shortcut | Verification options |
| --- | --- |
| `cicd/verify_fast.bat` | Default full verification with the `fast` suite |
| `cicd/verify_nobuild.bat` | `-SkipBuild`: reuse app EXEs; isolated xUnit build/tests and all other gates still run |
| `cicd/verify_all_videos.bat` | `-Suite all -Jobs 4`: one parallel full-corpus run; unreviewed cases remain `OBSERVED` |

Extra PowerShell arguments are forwarded, including `-BaselineReport "path with spaces/report.json"`.
The wrappers strip `--no-pause`; otherwise they pause at the end unless `CI=1`.
They return PowerShell's exit code even after a pause. `LUMITRACKER_VERIFY_SCRIPT` can
override the script path for stub-based wrapper tests; normal use resolves `scripts\verify.ps1`
under `cicd\`. Full-corpus runs require the private corpus described below.

Bare-root worktrees share immutable inputs through junctions. Use `cicd/scripts/worktree_init.ps1` for initialization, leave `_shared` and other worktrees untouched, and keep per-worktree output under `bin/` or `agent/temp/`. The direct test property redirects all referenced project outputs to `bin/tests/` and disables runtime junctions. Full solution builds also keep test/xUnit binaries out of app output.

## Optional Maintenance and Test Tools

[requirements.txt](../requirements.txt) covers the bundled backend, not the whole development environment. Install only the extra tools needed for the task. A standard Python 3 installation providing the `python` command can create a separate tooling environment; do not assume the embedded interpreter includes `venv`.

From the repository root, create and activate a tooling environment under the allowed temporary directory:

```powershell
python -m venv .\agent\temp\tools
.\agent\temp\tools\Scripts\Activate.ps1
python -c "import sys; print(sys.executable)"
```

Expect the executable under `agent/temp/tools/`. If shell policy prevents activation, invoke that environment's `Scripts/python.exe` explicitly wherever tooling examples use `python`. Commands using `./python/python.exe` still target the bundled runtime regardless of activation.

| Task | Additional dependencies / verification imports |
| --- | --- |
| Full verification (`cicd/scripts/verify.ps1`) | `Pillow`, `numpy`, `opencv-python-headless`, `tqdm`, `py7zr`, `sortedcontainers` (required by `build_database.py` font/SVG synthesis, `test_v25_phase10.py`, `test_card_scripts.py`, and `cicd/tests/test_packaging.py`) |
| Card fetch/update | `tqdm`, `Pillow`; import `tqdm` and `PIL.Image` |
| Release packaging | `py7zr`, `sortedcontainers`, `tqdm`; full installer creation also needs Inno Setup |
| Private spreadsheet generation | `pandas`, `xlwings`, an XLSX engine such as `openpyxl`; the fallback repair path needs installed Excel |
| Interactive recognition scripts | Runtime dependencies plus `matplotlib` in the interpreter running the harness, and suitable local captures/source data |

Run only the relevant install/import pair in the tooling environment:

```powershell
# Full verification (card-script, font/SVG synthesis + cicd tests)
python -m pip install Pillow numpy opencv-python-headless tqdm py7zr sortedcontainers
python -B -c "import cv2, numpy, tqdm, py7zr, sortedcontainers; from PIL import Image"

# Card maintenance
python -m pip install tqdm Pillow
python -B -c "import tqdm; from PIL import Image"

# Packaging
python -m pip install py7zr sortedcontainers tqdm
python -B -c "import py7zr, sortedcontainers, tqdm"

# Spreadsheet generation, after obtaining the source dataset
python -m pip install pandas xlwings openpyxl
python -B -c "import pandas, xlwings, openpyxl"
```

These tools have no repository-wide version lock; the commands describe required packages, not a tested compatibility matrix. Preserve the pinned backend requirements when adding plotting dependencies to a recognition environment. Existing image scripts also need compatibility review and local fixtures. See [card maintenance](card-update.md) and [packaging](release.md#packaging-contract) for inputs and operations; check the configured Inno Setup path on your machine before packaging.

## Source and Generated Files

| Input or owner | Output / editing rule |
| --- | --- |
| `src/LumiTracker.Watcher/watcher/` | Canonical Python source; root/output `watcher/` paths are junctions |
| `cards/` | Not public for now; it may be made public in the future. The maintainer's dataset is a separate nested Git repository, ignored by the parent and not a registered submodule. Review its changes independently when available |
| `cards/generate.py` and its spreadsheet | Rewrites `cards/generated/*.csv`; this is the spreadsheet workflow, distinct from the agent CSV-update workflow |
| `cicd/card_studio/` (`cicd/card_studio.bat`) | Deterministic card update pipeline (`cli.py`, `apply.py`, `build_database.py`, multi-source fetchers, share-code tools, workbook verifier, Eagle sync) and one-stop local Card Studio web app |
| `cicd/run_app.bat`, `cicd/build_release.bat`, `cicd/scripts/` | One-click app launcher, no-VS MSBuild Release x64 build (`build.ps1`), verification/worktree helpers, and ordered GitHub/Gitee release publisher (`publish.py`, `--dry-run` by default) |
| `watcher.database` | Thin forwarding shim to `cicd/card_studio/build_database.py`; writes `assets/database/db.json` (including `game_version`), `assets/database/templates.npz`, `Enums.gen.cs`, `_enums_gen.py`; `image` also exports runtime images |
| `src/LumiTracker.Config/Lang.resx` | Base localization resources; Visual Studio's `PublicResXFileCodeGenerator` produces `Lang.Designer.cs` |
| `Lang.zh-HANS.resx`, `Lang.ja-JP.resx` | Translated resources; maintain corresponding keys when changing UI text |
| `Directory.Build.props`, publish profile, `cicd/` | Version/build/package configuration; `bin/` and `publish/` contain generated output |

### Private and Local Dependencies

| Location | Classification and availability |
| --- | --- |
| `cards/` | Source dataset and tooling, not public for now and possibly public in the future; contact the author for the required inputs. A public clone does not include it |
| `assets/images/` | Ignored generated runtime images; included in release distributions |
| Installed packages under `python/` | Local runtime dependencies; the bundled interpreter is tracked, while installed package directories are generally ignored and included in distributions |
| `bin/`, `publish/` | Generated build and release output |
| `temp/card_studio/` | Ignored Card Studio runtime workspace (batches, images, rollback snapshots, `logs/studio.log`, `instance.json`) |
| `agent/temp/` | Ignored temporary agent work |

Ignored does not mean private. Keep private repository addresses, credentials, and access instructions in private documentation; public guidance records roles and prerequisites only. Parent Git status does not track the private card changes or ignored generated images.

Keep temporary scripts, captures, and logs for agent work under `agent/temp/`, and keep Card Studio runtime state under `temp/card_studio/`. Some legacy debug paths outside `temp/card_studio/` still reference root `temp/`; inspect and redirect those paths for new agent work rather than copying that convention.

## Validation by Change Type

### Offline Backend Pipeline (Stage 1A)

The [pipeline guide](../src/LumiTracker.Watcher/watcher/test/pipeline/README.md) covers the
grouped private packs, four case kinds, reviewed expectations, timing and offline viewer.
Execution reuses a cached database in-process; `--jobs N` provides persistent workers.
Small clock/log/region/database seams preserve recognition logic and support Stage 2a tests.
Canonical source imports do not require the root `watcher/` junction.

```powershell
.\python\python.exe -E -B .\src\LumiTracker.Watcher\watcher\test\pipeline\test_pipeline.py
$pipeline = '.\src\LumiTracker.Watcher\watcher\test\run_pipeline.py'
.\python\python.exe -E -B $pipeline doctor
.\python\python.exe -E -B $pipeline validate --all
.\python\python.exe -E -B $pipeline run --suite fast
.\python\python.exe -E -B $pipeline run --suite smoke --visualization --open
# Full local-corpus timing, when private media is available:
.\python\python.exe -E -B $pipeline run --suite all --benchmark --repeat 3
```

The default pack is `cards/testcases/pack.json`; `--pack` selects another. Tier 1 `fast`
contains the runtime/source-art audit and curated frames/crops with no videos (under-five-second
local target). `smoke` adds a short recording; Tier 2 `videos` / `all` covers recorded gameplay.
`--benchmark` detaches overlays and reports per-state latency; `perf-compare` compares saved runs.
These commands are available to future CI/CD integration, not an installed hosted workflow.

The independent cards repository tracks clean text manifests; its single root `cards/.gitignore`
ignores `testcases/media/` and local overrides. Reports stay under `agent/temp/backend-tests/runs/`.
`--visualization` adds one offline HTML file with local media links, named events, global overlays,
interactive timelines and a performance dashboard. `--open` launches it only when HTML is enabled.
Missing inputs are reported explicitly. `OBSERVED`/draft cases are not passes (exit 3); human
video review and maintainer acceptance remain open. Legacy interactive scripts remain separate.

### Culture-Safe Numeric Parsing

Use `CultureInfo.InvariantCulture` for numeric strings in XAML, version identifiers, and update metadata. Use an explicit `CultureInfo.CurrentCulture` for localized user input. Do not change thread cultures or enable invariant globalization to fix internal parsing; UI language selection and regional formatting remain separate.

The C# projects share a build-only `Microsoft.CodeAnalysis.BannedApiAnalyzers` dependency through `Directory.Build.props`. `src/BannedSymbols.txt` lists numeric `Parse`/`TryParse` overloads without a culture provider; the root `.editorconfig` makes their use a build error (`RS0030`). Choose a provider-taking overload rather than suppressing the diagnostic. Provider-taking APIs must also receive an explicit, non-null provider, including APIs with optional provider arguments. Enum, GUID, and JSON parsers are outside this rule. When upgrading the target framework, review new numeric overloads against the list.

For parsing changes, exercise at least English, French, Russian, and German cultures, including mismatched UI and numeric cultures. For layout converters, check invalid parameters, finite results, initial zero dimensions, and the affected main/observer controls after resizing.

### Checks by Area

The eight-project solution includes non-WPF `LumiTracker.Tests`, the Core foundation, and shared WPF UI services. `AppEnvironment` owns configuration/log/cache lifetime and preserves the existing static facade. `watcher/test/` combines legacy interactive debugging scripts with automated suites for pure logic without `cv2`, the v2.3 dependency DAG, v2.4 slots and 60 FPS pacing, and v2.5 font/SVG templates and database v3. `watcher/test/pipeline/` provides synthetic framework checks and configured offline fixture runs. Choose checks that exercise the changed behavior and report any missing prerequisites or unreviewed expectations.

| Change | Useful validation |
| --- | --- |
| Documentation | Check linked paths, commands against their implementation, and `git diff --check` |
| C#/XAML | Build Debug/x64; open the affected page/dialog and exercise the changed interaction |
| Localization | Check resource keys across the three `.resx` files; regenerate the designer if needed, build, and inspect the affected UI languages |
| Python recognition | Parse changed Python files, then exercise representative captures or a live game; inspect emitted events and tracking UI |
| C#/Python event contract | Build and run the producer/consumer path; verify event name, fields, and resulting UI state, including OB if affected |
| Card data | Follow the script guide; inspect both repositories, mappings, generated enums, and recognition/import behavior |
| Launcher or packaging | Build the relevant configuration; validate staged launch/update behavior when release work is in scope |

For a Python syntax-only check that does not import application modules or create bytecode, replace the path below with the changed file:

```powershell
.\python\python.exe -E -B -c "import ast, pathlib; p = pathlib.Path('src/LumiTracker.Watcher/watcher/engine/frame_manager.py'); ast.parse(p.read_text(encoding='utf-8-sig'), filename=str(p))"
```

The existing image scripts require local captures and `matplotlib`, which is not in runtime `requirements.txt`. Several also use old constructor calls or hardcoded paths; inspect compatibility before using one. Syntax checks alone do not verify recognition accuracy.

Card-pipeline edge cases are described in [the testing spec](openspec/specs/testing/spec.md). Its version-specific examples and `.bak` fixtures are historical: adapt them to isolated data under `agent/temp/`, not the live card database.

Publishing invokes copy hooks and publishes OB with the same explicit `PublishDir`. Shipped configs already contain release defaults; `publish_reset_config.py` is retired. Packaging uses tooling Python plus `py7zr`, `sortedcontainers`, and `tqdm`; `cicd/packaging/package.py` discovers Inno Setup or accepts `--iscc`. These operations are separate from a normal build and are not routine smoke tests.

## Keeping Guidance Small

Keep mandatory rules in `AGENTS.md`, navigation/build guidance here, card commands in `card-update.md`, and release state in `release.md`. Update the relevant section when an entry point or command changes instead of adding a parallel guide. Consult existing specs under `agent/openspec/specs/` for the relevant behavior; create or manage OpenSpec artifacts only under `agent/openspec/`.


### Video capture and ordinary list follow-up

Video remains an extra client selected through user configuration. Its optional
`video_capture_type` preference defaults to `WindowsCapture`; explicit `BitBlt` is
now honored. The regular `capture_type` game preference is independent. Capture
selection rules live in `EnumHelpers` in `src/LumiTracker.Config/Enums.cs`. Cloud
clients still require WGC. Use Capture Test to check for blank BitBlt player frames;
FPS alone does not establish useful image capture. Video-specific diagnostics stay
in the log; new or changed UI wording requires separate maintainer approval.
The earlier PotPlayer/WGC 2K investigation is now resolved (root causes: the pre-refactor debug-built `windows-capture` wheel holding the GIL, allocating per-frame D3D11 staging textures, and keeping a 1-buffer pool across `Pace()`, compounded by an external `madVR` renderer override on 2K upscaling); verified Release x64 `v1.3.14` vs latest benchmark evidence is recorded in the [backend optimization roadmap](openspec/backend-optimization-roadmap.md) and the [threading spec follow-up](openspec/changes/archive/2026-12-13-backend-threading-config/specs/backend-threading-config/spec.md#live-capture-follow-up-2026-11-29).

Ordinary lists use `PlainListViewItemStyle` with WPF-UI's existing ordinary item
template, avoiding its ancestor-dependent `ViewState` style triggers. The application
implicit item style also uses this replacement so detached containers cannot fall
back to WPF-UI's ancestor bindings. Card views
retain their observable collection and update items/order incrementally. The shared
resource smoke checks cover collection identity, ordering and template resolution.
`verify.ps1` runs them automatically. After building, check overlay updates,
reset/end, tabs/history and closure in Visual Studio's XAML Binding Failures window.
