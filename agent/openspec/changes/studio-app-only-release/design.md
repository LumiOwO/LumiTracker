# Design: Card Studio App-Only / Patch Release Mode

## 1. Data Model & Persistence (`cicd/card_studio/batch.py`)

- Export reserved identifier and helpers:
  - `APP_ONLY_VERSION = "_app_release"` (valid under `SAFE_SEGMENT_RE`).
  - `is_app_only_batch(batch) -> bool`: returns `isinstance(batch, dict) and (batch.get("mode") == "app_only" or batch.get("version") == APP_ONLY_VERSION)`.
  - `make_app_only_batch(app_props_key="") -> dict`: builds a minimal schema-v2 batch dict with:
    - `"schema_version": 2`, `"mode": "app_only"`, `"version": APP_ONLY_VERSION`, `"game_version": ""`, `"app_props_key": str(app_props_key or "")`
    - empty lists for `"characters"`, `"actions"`, `"tokens"`, `"token_candidates"`, `"patches"`, `"test_decks"`
    - `"changelog_draft": ""`, `"patch_notes_draft": ""`, `"manual_checklist": {}`
    - `"workflow_state": dict(DEFAULT_WORKFLOW_STATE)`
- Extend `DEFAULT_WORKFLOW_STATE` with `"qq_sync_pending": False` (harmless default for existing batches; tracks unresolved `Lang*.resx` -> QQ Docs sync obligation across partial failures).
- `load_batch(updates_dir)`:
  - Backfill `data.setdefault("mode", "app_only" if data.get("version") == APP_ONLY_VERSION else "cards")` and `data.setdefault("app_props_key", "")`.
- `save_batch(updates_dir, batch, allow_shared_write=False)`:
  - When `is_app_only_batch(batch)` is true, skip `_write_batch_csv_mirrors(updates_dir, batch)` so `temp/card_studio/updates/_app_release/` stays clean (only `batch.json` and `changelog_draft.md`).

## 2. Backend Operations & Verification (`cicd/card_studio/web/ops.py`)

Add Option 1 verification (basic Release smoke + isolated C# xUnit, skipping offline card recognition):
1. `find_app_dir(repo_root, configuration="Auto", exact_version=False)`:
   - Preserve existing fallback behavior when `exact_version=False`.
   - When `exact_version=True`, require the exact `LumiTrackerApp-{informational_version}` directory matching current `Directory.Build.props` (returning `None` instead of falling back to an older version's directory).
2. `run_release_smoke(ctx, log_fn, exact_version=False)`:
   - Uses `ctx.find_app_dir("Release", exact_version=exact_version)`; when `exact_version=True` and missing, fails clearly instructing the user to build the current Release version first.
3. `run_csharp_xunit_tests(ctx, log_fn)`:
   - Runs `dotnet test tests/LumiTracker.Tests/LumiTracker.Tests.csproj -p:Configuration=Debug -p:Platform=x64 -p:LumiTestBuild=true --verbosity minimal` via `ctx.run_subprocess_logged(...)`.
   - Raises `RuntimeError` on non-zero exit; best-effort parses passed test count without locale fragility.
4. `run_app_only_smoke_and_tests(ctx, log_fn)`:
   - Step 1 (0–45%): `run_release_smoke(ctx, log_fn, exact_version=True)` (Release x64 `LumiTrackerApp.exe` + `LumiTrackerOB.exe` `--smoke-resources` under isolated `LUMITRACKER_DATA_ROOT`).
   - Step 2 (45–100%): `run_csharp_xunit_tests(ctx, log_fn)`.
   - Returns `{"mode": "app_only", "smoke_ok": True, "xunit_ok": True, "passed_tests": passed_count}`.
   - Never runs `run_pipeline.py` and never writes to `cards/` or `assets/`.
- Expose `StudioContext.run_app_only_smoke_and_tests(self, log_fn)`.

## 3. Server API, Cycle Tracking & Guards (`cicd/card_studio/web/server.py`)

### 3.1 Cycle Key (`app_props_key`) & Authoritative Drift Helper
- Helper `_current_app_props_key(repo_root)`: reads `Directory.Build.props` via `read_build_props` and returns `f"{version_number}|{beta_number}|{patch_number}"`.
- Helper `_sync_app_only_cycle(batch, props_key)` (called under `_batch_lock`):
  - If `is_app_only_batch(batch)` and `batch.get("app_props_key") != props_key`:
    - Reset `workflow_state` release/build/verify flags (`built`, `fast_verified`, `packaged`, `packaged_mode`, `release_dry_run_ok`, `release_published`, `workbook_verified` -> `False` / `""`), clear `manual_checklist = {}`, and update `batch["app_props_key"] = props_key` (preserving `changelog_draft` / `patch_notes_draft` AND preserving unresolved `qq_sync_pending` — `qq_sync_pending` is cleared ONLY after successful QQ sync/workbook verification so a version bump can never erase an unfinished remote sync obligation).
    - Return `True` (caller persists `batch`).
  - Handles version edits done via `/api/props`, from a card batch, or directly on disk outside Studio.
- Helper `_evaluate_resx_drift_gate(repo_root, cards_dir, batch=None)`:
  - Calls `check_language_resx_drift(repo_root, cards_dir)`.
  - Aligned with `qq_docs.py:833`: actionable drift is `bool(missing_in_csv or value_diffs)` (intentionally NOT blocking on `csv_only`, because `qq_docs.py` preserves historical `language.csv` keys and never deletes them).
  - Explicitly detects comparison error: `has_error = bool(drift.get("available") and drift.get("error"))`.
  - Computes `pending = bool((batch or {}).get("workflow_state", {}).get("qq_sync_pending"))`.
  - Computes `verified = bool((batch or {}).get("workflow_state", {}).get("workbook_verified"))`.
  - `blocked = has_error or has_drift or (pending and not verified)`.

### 3.2 Lazy Loading, Listing & Strict Card-Mutation Guards
- `StudioContext.load_or_init_app_only_batch()` (called under `_batch_lock`):
  - Loads `updates_root / "_app_release" / "batch.json"` (or creates `make_app_only_batch(current_key)`).
  - Runs `_sync_app_only_cycle(batch, current_key)`.
  - If `_evaluate_resx_drift_gate` detects actionable drift (`has_drift`), latches `batch["workflow_state"]["qq_sync_pending"] = True` and `workbook_verified = False` (so even a later partial QQ sync failure that already updated `language.csv` cannot erase the outstanding sync obligation).
  - Saves only if newly created or mutated.
- `StudioContext.load_batch_bundle(version)`:
  - When `version == APP_ONLY_VERSION`: calls `load_or_init_app_only_batch()` under `_batch_lock` and returns `{"batch": batch, "review_hints": None, "qq_paste": None, "rollback_info": {"available": False}}` (skipping image health, share-code hydration, review hints, and QQ paste).
- `_handle_list_batches()`:
  - Excludes `child.name == APP_ONLY_VERSION` or `is_app_only_batch(b)`.
- **Explicit HTTP 400 guard** when `ver == APP_ONLY_VERSION` on card-only routes:
  - `POST /api/batch/_app_release/{fetch,rescan-obc,enrich-tokens,announcement,decode-share-codes,insert-placeholder,encode-test-codes,upload-image,switch-image-source,dry-run,apply-and-build,rollback,reset-draft,eagle-sync}` -> HTTP `400`.
  - `GET /api/batch/_app_release/qq-paste` -> HTTP `400`.
- `_handle_batch_save(version, body)`:
  - When `version == APP_ONLY_VERSION`: lazily init/sync cycle under `_batch_lock`, accept ONLY `changelog_draft`, `patch_notes_draft`, and `manual_checklist` (applying `manual_checklist` ONLY when `body.get("app_props_key") == batch.get("app_props_key")` so a stale tab cannot restore a reset cycle's checklist; never mutating card arrays, `mode`, `version`, `app_props_key`, or client-supplied `workflow_state`), invalidate `release_dry_run_ok = False` if `changelog_draft` or `patch_notes_draft` changed, skip `refresh_batch_image_health`, and persist.

### 3.3 Mode-Aware Jobs, Lock Ordering & Authoritative Release Gate
- **Atomic props lock serialization (`DomainLockManager` + `_handle_update_props`)**:
  - Add `"props_write"` domain to `DOMAIN_CONFLICTS` conflicting with `frozenset({"props_write", "build_pkg", "qq_docs"})` (and add `"props_write"` to `build_pkg` and `qq_docs` conflicts).
  - `_handle_update_props` atomically acquires `"props_write"` (returning HTTP `409` if blocked), holds it through `write_build_props` + `_sync_app_only_cycle`, and releases in `finally` (preserving domain-before-batch lock ordering).
  - When `changed`: if `version == APP_ONLY_VERSION` (or `_app_release/batch.json` exists on disk), sync/reset `_app_release` cycle via `_sync_app_only_cycle` (resetting workflow flags + `manual_checklist` while preserving unresolved `qq_sync_pending`).
- **Stale-cycle completion guard**:
  - Every `app_only` completion writer — BOTH background jobs (`run-stage3-pipeline`, `ops/build`, `ops/verify-fast`, `ops/package`, `qq-docs`, `ops/release-execute`) AND synchronous endpoints (`ops/release-dry-run`, `verify-workbook`) — captures `started_key = _current_app_props_key(self.ctx.repo_root)` before work begins; on completion, it persists completion flags to `_app_release` ONLY if `batch.get("app_props_key") == started_key` and `_current_app_props_key(self.ctx.repo_root) == started_key`.
- **Global RESX-to-CSV pending latch helper (`_latch_app_only_qq_pending`)**:
  - Whenever ANY Studio path applies actionable RESX changes to `cards/generated/language.csv` (`_handle_sync_resx_language` OR `_handle_qq_docs(..., execute=True)` for either card or app-only mode), latch `qq_sync_pending = True, workbook_verified = False` on `_app_release` (initializing it if needed) BEFORE mutating `language.csv`, and clear `qq_sync_pending = False` when `sync_qq_docs(..., execute=True)` succeeds cleanly (normal card-batch flags unchanged).
- **`_handle_run_stage3_pipeline(version, body)`** when `version == APP_ONLY_VERSION`:
  - Acquires ONLY `build_pkg` domain lock (never `cards_write`).
  - Syncs cycle key first; runs 2 steps:
    1. `build` (`编译 Release x64`): skips if `wf.get("built")`, else runs `run_msbuild(Release)` and persists `built = True, fast_verified = False, packaged = False, release_dry_run_ok = False`.
    2. `verify` (`冒烟与单测回归`): skips if `wf.get("fast_verified")`, else runs `run_app_only_smoke_and_tests` and persists `fast_verified = True`.
- **`_handle_ops_build(body)`**:
  - For `app_only` (`Release`): persists `built = True, fast_verified = False, packaged = False, packaged_mode = "", release_dry_run_ok = False` (forcing re-verification after any fresh rebuild).
- **`_handle_ops_verify_fast(body)`**:
  - For `app_only`: runs `run_app_only_smoke_and_tests(log_fn)` (exact current version smoke + isolated C# xUnit) and persists `fast_verified = True` ONLY when `wf.get("built")` is true for the current `started_key`.
- **`_handle_ops_package(body)`**:
  - For `app_only`: lazily initializes/syncs `_app_release` before setting `built = True, packaged = True, packaged_mode = mode, release_dry_run_ok = False` (preserving `fast_verified` so the linear Stage 3 checklist stays green across packaging).
- **`_handle_qq_docs(body, execute=False)` & `_handle_verify_workbook(version, body)`**:
  - For `_app_release`:
    - On `execute=True` start: if drift is present, latch `qq_sync_pending = True, workbook_verified = False` before touching `language.csv`.
    - On `execute=True` success (zero conflicts, 6-table verified, matching `started_key`): set `workbook_verified = True, qq_sync_pending = False`.
    - On `execute=False` (read-only diff): do NOT auto-verify (`workbook_verified = True`) while `qq_sync_pending` is true.
    - On `_handle_verify_workbook` for `_app_release`: when matching `started_key`, set `workbook_verified = True, qq_sync_pending = False` only when `result.get("ok")` AND actionable RESX drift is empty (`not has_drift and not has_error`).
- **Lock-safe release preparation & authoritative localization gate (`_handle_ops_release_dry_run` & `_handle_ops_release_execute`)**:
  - Split `_prepare_release_command` into pure validation/args construction vs writing mutable files (`PatchN.md`, `changelog_draft.md`):
    - `_handle_ops_release_execute` validates `confirm_tag`, `changelog`, and (for `_app_release`) `_evaluate_resx_drift_gate` early for immediate 400 feedback, THEN inside `_work` (AFTER `build_pkg` is acquired) revalidates current `props` / `confirm_tag` / localization gate BEFORE writing `PatchN.md` / `changelog_draft.md` or launching `publish.py` (preventing both clobbering by rejected requests and version drift between confirmation and lock acquisition).
  - In `_handle_ops_release_dry_run` (under `build_pkg` lock): capture `started_key` and submitted `(changelog, patch_notes)`; when `version == APP_ONLY_VERSION`, sync cycle key and check `_evaluate_resx_drift_gate` (returning HTTP `400` if blocked); on completion, credit `release_dry_run_ok = True` ONLY if `app_props_key == started_key` AND saved `changelog_draft` / `patch_notes_draft` still match the validated inputs.

## 4. Minimal Subtractive UI (`index.html`, `state.js`, `stage1.js`, `stage3_local.js`, `stage3_release.js`)

### 4.1 Batch Selector, Stage Navigation & Undo/Autosave (`state.js`, `stage1.js`)
- Define `const APP_ONLY_VERSION = "_app_release";` and `function isAppOnlyMode() { return state.version === APP_ONLY_VERSION || state.batch?.mode === "app_only"; }`.
- `renderBatchSelect()`:
  - Always visible (`sel.classList.remove("hidden")`).
  - When `!state.version`, render `<option value="" disabled selected>选择发布模式或批次...</option>` FIRST so the browser does not auto-select `_app_release` and swallow the user's first `change` event.
  - Always include `<option value="_app_release">仅程序发布（无卡牌变更）</option>`, followed by card batches from `state.batches`.
  - Explicitly assign `sel.value = state.version || ""`.
- `loadBatchByVersion(ver)`:
  - When `ver === APP_ONLY_VERSION`: do NOT write `_app_release` into `#fetchVersion`, call `resetUndo()` if the loaded `app_props_key` differs from the previous `state.batch?.app_props_key`, and call `await refreshMetaState()` so `state.meta.language_resx_drift` and `state.meta.props` are always fresh upon entering app-only mode.
- `scheduleAutoSave()` / `saveBatchNow()` (`state.js`):
  - Include `app_props_key: state.batch.app_props_key || ""` in the save payload when `isAppOnlyMode()` is true.
- `autoPickStageAndSelection()` & `switchStage(num)`:
  - In `app_only` mode: `autoPickStageAndSelection()` switches directly to Stage 3; `switchStage(2)` is blocked (Stage 2 nav button `disabled` with tooltip `"纯程序发布模式无卡牌可核对"`).
  - Stage 1 remains clickable so the user can fetch a new card batch at any time; `renderStage1()` uses `const b = isAppOnlyMode() ? null : state.batch;` to display a clean new-card fetch form.
- `undoDraftEdit()` (`state.js`):
  - If `changelog_draft` or `patch_notes_draft` changed during undo, invoke `setDirty(true, false, "changelog")` so client `workflow_state.release_dry_run_ok` is immediately invalidated (matching server save behavior).
- `updateTopStageBadges()`:
  - In `app_only` mode: Stage 1 & 2 stay neutral (`"1"`, `"2"`), Stage 2 button disabled; Stage 3 marks `done` when `wf.built && wf.fast_verified && (wf.release_dry_run_ok || wf.release_published) && !isAppOnlyQqBlocked()`.

### 4.2 Stage 3 Left Pane (`index.html`, `stage3_local.js`)
- Minimal container IDs on existing elements in `index.html`: `s3StepGrid`, `s3LocalAcceptRow`, `s3EagleCard`, `s3QqDocsCard`, plus `<span id="s3ResxDriftPill" class="pill warn hidden"></span>` inside the existing QQ Docs card title bar.
- In `renderStage3Local()` when `isAppOnlyMode()`:
  - Hide `#btnDryRun`, `#btnApplyBuild`, `#btnRollback`, `#btnGenTestCodes`, `#testCodesBox`, `#s3EagleCard`; collapse `#s3LocalAcceptRow` to 1 column (`#btnOpsLaunch`).
  - `#btnRunAllPipeline`: always uses `"build_pkg"` domain, never blocked by `pendingTokens` or Stage 2 checklist; displays `一键编译与回归` (`本地构建已通过` when `wf.built && wf.fast_verified`, `继续执行剩余流程` when `wf.built && !wf.fast_verified`), initializing 2 steps (`build`, `verify`).
  - `#btnOpsVerifyFast` displays `冒烟与单测回归` (and completion message `冒烟与 C# 单测通过（${passed} 项）`); disabled until `wf.built` is true in `app_only` mode? Keep clickable when `release_ready` or `wf.built` (backend enforces `exact_version=True` and credits `fast_verified` against current build).
  - In `ensurePropsReadyBeforeAction`: when `res.changed && res.batch && isAppOnlyMode()`, also apply `state.batch.manual_checklist = res.batch.manual_checklist || {}`, `state.batch.app_props_key = res.batch.app_props_key || ""`, and `resetUndo()` so cleared checklists are reflected immediately and cannot be overwritten by stale autosave/undo snapshots.

### 4.3 Stage 3 Right Pane & Automatic `Lang*.resx` Gate (`stage3_release.js`)
- Helper `getResxDriftSummary()`:
  - Reads `state.meta?.language_resx_drift`:
    - `available = Boolean(d?.available)`
    - `hasError = Boolean(available && d?.error)`
    - `added = Array.isArray(d?.missing_in_csv) ? d.missing_in_csv.length : 0`
    - `updated = Array.isArray(d?.value_diffs) ? d.value_diffs.length : 0`
    - `hasDrift = available && (added > 0 || updated > 0)`
    - `pending = Boolean(state.batch?.workflow_state?.qq_sync_pending)`
    - `needsSync = hasError || hasDrift || (pending && !state.batch?.workflow_state?.workbook_verified)`
- Helper `shouldShowQqDocsInAppOnly()`:
  - Returns `getResxDriftSummary().needsSync || Boolean(state.batch?.workflow_state?.workbook_verified)`.
- Dynamic `getActiveChecklistItems()`:
  - Card mode: returns exact existing 8-item `CHECKLIST_ITEMS` unchanged.
  - App-only mode: every automatic item explicitly sets **`kind: "auto"`**:
    - `{ key: "local_pipeline", label: "编译与单测", kind: "auto", prereq: true, check: wf => !!(wf.built && wf.fast_verified) }`
    - `{ key: "packaged", label: "Release 打包", kind: "auto", prereq: true, check: wf => !!wf.packaged }`
    - *(Inserted ONLY when `shouldShowQqDocsInAppOnly()` is true)* `{ key: "qq_workbook", label: "QQ 文档 & 六表校验", kind: "auto", prereq: true, check: wf => !!wf.workbook_verified && !getResxDriftSummary().needsSync }`
    - `{ key: "git_review_commit", label: "核对并提交 Git", kind: "manual", prereq: true }`
    - `{ key: "published", label: "GitHub & Gitee 发布", kind: "auto", prereq: false, check: wf => !!wf.release_published }`
    - `{ key: "baidu_pan", label: "百度网盘全量包", kind: "manual", prereq: false }`
    - `{ key: "bilibili_post", label: "B 站更新动态", kind: "manual", prereq: false }`
- QQ Docs card & refresh:
  - `#s3QqDocsCard.classList.toggle("hidden", isAppOnlyMode() && !shouldShowQqDocsInAppOnly())`.
  - `#s3ResxDriftPill`: hidden unless `drift.hasDrift || drift.hasError || (drift.pending && !wf.workbook_verified)`; shows compact text (`Lang*.resx +2/~1`, `Lang*.resx 检查失败`, or `待完成 QQ 同步`).
  - In `app_only` mode, hide `#btnLoadQqPaste` inside `<details id="qqManualFallback">`.
  - After `btnQqRemoteDiff`, `btnQqRemoteSync`, or `submitWorkbookVerify` finishes (BOTH success AND failure callbacks of `btnQqRemoteSync`!), call `await refreshMetaState()` AND (when `ver === APP_ONLY_VERSION`) merge/reload authoritative `workflow_state` (preserving unsaved local draft text) so `qq_sync_pending = true` after a partial failure keeps the QQ Docs recovery controls visible.

## 5. Verification Plan
- Python offline tests (`cicd/tests/test_card_studio.py`, `cicd/tests/test_card_studio_runtime.py`):
  - `_app_release` lazy init, `/api/batches` exclusion, zero CSV mirror files, HTTP 400 on card-only routes, restricted save, `app_props_key` auto-reset on external/card-batch/API version edits.
  - Overlapping job vs `/api/props` 409 lock guard & stale `started_key` completion guard.
  - Lock-safe `_handle_ops_release_execute` (rejected 400/409 requests do not clobber `PatchN.md` or `changelog_draft.md`).
  - 2-step `run-stage3-pipeline` (`build_pkg` only), `exact_version=True` smoke check rejecting stale fallback exe, rebuild invalidating `fast_verified`, and `run_app_only_smoke_and_tests` unit test.
  - `Lang*.resx` drift gate: actionable drift (`missing_in_csv` / `value_diffs`), non-blocking `csv_only`, error state (`missing language.csv`), partial sync failure latching `qq_sync_pending` (blocking read-only preview auto-verify), authoritative server Dry-Run/Execute 400 enforcement.
- Node JS UI contract tests (`cicd/tests/card_studio_ui_checks.js` executed by `test_card_studio_runtime.py`):
  - Update lines 1004–1013 for the new `#batchSelect` empty-history placeholder + fixed `_app_release` option.
  - Test empty-history first selection of `_app_release`, card <-> app-only mode switching, `kind: "auto"` enforcement (cannot be manually ticked), hidden card-only elements, 6-item vs 7-item dynamic checklist on `language_resx_drift` / error / `qq_sync_pending`, cycle-reset checklist clearing, and undo invalidating `release_dry_run_ok`.
- Full test suites: `cicd/tests/` (100% pass), C# isolated xUnit (`258/258`), and live isolated Studio HTTP server smoke check.
