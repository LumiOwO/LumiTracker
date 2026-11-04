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

The script compares current Yatta API data against local card names and downloads art. The version argument names the output folder; it does not select a historical API snapshot.

The fetcher proposes share IDs by continuing the local sequence, assigning characters before actions. These are provisional: a consecutive sequence does not prove the IDs match the game. Talent ownership and token discovery are also partly inferred. Human review must confirm IDs, relationships, token/action classification, translations, and image selection.

Name-based discovery of new cards does not comprehensively detect changes to existing cards or new mechanics. Review the game update's scope separately; a completed fetch is not proof that the update is fully covered.

Output is `agent/temp/updates/<version>/`: temporary CSVs, `new_cards_api_data.json`, `TODO-list.md`, and `images/`. Re-fetching the same label rewrites the temporary CSVs, so preserve manual corrections first.

- Read `TODO-list.md`; fill missing fields, share IDs, and talent `character_share_id` references. Review translated names, costs, elements, and card types.
- Put every card image, including manually supplied token art, in `agent/temp/updates/<version>/images/<icon_name>.png`.
- Put character avatars in that same directory as `<avatar_name>.png`; the fetcher normally sets `avatar_name` to `avatar_<icon_name>`.
- Resolve failed downloads and invalid images before applying.

### 2. Apply to the Card Dataset

```powershell
python -B agent/scripts/update_cards_db.py $cardVersion
```

Stop if any step exits unsuccessfully. The updater validates required CSV cells, consecutive/unique new share IDs, conflicts with existing share IDs, and talent-character references before applying rows. Missing or header-only `tokens.csv` is accepted.

- Requires Pillow (`PIL`) for PNG validation.
- Checks every card image and character avatar before changing database files. Missing or invalid images are reported with item names and paths, and the update is aborted.
- Sorts new characters and actions numerically by `share_id` before assigning internal IDs and talent references. Tokens retain their manual CSV order; existing card IDs are preserved.
- Fetched CSVs omit `snapshot_top`. The updater defaults missing or blank values to `250` for actions and tokens, while preserving explicit values in older or manually extended CSVs.

This step rewrites `cards/generated/characters.csv`, appends action/token/share-code rows as applicable, and copies art to `cards/characters/`, `cards/actions/`, `cards/actions/tokens/`, and `cards/avatars/`. Existing character talent references may also change. There is no dry-run option or transactional rollback; inspect the CSVs and images before running it. A successful update is not intended to be rerun on the same batch.

If artifact cards were added, update `cards/generated/artifacts.csv` as the script's warning instructs. Review card IDs and talent/share-code mappings before proceeding.

### 3. Rebuild Runtime Data

For this CSV workflow, run the database generator directly. **Do not run `cards/generate.py` or `dev_assets/[2] update_database.bat` after applying the CSV update unless the spreadsheet has also been reconciled.** The batch file regenerates CSVs from the spreadsheet first and can replace the changes just applied.

Review `assets/config.json` before generation. With `DEBUG` enabled, the generator reads legacy local test images (including `temp/test/game_start_frame.png`); `DEBUG_SAVE` enables additional image tests/output. Use `DEBUG: false` and `DEBUG_SAVE: false` for generation without those fixtures; preserve the original settings and restore them afterward. Keep any agent-created diagnostic output under `agent/temp/`.

With those prerequisites satisfied, from the repository root:

```powershell
.\python\python.exe -E -B -m watcher.database image
```

This command changes files; it is not a read-only validation. It regenerates:

- `assets/database/db.json` and recognition `.ann` indexes.
- `src/LumiTracker.Config/Enums.gen.cs` and `src/LumiTracker.Watcher/watcher/_enums_gen.py`.
- Runtime art under `assets/images/` because `image` was supplied.
- `assets/config.json`, reserialized from the loaded configuration. Review its diff and restore temporary settings afterward.

The separate spreadsheet workflow runs `generate.py` from inside `cards/`, using tooling Python with `pandas`, an XLSX engine, and `xlwings`; its fallback repair path needs Excel. Use it only when the spreadsheet is the intended source. It also exports localization data and asks for `.resx` updates.

### 4. Review and Validate

```powershell
git status --short
git diff --check
git -C cards status --short
git -C cards diff --check
```

Review both repositories' diffs, generated enum alignment, share-code and talent references, and image presence. Parent Git status does not cover the ignored card dataset or runtime images. Build the app after generation, then check new-card display, deck import, and relevant recognition behavior when the game is available. Continue with [the release guide](../release.md) for app versioning, publishing, packaging, manual upload, and final verification.

[Testing scenarios](../openspec/specs/testing/spec.md), [fetch requirements](../openspec/specs/fetch-cards-data/spec.md), and [update requirements](../openspec/specs/update-cards-db/spec.md) provide additional context. Use isolated inputs under `agent/temp/` for negative tests; the historical testing spec's removal/replay example is not an instruction to delete live card data.

`yatta_mapping.py` supplies API-to-local enum mappings to the fetcher; it is not a separate pipeline command.
