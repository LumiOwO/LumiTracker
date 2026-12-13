# Spec Delta: Card Studio App-Only Release Mode

## Requirement 1: Reserved App-Only Workspace, Cycle Tracking & Isolation Guards
Card Studio SHALL provide a reserved app-only release workspace (`_app_release`, `mode: "app_only"`) isolated under `temp/card_studio/updates/_app_release/batch.json` without affecting normal card batches or `cards/`.

- **WHEN** `GET /api/batch/_app_release` is requested and no file exists yet
- **THEN** the server SHALL lazily initialize and persist a minimal `mode: "app_only"` batch tagged with the current `Directory.Build.props` tuple (`app_props_key`) without writing staging CSV mirrors, returning `review_hints: null`, `qq_paste: null`, `rollback_info: { available: false }`.
- **WHEN** `GET /api/batches` is requested
- **THEN** `_app_release` SHALL NOT appear in the returned card-batch list.
- **WHEN** card-only routes (`fetch`, `rescan-obc`, `enrich-tokens`, `announcement`, `decode-share-codes`, `insert-placeholder`, `encode-test-codes`, `upload-image`, `switch-image-source`, `dry-run`, `apply-and-build`, `rollback`, `reset-draft`, `eagle-sync`, or `GET .../qq-paste`) are called for `_app_release`
- **THEN** the server SHALL return HTTP `400` without mutating `cards/` or creating snapshots.
- **WHEN** `POST /api/batch/_app_release/save` is called
- **THEN** the server SHALL persist ONLY `changelog_draft`, `patch_notes_draft`, and (when submitted `app_props_key` matches current `app_props_key`) `manual_checklist` (invalidating `release_dry_run_ok` when changelog or patch notes change) and SHALL preserve `mode`, `version`, `app_props_key`, and server-owned `workflow_state`.
- **WHEN** `Directory.Build.props` (`VersionNumber|BetaNumber|PatchNumber`) differs from `_app_release`'s recorded `app_props_key` (whether changed via `/api/props`, from a card batch, or externally on disk)
- **THEN** the server SHALL automatically reset `built`, `fast_verified`, `packaged`, `packaged_mode`, `release_dry_run_ok`, `release_published`, `workbook_verified`, and `manual_checklist` while preserving release-note drafts AND unresolved `qq_sync_pending`; `POST /api/props` SHALL atomically acquire a `props_write` domain lock conflicting with `build_pkg` and `qq_docs` (returning HTTP `409` if blocked), and completing background or synchronous operations SHALL NOT overwrite flags for a newer `app_props_key` or edited release notes.

## Requirement 2: Option 1 Verification & Lock-Safe Release Execution
In `app_only` mode, local build and verification SHALL execute under `build_pkg` locking without requiring card-apply flags or offline card recognition.

- **WHEN** `POST /api/batch/_app_release/run-stage3-pipeline` runs
- **THEN** the server SHALL acquire only `build_pkg` (never `cards_write`) and execute 2 steps: (1) Release x64 build (`built = true`, invalidating `fast_verified`/`packaged`/`release_dry_run_ok`), (2) `run_app_only_smoke_and_tests` verifying the exact current version's Release Main/OB `--smoke-resources` (no fallback to an older version's directory) and isolated C# xUnit (`dotnet test ... -p:LumiTestBuild=true`) (`fast_verified = true`).
- **WHEN** standalone `POST /api/ops/build` or `POST /api/ops/verify-fast` completes for `_app_release`
- **THEN** Release build SHALL set `built = true` and clear `fast_verified`/`packaged`/`release_dry_run_ok`; `verify-fast` SHALL run `run_app_only_smoke_and_tests` and credit `fast_verified = true` only when `built` is true for the current `app_props_key`.
- **WHEN** `POST /api/ops/release-execute` is invoked
- **THEN** the server SHALL validate `confirm_tag`, `changelog`, and (for `_app_release`) the authoritative localization gate before acquiring `build_pkg`, SHALL revalidate current `props`, `confirm_tag`, and the localization gate after `build_pkg` is acquired, and SHALL write mutable `PatchN.md` / `changelog_draft.md` files only after post-lock revalidation succeeds so rejected 400/409 requests never clobber in-flight release files or publish an unconfirmed version.

## Requirement 3: Minimal Subtractive UI & Authoritative `Lang*.resx` -> QQ Docs Gate
The Card Studio frontend and backend SHALL expose app-only mode with zero new buttons or redundant banners while authoritatively enforcing QQ Docs synchronization whenever `Lang*.resx` drifts from `cards/generated/language.csv`.

- **WHEN** Card Studio boots or renders `#batchSelect`
- **THEN** `#batchSelect` SHALL always be visible, explicitly select a disabled placeholder when no batch is active (so first selection of `_app_release` fires `change`), and include `_app_release` (`仅程序发布（无卡牌变更）`) alongside any card batches; selecting `_app_release` SHALL refresh metadata, switch to Stage 3, disable Stage 2, and keep Stage 1 clickable as a clean new-card fetch form.
- **WHEN** `_app_release` is active in Stage 3
- **THEN** the UI SHALL hide card-only controls (`预检 Dry-Run`, `写入并重建 DB`, `撤销写入`, `生成测试码`, `Eagle 图库同步`), render a 2-step `一键编译与回归` flow, preserve card-batch UI 100% unchanged when any card batch is selected, sync cleared `manual_checklist` on cycle reset, and invalidate client `release_dry_run_ok` when undoing changelog/patch-notes edits.
- **WHEN** `_app_release` is active AND `language_resx_drift` has zero actionable drift (`missing_in_csv` and `value_diffs` empty, ignoring non-destructive `csv_only`) AND no comparison error AND `qq_sync_pending` is false AND `workbook_verified` is false
- **THEN** the release checklist SHALL contain 6 items (all automatic entries using `kind: "auto"`, 3 prerequisites: `编译与单测`, `Release 打包`, `核对并提交 Git`; 3 post-release items) and the QQ Docs sync card SHALL be hidden.
- **WHEN** `_app_release` is active AND (`missing_in_csv` or `value_diffs` is non-empty, OR `language_resx_drift` reports an error, OR `qq_sync_pending` is true, OR `workbook_verified` is true)
- **THEN** the release checklist SHALL include `QQ 文档 & 六表校验` (`kind: "auto"`, `prereq: true`, satisfied only when `workbook_verified && !needsSync`), the existing QQ Docs sync card SHALL be visible with a compact status pill when action is needed, any Studio path that writes actionable `Lang*.resx` changes to `language.csv` (`/api/language/sync-resx` or `/api/qq-docs/sync`) SHALL latch `qq_sync_pending = true` until full QQ sync/verification succeeds (blocking read-only preview auto-verify and keeping recovery controls visible after partial failure), and `POST /api/ops/release-dry-run` / `POST /api/ops/release-execute` SHALL authoritatively reject `_app_release` with HTTP `400` while the localization gate is unsatisfied.
