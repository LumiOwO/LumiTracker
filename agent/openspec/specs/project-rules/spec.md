# project-rules Specification

## Purpose
Define workspace boundaries, source layout, and coding conventions for LumiTracker contributors.

The root `.clang-format` specifies Allman braces and four spaces for C#. `src/LumiTracker.Launcher/.clang-format` disables formatting for the native launcher. The root `.editorconfig` sets UTF-8, four spaces, Windows CRLF (`\r\n`), and `RS0030 = error` for all C# files. `.gitattributes` sets `eol=crlf` for project text files.

Edit `src/LumiTracker.Watcher/watcher/` directly. Its layout covers Python capture, CV primitives (`cv/`), database runtime (`db/`), visual sensors (`sensors/`), pixel-free logic state machine (`logic/`), runtime engine (`engine/`), protocol (`protocol/`). The root `watcher/` junction is optional.

## Requirements
### Requirement: Agent File Location Constraints
The AI agent SHALL strictly use designated directories for its operations.

#### Scenario: Creating OpenSpec artifacts
- **WHEN** the agent proposes a change or manages specs
- **THEN** it must operate within the `./agent` path and NOT the repository root.

#### Scenario: Creating temporary files
- **WHEN** the agent requires a temporary workspace or scratchpad
- **THEN** it must save those temporary files to `./agent/temp`.

### Requirement: Code Generation Conventions
The AI agent SHALL adhere to the project's established multi-language coding conventions.

#### Scenario: Modifying C# files
- **WHEN** the agent writes C# code under `src/` or `tests/`
- **THEN** it must use C# 12/.NET 8.0 conventions, Allman brace style, `PascalCase` for types/methods, `_camelCase` for private fields, and avoid hardcoded strings by using `LumiTracker.Config` localization.

#### Scenario: Modifying Python files
- **WHEN** the agent writes Python code in `src/LumiTracker.Watcher/watcher/`
- **THEN** it must use 4-space indentation, `snake_case` for files, modules, standalone functions, variables and parameters, `PascalCase` for classes and methods, and utilize `config.LogDebug` or `config.LogError` for IPC logging.
