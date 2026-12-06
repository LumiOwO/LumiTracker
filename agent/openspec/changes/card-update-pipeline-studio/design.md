# Design: Shared Card Studio Engine and Worktree Runtime

## 1. Package and Entry Points

`cicd/card_studio/` contains `cli.py`, `batch.py`, `apply.py`, `rules.py`,
`share_code.py`, `build_database.py`, `verify_workbook.py`, `eagle_sync.py`,
`yatta_mapping.py`, `sources/`, and `web/`. `web/server.py` hosts the HTTP API
(delegating job execution, build, smoke/fast verification, and release-prop helpers to
`web/ops.py`, re-exported from `web/server.py` for compatibility) and serves the
zero-build modular native frontend (`web/index.html`, `web/studio.css`, and
`web/js/{state,stage1,ai_review,overview,stage2,stage3_local,stage3_release,app}.js`)
from disk via `/static/<path>` (plus read-only `/assets/avatars/<id>.png` and
`/assets/snapshots/<id>.jpg` for old-card overview rendering; Studio is a Chinese-only
internal maintainer tool using flat enum lookup maps rather than a multi-locale `I18N`
layer); `logging_utils.py`
and `instance.py` hold small stdlib runtime helpers. The watcher database module
forwards to this builder without changing the `python -m watcher.database` contract.

`cicd/card_studio.bat` invokes `python -B -m cicd.card_studio.cli studio`.
The CLI also supports fetch, rescan-obc, decode, encode-test, dry-run, apply,
rollback, build-db, verify-workbook and eagle-sync. Path overrides retain their
existing meaning; batch `--updates-dir` is the batch directory itself.

## 2. Runtime Paths and Isolation

Package constants define `STUDIO_RUNTIME_DIR`, `DEFAULT_UPDATES_ROOT`,
`DEFAULT_LOGS_DIR` and `DEFAULT_INSTANCE_FILE`. Injected `repo_root` resolves the
same layout beneath that worktree. Explicit updates/logs/instance paths take
precedence. Default runtime layout:

```text
temp/card_studio/
  updates/<version>/batch.json
  updates/<version>/images/
  updates/<version>/review_hints.json
  updates/<version>/.rollback/manifest.json
  updates/<version>/.rollback/files/
  logs/studio.log
  logs/studio_<timestamp>[_N].log
  instance.json
  workbook-verify/
```

`/temp` already ignores runtime files. Agent scratchpads and disposable tests stay
under `agent/temp/`. No data is implicitly moved from earlier runtime locations.
Resolved `_shared` write checks remain in effect; a junction is not an isolation
boundary. Tests inject all writable roots and external openers/subprocesses.

## 3. Fetch, Review and Apply

Source adapters separate Yatta catalogs/details, Card Square role art, OBC gallery
art/tokens, Miyoushe announcement extraction, and on-demand name-based token reference
enrichment (Yatta dictionary reverse-lookup + Fandom MediaWiki fallback with silent
degradation; zero image hashing). Failures are reported per source.
Rules preserve name normalization, full-name short defaults, cost parsing, enum
collision checks, PNG/dimension/alpha health checks and tiered snapshot defaults.
Share codes use the existing 51-byte format and randomized keys; decoded counts
and gaps are surfaced for review. Unknown placeholders can later be filled in
place without renumbering. New artifacts are inserted before anchor 104 and remain
manually reorderable. OBC triage lives inside the single dataset metadata file
`cards/metadata.json` (`obc_triage.ignored_non_hand` + `obc_triage.deferred_variants`,
with read-only fallback for legacy `cards/obc_triage.json`, no `cards/deferred_variants/`
art archiving, and optional human/Agent reference `reason` metadata with zero runtime
logic); it filters ignored/deferred entries before image download and automatically
silences the original `obc_content_id` when an `include`d OBC candidate is renamed to a
unified canonical token name.

`batch.json` retains characters, actions, tokens, token_candidates, patches (supporting
auto-detected diffs plus manual human-added patches across actions, characters, and
tokens, excluding old-card `zh-HANS` renames whose filenames and auxiliary tables key on
Chinese names), artifacts_plan, share_codes, announcement, changelog_draft and workflow_state.
`save_json_atomic` writes unique per-call temp files before `os.replace`, and server-side
batch/dataset locks serialize read-modify-write and reject concurrent dataset/build mutation
jobs (HTTP 409). Async enrichment and OBC rescan reload `batch.json` after network calls and
merge only their owned fields.
`plan_update` validates new and patched fields (`element`, `type`, `cost`, `0..570`
`snapshot_top` preserving explicit `0`, rejecting blank required patch values and blank
new `batch_json` `en-US` / present `element` / present `cost`), derives authoritative
`artifacts.csv` membership and Chinese names from the final merged `actions` table while
using `artifacts_plan.ordered_entries` only as preferred ordering (inserting missing new
artifacts before anchor `104`), checks `appended_sids[0] == max_existing_sid + 1` when
`share_code.csv` is non-empty, runs full-table enum collision checks after applying
patches and placeholder fills, and rejects old-card `zh-HANS` patches.
`save_rollback_snapshot` refuses to overwrite an existing unconsumed `.rollback/`
snapshot, and both CLI and HTTP apply paths reject re-applying when an unconsumed
`.rollback/` exists (and CLI rejects re-applying an already-`applied` batch).
`apply_planned_writes` handles an ordinary Python failure by restoring in-memory
bytes/mode/timestamps; if recovery fails on any file, it raises with recovery-failure state
so callers preserve `.rollback/` instead of deleting the last backup. While a batch is in
the `plan_update -> apply_planned_writes -> applied=true` commit window, draft-content
saves for that batch return HTTP 409 so unapplied edits are never stamped `applied=true`.
After successful apply, `applied=true` is persisted (and downstream `db_built`/`built`/
`fast_verified`/`workbook_verified`/`eagle_synced`/`packaged` checkpoints are cleared;
`run_db_build` likewise clears `built`/`fast_verified`/`packaged`) before writing derived
QQ Docs TSV artifacts; standalone build/verify/package checkpoints only mark the batch
passed when the required upstream step (`applied` / `db_built` / Release `built`) holds.
Standalone apply-and-build shares the apply/DB step with Stage 3 pipeline so
`applied=true && db_built=false` resumes DB rebuild cleanly. Workbook verification exports
a supplied workbook in an isolated directory and compares all six CSVs byte-for-byte
directly (without redundant SHA-256 hashing).

### File-only rollback and reset

Immediately before apply, `.rollback/` is replaced with exact backup bytes and an
atomic schema-1 manifest containing UTC creation time, resolved cards_dir,
overwritten destination/backup/mode/mtime_ns entries and created destinations.
If transactional apply fails and in-memory recovery fully succeeds, its unused snapshot
is removed; if in-memory recovery fails on any file, `.rollback/` is preserved. Later
build failure retains the snapshot because dataset apply already succeeded.

Rollback validates the expected dataset root, refuses out-of-order rollback when a sibling
batch under the same `updates_root` holds a newer unconsumed `.rollback/manifest.json`
targeting the same `cards_dir` (enforcing LIFO without polluting tracked
`cards/metadata.json`), validates every destination's write guard and
every backup before mutation. It restores bytes with best-effort mode/mtime,
unlinks newly created files, prunes only empty parents beneath cards_dir, removes stale
`qq_doc_paste.json`/`qq_doc_sync.md`, and consumes the snapshot after success. Unapplied
batches never serve cached `qq_doc_paste.json`. Rollback preserves all batch edits while
clearing all nine downstream flags (`dry_run_ok`, `applied`, `db_built`, `built`,
`fast_verified`, `workbook_verified`, `eagle_synced`, `packaged`, and
`release_dry_run_ok`). This is recovery from a completed apply, not a promise of
power-loss-safe multi-file transactions.

Studio UI always invokes rollback with `rebuild_db: true` so `build_database.py --images`
immediately restores `assets/` and generated enums in lockstep with `cards/`, remaining on
Stage 3 with live bottom-console output until the DB rebuild job finishes before switching
back to Stage 2. CLI rollback remains file-only (`rebuild_db` defaults to `True` on the
HTTP route while accepting `rebuild_db: false` for isolated file-only tests). Reset deletes
a recognized batch workspace only before apply/after rollback and rejects an applied batch
or a batch holding `.rollback/` with HTTP 400. Full re-fetch likewise requires rolling back
an applied batch first and resets unapplied workflow checkpoints cleanly (`fetched: true`).
Neither action runs Git; the developer owns repository history.

## 4. Logging and HTTP Lifecycle

After binding successfully, Studio opens UTF-8 `studio.log`. Existing active logs
are renamed using their mtime (`YYYY-MM-DD_HH-MM-SS`), adding numeric suffixes on
collision. Oldest archives are removed until at most 200 remain. One lock protects
each line write/flush and close. Failed binds do not rotate another instance's log.

Startup/shutdown records identify PID, URL and runtime roots. Mutation requests
record method/path/status/elapsed milliseconds/error; failed GETs are recorded,
successful ping/job polls are omitted. Jobs persist start, each emitted line,
completion and full exception tracebacks. `server_close()` closes the context logger;
late writes after close are harmless. `POST /api/ops/open-logs` uses an injectable
opener (`os.startfile` on Windows); `/api/state` exposes log paths and metadata.

## 5. Instance Discovery and Reconnection

The logger also appends each flushed formatted line under the same lock to a
deque(maxlen=1000), using sequence numbers starting at 1. GET /api/logs accepts
since=0 and limit=500 (clamped to 1-1000). Initial reads return the latest page;
incremental reads return the earliest available lines after the cursor. next_seq
is the last returned sequence (the current sequence when empty). Initial truncation
reports omitted/evicted history; incremental truncation reports a cursor behind the
retained window. Successful polls never log themselves. The UI serializes log reads,
resets on boot/server identity changes, and appends on job ticks/completion, mutations,
errors and drawer expansion, respecting readers who have scrolled away from the bottom.

Preferred port = `17620 + crc32(str(Path(repo_root).resolve()).lower().encode()) % 80`.
The CLI default port is None. A valid instance record is probed on loopback with a
0.5-second timeout. Reuse requires `app == lumitracker-card-studio` and matching
normalized repo_root; it returns before opening/rotating logs. Missing, malformed
or dead records also trigger a preferred-port probe. Unmatched listeners lead
to a preferred-port bind, sequential wraparound through the 80-port window, then
port 0 as last resort. The atomic instance record contains pid, host, port,
repo_root and started_at and is removed on exit only when still owned by this PID.
Explicit port 0 bypasses reuse; an explicit nonzero port binds exactly that port.
`create_studio_server` retains ephemeral port 0 for parallel-safe tests.

`/api/ping` exposes app, pid, repo_root, worktree_name and started_at. The frontend
shows the worktree subtitle, online pill and a non-blocking disconnect banner.
Heartbeat runs every 4 seconds with a 2.5-second abort timeout and on focus/visible
transitions. API network failures immediately mark offline. PID/start changes or
a missing active job stop polling and append an interrupted-job message.

Reconnect never replaces dirty in-memory batch data and automatically flushes pending
saves. A clean page refreshes state
and the current batch; the load response checks dirtiness again so edits made while
the refresh is in flight survive. Jobs are not automatically replayed after restart.

## 6. Three-stage Chinese UI and Font Settings

Stage 1 owns version/source/announcement controls and draft reset. Stage 2 has
navigation, editable details/triage/artifact ordering and a crop/preview column,
plus a three-pane overview and share-code order verifier. Stage 3 combines local
dry-run/apply/undo, database build, Release build/verification, test share codes,
app launch and Eagle sync (left pane) with packaging/changelog/release dry-run
and QQ Docs sync/verification (right pane).
The flex shell is 100vw by 100vh with hidden outer overflow and internal scrolling.

Default root font size is 16px; normal text uses rem with smaller labels/badges,
1.04rem pane titles, 1.5rem KPI values and 0.82rem terminal/log text. A collapsed
gear popover contains only a 12-20px slider, synchronized decimal input, px label
and reset to 16px. Slider input snaps to 0.5px; typed values accept tenths, clamp
to bounds and round to one decimal. While typing, the raw field stays editable;
commit normalizes it. The thumb uses 0.1px precision when displaying a typed tenth
off the half-pixel grid. Every applied value persists to
`lumitracker.card_studio.fontSize`; invalid/missing storage falls back to 16px.
Outside click/Escape/re-click closes the popover.
Control rows can wrap, but buttons remain single-line. Custom dark checkboxes are
used throughout. Stage 2 rail/preview widths use clamp(296px, 19vw, 360px) and
clamp(326px, 23vw, 420px). Single-card subcards cap at 820px while overview and diff
tables fill the center; the workspace remains full-bleed. Card width uses
clamp(210px, min(15.5vw, 24vh), 300px), with a matching-width circular avatar below.
Card height keeps the 420:720 aspect ratio. Crop left/width/height use
12/420, 396/420 and 150/720 percentages; top uses top/720. Dragging converts screen
delta through 720/stage.clientHeight, so source coordinates do not drift. Only the
CardList row stays fixed at 46px, with 196px art and a 30px cost container.

### Share-code order verification and compact overview

The decoder retains sorted new_char_sids/new_action_sids for existing consumers,
and adds ordered_new_char_sids/ordered_new_action_sids in first-appearance order.
decoded_decks preserves each code's character/action positions, collapsing copies
at first appearance with counts and known/placeholder/new classification. Known
entries include internal_id, known_name, element, cost and type from existing
characters.csv/actions.csv when provided; zero IDs are omitted. No inner game
sort rules are replicated.

`share_code.py` owns the single-source-of-truth default mapping (`default_ids`), conflict
and excess detection (`blocked_conflicts`), and atomic character-to-talent
`character_share_id` synchronization shared by CLI, HTTP API, and frontend: characters
pre-fill in batch order and actions by authoritative `ACTION_TYPE_OPTIONS` order (original
Yatta index as tie-breaker, keeping the actions array intact). Any unmapped card whose
residual provisional `share_id` collides with a newly decoded ID is cleared to `""` so
partial decodes never introduce duplicate IDs, and `share_ids_reviewed` is marked only
when all batch cards have unique non-empty IDs. Any character `share_id`
change (decode apply, drag reorder, reset, clear, or manual edit) simultaneously updates
matching batch Talent cards' `character_share_id` in the same undo snapshot. Clearing
share codes writes the canonical empty object `{input_codes: [], analysis: null}` so
persistence removes old decks on disk. To handle multi-code conflicts cleanly without adding
confirmation friction on the happy path (Plan 2), `analyze_share_codes` detects cross-deck
pairwise order contradictions (`order_conflicts`) and count excess
(`ordered_new_*_sids.length > batch.*.length`): clean decodes immediately apply `share_id`s,
snapshot `initial_ids`, mark `share_ids_reviewed = true`, save immediately and open
`牌表总览`; conflicting or excess decodes preserve existing card `share_id`s, open
`牌表总览` with an explicit conflict banner and let the operator delete unwanted codes
individually. Both decode and `StudioContext.load_batch_bundle` run
`enrich_decoded_decks(...)` so even previously saved `batch.json` drafts immediately hydrate
old-card `internal_id`, `element`, `cost`, `type` and render real avatars from
`/assets/avatars/<id>.png` (with `cards/avatars/` fallback) and pre-cropped action
snapshots from `/assets/snapshots/<id>.jpg`.

`牌表总览` reuses Stage 2's three-pane shell (`s2-rail` | `s2-center` | `s2-preview`)
mirroring LumiTracker App's deck view. In `.topbar`, `.brand` matches `.s2-rail`'s width
(`clamp(296px, 19vw, 360px)`) and `.topbar-center` left-aligns immediately after it so
`#batchSelect` shares an exact 0px left-edge grid line with `.s2-center` across desktop
widths (releasing fixed width below 1220px). Left-rail overview cards (`AI 核对建议`,
`牌表总览`) use a flex-centered 14×14 SVG `.nav-chevron` and `line-height: 1`
`.count-badge` so count and chevron share the exact horizontal centerline:
- **Left rail (`s2-rail`)**: clean navigation list only (`AI 核对建议`, `牌表总览`,
  new characters, new actions, token candidates, special checks); share-code input is
  moved out of the left rail into `牌表总览`.
- **Center pane (`s2-center`)**:
  1. Top open showcase (no outer `角色牌` box/title): **3 fixed enlarged circular
     character avatar slots** (`clamp(116px, 9.5vw, 156px)` tightly centered with
     `gap: clamp(18px, 2.2vw, 32px)`) with fixed `#share_id` badges outside the draggable
     avatar (never hidden by `只显示新卡`; padded with empty dashed circles when fewer
     than 3).
  2. Middle Operation Panel (below avatars, above deck list): single-line
     `#shareCodesInput` + append-mode `解码` button (`#btnDecodeShare`, Enter submits and
     appends new deck(s) without overwriting existing ones), followed by a 3-button row:
     highlight toggle button `只显示新卡` (`#btnOnlyNewCards`, affects action list only,
     default false), `重置排序` (`#btnResetShareOrder`, restores initial decoded mapping
     in one undoable step), and `清空全部` (`#btnClearShareCodes`, clears all decks and
     all new-card `share_id`s in one undoable step).
  3. Bottom Deck List (when `>= 1` deck imported): clickable deck switcher (`套牌 #1`,
     `套牌 #2`, ...), each with a verbatim `复制` button (`copyShareCode`) and individual
     `×` delete button (`removeShareCode`).
- **Right pane (`s2-preview.overview-deck`)**: wider single-column action deck pane
  (`clamp(440px, 36vw, 560px)`) with its top header hidden (no `行动卡` title bar) and
  independent vertical scroll. Any decode errors, cross-deck conflicts, warnings/gaps
  (with `+ 补 UnknownNNN`), or unmatched batch slots appear prominently at the top of
  this pane right above the action list (hidden when clean). New and old actions share
  the exact same 40px CardList row grammar (112px right-aligned art strip, real cost
  icon + number, Chinese name, `×2` badge; old cards remain read-only at clear 0.84
  opacity). Fixed `#share_id` slot badges stay outside draggable `.share-card` elements
  (drag-only Plan A, no arrow buttons). Dropping a card onto another new slot in the same
  group atomically rebinds global slot `share_id`s in one undo snapshot and immediate
  auto-save, staying consistent across all decks. Pre-decode overview uses the same
  3-pane layout with current `share_id` sorting. The AI and overview navigation cards use
  single-line titles without subtitles.

The visual system follows the CardList's obsidian surfaces (#090d16, #111827,
#161f32), hairline borders and tabular tags. Primary buttons use a restrained blue
fill with an inset highlight; secondary actions are tonal and destructive actions
have a quiet outline. Standard controls are 36px and compact controls 30px, with
explicit 32px topbar, 34px inspector and 38px fetch-row exceptions. Counts/statuses
use 5px rounded-square micro-badges, and 15px checkboxes align through flex labels.
Sticky table headers have opaque #141d31 backgrounds; identifier/field columns do
not wrap. The topbar remains relative at z-index 60 above the workspace.

Stage 1 uses equal-width source toggles and secondary draft actions. Stage 2 places
decode in the share-code header and shows card/avatar art together in one showcase.
Healthy image frames carry a small overlay replace trigger; an anchored floating
menu offers available sources and direct PNG upload without shifting the layout.
Outside click, Escape or a second trigger click closes it. Missing/invalid images
remain in-place dropzones. The full-width crop inspector has a composite top/px
input, an icon-only `↺` reset with accessible label/title `恢复默认`, and six connected
presets whose active state follows numeric input and dragging. Stages 3/4 use aligned
action grids and separate checkbox lines. These changes retain API/pipeline behavior
and hide AI surfaces in pure-human mode.

The page links `/favicon.ico`. The server reads the existing icon under
`src/LumiTracker/Assets/LumiTracker.ico`, returns its exact bytes with
`image/x-icon` and `Cache-Control: max-age=86400`, or 204 when absent.

### Automatic draft persistence and undo

The topbar version selector is 112px wide, contains only version labels and hides
when empty. Stage 1's version input distinguishes existing batches from a new
normalized version and adjusts the fetch label/actions accordingly. There is no
manual save button: a quiet status shows saved/saving/offline/error with retry.
Discrete edits and committed detail text save immediately; live crop/changelog
typing waits 400ms. A single save promise and
queued flag serialize snapshots, with edit revisions preventing an acknowledgment
from clearing newer edits. Save responses never replace the in-memory draft.
Automatic payloads send only review workflow flags; server-owned execution checkpoints
and announcements are preserved during draft undo. Superseded batch loads are discarded.
Offline edits stay pending; reconnect flushes them before any clean-state reload.
Ctrl+S and dependent operations (batch switch, dry-run, apply, TSV and test codes)
await the queue and stop if saving fails.

Before each draft mutation, undo captures a deep batch snapshot, keeping 30 entries.
Consecutive typing in one field coalesces for 800ms; dragging captures once at
mousedown and saves at mouseup. Undo restores the snapshot, rerenders and saves
immediately. Ctrl+Z outside inputs/textarea/select and the undo icon share this path;
native text undo remains available within fields. Different-batch loads and draft
reset clear the stack. Undo is draft-only and cannot restore uploaded file bytes.

Stage completion badges follow `fetched` (Stage 1); `dry_run_ok || applied` (Stage 2);
and full end-to-end closure `applied && db_built && built && fast_verified && workbook_verified && release_dry_run_ok`
(Stage 3). Any unapplied draft edit (`save`, `decode-share-codes`, `upload-image`,
`switch-image-source`, `insert-placeholder`, `rescan-obc`) automatically clears `dry_run_ok`;
editing `changelog_draft` clears `release_dry_run_ok`; failing `dry-run`, `verify-workbook`,
or `release-dry-run` clears its corresponding checkpoint flag; and skipped Eagle runs never
set `eagle_synced`. Background jobs across Stage 1 and Stage 3 (including packaging) enforce
UI mutual exclusion so a second job cannot drop the active job's completion callback, and
`run_subprocess_logged` terminates the full Windows process tree (`taskkill /F /T /PID`)
with bounded stdout-reader teardown on timeout so child processes cannot deadlock the
dataset lock. Async Stage 2 and Stage 3 responses (`enrich-tokens`, `insert-placeholder`,
image switch/upload, `qq-paste`, `verify-workbook`, `eagle-sync`, `dry-run`,
`release-dry-run`, `encode-test-codes`) check batch/version identity before mutating
state, and overlapping edits during token enrichment trigger one follow-up autosave after
merge. Manual old-card patch filtering keeps `<select>` selection synchronized with the
rendered 120-item slice. Image source replacement passes
`overwrite=True` and verifies downloaded PNGs via a temp file before atomic `os.replace`.
All file writes (including placeholder PNGs and release dry-run changelog drafts) pass
through `batch_dir()` and `check_write()`. Resume chooses Stage 1 before fetch, Stage 2
before apply, and Stage 3 once applied. The guide mirrors these three stages.

### Merged 3-Stage Workspace, Error-Only Auto-Expand Highlighted Console, Prioritized Share Codes & Streamlined QQ Sync

- **Error-Only Auto-Expand & Line-Highlighted Bottom Console**: Across all 3 stages, `#logBar`
  starts collapsed with a compact `155px` expanded height (plus top drag-resize handle and
  `清空视图` view reset). Starting jobs and warnings NEVER auto-open the log drawer; only
  genuine errors (failed job, failed dry-run/release-dry-run, workbook diff, or failed API
  mutation) automatically expand `#logBar`. Lines render incrementally as escaped `<div class="log-line">`
  elements with semantic severity colors: red (`.log-err`) for `error`/`fatal`/`exception`/`traceback`/`failed`/non-zero exit/HTTP 4xx-5xx/non-empty `error=<msg>` (explicitly excluding benign HTTP 200 trailing `error=`), amber (`.log-warn`) for `warn`/`warning`/`skipped`/`timeout`/`已中断`, and subtle green/cyan accents for pass/section headers.
- **Stage 1 KPI Dashboard & Quiet Fetch**: The 4 KPI cards (`新角色牌`, `新行动卡`, `衍生卡`,
  `旧卡变动`) feature semantic top accent bars (`--cyan`, `--indigo`, `--green`, `--amber`),
  `2rem` bold tabular numerals dimmed when zero/empty, and click-to-jump navigation into Stage 2.
  Stage 1 fetch/rescan shows inline equal-width CSS progress rings (`正在拉取数据...` / `正在增量补图...`).
- **Global 1:1 Inline SVG Icons**: `state.js` exports `svgIcon(name, size)` (`viewBox="0 0 16 16"`,
  `stroke-width="2"`) replacing all raw text `✓`/`✕`/`⏸` characters across the entire Studio.
- **Merged Stage 3 (`写入与发布`) Rebalanced Two-Column Layout (`js/stage3_local.js` + `js/stage3_release.js`, no `stage4.js` / `s4*` remnants)**:
  - **Left pane (`js/stage3_local.js` — local build, acceptance & local library)**:
    - Unified build/verify card with standout aurora-gradient Hero CTA `一键执行全部流程`
      (`POST /api/batch/<ver>/run-stage3-pipeline`, fail-fast 5-step job with smart resume),
      live 5-step status strip, 2×2 standalone step buttons (`预检 Dry-Run`, `写入并重建 DB`,
      `编译 Release x64`, `冒烟与快速回归` via `POST /api/ops/verify-fast` running Release-only
      App/OB `--smoke-resources` + `run_pipeline.py --suite fast`), and inline full-sync
      `撤销本次写入`.
    - Compact local acceptance card with Release readiness pill + `启动 LumiTrackerApp`, plus
      single-line (~36px) horizontal share-code rows: `阶段 2 分享码` displays the first imported
      Stage 2 code (`batch.share_codes.input_codes[0]`, omitting `#1`) and is never overwritten;
      `随机测试码` omits `#1` for a single deck (adding `#1/#2` only when split across >=2 decks).
    - Local `Eagle 图库同步` card placed at the bottom of the left pane with no redundant
      confirmation checkbox (`#chkEagleConfirm` removed; clicking `同步缺失 PNG` directly runs
      idempotent incremental import).
  - **Right pane (`js/stage3_release.js` — packaging & external release)**:
    - `打包与发布预演` card promoted to the **top of the right pane** (hosting `App v...` /
      `Patch ...` pills directly in its header, package action, trilingual changelog & dry-run).
    - Streamlined `QQ 文档同步` card underneath, ordered top-to-bottom: (1) row-count copy buttons
      for `characters`/`actions`/`tokens` (no `artifacts` copy, no `<details>` TSV previews),
      (2) `.xlsx` verification prefilled from `/api/state` `default_workbook_path`, (3) combined
      in-place edits (`characters`, `actions`, `tokens`) and new-artifact insertion position hints
      (`artifacts_insertions`), and (4) 6-table byte-for-byte zero-diff verification grid.
- **Stage 2 Manual Old-Card Patches & OBC Token Reference Enrichment**:
  - `旧卡属性变动核对` adds `+ 手动添加变动` supporting existing `action`, `character`, and
    `token` cards (indexed from `cards/generated/*.csv` via `/api/state`), allowing simultaneous
    `element + cost` edits (e.g., `4 Any -> 3 Same`) or arbitrary field edits; manual rows
    (`manual: true`) default checked and offer a row-end `✕` delete icon (undoable), while
    auto-detected Yatta rows stay checkbox-only. `apply.py` applies `token` patches in place and
    emits `tokens_modified` for QQ Docs hints.
  - Untriaged `obc_ch234` token candidates are enriched on fetch/rescan by card name (Yatta
    dictionary reverse lookup — including `dnode["cost"]` via `parse_yatta_cost` for offline
    verified element colors — plus Fandom MediaWiki API fallback with silent timeout
    degradation, zero image hashing) to populate `parent_name`, `description`, `parent_context`
    and prefill missing `en-US` / `ja-JP` and verified element colors (`element_verified`).
    When an `obc_ch234` candidate remains on unverified OBC placeholder `Same` with nonzero
    cost, Stage 2 displays a subtle amber reminder inside the reference card until verified.

## 7. Yatta Summaries and Optional Agent Hints

New card details are already in memory. Card-level lookup combines CHS catalog A/C
names, parent A ID, dictionary names and non-D__KEY__ params from dictionary/talent
nodes. Formatting overlays each node's own cleaned params, including numeric damage
and element placeholders, so skills cannot overwrite each other's numbers. Missing
damage becomes ?, missing element becomes 元素伤害, and other D__KEY__ identifiers
disappear. Markup/sprite removal optionally preserves clean line breaks. Each node
prefers description/desc over effect; numeric effect hashes are never text.
Effect summaries (400 chars), candidate descriptions (300) and parent context (400)
remain concise. Structured card_details adds character hp/energy/tags/story/skills
and action tags/description/story. Escaped, multiline references appear at the bottom
of the 820px detail column, with effect_summary fallback for older drafts. No extra
HTTP is required; candidate references use their own node params.

The Agent helper reads batch.json and writes only review_hints.json. Before writing,
it validates v2 summary_items/summary/token_decisions/patch_decisions/alerts and legacy decision
maps, with limits documented in the guide; invalid input returns 1 without replacing
the file. A missing legacy map is derived from token decisions. Hints contain only
actionable decisions and real risks, not workflow boilerplate. summary_items contains
1-4 ok/info/warn bullets of <=45 characters; strings normalize to info. Either these
or legacy nonempty summary <=200 is required, both validate when supplied, and a
missing summary is derived. Bullets state conclusions/additions/exceptions, not KPI counts.

Stage 2 normalizes v2 and legacy hints into token/patch/alert items. Keys encode token
name/decision, patch ID/accepted, or alert ID/text. One pure hintStatus function derives
token accepted/overridden from the actual decision, then rejected from dismissed,
otherwise pending. Patch acceptance requires both matching accepted and explicit
confirmed_patches; a mismatch plus dismissal is overridden, other dismissal rejected.
Alerts derive acknowledged from acked_alerts. hints_review stores only these maps
and visited_ai_view; legacy items/auto_opened are read and migrated on the next edit.
Checkbox changes update patch confirmation/dismissal. All mutations capture one undo
snapshot and auto-save; card and hint state undo together. Individual accept/reject/ack
toggles are reversible. Rejecting an accepted token returns it to pending; unrelated
manual choices remain intact. Group/all actions act only on pending items.

The AI overview is a full-width center view (s2Mode ai), not a modal. First Stage 2
entry with pending hints selects it once; persisted visit state and a session set
prevent subsequent navigation hijacking. The left rail orders AI, card overview,
characters, all actions in one flat group, candidates and special checks. Its AI
tile is purple while pending, green when resolved; candidate/patch markers derive
the same status. Pure-human mode hides all AI surfaces. Stage 1 shows an explicit
AI header, semantic bullets or legacy paragraph, pending pill and jump button.

The overview places alerts first, then token groups by group/decision, then patch
groups by accepted. Include/ignore, <=4-item and distinct-reason groups expand fully.
Homogeneous defer groups >=5 and false patch groups >=4 show the shared reason once,
chips or a table link, plus expansion stored in expandedAiGroups. Single token/patch
actions use fixed 28px square buttons with 14px SVGs: green accept and red reject.
Group actions use labeled 26px tonal buttons with 12px SVGs (整组采纳 / 整组拒绝),
disabled when no pending items remain. Alerts have a 风险提醒 title/count and a
toggleable 28px 已知晓 button with a 12px check SVG and selected green state.
Rows with flexible reason/alert text omit the spacer; name-only bulk rows retain it.
Token detail actions and patch recommendation badges share the same status logic.

renderStage2Nav updates navigation and global stage badges from batch state without
touching the center/preview bodies. Committed editField changes refresh that rail,
the selected title and live CardList row; only type changes rebuild the selected
detail form to update talent ownership and crop defaults. Detail text fields use
change, not input: Enter blurs to commit once, Escape restores the draft value and
blurs without a mutation. IME composition is left alone. Labels use share_id.
Crop top remains live on input and Enter flushes; the changelog textarea keeps
debounced input and ordinary newline insertion.

Plan C keeps element/type localization entirely in Studio. rules.py owns ordered
CHARACTER_ELEMENT_OPTIONS (7), COST_ELEMENT_OPTIONS (9), ACTION_TYPE_OPTIONS (17),
ELEMENT_LABELS_ZH and ACTION_TYPE_LABELS_ZH. Validation sets derive from the lists.
The state API exposes character_element_options, element_options, type_options,
element_labels and type_labels. The frontend uses these maps with matching built-in
fallbacks: Chinese-only rail/overview labels, bilingual select labels, unchanged
English option values, and appended fallback options for unexpected legacy values.
Neither db.json nor build_database.py changes for this presentation mapping.

The cost field is a 36px editable Obsidian combo with the existing change/Enter/blur
commit and Escape-revert behavior. Its anchored z-index 20 menu always lists 0-5,
then a divider, 1,2 / 1,1 / -1 with hints. Presets commit immediately through editField,
preserving undo, automatic saving and live preview. The menu marks the current value
and closes on selection, outside click, Escape or toggle. Parent cards do not clip it.
Mixed costs for the seven elements select ElementAttack.png and display the summed
cost; Same/Any and single costs retain ordinary icons. Number inputs inside input-group
hide WebKit spin controls and use textfield appearance in Firefox/standard CSS.

## 7a. Simplified Workflow and Safe Announcement Switching

One version input maps 7.2/v7.2 to v7.2 and game_version 7.2, while trimmed named
versions retain their label. Stage 1 orders KPIs, optional AI summary, then announcement.
POST announcement validates the explicit ID, calls only Miyoushe, reloads batch.json
after the request, and atomically changes only announcement and its source status.
Missing recent_posts retain the old list; failed fetches return Chinese 400 errors
without writes; successful no-TCG posts return a warning. The client merges only
those fields so in-memory edits survive.

The rail starts with optional AI, share codes and the overview nav item. Decode
preview is read-only on disk, uses the in-memory card lists, and invalid codes never
modify the draft. Valid codes fill IDs in memory and mark dirty. Overview hides the
right pane; card selection restores it. Stage 3 left owns apply/build/verify/test/launch/Eagle and right owns
package/changelog/release/workbook.

Image validation remains unchanged. Bad/missing card/avatar frames become clickable
PNG dropzones with reasons and available sources; good images expose only a small
on-demand replacement menu and warnings. Image responses merge health/source fields,
preserving unsaved edits. Crop controls exist only below the right-hand preview:
numeric top, reset, six presets, then the exact 46px row. Saved rows carry snapshot_default;
`/api/meta.snapshot_rules` computes defaults for current type/name, including named
Resonance cases. Food now defaults to 70, Location/Technique to 165, Weapon to 180;
existing manually chosen snapshot_top values are preserved until explicitly reset.

## 8. Existing Version, Build and Release Changes

Dataset metadata game_version is emitted by the builder. `Configuration.GameVersion`
uses `GetDatabaseGameVersion`/`FormatGameVersion`; AboutViewModel and AboutPage bind
localized `GameVersion`, hiding absent data. Resources use Genshin Version / 对应原神版本 /
対応原神バージョン, with the designer and workbook guidance aligned. Four theory cases
cover numeric, already-prefixed, named and null values.

The `cicd/` root contains all human-clickable batch entrypoints (including the
independent `cicd/run_app.bat`, which resolves the repository root as its parent
directory and finds the newest built LumiTrackerApp.exe, preferring Release then
Debug, and supports OB). Verify, compare, worktree initialization, MSBuild, and
release-publish implementations live together under `cicd/scripts/` (eliminating the
separate `cicd/release/` directory and its `.gitignore` exception against `[Rr]elease/`).
`cicd/scripts/build.ps1` discovers VS 2022 MSBuild without the IDE; its Publish
action packages existing publish output after building, rather than staging MSBuild
Publish itself. Existing packaging contracts (`cicd/packaging/`) remain unchanged.

Eagle sync defaults to read-only and skips a closed server (never marking `eagle_synced`
when skipped). Release publishing is stdlib HTTP, defaults to dry-run, validates package
checksums/version/trilingual changelog (rejecting empty or malformed changelogs and missing
or empty `Patch{N}.md` when `PatchNumber > 0`, and emitting non-blocking warnings when
full `.7z`/`Setup.exe` assets are absent in non-`patch_only` mode or when staged
`publish/LumiTracker/LumiTrackerApp-*` directory versions differ from
`Directory.Build.props`), and orders GitHub package uploads and
reachability checks before the version release and Gitee metadata. Runtime Studio exposes
previews; live external writes and Git operations remain separately authorized developer
actions.

## 9. Agent Runbook Separation, Context Pre-Computation and CLI `run-local`

Human-facing Card Studio documentation moves out of `agent/` to `cicd/card_studio/README.md`
(English framework with exact Chinese UI control labels), keeping `agent/card-update.md`
as a minimal English-framed Agent Runbook focused strictly on the 4 semantic tasks that
require LLM judgment (announcement vs diff cross-check, hand-entering token triage and
dice-color verification, character `_short` review, and concise `review_hints.json`
authoring) plus the two mandatory human checkpoints and CLI commands.

`agent/scripts/patch_context.py` includes `sources_status`, `token_candidates` fields
(`element`, `element_verified`, `enrichment_source`, `obc_tags`), and a deterministic
pre-computed `anomalies` list (failed sources, missing/unhealthy images, unbound Talent
cards, nonzero-cost unverified `Same` OBC tokens, missing `en-US`/`ja-JP` tokens, and
long/compound character names needing `_short` review) so Agents never inspect raw
`batch.json`. `--write-hints` also verifies that every referenced token `name` and patch
`id` exists in the target batch before writing `review_hints.json` atomically.

`agent/card-update.md` adopts a **default fast path + explicit escape hatch** rule:
for routine updates where CLI `--json` succeeds and `anomalies` is empty, the Agent relies
directly on CLI outputs and `patch_context.py` JSON without inspecting `agent/README.md`,
`cicd/card_studio/` source files, raw `batch.json`, `new_cards_api_data.json`, or hashing
PNGs; whenever a command fails, `--help`/JSON contradicts the runbook, or an anomaly or
ambiguous card requires deeper evidence, the Agent may inspect `--help`, raw files, or
source as needed.

`rules.py` exposes `normalize_batch_version()` (`7.2` / `V7.2` -> `v7.2`, named labels
preserved verbatim), reused by `cli.py` and `agent/scripts/patch_context.py` so CLI and
Web Studio always share the exact same `temp/card_studio/updates/v<ver>/` batch directory.

`cicd/card_studio/cli.py` adds `run-local <version> [--build] [--no-fast-verify] [--log-file <path>] --json`,
reusing `apply.py`, `web/ops.py` (`run_db_build`, `run_msbuild`,
`run_release_smoke_and_fast_verify`), and `share_code.py` (`generate_test_deck_codes`) to
run the same fail-fast, resumable Stage 3 local closure as the Web UI in one command
(`dry-run` -> `apply` -> `build-db --images` -> optional Release x64 build & App/OB
resource smoke -> Stage 1A `fast` -> `encode-test`), emitting one structured JSON report
and never invoking external publish or Git commands. In `--json` mode, subprocess progress
logs write to `--log-file` (default `updates_dir/run_local.log`, returned as `log_file` in
JSON) rather than `stderr` so Windows PowerShell 5.1 `2>&1` pipelines do not treat normal
progress lines as `NativeCommandError`.

## 10. Verification Boundaries

Offline tests cover the engine, renamed imports, builder/config compatibility,
HTTP apply/undo/reset, logging, instance recovery, summaries and frontend state
logic, decimal font input and favicon 200/204 responses. Browser visual acceptance
at 1400x860 across 12-20px is distinct
from source-marker/JavaScript unit tests. No live dataset, runtime assets, other
worktree, game, Eagle library or release destination is changed by these checks.
