# LumiTracker Card Studio Guide (Human Operator)

LumiTracker Card Studio is a local, pure-human desktop web app (`127.0.0.1`) for updating Genshin Impact TCG (`七圣召唤`) card data without AI or manual CSV editing. It shares the deterministic engine in `cicd/card_studio/` with the CLI.

> For Agent Co-Pilot automation rules and CLI flags, see [agent/card-update.md](../../agent/card-update.md). For app versioning, packaging, and upload boundaries, see [agent/release.md](../../agent/release.md).

## Launch & Runtime Workspace

Double-click **`cicd\card_studio.bat`** from Explorer (or run `python -B -m cicd.card_studio.cli studio` from the repository root).

- **Prerequisites**: private `cards/` dataset checkout; tooling `python` on PATH with `Pillow`, `numpy`, `opencv-python-headless`, and `tqdm` (plus `pandas`, `openpyxl`, `xlwings` for `.xlsx` verification); bundled `python\python.exe` for runtime verification and template database builds.
- **Single-instance port reuse**: each worktree uses a stable loopback port in `17620..17699` and reuses an already-running instance. Pass `--port 0` for an isolated ephemeral server.
- **Runtime state** (`temp/card_studio/`, gitignored via `/temp`):
  - `updates/<version>/`: `batch.json`, cached `images/`, optional `review_hints.json`, `.rollback/` snapshots, and QQ Docs paste files.
  - `logs/studio.log`: line-flushed session log rotated on launch (retains latest 200 archives).
  - `instance.json`: active server discovery for this worktree.
  - `local_credentials.json`: optional local credential overrides saved from `⚙` Settings (gitignored, never logged or echoed back to the browser).

## Global Controls

- **Topbar**: batch version selector (left of the 3-stage navigation), stage completion badges (Stage 2 turns green immediately once all applicable Stage 2 top-checklist items are confirmed, and reverts to `2` if edited/unchecked/rolled back), shared **`#globalTaskPill`** progress pill (hidden when idle; for 1 task renders un-truncated task text + progress ring + smooth inline progress bar & `%` and toggles live logs on click; for 2+ concurrent tasks keeps the exact single-task layout for the first task plus a **`+N ▾`** badge that expands a floating task popover listing every active task's live progress), exception-only connection and save indicators (hidden while online and saved; surface only for `服务已断开`, `保存中...`, `断线暂存`, or `保存失败` + `重试`), 30-step draft undo (`↶` / `Ctrl+Z`, preserving native undo inside text inputs), and collapsed **`⚙`** Settings popover containing:
  - **界面字号**: `12–20px` (default `16px`, persisted in browser storage).
  - **本地外部集成凭证**: optional local settings for `GitHub`, `Gitee`, and `QQ 文档` (single grouped section requiring both Token and URL/File ID before turning green; no Eagle token field), with official token-creation links and a single on-demand **`测试有效性`** button (never auto-run on boot; refreshes local state and probes GitHub via system proxy, Gitee direct, and QQ Docs via 1 read-only query). Resolution precedence: `已设置` (local settings) > `环境变量` > `本地令牌` > `Git 凭证` (in-memory `git credential fill`). Raw secrets are never echoed.
  - **关闭 Card Studio 服务**: cleanly shuts down the local loopback server via `POST /api/shutdown` after confirmation (blocked while tasks are running; also available via `python -B -m cicd.card_studio.cli studio-stop`).
- **Version visibility**: current card-database version (`cards/metadata.json` & `assets/database/db.json` — shown as `卡牌数据版本 vX.Y` when synced or an amber warning `卡库 vX.Y ≠ 运行库 vZ.W` when out of sync) and app version (`Directory.Build.props`) are shown across Stages 1, 2, and 3.
- **Unified logging & clean console**: the launch console prints only a concise Chinese startup/shutdown banner and points to `temp/card_studio/logs/studio.log` (local-timezone timestamps); all operational logs and unexpected server exceptions go to `studio.log` and the bottom live log drawer (collapsed by default, `155px` expanded, drag-resizable top edge, chevron toggle; auto-expands only on real errors; exposes **`打开日志目录`** and **`清空视图`**).
- **Auto-save & reconnect**: discrete choices and committed text (`Enter` / blur) save immediately; crop drag and changelog typing debounce 400ms. Restarting the server preserves unsaved in-memory edits and flushes on reconnect.

## 3-Stage Workflow

### Stage 1: `拉取与公告` (Fetch & Announcements)

1. Enter the Genshin version (`7.2` or `v7.2` both map to batch `v7.2` / `game_version: 7.2`; non-numeric labels are kept verbatim).
2. Click **`拉取新版本 <ver>`** (or **`重新拉取`** for an existing unapplied batch) to fetch Yatta trilingual data/details, Card Square avatars/cards, OBC art/token candidates (with automatic Yatta/Fandom enrichment), and the latest Miyoushe update announcement.
3. Review the 4 semantic KPI cards (`新角色牌`, `新行动卡`, `衍生卡`, `旧卡变动`; click any card to jump to Stage 2), optional **`✦ AI 核对要点`** (hidden when no `review_hints.json` exists), and announcement excerpts.
4. Use **`更换公告`** to switch the Miyoushe post without re-fetching cards or overwriting edits, **`增量补图`** to rescan OBC for late-uploaded art/tokens, or **`清空草稿`** to delete an unapplied batch workspace.

### Stage 2: `核对与微调` (3-Pane WYSIWYG Review)

- **Top global review checklist** (pinned above the entire center pane, keeping left rail and right preview at full height; dashed arrow flow matching Stage 3): tracks applicable Stage 2 checks dynamically — `图片与字段` (auto-checked for image health & required fields; clicking text jumps to the first issue), optional `AI 核对建议` (only when `review_hints.json` exists), `分享码排序`, `衍生卡收录与排序`, `裁剪预览 (M/N)` (tracks visited/adjusted actions and included tokens), `圣遗物排序` (only when new artifacts exist), and `旧卡变动` (only when patches exist). Each item splits into a left confirmation checkbox (read-only on pure-auto items or when blocked/applied) and a right jump label. Before `applied`, Stage 3 disables **`一键执行全部流程`** and **`写入并重建 DB`** (with a hover tooltip listing unconfirmed Stage 2 items) while keeping **`预检 Dry-Run`** available.
- **Left rail**: optional **`✦ AI 核对建议`** (pure-human mode hides all AI UI), **`▦ 牌表总览`**, new characters, new actions (always sorted ascending by `share_id`; before apply, drag items in the left rail or click **`↑ 上移`** / **`↓ 下移`** in the detail bar to quickly swap/shift `share_id`s even without pasting share codes, staying bidirectionally synced with `▦ 牌表总览` with `Ctrl+Z` undo), candidate tokens, and special checks (`圣遗物顺序`, `旧卡属性变动`).
- **`▦ 牌表总览` (3-pane overview & share-code verification)**:
  - Center pane: 3 fixed circular character slots (unaffected by `只显示新卡`), single-line append share-code decoder (`解码` appends decks without replacing earlier codes; conflicting decks never overwrite existing `share_id`s), action row (`只显示新卡` / `重置排序` / `清空全部`), and imported deck list (`复制` verbatim code, `×` single delete).
  - Right pane: diagnostics banner (errors, conflicts, gaps with `+ 补 UnknownNNN`, unmatched slots) above a single-column action deck showing real old-card and new-card visuals.
  - Drag any new `.share-card` onto another fixed `#share_id` slot in the same group to atomically swap global IDs (automatically remaps matching Talent `character_share_id`s) and auto-save.
- **Card detail editing**:
  - Text fields commit on `Enter`/blur and revert on `Escape`.
  - `元素类型` and `卡牌类型` show bilingual labels while saving canonical English enums (7 character elements, 9 cost elements including `Same`/`Any`, 17 action types).
  - Cost combo supports free text (`2,1`, `-1`) and presets (`0–5`, `1,2`, `1,1`, `-1`); mixed elemental costs preview `ElementAttack.png` with summed cost.
  - Read-only effect/parent references appear at the bottom of character, action, and enriched OBC candidate views.
- **Token triage (`cards/metadata.json` -> `obc_triage`)**:
  - Newly fetched candidate tokens default to **`收录`** (`include`) so projected `#id`s appear immediately; switch rare non-hand cards to **`永久忽略`** or **`暂存变体`** as needed. Stage 3 hard-blocks writes if any candidate token remains `pending`.
  - **`收录`** (`include`): add to `cards/generated/tokens.csv` in the exact order shown in Stage 2 (renaming an OBC candidate to a canonical name such as `藏品` automatically silences its original `obc_content_id` in `ignored_non_hand`). Included tokens preview their projected `tokens.csv` `#id` live in the left rail and detail header (`预计 #N` before apply, `已入库 #N` after apply), and can be reordered before apply by dragging items in the left rail or clicking **`↑ 上移`** / **`↓ 下移`** in the detail bar (with `Ctrl+Z` undo and immediate auto-save).
  - **`永久忽略`** (`ignore_non_hand`): cards that never enter hand (direct-equip vehicles, selection-only upgrades, duplicate aliases).
  - **`暂存变体`** (`defer_variant`): playable hand variants currently indistinguishable under current card descriptors (e.g. color variants of `呼噜噜秘藏瓶`).
  - Already-triaged OBC entries are skipped before downloading images on future fetches.
- **`旧卡属性变动` (Existing-card diffs & manual patches)**:
  - Auto-detected Yatta cost/element changes default checked; translation diffs default unchecked. Click **`确认变动无误`** to turn the left-rail review indicator green.
  - Click **`+ 手动添加变动`** to search existing `行动卡` / `衍生卡` / `角色卡` and add `费用与元素类型` or single-field edits (old-card `zh-HANS` renames are blocked because image filenames and auxiliary CSVs key on Chinese names). Manual rows default checked and support row-end `✕` deletion.
- **`圣遗物顺序` (Artifact ordering)**:
  - New `Artifact` actions insert automatically above anchor `104` (`破冰踏雪的回音`) and sync live when editing action `type` or `zh-HANS`; drag rows or click `↑`/`↓` to fine-tune order, or click **`确认排序无误`** to turn the left-rail indicator green.
- **Right crop/preview pane**:
  - Drag the crop frame directly over the 420×720 source art, type exact `top`, click **`↺`** to restore shared rule defaults (`Artifact` 200, weapons/`Transfiguration` 180, `Companion` 120, `Location`/`Technique` 165, `Food` 70, `Resonance` name rules, fallback 250), or pick presets while checking the live `46px` CardList row.
  - Missing/corrupt images show clickable PNG dropzones; healthy images show an overlay **`换图`** menu.

### Stage 3: `写入与发布` (Build, Verify, Sync & Release)

- **Left pane (App version, local build, acceptance & Eagle)**:
  - **App version inputs** (top of `本地构建与验证`, above `一键执行全部流程`): edit `记牌器版本`, `Beta` (`0` or blank = stable), and `Patch` directly with live validation and target Tag/channel preview (no manual `保存版本` button). Triggering build, pipeline, or packaging automatically validates and writes `Directory.Build.props` (invalidating downstream checkpoints when changed); compiling also runs a quick remote-version probe and asks confirmation if `local <= remote latest`.
  - **`一键执行全部流程`**: fail-fast, resumable 5-step pipeline (`预检 Dry-Run` -> `写入并重建 DB` -> `编译 Release x64` -> `冒烟与快速回归` -> `生成测试码`), plus 2×2 single-step buttons showing live running/done/error states directly (completed buttons converge to soft emerald `.is-done` with SVG check) and a compact title-bar **`撤销写入`** button when a rollback snapshot is active. Before `applied`, **`一键执行全部流程`** and **`写入并重建 DB`** require all applicable Stage 2 top-checklist items confirmed (disabled with hover tooltip listing missing items; **`预检 Dry-Run`** stays available unless candidate tokens remain `pending`). Once `cards/` writes finish, Release compilation/packaging, local Eagle sync, and QQ Docs diff/sync can run concurrently.
  - **Local acceptance**: right-aligned primary execution layout — **`生成测试码`** / **`重新生成测试码`** (left, `tonal`; batches without new characters/actions generate a valid fallback random regression code and persist it across reloads) and permanently bright-blue **`启动 LumiTrackerApp`** (right, `primary`; prefers exact `LumiTrackerApp-{version}` directory and detaches from the Studio console), plus **`阶段 2 分享码`** when present.
  - **`Eagle 图库同步`**: live **`Eagle 在线` / `Eagle 未启动`** status pill (auto-refreshes quietly when Stage 3 is active or window regains focus), **`只读检查缺失`** (left, `tonal`; blue `.info` preview banner; auto-checks Eagle synced when 0 missing), and crimson **`同步缺失 PNG`** (right, `danger-solid`; idempotent incremental import into local Eagle; converges to soft-emerald `.is-done` once synced, with green `.ok` result banner and crimson hover warning; runs in parallel with packaging and QQ sync).
- **Right pane (Ordered top checklist, packaging/release & unified QQ Docs)**:
  - **Ordered top checklist** (pinned at top of right pane, dashed arrow connectors, earlier rows filled and last row left-aligned, green border/tint on done with no strikethrough): 8 items in release order — `1. 本地构建与回归 → 2. Release 打包 → 3. Eagle 图库同步 → 4. QQ 文档 & 六表校验 → 5. 核对并提交 Git → 6. GitHub & Gitee 发布 → 7. 百度网盘全量包 → 8. B 站更新动态`. Items 1–5 can be completed in any order; **both `发布预演 Dry-Run` and `正式上传发布` require all 5 preceding items checked**, and `正式上传发布` additionally requires passing Dry-Run + GitHub/Gitee credentials ready.
  - **`打包与发布`**: minimal 2-pill read-only header (`卡牌数据版本` and `APP版本`, folding `-PatchN` when `PatchNumber > 0`; credentials live solely in top-right `⚙` Settings), right-aligned packaging row — **`打包补丁包`** (left, `tonal`) / **`打包完整安装包`** (right, `primary`; completed `packaged_mode` button converges to soft-emerald `.is-done`; runs clean staging + real `MSBuild /t:Publish` + protocol invariants + live staged `--smoke-resources` & pruned Python/DB smoke probes + `.7z`/Inno `Setup.exe`), trilingual changelog editor + conditional **`PatchN.md`** editor when `PatchNumber > 0`, **`发布预演 Dry-Run`** (left, `tonal`; gated on checklist items 1–5; validates packages, changelog, and checks local `AppVersion > remote latest` using the app's exact `Version.cs` ordering; blue `.info` banner on pass; surfaces structured Chinese failure reasons via toast + collapsible error card without opening the raw log bar), and emerald-green **`正式上传发布`** (right, `publish-solid`; confirmation-gated by exact typed tag; converges to `.is-done` `已完成发布` with green `.ok` summary after live upload).
  - **`QQ 文档同步与 .xlsx 校验`**: clean header with 2 buttons — **`远程 Diff 预检`** (left, `tonal`; blue `.info` preview banner) and crimson **`同步到在线文档并校验`** (right, `danger-solid`; converges to soft-emerald `.is-done` when verified; green `.ok` result banner). Both stay clickable even before QQ Docs credentials are configured and pop a toast directing the user to `⚙` Settings. `Lang*.resx` is treated as the code SSOT for UI strings and merged directly into the `language` sheet diff; clicking **`同步到在线文档并校验`** automatically updates `cards/generated/language.csv`, pushes all 5 sheets, validates, exports `.xlsx`, and runs the 6/6 zero-diff check (a 0-diff remote check also auto-passes `QQ 文档 & 六表校验`). A collapsed `<details>` fallback drawer (`手动备选：TSV 粘贴与本地 .xlsx 校验`) holds **`校验本地 .xlsx`**, manual TSV copy/paste, and custom `.xlsx` upload.

## Rollback & Clearing Studio State

`git add` / `git commit` remain developer-managed; Stage 3 release (`publish.py --sync-git`) only performs clean-tree preflight, fast-forward `master` merge, lightweight tagging, and dual-remote push.

- **Before Apply (not yet written to `cards/`)**: click **`清空草稿`** in Stage 1, or manually delete `temp/card_studio/updates/<version>/` and refresh the browser (`F5`).
- **After Apply (already written to `cards/`)**: **do NOT delete `updates/<version>/` manually first** because `.rollback/` lives inside it. Click **`撤销本次写入`** in Stage 3 (restores overwritten `cards/` files byte-for-byte, removes created PNGs, rebuilds the previous runtime database, clears all 9 downstream checkpoints, and preserves Stage 2 edits in `batch.json`). Multi-batch rollbacks targeting the same `cards/` directory enforce LIFO order; an unconsumed `.rollback/` blocks re-applying until rolled back.
