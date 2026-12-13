# Card Update Pipeline and Studio Requirements

## ADDED Requirements

### Requirement: Shared deterministic package and isolated runtime
CLI, Studio and watcher database forwarding SHALL share `cicd/card_studio/`, with
the web server split into `web/server.py` (HTTP routing/context, re-exporting ops helpers
for compatibility) and `web/ops.py` (job manager, build, smoke/fast verification, version
props), and the frontend under `web/` split into zero-build native assets (`index.html`,
`studio.css`, and `js/{state,stage1,ai_review,overview,stage2,stage3_local,stage3_release,app}.js`)
served from disk via safe `/static/<path>` routing (rejecting path traversal and retaining
instant reload without bundlers or npm; `stage4.js` and `s4*` naming remnants SHALL be absent).
Studio state SHALL default to `temp/card_studio/`, with updates, logs and instance.json
separated; Agent scratch SHALL remain in `agent/temp/`. Injectable paths SHALL keep tests
self-contained. Runtime code SHALL not execute Git; repository history SHALL remain
developer-managed.

#### Scenario: Default and overridden workspaces
- WHEN Studio starts normally
- THEN batches/images/hints/.rollback live under updates/<version> and logs and
  instance discovery use the same worktree runtime root
- AND explicit updates/logs/instance paths replace those defaults.

### Requirement: Multi-source review and stable card contracts
The pipeline SHALL retain Yatta trilingual metadata/detail discovery, Card Square
art, OBC candidates/rescan/triage, Miyoushe excerpts, name/cost/crop rules, PNG
health checks, artifact anchor 104, enum checks and existing generated IDs.
Share-code decoding/encoding SHALL preserve the current 51-byte format and expose
count/gap mismatches for human review. Unknown placeholders SHALL be fillable in place.

#### Scenario: Source degradation and manual review
- WHEN an optional source fails or an ID/image requires review
- THEN the batch records the source/error or review requirement without silently
  treating guessed IDs or unhealthy images as human-approved.

### Requirement: Transactional apply and pure-file rollback
Apply SHALL snapshot exact overwritten bytes plus mode/mtime and record created
paths in an atomic schema-1 manifest before mutation, and `save_rollback_snapshot`
SHALL refuse to overwrite an existing unconsumed `.rollback/` snapshot (both CLI and
HTTP SHALL require rolling back an unconsumed `.rollback/` before re-applying, and CLI
SHALL refuse re-applying an already-`applied` batch). Ordinary apply failures SHALL
use the in-memory recovery and remove the unused persistent snapshot ONLY when
in-memory recovery fully succeeds; if recovery fails on any file, `.rollback/` SHALL
be preserved. While a batch is in the `plan_update -> apply_planned_writes -> applied=true`
commit window, conflicting draft-content saves SHALL return HTTP 409. After
`apply_planned_writes` succeeds, `applied=true` SHALL be persisted and downstream
checkpoints (`db_built`, `built`, `fast_verified`, `workbook_verified`, `eagle_synced`,
`packaged`) SHALL be cleared before writing derived QQ Docs TSV files; `run_db_build`
SHALL clear `built`/`fast_verified`/`packaged`; standalone build/verify/package actions
SHALL only mark batch checkpoints when upstream prerequisites (`applied`, `db_built`,
Release `built`) are satisfied. Standalone apply-and-build SHALL reuse
the same resume-capable step as Stage 3 pipeline so `applied=true && db_built=false`
resumes DB rebuild cleanly. Rollback SHALL validate expected cards_dir, refuse
out-of-order rollback when a sibling batch under `updates_root` holds a newer
`.rollback/manifest.json` for the same `cards_dir` (enforcing LIFO without polluting
`cards/metadata.json`), validate all write guards
and all backups before mutations, restore overwritten files, remove new files/empty
parents below cards_dir, remove stale `qq_doc_paste.json`/`qq_doc_sync.md` (and unapplied
batches SHALL never serve cached `qq_doc_paste.json`), and consume the snapshot on
success. It SHALL preserve batch edits and clear all nine downstream flags (`dry_run_ok`,
`applied`, `db_built`, `built`, `fast_verified`, `workbook_verified`, `eagle_synced`,
`packaged`, and `release_dry_run_ok`). `plan_update` SHALL validate new and patched
fields (`element`, `type`, `cost`, `0..570` `snapshot_top` preserving explicit `0`,
rejecting blank required patch values and blank `batch_json` `en-US` / present `element`
/ present `cost`), derive authoritative `artifacts.csv` membership and names from the
final merged `actions` table while using `artifacts_plan` for ordering,
enforce `appended_sids[0] == max_existing_sid + 1` when `share_code.csv` is non-empty,
run post-patch full-table enum collision checks, and reject old-card `zh-HANS` patches.
All disk writes (including placeholder PNGs and release dry-run changelogs) SHALL pass
through `batch_dir()` and `check_write()`, `save_json_atomic` SHALL use unique temp
filenames, `run_subprocess_logged` SHALL terminate the full process tree on timeout
with bounded pipe teardown, and server batch/dataset locks SHALL serialize batch writes
and reject concurrent dataset/build mutation jobs with HTTP 409.

#### Scenario: Undo and re-edit
- WHEN the user selects 「撤销本次写入」 in Studio
- THEN dataset changes are undone without Git, unrelated files remain, all nine downstream
  workflow flags are cleared, and Studio automatically rebuilds the old runtime database
  (`build_database.py --images`) so `cards/` and `assets/` stay synchronized
- AND once database restoration finishes, Studio returns to Stage 2 with all edits preserved
- AND CLI rollback retains its file-only behavior (`rebuild_db` remains controllable via API).

#### Scenario: Draft reset
- WHEN an applied batch (or one holding `.rollback/`) is reset or full re-fetched
- THEN HTTP 400 / error requires rollback first
- BUT after rollback or before apply, 「清空草稿」 removes the recognized batch workspace
  and leaves Studio cleanly in Stage 1, and full re-fetch resets unapplied workflow flags
  cleanly to `fetched: true`.

### Requirement: Persistent diagnosable logs
Studio SHALL write thread-safe UTF-8 studio.log with immediate line flush, rotate
on startup with timestamp/collision suffixes, keep at most 200 archives and close
handles on shutdown. Logs SHALL include startup/shutdown roots/PID/URL, mutation
request status/duration/errors, GET failures and job starts/lines/results/tracebacks.
Successful polling SHALL not flood the log.

#### Scenario: Shared live log cursor
- WHEN StudioLogger writes a line, it SHALL flush the identical timestamped line to
  disk and append it to a locked 1000-entry ring with sequence numbers starting at 1
- WHEN GET /api/logs is called, since SHALL default to 0 and limit to 500, clamped to 1-1000
- THEN initial reads SHALL return the latest page; incremental reads SHALL return
  lines after since in order, with next_seq and a retained-window truncation flag
- AND initial truncation SHALL include omitted page history or evicted lines
- AND 200 OK polling SHALL not create log entries
- AND the UI SHALL reset the cursor at boot/server restart and append subsequent
  mutation/error/job/drawer reads without replacing history with one job's logs
- AND readers away from the bottom SHALL retain their scroll position on append.

#### Scenario: Open logs and restart
- WHEN the operator clicks 「打开日志目录」
- THEN the directory opens through the configured opener without toggling the drawer
- AND `/api/state` exposes logs_dir and log_file
- AND a later startup archives the previous log without overwriting collisions.

### Requirement: Per-worktree instance discovery and stable ports
Default startup SHALL reuse only a responding matching app/repo ping, using a
0.5-second probe. Otherwise it SHALL bind the CRC32-derived preferred port in
17620..17699, scan the window on conflicts, then use port 0 if exhausted. The
instance record SHALL be atomic and removed only if still owned by this PID.
Explicit port 0 SHALL bypass reuse; explicit nonzero ports SHALL bind exactly.

#### Scenario: Reuse, stale record or unrelated listener
- WHEN the recorded listener is alive and identifies this worktree
- THEN launch returns its URL and optionally opens the browser without a second server
- OTHERWISE startup recovers from the stale/mismatched record using available ports.

#### Scenario: Live server without a usable instance file
- WHEN instance.json is missing, malformed or records a dead listener
- THEN discovery SHALL also ping the deterministic preferred port with timeout 0.5
- AND matching app/repo identity SHALL return the existing URL before opening logs.

### Requirement: Reconnect without losing unsaved edits
The frontend SHALL display worktree identity and online/offline status; poll ping
every 4000ms with a 2500ms timeout; probe on focus/visibility and mark network errors
offline immediately. A non-blocking banner SHALL offer immediate reconnect.

#### Scenario: Dirty reconnect and interrupted jobs
- WHEN connectivity resumes
- THEN dirty batch data is retained in memory and pending edits are automatically saved
- AND clean state refreshes from disk, with another dirty check after awaiting data
- AND a changed server identity or missing active job marks that job interrupted,
  stops polling and never replays it automatically.

### Requirement: Readable Chinese full-viewport workspace
Studio SHALL use three Chinese stages (`1 采集与公告`, `2 核对与微调`, `3 写入与发布`),
internal scrolling and a 100vw by 100vh outer shell with hidden overflow. The collapsed gear popover SHALL contain only
font controls: a 12-20px range slider and numeric input, px label and reset button.
The default SHALL be 16px, stored in localStorage. Text SHALL scale
in rem; card geometry SHALL scale with the viewport rather than the font setting.

#### Scenario: Font change at 1400x860
- WHEN any font size in 12-20px is chosen
- THEN headers/buttons fit without clipping or outer scrollbars
- AND card/avatar widths SHALL match at clamp(210px, min(15.5vw, 24vh), 300px)
- AND card height SHALL retain 720/420; crop geometry SHALL use exact source proportions
  (left 12/420, width 396/420, height 150/720 and top/720), with drag scale 720/clientHeight
- AND the 46px row, 196px art and 30px cost geometry SHALL remain fixed
- AND detail forms SHALL cap at 820px while overview/tables and the workspace stay full-width
- AND outside click, Escape or re-click closes the popover.

#### Scenario: Live decimal font adjustment and recovery
- WHEN the slider is dragged, its input events SHALL apply 0.5px steps immediately
- WHEN a number is typed, integer and decimal values SHALL apply live, clamp to
  12-20px and round to one decimal (15.25 becomes 15.3)
- THEN both controls SHALL reflect the applied size on commit, including 16.2px,
  and localStorage SHALL retain it
- AND partial typed text SHALL remain editable until commit
- AND reset, invalid/NaN values or missing/invalid storage SHALL use 16px.

### Requirement: LumiTracker favicon
The HTML head SHALL link `/favicon.ico`. The endpoint SHALL read the icon from
`src/LumiTracker/Assets/LumiTracker.ico` beneath the injected repo root.

#### Scenario: Icon exists or is absent in an isolated repo
- WHEN the icon exists, GET SHALL return 200 with its exact bytes,
  Content-Type image/x-icon and Cache-Control max-age=86400
- WHEN it is absent, GET SHALL return 204 with an empty body.

### Requirement: Zero-extra-request effects and explicit AI adoption
Already-fetched Yatta details SHALL supply stripped effect_summary (400 chars),
token description (300) and parent_context (400), with parent_name in Agent context.
Studio SHALL display structured card_details and candidate references read-only at
the bottom of single-card forms, falling back to effect_summary on older batches.
Characters SHALL include hp, energy, localized tags, story and individually formatted
skills; actions SHALL include tags, multiline description and story. The Agent helper SHALL write
only review_hints.json, never batch.json.

#### Scenario: Human-readable effects without extra requests
- WHEN details contain A/C/K placeholders or SPRITE_PRESET markup
- THEN dictionary names, CHS catalog A/C names, parent A ID and non-D__KEY__ params SHALL resolve known keys
- AND each dictionary/talent node SHALL overlay its own params, including damage and element values
- AND sprite tokens SHALL disappear; missing damage SHALL become ?, missing element 元素伤害,
  and other unresolved D__KEY__ identifiers SHALL disappear; other unknown keys MAY retain a fallback
- AND description/desc SHALL take precedence over effect on each node; numeric effect hashes SHALL be ignored
- AND multiline references SHALL normalize escaped/newline/HTML breaks without extra requests.

### Requirement: Validated structured review hints
The helper SHALL require summary_items (1-4 nonempty <=45-character ok/info/warn items)
or a legacy nonempty summary <=200. Plain summary_items strings SHALL normalize to info;
missing summary SHALL be derived; when both are supplied both SHALL validate before writing.
Stage 1 SHALL show an explicit AI header, semantic bullet dots, pending/resolved pill
and a jump to Stage 2 AI overview; legacy summary SHALL render as a paragraph.
Agents SHALL avoid repeating KPI counts and focus on conclusions, additions and exceptions.
The helper SHALL validate token name/decision/reason and
optional group (reason <=120, group <=60), patch ID/boolean accepted/reason <=120,
and at most five string or id/text alerts of <=100 characters. Allowed token decisions
SHALL be include, defer_variant and ignore_non_hand. A missing legacy map SHALL be
derived from v2 token_decisions; supplied legacy maps SHALL also be validated.

#### Scenario: Invalid hint input
- WHEN JSON or its schema is invalid
- THEN the helper SHALL exit 1 with a clear stderr error and leave the existing file intact
- AND Agents SHALL supply only actionable decisions and real risks, not routine reminders.

### Requirement: Explicit AI review lifecycle
Studio SHALL normalize v2 and legacy hints and derive statuses through one pure
hintStatus function. hints_review SHALL contain visited_ai_view, dismissed,
confirmed_patches and acked_alerts, not duplicate card decisions. Legacy items and
auto_opened SHALL remain readable. Pure-human mode SHALL hide all AI surfaces.

#### Scenario: Review, navigate and return
- WHEN Stage 2 is first entered with unresolved hints
- THEN the nonblocking AI overview SHALL be selected once, with a purple pending navigation tile
- AND later navigation SHALL not be hijacked; zero pending SHALL show a green resolved tile
- AND the rail SHALL order AI, card overview, characters, flat always-expanded actions,
  candidates and special checks, without a rule-card drawer
- AND alerts SHALL appear first, followed by grouped tokens and grouped patches
- AND homogeneous defer groups >=5 and false-patch groups >=4 SHALL support compact
  shared reasons and persistent expansion; other groups SHALL display individual rows
- AND per-row token/patch actions SHALL use accessible 28x28 buttons with 14x14 stroke SVGs,
  green acceptance and red rejection, including inline token-detail actions.
- AND group headers SHALL use green 整组采纳 and red 整组拒绝 labeled 26px buttons
  with 12px SVGs, both disabled when no group item is pending
- AND alerts SHALL have a 风险提醒 title/count and toggleable labeled 28px 已知晓
  button with a 12px check SVG; all-accept SHALL also acknowledge pending alerts
- AND flexible reason/alert text SHALL not share available width with a flex spacer;
  name-only expanded bulk rows SHALL retain a spacer before actions.

#### Scenario: Commit detail text without losing focus
- WHEN typing into a Stage 2 detail text field
- THEN batch state SHALL remain unchanged until Enter or blur triggers change
- AND Escape SHALL restore the committed value and blur without saving partial text
- AND a commit SHALL capture undo and save immediately, updating navigation, selected
  title and live CardList row without replacing the center form or preview body
- AND renderStage2Nav SHALL independently update the rail and global stage badges
- AND only card type changes SHALL rebuild the detail form for dependent controls
- AND character/action labels SHALL use share_id
- AND crop top SHALL retain live input with Enter flushing immediately; changelog
  input SHALL remain debounced and Enter SHALL insert a newline.

#### Scenario: Card decisions and hint state stay synchronized
- WHEN a card decision or review confirmation changes
- THEN a token matching its hint SHALL be accepted; a different nonpending
  decision SHALL be overridden; pending with dismissal SHALL be rejected, otherwise pending
- AND a matching patch with explicit confirmation SHALL be accepted; a mismatch
  with dismissal SHALL be overridden; other dismissal SHALL be rejected, otherwise pending
- AND patch checkbox/all-checkbox changes SHALL update confirmation and dismissal accordingly
- AND alert acknowledgment SHALL be toggleable through acked_alerts
- AND individual actions SHALL be reversible: acceptance toggles back to pending review;
  rejecting an accepted token resets it to pending, while other manual decisions remain intact
- AND group/all acceptance SHALL act only on pending items and never overwrite human overrides
- AND undo SHALL restore card fields and AI state together, followed by automatic saving.

### Requirement: Studio-only Chinese enum presentation
rules.py SHALL own ordered lists for seven character elements, nine cost elements
and seventeen action types, plus all 26 Chinese labels. The state API SHALL expose
these as character_element_options, element_options, type_options, element_labels
and type_labels. This Plan C change SHALL not modify runtime database generation.

#### Scenario: Select localized labels while preserving enum values
- WHEN browsing the rail or overview, known element/type labels SHALL be Chinese-only
- WHEN editing, select labels SHALL be bilingual Chinese (English) with English values
- AND character choices SHALL exclude Same/Any, while cost choices SHALL include both
- AND unexpected existing values SHALL remain available as fallback options
- AND frontend fallback maps SHALL match the API; unknown labels SHALL fall back to raw keys.

### Requirement: Editable cost combo and faithful mixed-cost preview
The cost field SHALL use a 36px dark combo with matching focus styling, free text
and the existing commit/cancel behavior. Its z-index 20 popover SHALL not be clipped
by the containing subcard. Grouped numeric controls SHALL hide native spin arrows.

#### Scenario: Choose or type a cost
- WHEN opening the combo, all presets 0-5, 1,2, 1,1 and -1 SHALL remain visible,
  regardless of the current value, with a divider and mixed/dynamic cost hints
- WHEN choosing a preset, the input and batch SHALL update immediately through
  editField, capturing undo, saving, refreshing the preview and closing the menu
- AND outside click, Escape or re-click SHALL close the menu and reset aria-expanded
- AND free-text values such as 2,1 SHALL commit on Enter/blur and revert on Escape
- AND mixed costs using one of the seven elements SHALL render ElementAttack.png
  and the sum; Same/Any and single costs SHALL retain their ordinary icons.

### Requirement: Focused three-stage controls
The 16px baseline SHALL keep buttons single-line and use custom dark checkboxes.
The compact topbar SHALL expose version labels only and hide the dropdown when empty.
Stage 1 SHALL label a new normalized version as 拉取新版本 <version>, an existing one
as 重新拉取 and an empty input as 拉取数据. Draft actions SHALL show only for the loaded version.

#### Scenario: Consistent obsidian controls
- WHEN any stage or modal is displayed
- THEN surfaces SHALL use the shared obsidian palette and hairline borders without glowing buttons
- AND counts/statuses SHALL use compact 5px rounded-square badges and tabular numerals
- AND custom 15px checkboxes SHALL align with their labels without vertical-offset hacks
- AND sticky table headers SHALL have opaque backgrounds; checkbox/card/field columns SHALL not wrap
- AND source choices, draft actions and Stage 3 actions SHALL follow equal-width or explicit aligned grids
- AND the topbar SHALL remain above the workspace at z-index 60 with 32px controls.

#### Scenario: Version entry and announcement-only switch
- WHEN 7.2 or v7.2 is entered, batch version SHALL be v7.2 and game_version SHALL be 7.2
- AND trimmed nonnumeric labels SHALL be retained in both fields
- WHEN POST /api/batch/<version>/announcement is used
- THEN only Miyoushe SHALL be fetched; only announcement/source status SHALL be saved
- AND absent recent_posts SHALL preserve the previous list
- AND invalid input or fetch failure SHALL return Chinese 400 errors without mutation
- AND successful no-TCG posts SHALL return 200 with has_tcg_excerpts false and a warning.

#### Scenario: Navigation, sharing and preview
- WHEN overview is selected without decoded order, cards SHALL sort by share_id across the
  three-pane overview layout (characters and controls in center, single-column actions in
  right pane); selecting a card SHALL restore the detail editor and crop preview; AI review
  SHALL hide the right pane
- WHEN decode succeeds without cross-deck order conflicts or excess new IDs, first-appearance
  IDs SHALL fill characters in batch order and actions by primary type order, retaining
  original index within each type, snapshot `initial_ids`, save immediately and open overview
- WHEN decode detects cross-deck pairwise order conflicts or more new IDs than batch cards,
  Studio SHALL keep existing card `share_id`s untouched, open overview with a conflict alert
  and allow removing individual unwanted share codes
- AND the actions array SHALL remain in its original order; invalid decode SHALL display
  diagnostics without modifying the draft
- WHEN card/avatar health fails, its frame SHALL be a clickable PNG dropzone with reason
- AND healthy images SHALL show no OK/resolution badges, only an overlay replacement trigger
  opening an anchored menu with available sources and direct PNG upload, without layout shift
- AND outside click, Escape or trigger re-click SHALL close the replacement menu
- AND card/avatar previews SHALL share a unified showcase
- AND crop controls SHALL exist only on the right: composite top/px input, icon-only `↺`
  exact rule reset (title and aria-label `恢复默认`), six connected presets with live active state
  and fixed 46px CardList preview; defaults SHALL follow current type/name
- AND Stage 1 KPI cards (`新角色牌`, `新行动卡`, `衍生卡`, `旧卡变动`) SHALL use distinct semantic accent tints, `2rem` bold tabular numerals dimmed when zero/empty, and clickable navigation to the matching Stage 2 group when a batch is loaded
- AND Stage 1 fetch/rescan jobs SHALL keep the bottom log drawer collapsed and display an inline equal-width CSS progress ring inside the trigger button (`正在拉取数据...` / `正在增量补图...`)
- AND the unified bottom log panel SHALL stay collapsed by default across all three stages (`155px` default expanded height, drag-resizable top edge, plus `清空视图`), auto-expand ONLY on real errors (never on normal job start or warnings), and apply per-line severity coloring (red for errors/fatals/4xx-5xx/non-empty `error=...` while excluding benign empty `error=`, yellow for warnings/skips/timeouts, subtle green for pass/completion); scattered inline terminal boxes (`#dryRunReport`, `#releaseDryRunBox`) SHALL remain absent
- AND Stage 3 (`写入与发布`) SHALL merge local validation and external sync/release into a single streamlined two-column workspace (`js/stage3_local.js` + `js/stage3_release.js`, no `stage4.js`/`s4*` remnants) omitting redundant outer pane headers and verbose subtitles:
  - Left pane (`stage3_local.js`): (1) compact build/verify card hosting the standout gradient Hero CTA 「一键执行全部流程」 (`POST /api/batch/<version>/run-stage3-pipeline`, fail-fast 5-step job with smart resume), live 5-step status strip, 2×2 standalone step buttons (including independent 「冒烟与快速回归」 via `POST /api/ops/verify-fast` running Release-only `LumiTrackerApp.exe`/`LumiTrackerOB.exe --smoke-resources` + `run_pipeline.py --suite fast`), and inline full-sync 「撤销本次写入」; (2) compact local acceptance card hosting Release readiness + 「启动 LumiTrackerApp」 and single-line horizontal share-code rows where 「阶段 2 分享码」 displays the first Stage 2 imported code (`batch.share_codes.input_codes[0]`, omitting `#1`) without ever being overwritten and 「随机测试码」 omits `#1` for a single deck; and (3) 「Eagle 图库同步」 at the bottom of the left pane without a redundant confirmation checkbox (`#chkEagleConfirm` removed; clicking 「同步缺失 PNG」 directly runs idempotent incremental import)
  - Right pane (`stage3_release.js`): (1) 「打包与发布预演」 promoted to the top of the right pane (packaging, trilingual changelog, release dry-run); and (2) streamlined 「QQ 文档同步」 underneath, ordered top-to-bottom as row-count copy buttons for `characters`/`actions`/`tokens` only (omitting `artifacts` copy and `<details>` TSV previews), `.xlsx` verification prefilled with `default_workbook_path`, combined in-place edits (`characters`/`actions`/`tokens`) and new-artifact insertion position hints (`artifacts_insertions`), and 6-table byte-for-byte zero-diff verification results (no redundant SHA-256 hashing in `verify_workbook.py`)
- AND Stage 2 「旧卡属性变动核对」 SHALL allow manually adding edits (`+ 手动添加变动`) against existing `actions`, `characters`, and `tokens` rows (supporting simultaneous `element + cost` updates or single-field updates, excluding `zh-HANS` because image paths and auxiliary CSVs key on Chinese names); manual rows (`manual: true`) SHALL default to accepted and offer a row-end delete button (undoable), while auto-detected Yatta rows remain checkbox-only; `apply.py` SHALL apply accepted `token` patches in place and report `tokens_modified` in QQ Docs hints
- AND untriaged `obc_ch234` token candidates SHALL be enriched by card name (Yatta dictionary reverse lookup reading real `(cid, lang)` cached details and `dnode["cost"]` parsing + Fandom MediaWiki fallback with `max_retries=1` and source-level circuit breakers, zero image hashing; re-enrichment targets candidates still missing description, translations, or verified element without clobbering manual values; async UI responses verify batch identity and merge only enrichment fields) to display parent/effect reference cards in Stage 2, prefill missing `en-US` / `ja-JP` and verified element colors (`element_verified`), and surface an amber placeholder-element reminder when nonzero-cost OBC candidates remain on unverified `Same`
- AND OBC triage SHALL persist inside the single dataset metadata file `cards/metadata.json` under `obc_triage` (`ignored_non_hand` + `deferred_variants`, with read-only fallback for legacy `cards/obc_triage.json`, optional non-functional reference `reason` metadata, and zero `cards/deferred_variants/` art archiving); already-triaged entries SHALL be filtered before image download; Yatta/OBC merge and rescan backfill SHALL retain `obc_title`; renaming an `include`d OBC candidate away from its original `obc_title` SHALL automatically record its original `obc_content_id` in `ignored_non_hand` so future scans do not re-surface it
- AND image source switching SHALL pass `overwrite=True` and verify downloaded PNGs via a temp file before atomic `os.replace`; Stage 1/Stage 3 background jobs (including packaging) SHALL share mutual exclusion so a second job cannot overwrite `activeJob` and freeze `stage3Busy`; async Stage 2/Stage 3 responses SHALL verify batch/version identity before updating UI state (with overlapping edits during token enrichment scheduling one follow-up autosave), and manual old-card patch filtering SHALL keep `<select>` selection synchronized with the rendered slice
- AND all UI checkmark/cross/pause glyphs (`✓`, `✕`, `⏸`) across topbar stage badges, save status, Stage 1 AI banner, Stage 2 AI nav tile, token triage buttons, and Stage 3 verification status SHALL use unified 1:1 inline SVG icons (`svgIcon`).

#### Scenario: Fixed share-code slots, 3-pane App-style overview and drag-only rebinding
- WHEN share codes are analyzed, sorted new-ID arrays SHALL remain compatible
- AND ordered_new_char_sids and ordered_new_action_sids SHALL preserve unique
  first-appearance order, including placeholder IDs, and order_conflicts SHALL report
  any pairwise relative-order contradiction across multiple decoded decks
- AND decoded_decks SHALL preserve per-code order, collapse duplicate copies into
  count, omit nonpositive IDs and expose known_name, kind and existing card metadata
  (internal_id, element, cost, type) on BOTH decode and batch load hydration
- AND the server SHALL expose safe read-only `/assets/avatars/<id>.png` (with
  `cards/avatars/` fallback) and `/assets/snapshots/<id>.jpg` routes
- WHEN overview is displayed, the topbar SHALL place `#batchSelect` immediately left of
  the three-stage stepper, the left rail SHALL omit share-code input, and Stage 2 SHALL
  keep the right pane visible and widened (`.s2-preview.overview-deck`) with its header
  bar hidden (no `行动卡` title) for the single-column action deck list
- AND `.s2-center` SHALL display (top to bottom): 3 fixed enlarged circular character
  avatar slots (`~96–104px`, no outer `角色牌` title, never hidden by `只显示新卡`), an
  Operation Panel with single-line `#shareCodesInput` + append-mode `解码` button plus a
  three-button row (highlight toggle button `只显示新卡` affecting actions only,
  `重置排序`, and `清空全部` clearing all decks and new-card `share_id`s), and below it
  the imported deck list (`套牌 #1`, `套牌 #2`, ...) where each deck offers verbatim
  `复制` (`copyShareCode`) and single-deck `×` deletion (`removeShareCode`)
- AND any decode error, cross-deck conflict, warning/gap (`+ 补 UnknownNNN`), or
  unmatched batch slot SHALL render at the top of the right pane above the action list
  (omitted when clean), with no redundant card-count or drag-instruction subtitles
- AND new and old cards SHALL share the same visual card format (real avatars, pre-cropped
  snapshots, real cost icons, `×2` copy badges; old cards remain read-only)
- AND fixed `#share_id` slot labels SHALL sit outside the draggable `.share-card`
  element (drag-only Plan A without `↑↓` arrow buttons; in-row `#share_id` omitted)
  so dragging moves only the card between fixed slots
- WHEN a same-group `.share-card` is dropped onto another new slot, Studio SHALL
  remove/insert its card mapping, atomically reassign global slot IDs across all decks and
  preserve the batch array order
- AND no duplicate IDs SHALL be introduced; missing or ambiguous mappings SHALL
  block reordering, and extra cards SHALL stay visible without being reassigned
- AND rebinding, reset, decode apply, manual character `share_id` edits, and clear SHALL
  atomically synchronize matching batch Talent cards' `character_share_id` via shared
  mapping helpers in `share_code.py` (CLI/API/UI single source of truth; clearing residual
  colliding provisional IDs on partial decode so duplicates are never introduced and
  marking `share_ids_reviewed` only when all batch cards have unique non-empty IDs),
  persist canonical empty `{input_codes: [], analysis: null}` on clear, update the left
  rail, save immediately and undo in one step
- AND clicking new card content SHALL open its detail editor; old cards remain read-only
- AND AI/overview top navigation cards SHALL omit redundant subtitles.

#### Scenario: Three-stage resume, invalidation and completion
- WHEN resuming, unfetched batches SHALL enter Stage 1, fetched/unapplied batches SHALL enter Stage 2, and applied batches SHALL enter Stage 3
- AND completion badges SHALL use `fetched` (Stage 1); `dry_run_ok || applied` (Stage 2); and full end-to-end closure `applied && db_built && built && fast_verified && workbook_verified && release_dry_run_ok` (Stage 3)
- AND any unapplied draft mutation (`save`, `decode-share-codes`, `upload-image`,
  `switch-image-source`, `insert-placeholder`, `rescan-obc`) SHALL clear `dry_run_ok`
- AND editing `changelog_draft` SHALL clear `release_dry_run_ok`
- AND failed `dry-run`, `verify-workbook`, or `release-dry-run` checks SHALL clear their
  corresponding checkpoint flag; skipped Eagle sync SHALL never set `eagle_synced`.

### Requirement: Serialized automatic saves and draft undo
Studio SHALL replace manual save controls with status/retry and a draft undo icon.
Discrete edits and committed detail text SHALL save immediately; live crop/changelog
typing SHALL debounce 400ms. One in-flight
save and a queued flag SHALL serialize snapshots. Responses SHALL acknowledge only
their revision and SHALL never overwrite newer in-memory edits. Offline edits SHALL
stay pending until reconnect, with failed saves showing retry.

#### Scenario: Save barrier and undo
- WHEN switching batch or running dry-run/apply/TSV/test-code operations, the UI SHALL
  await flushAutoSave and stop the operation on save failure; Ctrl+S SHALL also flush
- WHEN editing, Studio SHALL capture up to 30 deep draft snapshots before mutation,
  coalescing consecutive typing in one field within 800ms and capturing drag once at mousedown
- WHEN undo is requested, the latest snapshot SHALL restore and immediately auto-save
- AND Ctrl+Z SHALL use draft undo only outside input/textarea/select, preserving native text undo
- AND loading a different batch or resetting the draft SHALL clear the undo stack.

### Requirement: Game version localization and maintenance entrypoints
The builder SHALL propagate game_version from card metadata. AboutPage SHALL use
localized GameVersion and hide missing data; numeric versions gain v and named
versions remain unchanged. Four representative theory rows SHALL remain.
The cicd root SHALL expose all human-clickable batch entrypoints (including independent
`cicd/run_app.bat`), with implementations organized under `card_studio`, `scripts`
(including `build.ps1` and `publish.py`), and `packaging` directories.

#### Scenario: Sync and release preview boundaries
- WHEN workbook/Eagle/build/release operations are requested
- THEN six-table workbook comparison stays isolated, Eagle defaults to read-only (never
  marking `eagle_synced` when skipped), builds use VS 2022 MSBuild, and release previews
  validate version/checksums/trilingual changelog (rejecting empty or malformed changelogs
  and missing/empty `Patch{N}.md` when `PatchNumber > 0`, while warning when full
  `.7z`/`Setup.exe` assets are absent in non-`patch_only` mode or staged app-directory
  versions differ from `Directory.Build.props`)
- AND actual publishing orders GitHub packages/reachability before version release
  and Gitee metadata, without changing update-feed or package layout contracts.

### Requirement: Minimal Agent runbook, deterministic anomalies and CLI `run-local`
Human Card Studio UI instructions SHALL reside in `cicd/card_studio/README.md` (English
framework with exact Chinese UI control labels), while `agent/card-update.md` SHALL stay a
concise English-framed Agent Runbook scoping Agent work to semantic review and CLI invocation.

#### Scenario: Enriched Agent context, reference-checked hints and single-command local closure
- WHEN `agent/scripts/patch_context.py <version>` builds context from `batch.json`
- THEN it SHALL expose `sources_status`, `token_candidates` fields (`element`, `element_verified`,
  `enrichment_source`, `obc_tags`), and a deterministic `anomalies` list covering degraded sources,
  unhealthy/missing images, unbound Talent cards, unverified nonzero-cost `Same` or untranslated
  candidate tokens, and long/compound character names still matching `zh-HANS_short`
- WHEN `agent/scripts/patch_context.py <version> --write-hints` validates hints against `batch.json`
- THEN every referenced `token_decisions[].name` (and `recommended_token_decisions` key) SHALL
  match an existing `token_candidates` entry and every `patch_decisions[].id` SHALL match an
  existing `patches` entry; unknown names or IDs SHALL exit 1 without mutating existing hints
- WHEN `python -B -m cicd.card_studio.cli <cmd> 7.2` or `agent/scripts/patch_context.py 7.2` runs without explicit `--updates-dir`
- THEN numeric version labels (`7.2`, `V7.2`) SHALL normalize via `rules.normalize_batch_version()` to `v7.2` (matching Web UI `temp/card_studio/updates/v7.2/`), while non-numeric labels remain verbatim
- WHEN `python -B -m cicd.card_studio.cli run-local <version> [--build] [--no-fast-verify] [--log-file <path>] --json` runs
- THEN it SHALL execute the fail-fast, resumable local Stage 3 pipeline reusing `apply.py`,
  `web/ops.py`, and `share_code.py` (`dry-run` -> `apply` -> `build-db --images` -> optional
  Release x64 build & App/OB resource smoke -> Stage 1A `fast` -> `encode-test`), update
  `workflow_state` identically to the Web UI, write subprocess progress logs to `--log-file`
  (defaulting to `updates_dir/run_local.log` in `--json` mode with clean empty `stderr` to
  avoid PowerShell 5.1 `2>&1` false `NativeCommandError`), emit one JSON summary including
  `steps`, `qq_doc_sync_path`, `log_file`, `decks`, and `verify`, and never invoke publishing
  or Git commands.

### Requirement: Verification isolation
Tests SHALL inject disposable paths and mock external mutations. Implementation
verification SHALL not modify live cards/assets, another worktree, installed apps,
Eagle libraries or release destinations. Live/visual acceptance SHALL be reported
separately from offline automated tests.

#### Scenario: Full follow-up verification
- WHEN the renamed card script, cicd discovery, database builder and configuration
  event suites run
- THEN results are reported exactly, whitespace checks pass and tracked-file searches
  contain no obsolete package references; no commit is created.
