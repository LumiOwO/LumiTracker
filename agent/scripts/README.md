# Agent Scripts

Run these PowerShell examples from the **repository root**. Complete the relevant [fresh-clone setup](../README.md#fresh-clone-setup) and [optional tooling setup](../README.md#optional-maintenance-and-test-tools) first.

## TCG Card Update Pipeline

### Prerequisites

- An existing `cards/` dataset with `generated/*.csv` and card art. It is not public for now; it may be made public in the future. Contact the author for dataset access needed to rebuild ANN indexes or update/test feature-extraction algorithms. The maintainer's dataset is a separate nested Git repository, ignored by the parent and not a registered submodule; inspect both working trees when it is available. Release runtime images alone do not provide these source inputs.
- Tooling Python available as `python`, with `tqdm` and Pillow (`PIL`). The fetcher uses Pillow for WebP-to-PNG conversion; the updater uses it to validate PNGs. These tooling dependencies are separate from runtime `requirements.txt`.
- For runtime regeneration: bundled `python/python.exe` with runtime dependencies installed, a root `watcher/` junction, and the complete card image/CSV inputs.

Check the tooling interpreter without downloading data:

```powershell
python --version
python -B -c "import tqdm; from PIL import Image"
```

### 1. Fetch and Review

```powershell
$cardVersion = 'v6.4' # Replace with the target update label.
$env:PYTHONIOENCODING = 'utf-8'
python -B agent/scripts/fetch_cards_data.py $cardVersion
```

The script compares current Yatta API data against local card names and downloads art. The version argument names the default output folder; it does not select a historical API snapshot. `--cards-dir` selects the cards root to read (default: `<repo_root>/cards`). `--updates-dir` selects the **exact batch directory**, without appending the version (default: `<repo_root>/agent/temp/updates/<version>`). Both scripts use these same path semantics.

The fetcher permits read-only inputs through `_shared` junctions. Output paths are resolved before creating directories or writing; output into `_shared` requires explicit `--allow-shared-write`. During refactoring, use isolated output under `agent/temp/` and never enable shared writes against the live dataset.

The fetcher proposes share IDs by continuing the local sequence, assigning characters before actions. These are provisional: a consecutive sequence does not prove the IDs match the game. Talent ownership and token discovery are also partly inferred. Human review must confirm IDs, relationships, token/action classification, translations, and image selection.

Name-based discovery of new cards does not comprehensively detect changes to existing cards or new mechanics. Review the game update's scope separately; a completed fetch is not proof that the update is fully covered.

Output is the selected batch directory: temporary CSVs, `new_cards_api_data.json`, `TODO-list.md`, and `images/`. Re-fetching into the same directory rewrites the temporary CSVs, so preserve manual corrections first.

- Read `TODO-list.md`; fill missing fields, share IDs, and talent `character_share_id` references. Review translated names, costs, elements, and card types.
- Put every card image, including manually supplied token art, in `<updates-dir>/images/<icon_name>.png`.
- Put character avatars in that same directory as `<avatar_name>.png`; the fetcher normally sets `avatar_name` to `avatar_<icon_name>`.
- Resolve failed downloads and invalid images before applying.

### 2. Apply to the Card Dataset

```powershell
python -B agent/scripts/update_cards_db.py $cardVersion --dry-run
python -B agent/scripts/update_cards_db.py $cardVersion
```

For isolated fixtures, pass the same overrides to both scripts:

```powershell
$cardsDir = 'agent/temp/card-fixture'
$updatesDir = 'agent/temp/reviewed-batch'
python -B agent/scripts/fetch_cards_data.py $cardVersion --cards-dir $cardsDir --updates-dir $updatesDir
python -B agent/scripts/update_cards_db.py $cardVersion --cards-dir $cardsDir --updates-dir $updatesDir --dry-run
# Complete the manual review above before applying.
python -B agent/scripts/update_cards_db.py $cardVersion --cards-dir $cardsDir --updates-dir $updatesDir
```

`--dry-run` validates the entire batch and lists every planned CSV edit and PNG creation/overwrite, including the artifact warning, with zero file or directory mutations. It can inspect `_shared` inputs without permission and reports when applying would require `--allow-shared-write`. Applying checks the resolved cards root and every planned destination (including nested junctions) before any mutation; shared writes require that explicit flag.

Stop if any step exits unsuccessfully. The updater validates required CSV cells, consecutive/unique new share IDs, conflicts with existing share IDs, and talent-character references before applying rows. Missing or header-only `tokens.csv` is accepted.

- Requires Pillow (`PIL`) for PNG validation.
- Checks every card image and character avatar before changing database files. Missing or invalid images are reported with item names and paths, and the update is aborted.
- Sorts new characters and actions numerically by `share_id` before assigning internal IDs and talent references. Tokens retain their manual CSV order; existing card IDs are preserved.
- Fetched CSVs omit `snapshot_top`. The updater defaults missing or blank values to `250` for actions and tokens, while preserving explicit values in older or manually extended CSVs.

This step computes complete final CSV contents in memory, rewrites `characters.csv` and numerically sorted `share_code.csv`, appends action/token rows as applicable, and copies art to `characters/`, `actions/`, `actions/tokens/`, and `avatars/` under the selected cards root. Existing character talent references may also change. Applying is transactional for reported Python failures: in-memory backups restore overwritten CSVs and PNGs (bytes, modes and timestamps), new files are deleted, and newly created empty directories are removed in reverse order. This is not crash recovery for a killed process or power loss. Inspect the CSVs and images before applying; a successful update is not intended to be rerun on the same batch.

If artifact cards were added, update `cards/generated/artifacts.csv` as the script's warning instructs. Review card IDs and talent/share-code mappings before proceeding.

### 3. Synchronize the Collaborative Workbook

The current workflow is CSV-first: review and update CSVs, manually synchronize them back to the online Excel workbook, download a fresh workbook, and re-export it to verify zero differences. The spreadsheet-first route is historical; do not use an older workbook to overwrite reviewed CSV changes.

1. Preserve all six reviewed `cards/generated/*.csv` files as a baseline under `agent/temp/` after completing artifact ordering and other manual corrections.
2. Have a human synchronize new and changed rows to the online workbook, including existing character talent references. Resolve collaborators' concurrent edits and preserve IDs, column names, types, and row order. Share-code mappings are derived from the character/action sheets; exported localization data has a different layout from its source sheet.
3. Download the synchronized workbook. If manual sync or download is outstanding, report that checkpoint and wait for the user's file/message; do not declare the update complete.
4. In a fresh directory under `agent/temp/`, copy `cards/generate.py` and the downloaded workbook using its expected filename, and create an empty `generated/` directory. Run `python -B generate.py` from that isolated directory with tooling Python (`pandas`, `openpyxl`, `xlwings`). Its fallback repair path needs Excel and can resave the temporary workbook.
5. Require all six outputs (`characters`, `actions`, `tokens`, `artifacts`, `share_code`, `language`) and compare their complete contents against the baseline. Missing files or any differences require investigation. Zero diff means no changes introduced by re-export relative to the reviewed CSV snapshot, not a clean Git diff against the previous commit. Do not silently ignore formatting differences or discard concurrent changes to force a pass.
6. Resolve differences and repeat as needed. After a passing comparison, retain the synchronized workbook in `cards/` and review its change; investigate any fallback repair before adopting a resaved copy. Continue with runtime generation from the verified CSVs.

Dataset users can read `cards/README.md` in their separately obtained checkout for the schema, image naming, and detailed procedure. That file is absent from a public application clone. This checkpoint is a supervised process; no online synchronization or automatic round-trip checker has been added.

### 4. Rebuild Runtime Data

For this CSV workflow, run the database generator directly. **Do not run `cards/generate.py` after applying the CSV update unless the spreadsheet has also been reconciled.** The old `[2] update_database.bat` has been removed; it exported spreadsheets before runtime generation and could replace reviewed changes.

Shipped `assets/config.json` contains no development keys. Python supplies safe missing-key defaults (`DEBUG=false`, `DEBUG_SAVE=false`, `debug_dir="temp"`, `cards_dir="cards"`). Database generation no longer rewrites configuration. Legacy debug blocks still require local fixtures if explicitly enabled; keep agent diagnostics under `agent/temp/`. In bare-root worktrees, do not mutate the shared card/image dataset during refactoring.

With those prerequisites satisfied, from the repository root:

```powershell
.\python\python.exe -E -B -m watcher.database image
```

This command changes files; it is not a read-only validation. It regenerates:

- `assets/database/db.json` and recognition `.ann` indexes.
- `src/LumiTracker.Config/Enums.gen.cs` and `src/LumiTracker.Watcher/watcher/_enums_gen.py`.
- Runtime art under `assets/images/` because `image` was supplied.

The spreadsheet exporter also produces localization data and asks for `.resx` updates; it does not apply those updates itself. Direct export from inside `cards/` overwrites tracked CSVs. Use the isolated round-trip checkpoint above for the current version-update workflow.

### 5. Review and Validate

```powershell
git status --short
git diff --check
git -C cards status --short
git -C cards diff --check

$pipeline = '.\src\LumiTracker.Watcher\watcher\test\run_pipeline.py'
# Standard post-DB-update check (~4s): checks all source PNGs in cards/ + curated frames/crops
.\python\python.exe -E -B $pipeline run --suite fast
# Optional thorough pre-release check (~1.5-2 min): includes all local gameplay recordings
.\python\python.exe -E -B $pipeline run --suite all --jobs 4
```

The offline backend pipeline uses canonical repo imports (no root `watcher/` junction required). In `--suite fast`, confirm `audit-runtime` (`source_art.mismatched == 0`) and all asserted cases report `PASS` with zero `FAIL`/`ERROR` (exit `3` simply indicates remaining `OBSERVED` cases). If any case fails, inspect it visually with `run --case <id> --visualization --open`.

Review both repositories' diffs, generated enum alignment, share-code and talent references, and image presence. Parent Git status does not cover the ignored card dataset or runtime images. Build the app after generation, then check new-card display, deck import, and relevant recognition behavior when the game is available. Continue with [the release guide](../release.md) for app versioning, publishing, packaging, manual upload, and final verification.

[Testing scenarios](../openspec/specs/testing/spec.md), [fetch requirements](../openspec/specs/fetch-cards-data/spec.md), and [update requirements](../openspec/specs/update-cards-db/spec.md) provide additional context. Use isolated inputs under `agent/temp/` for negative tests; the historical testing spec's removal/replay example is not an instruction to delete live card data.

`yatta_mapping.py` supplies API-to-local enum mappings to the fetcher; it is not a separate pipeline command.

Build/test automation lives in `cicd/verify.ps1`, and packaging in `cicd/packaging/`. `publish_reset_config.py` is retired because public configs now match published defaults. Direct C# tests use `dotnet test tests/LumiTracker.Tests/LumiTracker.Tests.csproj -p:Configuration=Debug -p:Platform=x64 -p:LumiTestBuild=true`; this keeps the dependency graph and runtime junctions isolated.
