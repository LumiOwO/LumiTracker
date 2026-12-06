# Card Update Pipeline, Card Studio and Release Tooling

Status: Maintainer-approved implementation, including the follow-up review of the
first Studio/Agent simulation. This proposal covers the full uncommitted change,
not only the latest UI additions. No commit or live dataset/release operation is
part of this implementation.

## Why

Card maintenance previously required disconnected scripts, manual image collection,
unreviewed share-ID guesses and repeated database builds to tune crops. Operators
also need to recover an applied batch without changing Git history, understand
hidden-token effects, retain edits when a server restarts, and diagnose failures
after a console closes.

## What Changes

- Consolidate the deterministic engine in `cicd/card_studio/` and its stdlib HTTP
  server plus zero-build modular native frontend (`index.html`, `studio.css`, `js/*.js`)
  in `web/`. CLI, Studio and the watcher database shim
  share implementation. Remove duplicate Agent fetch/update scripts; the remaining
  `agent/scripts/patch_context.py` produces context and optional review hints.
- Fetch Yatta trilingual catalogs/details, official Card Square avatars/cards, OBC
  art/token candidates and Miyoushe announcement excerpts. Preserve source failure
  reporting, image validation, cost/name normalization, crop tiers, artifact anchor
  104, share-code decoding/encoding, Unknown placeholders and persistent OBC triage.
- Persist batches in `temp/card_studio/updates/<version>/`, including images,
  review hints and `.rollback/` snapshots. Keep logs and instance discovery in
  `temp/card_studio/logs/` and `temp/card_studio/instance.json`. `/temp` already
  ignores runtime state; `agent/temp/` remains Agent/test scratch space.
- Save a file snapshot before apply. Undo restores overwritten bytes/metadata,
  removes new files/empty dataset directories, preserves Stage 2 edits and clears
  downstream validation checkpoints. Draft reset refuses applied batches. Git
  history remains exclusively developer-managed; runtime tooling invokes no Git.
- Provide a Simplified Chinese, full-viewport three-stage workspace: fetch and
  announcements; review/crop/triage; apply, local validation, sync, packaging and release.
  Match fluid card/avatar widths (210-300px), preserve source crop coordinates and
  the exact 46px CardList row, and cap detail forms at 820px while offering 12-20px typography
  through a collapsed font-only popover, default 16px, with a live slider,
  decimal input and reset. Serve the real LumiTracker favicon with a missing-file fallback.
- Add flushed, thread-safe logs with startup rotation, collision suffixes and a
  200-archive limit. Log mutations, errors and job tracebacks; expose an open-logs
  action and close handles on shutdown. A locked 1000-line ring shares the exact
  file-write path and exposes cursor-based live logs without poll pollution.
- Reuse a live per-worktree instance and choose a deterministic preferred loopback
  port in 17620..17699. Recover stale instance records and occupied ports. Heartbeat
  and reconnect preserve and automatically save pending edits, and mark vanished jobs interrupted.
- Serialize automatic draft saves (immediate decisions, 400ms typing debounce),
  retain newer edits across responses and expose retry. Add 30-step draft undo with
  800ms typing coalescing and native text-field undo. Flush before dependent operations
  and batch switches. Keep the version dropdown minimal; create new versions from Stage 1.
- Extract scoped, nonduplicated Yatta effects and structured card/skill references
  from already-fetched details without extra HTTP. Resolve per-node params, remove
  sprite markup and preserve multiline text. Validate v2 hints and 1-4 semantic
  summary bullets atomically; keep the Agent read-only on `batch.json`.
  Use a nonblocking Stage 2 AI overview above flat card navigation. Derive suggestion
  status from actual token/patch decisions, storing only explicit dismissals,
  confirmations, alert acknowledgments and visit state. Support reversible SVG
  actions, persistent bulk expansion and undo; pure-human mode hides AI completely.
- Simplify the 16px baseline to single-line controls, custom checkboxes, one version
  input, announcement-only switching and a unified overview/card navigation rail.
  Show missing images in-place, keep healthy previews uncluttered, and restore exact
  type/name crop defaults from shared rules. Combine local apply/build/acceptance/Eagle
  sync (left pane) and packaging/release/QQ Docs verification (right pane) in Stage 3.
- Probe the preferred port even without a usable instance record to avoid opening
  another logger against a live server's active log.
- Propagate dataset `game_version` through the builder and expose localized
  `GameVersion` on the About page. Numeric versions gain `v`; named versions remain
  unchanged; missing values hide the row. Keep four representative InlineData rows.
- Keep `cicd/` root limited to human-clickable batch entrypoints (including
  `cicd/run_app.bat`), and consolidate build/verify/compare/worktree/publish scripts
  under `cicd/scripts/` (removing the separate `cicd/release/` folder and its
  `.gitignore` exception).
  Preserve no-IDE MSBuild discovery, isolated workbook comparison, optional Eagle
  sync and ordered GitHub/Gitee publisher previews with explicit execute boundaries.

## Scope and Compatibility

Recognition algorithms, IDs, IPC, update-feed/package contracts, native launcher,
user data formats and OBS exports remain unchanged. Private card data, live runtime
assets, other worktrees and publication targets are outside implementation writes.
Tests inject roots, logs, instance paths, network responses and external openers.
Existing runtime batches are not automatically migrated. A prior batch without a
compatible snapshot cannot be rolled back by the new file-only action.

## Acceptance

The renamed package must have no stale references or leftover directory. Offline
tests cover file transactions, HTTP workflows, logs, instance lifecycle, summaries,
Agent context, frontend state transitions and the existing builder/config contracts.
The UI must retain a 100vw by 100vh shell without outer scrolling and preserve crop
coordinates across the 12-20px font range and 1280-2560px viewport widths, without
automatically enlarging text on wide monitors. Live game/QQ Docs/Eagle/release acceptance
remains a separate maintainer step. Historical simulation evidence is not a claim
that live data was rebuilt or revalidated in this follow-up.
