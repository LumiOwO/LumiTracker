# LumiTracker Project Rules

**CRITICAL: You must adhere to the following rules for all tasks.**

## Start Here

LumiTracker is a Windows Genshin Impact TCG tracker: Python recognizes captured game frames, and the C# WPF apps display card tracking and match information.

Read [the working guide](agent/README.md) for task entry points, build/run instructions, and validation. Read [the card-update workflow](agent/scripts/README.md) when changing card data, and [the release guide](agent/release.md) for the full pipeline, human checks, and current automation boundaries.

| Path | Responsibility |
| --- | --- |
| `src/LumiTracker/` | Main WPF app, deck models, views/view models, updates |
| `src/LumiTracker.Watcher/` | C# window/process management and Python event bridge |
| `src/LumiTracker.Watcher/watcher/` | Python capture, recognition tasks, game states, database generation |
| `src/LumiTracker.Config/` | Shared configuration, localization, logging, enums |
| `src/LumiTracker.OB/` | Observer WPF app and network event reception |
| `src/LumiTracker.Launcher/` | Native C++ launcher and version selection |
| `assets/`, `dev_assets/` | Runtime data; setup and packaging tools |
| `agent/` | Agent guidance, scripts, OpenSpec, temporary work |

## 1. Agent File Location Constraints

- **OpenSpec Artifacts:** When managing specs or proposing changes, you MUST operate within the `./agent` directory and NOT the repository root. All OpenSpec files and changes are located in `./agent/openspec`.
- **Temporary Files:** If you require a temporary workspace or scratchpad file, you MUST save those temporary files to `./agent/temp/`. Do NOT create temporary files in the repository root or anywhere else.

## 2. Code Generation Conventions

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
- The `cards/` source dataset is not public for now; it may be made public in the future. The maintainer's checkout is a separate nested Git repository, ignored by this repository and not a registered submodule. Inspect its status separately when available. For ANN rebuilding or feature-extraction work requiring the dataset, contact the author; frontend testing can use release resources as described in the working guide.
- Regenerate `src/LumiTracker.Config/Enums.gen.cs` and `src/LumiTracker.Watcher/watcher/_enums_gen.py` through `watcher.database`; do not hand-edit them. Regenerate `Lang.Designer.cs` from `Lang.resx` using its Visual Studio custom tool.
- The full solution includes C++; use Visual Studio/MSBuild with the dependencies in the working guide. Build output contains junctions to source/runtime directories.
- Choose checks for the area changed using the working guide. Existing Python image-debugging scripts require local fixtures; do not report them as an automated test suite.
- Setup, database generation, publishing, and packaging change files. Run them only when relevant to the task, and review their outputs separately from ordinary build checks.
- Preserve unrelated working-tree changes. Report what was checked and any checks blocked by missing tools, assets, or a running game.
