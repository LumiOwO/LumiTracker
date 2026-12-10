# Proposal: Card Studio App-Only / Patch Release Mode

## Problem
Card Studio (`cicd/card_studio/`) currently assumes every release begins with a card-data update batch (`Stage 1 fetch -> Stage 2 review -> Stage 3 apply/DB/Eagle/QQ Docs -> package -> publish`). When shipping an application-only release, bug-fix hotfix (`PatchN`), or beta build (such as `v1.3.15-beta1` for updater testing) with no card data changes:
- Stage 3's release checklist (`CHECKLIST_ITEMS` in `stage3_release.js`) hard-blocks Dry-Run and Publish behind `applied`, `db_built`, `eagle_synced`, `workbook_verified`, and a card batch object.
- `server.py` gates `built` and `fast_verified` persistence behind `wf.applied && wf.db_built`, and its verify step runs offline card recognition (`run_pipeline.py`) rather than C# xUnit tests.
- Yet if an app-only release modifies WPF localization files (`src/LumiTracker.Config/Lang*.resx`), those UI string changes still must be synchronized to `cards/generated/language.csv`, online QQ Docs, and the local `.xlsx` workbook before release.

## Proposed Solution
Introduce a first-class **App-Only Release Mode** (`APP_ONLY_VERSION = "_app_release"`, `mode = "app_only"`) in Card Studio that reuses existing batch persistence, autosave, undo, packaging, Dry-Run (`ghproxy` mirror scan), and Execute (`ghproxy.txt` sync) infrastructure while keeping the UI minimal and leaving card-update batches 100% untouched:
1. **Reserved persistent batch (`_app_release`)**: lazily created under `temp/card_studio/updates/_app_release/batch.json` (gitignored, per-worktree isolated), filtered from `GET /api/batches`, and strictly guarded against all card-mutation endpoints (HTTP 400).
2. **Option 1 verification (`Release --smoke-resources` + C# isolated xUnit)**: `app_only` pipeline runs a 2-step `build_pkg`-locked flow (`Build Release x64` -> `Release Main/OB --smoke-resources` + isolated `dotnet test -p:LumiTestBuild=true`), without touching `cards/` or offline card-recognition suites.
3. **Minimal, subtractive UI**: add only 1 fixed option (`仅程序发布（无卡牌变更）`) to `#batchSelect`; hide card-only controls/cards in Stage 3; keep Stage 1 reachable for starting new card batches while disabling Stage 2.
4. **Automatic, fact-driven `Lang*.resx` -> QQ Docs gate**: reuse `check_language_resx_drift` (`GET /api/state`) to hide QQ Docs completely when `Lang*.resx` is in sync, and automatically re-enable the existing `QQ 文档 & 六表校验` checklist prerequisite + existing QQ Docs sync card (with a compact drift pill) whenever `Lang*.resx` has drifted (or was synced in the current release round).

## Non-Goals & Scope Boundaries
- Zero edits to C# application source (`src/`), `Directory.Build.props`, `Lang*.resx`, `cards/`, `assets/`, `develop/`, or the committed `43a58be` updater work.
- Zero new UI buttons, banners, or modals; zero behavior changes to normal card-update batches (`v7.2`, etc.).
