# Tasks: Card Studio App-Only / Patch Release Mode

## Stage 1 & 2: OpenSpec Authoring & Two-Round Astra Review (`gpt-6-astra`, `high`, `--no-fast`)
- [x] Author OpenSpec (`proposal.md`, `design.md`, `specs/studio-app-only-release/spec.md`, `tasks.md`).
- [x] Run Astra Spec Review Round 1 (single, `read-only`, Thread `01a2609d-cc7c-7cf1-9320-a36c6d1a916c`) -> Leader triaged all 14 findings (0 P0 / 9 P1 / 5 P2) & updated OpenSpec.
- [x] Run Astra Spec Review Round 2 (parallel: resume R1 P0-only `01a2609d` -> 0 P0 PASS; cold-start full `01a260a5` -> 0 P0 / 4 P1 / 5 P2) -> Leader accepted 8 surgical fixes, rejected 1 (packaging must not clear `fast_verified`), and locked OpenSpec.

## Stage 3: Implementation & Testing (`gpt-6-astra`, `high`, `--no-fast`)
- [x] Update `cicd/card_studio/batch.py` (`APP_ONLY_VERSION`, `make_app_only_batch`, `is_app_only_batch`, `qq_sync_pending` default, `app_props_key` backfill, skip CSV mirrors on `app_only`).
- [x] Update `cicd/card_studio/web/ops.py` (`find_app_dir(..., exact_version=False)`, `run_release_smoke(..., exact_version=False)`, `run_csharp_xunit_tests`, `run_app_only_smoke_and_tests`).
- [x] Update `cicd/card_studio/web/server.py` (lazy `_app_release`, `app_props_key` cycle auto-reset, `/api/batches` exclusion, HTTP 400 card guards, restricted save, `/api/props` 409 active-job guard, `started_key` stale-completion guard, 2-step `build_pkg` pipeline, mode-aware `build`/`verify-fast`/`package`/`qq-docs`/`verify-workbook`, lock-safe release prep, authoritative `Lang*.resx` drift gate on Dry-Run & Execute).
- [x] Update minimal UI in `cicd/card_studio/web/index.html` and `js/{state,stage1,stage3_local,stage3_release}.js` (empty placeholder + fixed `_app_release` option, Stage 2 disable + clean Stage 1, subtractive Stage 3, `kind: "auto"` checklist, automatic `Lang*.resx` drift/error/pending -> QQ Docs gate, cycle-reset checklist sync, undo dry-run invalidation).
- [x] Update & expand tests in `cicd/tests/test_card_studio.py`, `cicd/tests/test_card_studio_runtime.py`, and `cicd/tests/card_studio_ui_checks.js`.

## Stage 4 & 5: Two-Round Staged Code Review & Final Verification
- [x] Stage all changes (`git add`, no commit) and run Astra Code Review Round 1 (single, `read-only`, `high`, `--no-fast`, Thread `01a260c2-6f77-7e72-9860-4eb5f3f33f09`) -> 0 P0 / 2 P1 / 2 P2 -> fixed all 4 findings (`cards_write`/`props_write` mutual conflict, pre-execution checkpoint invalidation on explicit `app_only` rebuild/verify/package reruns, strict `_app_release` Windows alias rejection, Dry-Run/Execute rejection metadata+workflow refresh) with regression tests.
- [x] Re-stage and run Astra Code Review Round 2 (parallel: resume R1 P0-only `01a260c2` -> 0 P0 PASS; cold-start full `01a260cf` -> 0 P0 / 1 P1 / 0 P2) -> fixed the 1 P1 (`on_before_resx_sync` latch inside `sync_qq_docs` right before `language.csv` mutation) with regression test.
- [x] Run full Python `cicd/tests/` (`119/119`, including Node UI checks), C# isolated xUnit (`258/258`), and live isolated Card Studio server smoke (`LIVE_SMOKE_PASS`); verify clean `git diff --cached --check` and `develop` clean; deliver final report (no `git commit`/`push`).
