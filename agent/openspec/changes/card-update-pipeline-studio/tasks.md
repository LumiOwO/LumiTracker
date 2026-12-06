# Implementation Tasks and Verification

Status: Maintainer-approved baseline and follow-up implementation. No commit or
live data/release action is authorized by this checklist.

## Shared pipeline and earlier uncommitted work
- [x] Consolidate source adapters, rules, share codes, triage, artifact ordering,
  transactional apply, workbook verification, Eagle sync and the database builder.
- [x] Preserve watcher database forwarding and remove duplicate Agent scripts.
- [x] Implement Chinese three-stage full-viewport Studio and optional Agent hints.
- [x] Implement pure-file snapshots, CLI/HTTP rollback, Stage 2 edit preservation,
  optional database rebuild and applied-state-protected draft reset.
- [x] Add GameVersion propagation, localized AboutPage/resources/designer and four
  representative formatting theory rows.
- [x] Keep cicd root batch-only, relocate verification scripts to cicd/scripts,
  add standalone run_app.bat and no-IDE build/release tools.
- [x] Preserve ordered publisher preview/checksum/changelog gates and update feeds.

## Maintainer-approved follow-up tasks
- [x] Rename the package to cicd/card_studio and its UI folder to web using git mv;
  rename the pipeline suite and update repository references.
- [x] Centralize runtime constants and injectable updates/logs/instance paths under
  temp/card_studio; distinguish Agent scratch in all working guides.
- [x] Add thread-safe flushed logs, startup archives/collision handling/200 retention,
  API/job diagnostics, shutdown disposal, state paths and open-logs button/API.
- [x] Add deterministic ports, ping identity, live-instance reuse, stale fallback,
  atomic instance state and owned shutdown cleanup; retain ephemeral test servers.
- [x] Add online status/banner, timed heartbeat, focus/visibility checks, restart
  interruption and dirty-state-safe reconnect with in-flight response protection.
- [x] Add default 16px rem typography and collapsed slider/decimal font popover while
  retaining pixel preview geometry and internally scrolling viewport layout.
- [x] Derive Yatta effect/token/parent summaries without additional requests and
  expose them in Agent context and Stage 2 candidate details.
- [x] Add explicit AI recommendation review and editable results (expanded by the UX pass below).
- [x] Rewrite proposal/design/spec/tasks to describe the entire current uncommitted
  implementation, including earlier localization, rollback and CI/CD changes.

## Verification from the earlier follow-up
- [x] Add isolated runtime/logging/instance/summary tests and executable JavaScript
  state tests for AI adoption, font choices, reconnect, lost jobs and dirty races.
- [x] Run card script tests (17 passed), full cicd unittest discovery (53 passed),
  database builder tests (6 passed) and configuration event tests (7 passed).
- [x] Run git diff --check and the staged equivalent; both pass. Tracked-file search
  finds no obsolete package references, and the old package directory is absent.
- [x] Verify the earlier UI's real browser rendering at 1400x860 across four font tiers
  (13/14/15/16px), collapsed gear popover, read-only Yatta token context and
  one-click AI recommendation adoption: zero console errors, zero outer scrollbars,
  zero clipped controls and fixed 210x360 crop / 46px CardList row geometry.

## Favicon and continuous font-size polish
- [x] Serve the repository's LumiTracker icon with image/x-icon and one-day caching;
  link it from the HTML head and retain an empty 204 fallback for isolated repos.
- [x] Set CSS/JavaScript default font size to 16px; replace tiers with a live
  12-20px slider, integer/decimal input, px label and reset inside the font-only popover.
- [x] Clamp and round to one decimal, synchronize controls, preserve partial typing,
  persist preferences and fall back safely for invalid or inaccessible storage.
- [x] Let headers, stage controls and log controls wrap while preserving fixed
  crop/CardList pixel geometry and hidden outer overflow.
- [x] Add favicon 200/204 HTTP tests and executable font initialization/input/reset tests.
- [x] Run `python -B -m unittest discover -s cicd/tests -p test_*.py -v`:
  55 tests passed; `git diff --check` passed.
- [ ] Revalidate browser rendering at 1400x860 across 12-20px. Browser automation
  exposes no available browsers/apps in this polish session; earlier visual evidence
  above does not establish acceptance of the expanded font range.

## UX simplification and backend polish
- [x] Add announcement-only switching with Chinese validation errors, no-TCG warning,
  recent-post preservation and atomic announcement/source-status-only writes.
- [x] Resolve Yatta dictionary/catalog/parent placeholders and strip sprite tokens
  without extra HTTP; retain concise effect/token/parent summaries.
- [x] Probe the preferred port when instance state is absent, malformed or dead.
- [x] Validate v2/legacy review hints before writing; derive legacy maps and document
  actionable-only content, limits and nonmutation on invalid input.
- [x] Expose exact shared crop rules and saved defaults; align Food/Location/Technique/Weapon.
- [x] Simplify the 16px layout with single-line buttons, custom checkboxes, one version
  input, compact source actions, KPI/summary/announcement ordering and unified navigation.
- [x] Add the earlier once-opened AI modal (superseded by v5 below), persisted item resolutions, group and all actions,
  pure-human hiding, compact token badges and resolved/pending entry styling.
- [x] Put crop/reset/presets only under the visual preview; use in-place missing-image
  dropzones and on-demand replacement menus; preserve dirty drafts across responses.
- [x] Separate app update/build/launch from workbook/Eagle/package/release columns.
- [x] Update HTTP, schema, instance, summary and executable frontend behavior coverage.
- [x] Run all four required Python suites: card scripts 17, cicd discovery 61,
  database builder 6 and configuration events 7 passed. git diff --check passed.
- [x] Verify the redesigned 16px UI in the built-in browser across Stage 1/2/3 in
  both AI Co-Pilot and pure-human modes (0 console errors, `/favicon.ico` HTTP 200,
  single-line buttons, AI modal auto-open/accept-all/resolved state, unified nav,
  reset-to-default crop, in-place missing-image dropzone, zero outer scrollbars,
  and `.topbar` z-index stacking fix for the settings popover).

## Obsidian design-system polish
- [x] Unify all stages and modals with calm obsidian surfaces, hairline borders,
  restrained primary/tonal actions, quiet danger outlines and tabular micro-badges.
- [x] Align control heights, 15px checkbox labels, opaque sticky table headers and
  nonwrapping identifier/field columns; retain the viewport shell and fixed previews.
- [x] Align Stage 1 source toggles/draft actions and inset announcement controls;
  place share-code decode in its header and simplify Stage 3 action grids.
- [x] Replace native image disclosures with overlay triggers and anchored source/PNG
  menus that close on outside click, Escape or re-click, without layout shifts.
- [x] Use a unified character showcase and full-width crop inspector with composite
  top/px input, accessible icon-only reset and six connected, live-highlighted presets.
- [x] Extend executable frontend checks for menu lifecycle, PNG picker, crop reset
  and preset synchronization; add CSS/layout contract coverage.
- [x] Run full cicd unittest discovery: 62 tests passed; git diff --check passed.
- [x] Visually verify the obsidian design-system polish in the built-in browser at
  default 16px across Stage 1, Stage 2 (left rail, character showcase + floating
  replace popover, action composite top/px + icon-only `↺` + 6-segment presets +
  settings popover z-index, scrolled 15-row diff table with opaque flush sticky
  header and non-wrapping `ja-JP`) and Stage 3 aligned grids; 0.00px edge alignment
  verified and 11px sticky-header offset & 2px announcement-input height aligned.

## Live logs, fluid preview, automatic drafts and four stages
- [x] Add a locked 1000-line log ring sharing disk's formatted write path, cursor/tail
  API, truncation reporting and quiet successful polls; append shared UI logs across jobs.
- [x] Cap detail forms at 820px and use responsive rail/preview widths, matching
  fluid card/avatar widths, percentage crop coordinates and actual-height drag scale.
- [x] Replace manual save with serialized automatic saves, status/retry, offline
  pending/reconnect flush and barriers before switching or dependent operations.
- [x] Add 30-step deep-snapshot undo, 800ms typing coalescing, one-snapshot drag,
  immediate discrete saves and native text-field Ctrl+Z preservation.
- [x] Use version-only selection and dynamic Stage 1 new/existing-version fetch actions.
- [x] Split local validation and external sync/release into Stages 3/4, with four
  completion badges, resume rules and a matching guide.
- [x] Add ring/API, autosave/undo, cursor, crop-scale, version and four-stage tests;
  update the workflow guide and all four active OpenSpec documents.
- [x] Run the four required suites: card scripts 17, cicd discovery 65, database
  builder 6 and configuration/events 7 passed; git diff --check passed.
- [x] Visually verify the new four-stage shell in the built-in browser at default 16px:
  single-row 58px topbar with 4 stages, version-only dropdown, quiet auto-save status &
  undo button, live `GET /api/logs` startup + incremental save append, preset auto-save
  and `↶` undo roundtrip, matching-width character card & circular avatar (0px diff),
  percentage crop alignment, dynamic Stage 1 new-version action, and zero outer scrollbars
  across all 4 stages (2560x1282 2K monitor check left to maintainer's live screen).

## Card Studio v5: scoped references and unified AI review
- [x] Resolve dictionary/talent params at card and node scope, preserve clean line
  breaks, suppress unresolved D__KEY__ identifiers and avoid duplicate effect text.
- [x] Persist zero-extra-request character/action card_details and scoped candidate
  descriptions; place escaped read-only references at the bottom of detail forms.
- [x] Validate 1-4 semantic summary_items atomically, normalize strings, derive
  legacy summary and retain strict legacy validation. Show Stage 1 AI bullets and jump.
- [x] Replace the AI modal with a full-width overview in unified left navigation;
  flatten all new actions and retain pure-human hiding and one-time visit behavior.
- [x] Derive hint status from actual card decisions plus orthogonal review maps;
  synchronize detail/table edits, reversible SVG actions and joint draft undo.
- [x] Add persistent bulk expansion, compact shared reasons, alerts first and
  pending-only group/all adoption that preserves manual overrides.
- [x] Update the guide and four active OpenSpec files, including automatic-save
  checkpoint wording and legacy review-state compatibility.
- [x] Run card scripts (17 passed), cicd discovery (66 passed, including executable
  JavaScript behavior checks), database builder (6 passed), configuration/events
  (7 passed), and git diff --check.
- [x] Visually verify the v5 overview, Stage 1 AI bullets, SSOT live sync, equal-width
  28x28 SVG green accept / red reject controls, flat `新行动卡` navigation, and bottom
  read-only Yatta card/skill/token references in the built-in browser (0 console errors,
  zero outer scrollbars; fixed group-header red reject icon, duplicate left-rail sparkle,
  live Yatta `storyTitle`/`skill.tags`/`relatedEntries` extraction, and reason-cluster
  bulk collapse for homogeneous variant groups).

## Stage 2 row clarity and committed detail editing
- [x] Remove competing flex spacers beside reason/alert text, including inline token hints.
- [x] Add a titled risk section and toggleable labeled acknowledgment; distinguish
  labeled group actions from square per-row icons and disable resolved group actions.
- [x] Rename detail labels to share_id and extract independent renderStage2Nav.
- [x] Commit detail text on Enter/blur, revert on Escape, and update rail/title/live
  row without rebuilding ordinary forms. Retain live crop and debounced changelog input.
- [x] Add executable UI regression coverage for button states, spacers, commit/cancel,
  no center/preview writes, dependent type controls, crop Enter and changelog newlines.
- [x] Sync workflow guide, active design/spec/tasks; run cicd discovery (66 passed),
  card scripts (17 passed), database builder (6 passed), configuration/events
  (7 passed), and git diff --check.
- [x] Visually verify this Stage 2 follow-up in the built-in browser at 1440x900
  (0 console errors, zero outer scrollbars): titled `⚠ 风险提醒` card with full-width
  single-line alerts and toggleable `✓ 已知晓` buttons, zero competing `.spacer` nodes
  across alert and reason rows, distinct labeled `整组采纳`/`整组拒绝` group pills that
  disable when resolved alongside 28x28 per-row icons, `share_id` labels with zero
  `分享编号` remnants, and Plan 2 Enter/blur commit + Escape revert + immediate left-rail
  and live preview row sync + undo roundtrip.

## Studio-only enum labels and editable cost combo
- [x] Centralize ordered character/cost/type options and all 26 Chinese labels in
  rules.py, expose state metadata, and preserve English enum values and legacy fallbacks.
- [x] Use Chinese rail/overview labels and bilingual selects; restrict normal
  character choices to seven elements and provide all seventeen action types.
- [x] Hide native numeric spin arrows and add the 36px Obsidian cost combo with
  full presets, mixed/dynamic hints, selected state and toggle/outside/Escape closure.
- [x] Preserve free-text Enter/blur commit and Escape revert; preset selection
  immediately updates undo, automatic saving and the live CardList row.
- [x] Use ElementAttack.png for mixed costs of the seven elements, with summed
  displayed cost. Keep database generation and runtime data untouched.
- [x] Update API, CSS and executable frontend regression coverage and the active guide/specs.
- [x] Run cicd discovery (67 passed), card scripts (17 passed), database builder
  (6 passed), configuration/events (7 passed), and git diff --check.
- [x] Unify dark modern 5px rounded scrollbars globally (`:root { color-scheme: dark; }`
  and `*::-webkit-scrollbar*`, eliminating bright native scrollbars on textareas such
  as `#shareCodesInput` and terminals) with CSS contract coverage.
- [x] Visually verify the unified scrollbars, bilingual dropdowns, 7-element character
  selector, Chinese-only rail/overview labels, hidden `top` spin arrows, and dark
  editable cost ComboBox (`1,2` -> `PyroAttack.png` sum `3`, free-text `2,1` commit,
  `Escape` revert, undo roundtrip) in the built-in browser at 1440x900 (0 console errors,
  0 outer scrollbars).

## Share-code order verification follow-up

- [x] Remove subtitles from the AI and overview navigation cards.
- [x] Preserve first-appearance new/placeholder IDs and per-deck counted anchors
  while retaining the sorted compatibility arrays.
- [x] Pre-fill characters in batch order and actions by primary category plus original
  Yatta index, then auto-save and open the overview without reordering batch arrays.
- [x] Add fixed character/action slots, optional old-card anchors, multi-code dividers
  and read-only repeated appearances; retain sorted overview before decoding.
- [x] Add same-group drag/arrow rebinding, immediate save and one-step undo; block
  missing/duplicate mappings and preserve unmatched extra cards.
- [x] Cover decoding, anchors, mapping, navigation, drag/arrow moves, save/undo and
  mismatch handling in Python/JavaScript tests; sync the guide and active contracts.
- [x] Run cicd discovery (68 passed, including executable frontend checks), card
  scripts (17 passed), database builder (6 passed), configuration/events (7 passed),
  and git diff --check for this follow-up.
- [x] Visually verify share-code order verification in the built-in browser at 1440x900
  against the v7.1 cards baseline (0 console errors, 0 outer scrollbars): single-line
  `AI 核对建议` & `牌表总览` rail cards, real Genshin v7.2 share code auto-matching
  `#637 浮槃之歌` before `#636 元素幻变：燃烧祝佑` on first decode with optional old-card
  anchors (`琴 #37`, `杜林 #608`, `绝云锅巴 #265 ×2`..`黄油蟹蟹 #276`), simulated code
  `↑` swap & immediate left-rail sync + `↶` undo roundtrip, and fixed-width type pill
  column alignment.

## Zero-build web modularization and compact App-style overview (Plan A)

- [x] Sync OpenSpec (proposal/design/spec/tasks) and `agent/card-update.md` first.
- [x] Modularize `cicd/card_studio/web/` into zero-build native files (`index.html`,
  `studio.css`, `js/{state,stage1,ai_review,overview,stage2,stage3,stage4,app}.js`) served via
  safe `/static/<path>` in `server.py`, remove the partial `I18N` stub in favor of flat
  Chinese lookup constants (`SOURCE_NAMES`, `TOKEN_DECISION_LABELS`, `NO_BATCH_MSG`),
  assign every stage's event listeners to its corresponding file; update frontend test
  harness and verify zero regression across existing suites.
- [x] Add `/assets/avatars/<id>.png` (with `cards/avatars/` fallback) and
  `/assets/snapshots/<id>.jpg` routes in `server.py`, and enrich `decoded_decks` known
  entries in `share_code.py` (and `cli.py` decode) with `internal_id`, `element`,
  `cost` and `type`.
- [x] Redesign `牌表总览` (`js/overview.js` & `studio.css`) into a compact App-inspired
  single-screen layout: default showing both new and old cards (`只显示新卡` toggle
  default false), read-only real-art old cards matching new-card visual grammar,
  compact horizontal circular character avatars (`#share_id` + avatar only), tight
  2-column vertical-flow action rows, and decoupled fixed-slot drag-only reordering
  (Plan A, no `↑↓` arrows; fixed `#share_id` sits outside draggable `.share-card`).
- [x] Update Python & JavaScript tests, run all four Python suites (`cicd/tests` 69 passed,
  `test_card_scripts.py` 17 passed, `test_database_builder.py` 6 passed,
  `test_m5_config_events.py` 7 passed) plus `git diff --check`, perform built-in browser
  visual & interactive QA at 1440x900 against v7.1 baseline (0 console/network errors,
  live F5 reload of `/static/studio.css` & `/static/js/overview.js`, 0px vertical scroll
  overflow for full 3-character + 19-action deck, real v7.2 code auto-matching `#637`
  before `#636` with real old-card art & Pyro `0` badge on `#631`, simulated code real
  mouse drag-and-drop swap of `.share-card` between fixed `#636`/`#637` slots + left-rail
  sync + `↶` undo roundtrip), and sync verified updates to `sandbox-v7.1`.

## 3-pane App-style overview, batch hydration, conflict guard, Reset and Clear

- [x] Sync OpenSpec (`design.md`, `spec.md`, `tasks.md`) and `agent/card-update.md` first.
- [x] Extract `enrich_decoded_decks(...)` in `share_code.py`, add cross-deck pairwise
  `order_conflicts` detection, and hydrate historical `decoded_decks` automatically in
  `StudioContext.load_batch_bundle(...)` so old cards always show real art & costs.
- [x] Rebuild `牌表总览` on Stage 2's 3-pane shell (`s2-rail` | `s2-center` | widened
  `s2-preview.overview-deck`): 76px circular character avatars + Operation Panel
  (deck switcher with per-code `×`, `只显示新卡` default false, `重置排序`, `清空分享码`,
  conflict/unmatched diagnostics) in center; single-column action deck list in right pane;
  remove redundant count/drag hints; guard conflicting/excess multi-code decodes from
  overwriting existing `share_id`s; sync `#shareCodesInput` with active codes.
- [x] Update Python & JavaScript tests, run all four Python suites (`cicd/tests` 69 passed,
  `test_card_scripts.py` 17 passed, `test_database_builder.py` 6 passed,
  `test_m5_config_events.py` 7 passed) plus `git diff --check`, perform built-in browser
  visual & interactive QA at 1440x900 (`296px` | `479.2px` | `460.8px`, 0 console/network
  errors: direct load hydration of pre-upgrade `v7.2/batch.json` showing 23/23 old action
  snapshots & avatars without re-decoding, 2-code `#636/#637` conflict guard + single-code
  `×` removal, real mouse drag-swap + `重置排序`, `清空分享码` clearing all `share_id`s +
  `↶` undo restoration), and sync verified updates to `sandbox-v7.1`.

## Overview & topbar final polish (append decks, copy code, toggle button, right-top diagnostics)

- [x] Sync OpenSpec (`design.md`, `spec.md`, `tasks.md`) and `agent/card-update.md` first.
- [x] Move `#batchSelect` to the left of `#stageNav` in `.topbar-center`; remove the
  left-rail share-code card from `.s2-rail`.
- [x] Refine `牌表总览` (`overview.js`, `stage2.js`, `studio.css`): 3 fixed enlarged
  circular character avatar slots (`clamp(88px, 6.8vw, 104px)`, no `角色牌` box title,
  unaffected by `只显示新卡`); Operation Panel directly below avatars with single-line
  `#shareCodesInput` + append-mode `解码` button and 3-button row (highlight toggle
  `只显示新卡`, `重置排序`, `清空全部`); Deck List below operation controls with per-deck
  verbatim `复制` and `×` single-delete; hide right-pane `行动卡` header bar and show
  errors/conflicts/gaps/unmatched diagnostics at the top of the right pane above the
  action list.
- [x] Update tests, run all four Python suites (`cicd/tests` 69 passed,
  `test_card_scripts.py` 17 passed, `test_database_builder.py` 6 passed,
  `test_m5_config_events.py` 7 passed) + `git diff --check`, perform built-in browser
  visual & interactive QA at 1440x900 (0 console/network errors, 58px single-row topbar
  with `#batchSelect` left of `#stageNav`, 3 open 88px avatars unaffected by highlight
  `#btnOnlyNewCards`, single-line append adding `套牌 #2` + right-top conflict alert +
  single-delete `×` + verbatim `复制` + right-top invalid error preserving input), and
  sync verified updates to `sandbox-v7.1`.

- [x] Pixel-alignment polish: align `#batchSelect` left edge with `.s2-center` via
  rail-matched `.brand` width (`clamp(296px, 19vw, 360px)`), center `.count-badge` and
  an inline 14×14 SVG `.nav-chevron` on the exact horizontal centerline, and enlarge &
  tightly group the 3 circular character avatars (`clamp(116px, 9.5vw, 156px)`); verified
  in live browser at 1440x900 (`batchSelect.x = s2Center.x = 318px`, avatars `121.6px`)
  and 1920x1080 (`batchSelect.x = s2Center.x = 382px`, avatars `156px`, 0px delta).
- [x] Increase overview `.share-slot-id` legibility (`0.92rem`/`0.94rem` bold mono) and
  style AI `⚠ 风险提醒` header title (`var(--amber)`) and unacknowledged `已知晓` button
  (`#fde68a` amber tint -> `#6ee7b7` green when selected).

## Stage 1/3/4 Obsidian unification, unified log console, one-click pipeline & strict state rules

- [x] Sync OpenSpec (`design.md`, `spec.md`, `tasks.md`) and `agent/card-update.md`.
- [x] Backend (`apply.py`, `server.py`):
  - Expand `rollback_last_apply` to clear all 9 downstream workflow flags (`dry_run_ok`,
    `applied`, `db_built`, `built`, `fast_verified`, `workbook_verified`, `eagle_synced`,
    `packaged`, `release_dry_run_ok`) and default `/rollback` to `rebuild_db: true`.
  - Auto-invalidate `dry_run_ok` on any unapplied draft mutation and `release_dry_run_ok` on
    `changelog_draft` changes.
  - Route structured reports from synchronous endpoints (`dry-run`, `verify-workbook`,
    `eagle-sync`, `release-dry-run`, `rollback`, `encode-test-codes`) directly into `ctx.logger`.
  - Add standalone `POST /api/ops/verify-fast` (Release-only `LumiTrackerApp.exe` &
    `LumiTrackerOB.exe --smoke-resources` with isolated temp env + `run_pipeline.py validate --all`
    & `run --suite fast`) and fail-fast smart-resume `POST /api/batch/<ver>/run-stage3-pipeline`
    (5 steps: Dry-Run -> Apply & Build DB -> Build Release x64 -> Smoke & Fast Regression ->
    Test Share Codes).
- [x] Frontend (`index.html`, `studio.css`, `js/{state,stage1,ai_review,stage2,stage3,stage4}.js`):
  - Context-aware unified bottom log bar: collapsed in Stage 1/2 (Stage 1 fetch/rescan passes
    `openLog: false` and shows inline button spinner `正在拉取数据...` / `正在增量补图...`);
    auto-expanded & taller (`clamp(220px, 28vh, 340px)`, drag-resizable + `清空视图`) in Stage 3/4;
    remove `#dryRunReport` and `#releaseDryRunBox`.
  - Global 1:1 inline SVG icon helper (`svgIcon`) replacing all text `✓`/`✕`/`⏸` characters.
  - Enhance Stage 1 4-KPI cards with semantic accents, bold `2rem` numerals, zero-dimming, and
    click-to-jump into Stage 2.
  - Upgrade Stage 3 & Stage 4 to Stage 2's Obsidian standard: Stage 3 left Hero CTA
    `一键执行全部流程` + live 5-step status bar + 2×2 standalone buttons + full-sync rollback
    (remove `#chkRunFastVerify` and `#chkRollbackDb`); Stage 3 right Release launch + single
    merged `生成测试码` button (remove `#btnRerollTestCodes`); Stage 4 clean Obsidian cards.
  - Update Stage 3 badge (`applied && db_built && built && fast_verified`) and auto-resume rules.
- [x] Update Python & JavaScript automated tests, run all four Python suites (`cicd/tests`
  71 passed, `test_card_scripts.py` 17 passed, `test_database_builder.py` 6 passed,
  `test_m5_config_events.py` 7 passed) + `git diff --check`, perform live built-in browser
  visual & interactive QA at 1440x900 across Stages 1–4 (0 console/network errors, 0 outer
  scrollbars, Stage 3/4 pinned `252px` unified log console, Stage 1 auto-collapsed log &
  4 semantic KPI cards with Stage 2 jump, SVG checkmarks across topbar/save/stepper, merged
  test-code generation appending `[Test Codes v7.2]` to bottom log), and sync to `sandbox-v7.1`.

## Merged 3-Stage Workspace, Highlighted Error-Only Console, Prioritized Share Codes & QQ Sync Streamlining

- [x] Sync OpenSpec (`design.md`, `spec.md`, `tasks.md`) and `agent/card-update.md`.
- [x] Backend (`apply.py`, `server.py`):
  - Compute `artifacts_insertions` (with exact previous/next neighbor IDs & names for every new artifact) in `_build_qq_paste_data` and render insertion notes in `qq_doc_sync.md`; hydrate cached `qq_doc_paste.json` on batch load.
  - Expose `default_workbook_path` in `/api/state` (auto-detecting `cards/【七圣】多语言文本&卡牌数据.xlsx` or unique `cards/*.xlsx`).
  - Print distinct section headers for Release smoke vs fast regression in `run_release_smoke_and_fast_verify`.
- [x] Frontend (`index.html`, `studio.css`, `js/{state,stage3,stage4}.js`):
  - Merge Stage 3 and Stage 4 into 3 clean stages (`1 采集与公告` -> `2 核对与微调` -> `3 写入与发布`); remove redundant outer pane headers and verbose subtitles on Stage 3; update Stage 3 badge to full closure (`applied && db_built && built && fast_verified && workbook_verified && release_dry_run_ok`) and resume rule (`!fetched -> 1`, `!applied -> 2`, `applied -> 3`).
  - Restore bottom log panel to collapsed by default (`155px` expanded height), auto-expand ONLY on real errors (never on start or warning), and implement incremental per-line severity highlighting (red errors excluding benign empty `error=`, amber warnings, subtle green pass).
  - Prioritize Stage 2 imported share codes (`batch.share_codes.input_codes`) in the Stage 3 acceptance card without ever overwriting them when generating random-key test codes.
  - Streamline QQ Docs Sync card in order: row-count copy buttons (`characters`/`actions`/`tokens` only, removing `artifacts` copy and `<details>` TSV previews) -> `.xlsx` verification prefilled with `default_workbook_path` -> combined in-place edits + new artifact insertion position hints -> 6-table verification results.
- [x] Update Python & JS tests, run all four Python suites (`cicd/tests` 72 passed,
  `test_card_scripts.py` 17 passed, `test_database_builder.py` 6 passed,
  `test_m5_config_events.py` 7 passed) + `git diff --check`, run built-in browser visual QA
  at 1440x900 (0 console errors, 0 outer scrollbars, entire merged Stage 3 fitting in one
  1440x900 screen with collapsed log bar, Stage 2 share code preserved above generated test
  code, prefilled `.xlsx` path + artifact insertion neighbor hint, error-only auto-expand at
  155px with red `.log-err` lines), sync changes + `cards/testcases/` into `sandbox-v7.1`,
  and verify Release smoke + fast regression pass in `sandbox-v7.1`.

## Stage 3 Rebalance, Manual Patches, OBC Reference Enrichment, Single-File Triage & Structural Cleanup

- [x] Sync OpenSpec (`design.md`, `spec.md`, `tasks.md`), `agent/card-update.md` (including dual-bucket triage semantics, `reason` reference metadata, feature-extraction upgrade promotion rule for `deferred_variants`, and AI real-effect verification requirement), and `agent/README.md`.
- [x] Backend (`verify_workbook.py`, `apply.py`, `sources/obc.py`, `sources/token_enrich.py`, `batch.py`, `web/ops.py`, `web/server.py`):
  - Remove redundant `hashlib` / `sha256_bytes` from `verify_workbook.py`; compare CSV/workbook bytes directly.
  - Consolidate OBC triage into single dataset metadata file `cards/metadata.json` under `obc_triage` (with read-only fallback for legacy `cards/obc_triage.json`, no `cards/deferred_variants/` art archiving, optional reference `reason`, triaged entries filtered before image download, and auto-recording original `obc_content_id` in `ignored_non_hand` when an `include`d OBC candidate is renamed away from `obc_title`).
  - Support in-place `token` patches in `apply.py` (`tokens_modified` in `qq_paste` and `qq_doc_sync.md`) and expose existing local card index (`existing_cards`) in `/api/state` for Stage 2 manual patch creation.
  - Add name-based OBC token reference enrichment (`sources/token_enrich.py`: Yatta dictionary reverse lookup including `dnode["cost"]` parsing for offline verified element colors + Fandom MediaWiki API fallback with fast circuit breaker, zero image hashing) populating `parent_name`, `description`, `parent_context`, `element_verified`, and empty `en-US`/`ja-JP`/verified element color on untriaged `obc_ch234` candidates, plus Stage 2 amber placeholder-element reminder when nonzero-cost OBC candidates remain on unverified `Same`.
  - Extract `JobManager`, version-prop/changelog validation, `default_workbook_path`, and build/smoke/fast-verify runners from `web/server.py` into `web/ops.py` (re-exported in `web/server.py` for compatibility).
- [x] Frontend (`index.html`, `studio.css`, `js/{state,stage2,stage3_local,stage3_release,app}.js`, delete `js/stage4.js`):
  - Rebalance Stage 3: Left (`stage3_local.js`) = Build/Verify -> Compact single-line Acceptance (`阶段 2 分享码` first code only without `#1`, `随机测试码` without `#1` when single) -> `Eagle 图库同步` (remove `#chkEagleConfirm`); Right (`stage3_release.js`) = `打包与发布预演` on top -> `QQ 文档同步与 .xlsx 校验` below (byte-for-byte zero-diff copy).
  - Purge all `stage4` / `s4*` naming remnants across HTML, CSS, JS, and tests.
  - Add Stage 2 `+ 手动添加变动` in `旧卡属性变动核对` (searchable `actions`/`characters`/`tokens`, simultaneous `element + cost` or arbitrary field edit, undoable row-end `✕` delete for manual rows only) and render enriched OBC reference descriptions in Stage 2's bottom reference card.
- [x] Update Python & JS tests, run all four Python suites (`cicd/tests` 74 passed, `test_card_scripts.py` 17 passed, `test_database_builder.py` 6 passed, `test_m5_config_events.py` 7 passed) + `git diff --check`, run built-in browser QA at 1440x900 on `develop` (0 console errors, 0 outer scrollbars, 200 OK on `stage3_local.js` & `stage3_release.js`, 0 `stage4.js` requests, live manual patch add/delete & enriched OBC reference verified), then sync tool changes to `sandbox-v7.1` and verify end-to-end: 74/74 `cicd/tests` PASS, live enrichment 28/30 OBC candidates, rollback + full re-apply (+4 new tokens `藏品`/`月笼协奏`/`诳言之核`/`浮彩`, 14 old-card text patches, single-file `cards/obc_triage.json` with 23 ignored & 4 deferred & zero `cards/deferred_variants/`, post-cleanup 0 OBC candidates & 0 Yatta diffs), DB rebuild PASS, Release x64 MSBuild PASS, App/OB `--smoke-resources` PASS, and `run_pipeline.py --suite fast` 162/162 PASS (`PASS=149, XFAIL=8, OBSERVED=5`).

## Astra Round-1 Code Review Hardening (24 Accepted / Partial-Accepted Items)

- [x] Sync OpenSpec (`design.md`, `spec.md`, `tasks.md`) for accepted/partial-accepted Round-1 findings (keeping `[B-21]` live `--execute` resume deferred per `agent/release.md`).
- [x] Backend core & sources (`batch.py`, `share_code.py`, `apply.py`, `sources/http_utils.py`, `sources/token_enrich.py`, `cli.py`, `web/server.py`, `cicd/release/publish.py`):
  - `[D-01]` Unique temp filename in `save_json_atomic`, post-network reload-and-merge on enrich/rescan, and lightweight batch/dataset mutex locks in `StudioContext` (rejecting concurrent dataset/build jobs with HTTP 409).
  - `[D-02]` Block full `fetch_batch` on `applied` batches, reset unapplied workflow flags on full re-fetch, clear `dry_run_ok` inside `rescan_obc_batch`, and clear stale flags on failed `dry-run`/`verify-workbook`/`release-dry-run`.
  - `[D-03]` & `[B-01]` Centralize default share-ID mapping, conflict/excess detection, and simultaneous character-to-talent `character_share_id` rebinding in `share_code.py` for CLI, HTTP API, and UI.
  - `[B-02]` & `[B-03]` Preserve `.rollback/` when in-memory recovery fails; persist `applied=true` before QQ export; block `reset_batch_draft` if `.rollback/` exists.
  - `[B-04]` & `[B-05]` & `[B-06]` & `[B-07]` Post-patch full-table enum collision checks + validation of new/patched fields; reject old-card `zh-HANS` patches; enforce `appended_sids[0] == max_existing_sid + 1` when `share_code.csv` is non-empty; preserve explicit `snapshot_top = 0`.
  - `[B-10]` & `[B-12]` & `[B-13]` & `[B-14]` & `[B-15]` Atomic temp-file verify + `overwrite=True` on image switch; real `(cid, lang)` Yatta detail cache reuse; field-gap re-enrichment; `max_retries=1` + Yatta circuit breaker; preserve `obc_title` on merge/backfill.
  - `[B-16]` & `[B-17]` & `[B-18]` & `[B-19]` & `[B-20]` & `[B-22]` Enforce `batch_dir()`/`check_write()` on placeholder PNG & release dry-run changelog; unlink stale QQ paste on rollback and gate cache on `applied=true`; share apply/DB resume helper; require non-empty `Patch{N}.md` when `PatchNumber > 0` and non-empty valid changelog on dry-run; skip setting `eagle_synced` when Eagle is skipped.
- [x] Frontend (`js/overview.js`, `js/stage2.js`, `js/state.js`, `js/stage1.js`, `js/stage3_local.js`, `js/stage3_release.js`):
  - `[B-01]` & `[D-03]` Consume shared `default_ids`/`blocked_conflicts` and atomically sync talent `character_share_id` on every character `share_id` change.
  - `[B-05]` Remove `zh-HANS` from `MANUAL_PATCH_FIELDS`.
  - `[B-08]` & `[B-09]` & `[B-11]` Guard async Stage 2 responses by batch identity + field-scoped merge; unify Stage 1/Stage 3 job mutual exclusion (including packaging); persist canonical empty `share_codes` on clear & undo.
- [x] Add regression tests across `cicd/tests/`, `test_card_scripts.py`, and `card_studio_ui_checks.js`, and run full automated test suites (keeping all new edits unstaged per maintainer request).

## Astra Round-2 Dual-Window Hardening (12 Accepted / Partial-Accepted Items)

- [x] Sync OpenSpec (`design.md`, `spec.md`, `tasks.md`) for Round-2 verdicts (keeping `[B-08]`/`[B-21]` live Gitee `--execute` resume deferred).
- [x] Backend & ops (`apply.py`, `cli.py`, `share_code.py`, `web/ops.py`, `web/server.py`, `cicd/release/publish.py`):
  - `[P0-01]`/`[D-02]` Refuse overwriting an existing unconsumed `.rollback/` in `save_rollback_snapshot()`, CLI `cmd_apply`, and HTTP `_execute_apply_and_db_step`; reject CLI re-apply on already-`applied` batches.
  - `[D-01]` Clear downstream checkpoints on `apply` and `run_db_build`; gate standalone `built`/`fast_verified`/`packaged` flags on upstream prerequisites (`applied`, `db_built`, Release `built`).
  - `[D-03]` Derive authoritative `artifacts.csv` members/names in `apply.py` from final merged `actions` (`type == "Artifact"`) using `artifacts_plan` purely for order.
  - `[B-01]` Reject conflicting `draft_changed` saves with HTTP 409 while `_applying_version == version`.
  - `[B-02]` Enforce LIFO rollback across sibling batches under `updates_root` targeting the same `cards_dir` without polluting tracked `cards/metadata.json`.
  - `[B-03]` Reject blank required patch values and blank `batch_json` `en-US` / present `element` / present `cost` in `plan_update()`.
  - `[B-04]` Clear colliding residual provisional `share_id`s on partial decode and only mark `share_ids_reviewed=True` when all batch cards have unique non-empty IDs.
  - `[B-07]` Emit non-blocking warnings in `plan_release()` when full `.7z`/`Setup.exe` are absent or staged `LumiTrackerApp-*` directory versions mismatch `Directory.Build.props`.
  - `[B-10]` Terminate full Windows process tree (`taskkill /F /T /PID`) and bound stdout reader teardown on timeout in `run_subprocess_logged`.
- [x] Frontend (`js/stage2.js`, `js/stage3_local.js`, `js/stage3_release.js`, `js/state.js`, `js/overview.js`):
  - `[D-03]` Sync `artifacts_plan.ordered_entries` live when editing action `type` or `zh-HANS`.
  - `[B-04]` Align offline fallback `computeDefaultShareIds` duplicate-clearing and strict `share_ids_reviewed` computation with `share_code.py`.
  - `[B-05]` Synchronize `<select>` selection and rendered 120-item slice inside `filterManualPatchCards`.
  - `[B-06]` Trigger one follow-up autosave after `enrichTokenCandidate` merge if `editRevision` changed or save was pending during enrichment.
  - `[B-09]` Guard async Stage 3 calls (`loadQqPaste`, `submitWorkbookVerify`, `FileReader`, `runEncodeTest`, `btnDryRun`, `btnEagleSync`, `btnReleaseDryRun`) by batch/version identity and clear Stage 3 transient result boxes on batch switch.
- [x] Add targeted Round-2 regression tests, run all 4 Python suites (`cicd/tests` 79 passed including JS checks, `test_card_scripts.py` 19 passed, `test_database_builder.py` 6 passed, `test_m5_config_events.py` 7 passed) + `git diff --check` (0 issues), and sync updated Card Studio files to `sandbox-v7.1` (79/79 parity).

## Agent Runbook Slimming, Context Anomalies and CLI `run-local`

- [x] Update OpenSpec (`design.md`, `spec.md`, `tasks.md`) for doc split, `patch_context.py` enhancements, and `cli.py run-local`.
- [x] Move human Card Studio UI manual to `cicd/card_studio/README.md` (English framework + exact Chinese UI labels), rewrite `agent/card-update.md` into a compact English-framed Agent Runbook (~95 lines), and update links in `agent/README.md`.
- [x] Enhance `agent/scripts/patch_context.py` with `sources_status`, `token_candidates` (`element`, `element_verified`, `enrichment_source`, `obc_tags`), deterministic `anomalies`, and batch-existence validation on `--write-hints`.
- [x] Add `run-local <version> [--build] [--no-fast-verify] --json` to `cicd/card_studio/cli.py` reusing `apply.py`, `web/ops.py`, and `share_code.py`.
- [x] Add unit tests, run all 4 Python suites (`cicd/tests` 80 passed, `test_card_scripts.py` 19 passed, `test_database_builder.py` 6 passed, `test_m5_config_events.py` 7 passed) + `git diff --check` (0 issues) in `develop`, sync & reset `sandbox-v7.1`, and run end-to-end DeepSeek Flash (`dsh`) simulation through Release x64 build, App/OB smoke, and Stage 1A `fast` (162/162 PASS, byte-for-byte CSV parity, zero publish/Git actions).
- [x] Simulation follow-up polish: unify CLI/`patch_context.py` version normalization (`rules.normalize_batch_version`), route `run-local --json` progress logs to `--log-file` / `run_local.log` (clean empty `stderr`), add fast-path + escape-hatch guidance in `agent/card-update.md` and `AGENTS.md`, verify unit tests in `develop` (`cicd/tests` 80 passed, `test_card_scripts.py` 19 passed, `test_database_builder.py` 6 passed, `test_m5_config_events.py` 7 passed, `git diff --check` 0 issues), sync/reset `sandbox-v7.1`, and re-run realistic DeepSeek Flash simulation (minimal Turn 2 without disclosing human edit details: normalized `v7.2/`, zero `stderr` / zero `NativeCommandError` on `run-local --build --json`, total tokens reduced 47.2% from 13.74M to 7.26M, 100% byte-for-byte CSV parity + 65/65 token set parity, Release x64 build + App/OB smoke + Stage 1A `fast` 162/162 PASS).

## `cicd/` Script Consolidation (`scripts` + `release` Merge, Move `run_app.bat`)

- [x] Merge `cicd/release/` (`__init__.py`, `build.ps1`, `publish.py`) into `cicd/scripts/`, remove `!cicd/release/` rules from `.gitignore`, move root `run_app.bat` to `cicd/run_app.bat` (fixing `REPO_ROOT` resolution), update all code/test/doc references, and verify all tests + script path resolution (`cicd/tests` 81 passed, `test_card_scripts.py` 19 passed, `test_database_builder.py` 6 passed, `test_m5_config_events.py` 7 passed, real `cicd/build_release.bat` + `cicd/verify_fast.bat --no-pause` PASS including Debug/Release x64 builds, isolated xUnit, App/OB smoke, and Stage 1A `fast` 162/162).

Historical live simulation and prior build evidence remain distinct from this
follow-up's checks. Do not rerun a live data update, modify another worktree, publish
or commit as part of these implementation tests.
