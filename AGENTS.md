# LumiTracker Project Rules

**CRITICAL: You must adhere to the following rules for all tasks.**

## Start Here

LumiTracker is a Windows Genshin Impact TCG tracker: Python recognizes captured game frames, and the C# WPF apps display card tracking and match information.

Read [the working guide](agent/README.md) for general architecture, build/run instructions, and validation. For routine card-data updates, go straight to [the card-update runbook](agent/card-update.md) (self-contained; no need to read `agent/README.md` first). Read [the release guide](agent/release.md) for packaging, human checks, and release boundaries.

| Path | Responsibility |
| --- | --- |
| `src/LumiTracker/` | Main WPF app, deck models, views/view models, updates |
| `src/LumiTracker.Watcher/` | C# window/process management and Python event bridge |
| `src/LumiTracker.Watcher/watcher/` | Python capture, CV primitives (`cv/`), database runtime (`db/`), visual sensors (`sensors/`), pixel-free logic state machine (`logic/`), runtime engine (`engine/`), protocol (`protocol/`) |
| `src/LumiTracker.Config/` | Shared configuration, localization, logging, enums |
| `src/LumiTracker.OB/` | Observer WPF app and network event reception |
| `src/LumiTracker.Launcher/` | Native C++ launcher and version selection |
| `src/LumiTracker.Core/` | Non-WPF domain/protocol foundation; references Config only |
| `src/LumiTracker.UI/` | Shared WPF presentation; references Core and Config |
| `tests/LumiTracker.Tests/` | Non-WPF xUnit tests; references Config, Core, Watcher |
| `assets/`, `cicd/` | Published runtime defaults; setup, verification, packaging tools |
| `agent/` | Agent guidance, scripts, OpenSpec, temporary work |
| `cicd/card_studio/` | Shared card pipeline CLI and `web/` Card Studio server/UI |
| `temp/card_studio/` | Ignored Studio runtime: batches, images, rollback snapshots, logs, instance state |

The solution has eight projects: Config owns injectable `IAppPaths` and disposable `AppEnvironment` (preserving the static `Configuration` facade), Core owns non-WPF domain/protocol/updating logic, UI owns shared WPF presentation, and OB depends only on Config, Core, and UI.

## Runtime Logs (Portable Quick Reference)

Never hardcode machine-local paths or assume `%APPDATA%` / `%USERPROFILE%\Documents` (Windows `MyDocuments` may be redirected). Resolve the app data root identically to `AppPaths.cs`:

```powershell
$dataRoot = if ($env:LUMITRACKER_DATA_ROOT) { $env:LUMITRACKER_DATA_ROOT } else { Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'LumiTracker' }
```

| Component | Active Log File | Archives & Notes |
| --- | --- | --- |
| **Main App** (`LumiTrackerApp`) | `$dataRoot\log\LumiTracker.log` | Rotated on launch to `LumiTracker_yyyy-MM-dd_HH-mm-ss_fff.log` (latest 200). Python `watcher` logs (`LogDebug`/`LogError`) are forwarded here via IPC/stderr; there is no separate Python log file. |
| **OB App** (`LumiTrackerOB`) | `$dataRoot\ob\LumiTrackerOB.log` | Rotated on launch to `LumiTrackerOB_*.log` (latest 200). |
| **Card Studio** | `./temp/card_studio/logs/studio.log` | Rotated on launch to `studio_YYYY-MM-DD_HH-MM-SS.log` (latest 200); isolated per worktree. |

## Worktree and Compatibility Rules

- Bare-root layout: `{.git,_shared,develop,<milestone-worktrees>}`. Work only in the assigned worktree. Never modify `develop`, `develop/publish`, or `_shared` during refactoring. Keep relative Git pointers with `repositoryformatversion = 0`; use `cicd/scripts/worktree_init.ps1` for worktree initialization.
- Junctions are writable aliases. `cicd/setup_python.bat` rejects reparse/shared Python paths unless explicitly authorized with `--allow-shared-write`. Never bypass this guard for routine setup or tests. Keep temporary output under `agent/temp/`.
- Preserve recognition algorithms, thresholds, regions, generated IDs, IPC payloads, update feeds/package layout, INI/launcher behavior, user data formats, and OBS exports. Leave the native launcher unchanged. The first refactor release must use a distinct `InfoName` for old-client upgrade compatibility.
- Published configs contain no development keys. C# user overrides, `LUMITRACKER_DATA_ROOT`, and `init.json` `user_config_path` provide runtime isolation.
- Do not commit when the task reserves commits for human review. When authorized, use author `ai-agent <agent@lumitracker.local>`, subject `[agent] <scope>: <summary>` (at most 72 characters), a concise bullet body, and one final `Model: <Full Model Name>` trailer. Preserve branch authors on human merges.
- Never add machine-local absolute paths or personal identities to tracked files. Numeric parses in both `src/` and `tests/` must use `CultureInfo.InvariantCulture`; `RS0030` is an error.

## 1. Agent File Location Constraints

- **OpenSpec Artifacts:** When managing specs or proposing changes, you MUST operate within the `./agent` directory and NOT the repository root. All OpenSpec files and changes are located in `./agent/openspec`.
- **Temporary Files:** Agent scratchpads and disposable test fixtures MUST stay under `./agent/temp/`. Card Studio's own runtime workspace is `./temp/card_studio/` (ignored via `/temp`): `updates/<version>/` contains batches, cached images, review hints and `.rollback/`; `logs/` contains session logs; `instance.json` records the per-worktree server. Keep injectable runtime paths for isolated tests. Do not mix Studio runtime state with Agent scratchpads.

## 2. Code Generation Conventions

The root `.editorconfig` is the canonical style source (UTF-8, 4 spaces, Windows CRLF `\r\n`, C# 12 Allman braces, `RS0030 = error`), enforced for C# 12 via Roslyn `dotnet format whitespace` (which safely supports C# 11/12 raw strings and primary constructors). Root `.clang-format` mirrors the Allman 4-space CRLF rules for C-family tooling, `src/LumiTracker.Launcher/.clang-format` sets `DisableFormat: true` to protect the native launcher, and `.gitattributes` enforces `eol=crlf` for project text files.

You MUST adhere to the project's established multi-language coding conventions.

### Commenting Conventions
- **Language & Character Set:** You MUST use only English and ASCII characters in comments.
- **Style:** Do not write novels in comments. Keep comments concise and professional.
- **Placement:** Only give comments on keypoint lines or complex logic. Let the code explain itself; do not rely on comments for straightforward logic.

### C# Conventions (`src/LumiTracker*`, including `LumiTracker.OB`)
- **Language/Framework:** C# 12 / .NET 8.0, WPF UI.
- **Brace Style:** Use **Allman style** (braces on a new line).
- **Indentation:** Use **4 spaces**. Do not use tabs.
- **Naming:**
  - `PascalCase` for Classes, Structs, Interfaces (interfaces prefixed with `I`), Methods, and Properties.
  - `PascalCase` for Enums (prefixed with `E`, e.g., `EPackageType`).
  - `camelCase` or `_camelCase` for private fields and local variables.
- **Localization:** User-facing strings must use the localization engine (e.g., `Lang.UpdatePrompt_Fetching` or `LocalizationExtension.Create("Key")` in WPF XAML). Avoid hardcoded UI strings.
- **Logging:** Use `Configuration.Logger` for outputting state. Do not use `Console.WriteLine` directly.

### Python Conventions (`src/LumiTracker.Watcher/watcher`)
- **Indentation:** Use **4 spaces**. Do not use tabs.
- **Naming:**
  - `snake_case` for modules, files, standalone functions, variables, and parameters.
  - `PascalCase` for Classes and methods inside classes (to mirror the C# API design, e.g., `def Start(...)`).
- **Logging/IPC:** Use `LogDebug`, `LogError`, or specific message wrappers provided in `config.py` rather than standard `print()` statements for IPC communication with C#.

## 3. Editing and Validation

- Edit Python source under `src/LumiTracker.Watcher/watcher/`. Root `watcher/` is an ignored local helper junction, absent from a fresh clone. Create it using the working guide only when using the documented root-level Python module commands; compilation does not require it. Build hooks create their own output-directory junctions.
- The `cards/` source dataset is not public for now; it may be made public in the future. The maintainer's checkout is a separate nested Git repository, ignored by this repository and not a registered submodule. Inspect its status separately when available. For template database rebuilding or feature-extraction work requiring the dataset, contact the author; frontend testing can use release resources as described in the working guide.
- Regenerate `src/LumiTracker.Config/Enums.gen.cs` and `src/LumiTracker.Watcher/watcher/_enums_gen.py` through `watcher.database`; do not hand-edit them. Regenerate `Lang.Designer.cs` from `Lang.resx` using its Visual Studio custom tool.
- The full solution includes C++; use Visual Studio/MSBuild with the dependencies in the working guide. Build output contains junctions to source/runtime directories.
- Choose checks for the area changed using the working guide. Alongside automated suites, legacy Python image-debugging scripts require local fixtures; do not report them as an automated test suite.
- Setup, database generation, publishing, and packaging change files. Run them only when relevant to the task, and review their outputs separately from ordinary build checks.
- Preserve unrelated working-tree changes. Report what was checked and any checks blocked by missing tools, assets, or a running game.

Use `cicd/scripts/verify.ps1` (or clickable `cicd/verify_fast.bat`) for Debug/Release x64 builds, isolated xUnit tests, Main/OB resource smoke checks, and Stage 1A. Direct tests must pass `-p:LumiTestBuild=true` to isolate the entire dependency graph under `bin/tests/` and disable runtime junction hooks.
