# LumiTracker Card Studio Guide (Human Operator)

LumiTracker Card Studio is a local, pure-human desktop web app (`127.0.0.1`) for updating Genshin Impact TCG (`七圣召唤`) card data without AI or manual CSV editing. It shares the deterministic engine in `cicd/card_studio/` with the CLI.

> For Agent Co-Pilot automation rules and CLI flags, see [agent/card-update.md](../../agent/card-update.md). For app versioning, packaging, and upload boundaries, see [agent/release.md](../../agent/release.md).

## Launch & Runtime Workspace

Double-click **`cicd\card_studio.bat`** from Explorer (or run `python -B -m cicd.card_studio.cli studio` from the repository root).

- **Prerequisites**: private `cards/` dataset checkout; tooling `python` on PATH with `Pillow` and `tqdm` (plus `pandas`, `openpyxl`, `xlwings` for `.xlsx` verification); bundled `python\python.exe` for database/ANN builds.
- **Single-instance port reuse**: each worktree uses a stable loopback port in `17620..17699` and reuses an already-running instance. Pass `--port 0` for an isolated ephemeral server.
- **Runtime state** (`temp/card_studio/`, gitignored via `/temp`):
  - `updates/<version>/`: `batch.json`, cached `images/`, optional `review_hints.json`, `.rollback/` snapshots, and QQ Docs paste files.
  - `logs/studio.log`: line-flushed session log rotated on launch (retains latest 200 archives).
  - `instance.json`: active server discovery for this worktree.

## Global Controls

- **Topbar**: batch version selector (left of the 3-stage navigation), stage completion badges, quiet auto-save indicator (`Ctrl+S` forces immediate flush), 30-step draft undo (`↶` / `Ctrl+Z`, preserving native undo inside text inputs), and collapsed **`⚙`** font-size popover (`12–20px`, default `16px`, persisted in browser storage).
- **Bottom live log drawer**: collapsed by default (`155px` expanded, drag-resizable top edge). Auto-expands only on real errors (red = error, amber = warning, green = pass); exposes **`打开日志目录`** and **`清空视图`**.
- **Auto-save & reconnect**: discrete choices and committed text (`Enter` / blur) save immediately; crop drag and changelog typing debounce 400ms. Restarting the server preserves unsaved in-memory edits and flushes on reconnect.

## 3-Stage Workflow

### Stage 1: `拉取与公告` (Fetch & Announcements)

1. Enter the Genshin version (`7.2` or `v7.2` both map to batch `v7.2` / `game_version: 7.2`; non-numeric labels are kept verbatim).
2. Click **`拉取新版本 <ver>`** (or **`重新拉取`** for an existing unapplied batch) to fetch Yatta trilingual data/details, Card Square avatars/cards, OBC art/token candidates (with automatic Yatta/Fandom enrichment), and the latest Miyoushe update announcement.
3. Review the 4 semantic KPI cards (`新角色牌`, `新行动卡`, `衍生卡`, `旧卡变动`; click any card to jump to Stage 2), optional **`✦ AI 核对要点`** (hidden when no `review_hints.json` exists), and announcement excerpts.
4. Use **`更换公告`** to switch the Miyoushe post without re-fetching cards or overwriting edits, **`增量补图`** to rescan OBC for late-uploaded art/tokens, or **`清空草稿`** to delete an unapplied batch workspace.

### Stage 2: `核对与微调` (3-Pane WYSIWYG Review)

- **Left rail**: optional **`✦ AI 核对建议`** (pure-human mode hides all AI UI), **`▦ 牌表总览`**, new characters, new actions, candidate tokens, and special checks (`圣遗物顺序`, `旧卡属性变动`).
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
  - **`收录`** (`include`): add to `cards/generated/tokens.csv` (renaming an OBC candidate to a canonical name such as `藏品` automatically silences its original `obc_content_id` in `ignored_non_hand`).
  - **`永久忽略`** (`ignore_non_hand`): cards that never enter hand (direct-equip vehicles, selection-only upgrades, duplicate aliases).
  - **`暂存变体`** (`defer_variant`): playable hand variants currently indistinguishable under grayscale ORB (e.g. color variants of `呼噜噜秘藏瓶`).
  - Already-triaged OBC entries are skipped before downloading images on future fetches.
- **`旧卡属性变动` (Existing-card diffs & manual patches)**:
  - Auto-detected Yatta cost/element changes default checked; translation diffs default unchecked.
  - Click **`+ 手动添加变动`** to search existing `行动卡` / `衍生卡` / `角色卡` and add `费用与元素类型` or single-field edits (old-card `zh-HANS` renames are blocked because image filenames and auxiliary CSVs key on Chinese names). Manual rows default checked and support row-end `✕` deletion.
- **`圣遗物顺序` (Artifact ordering)**:
  - New `Artifact` actions insert automatically above anchor `104` (`破冰踏雪的回音`) and sync live when editing action `type` or `zh-HANS`; drag rows to fine-tune order.
- **Right crop/preview pane**:
  - Drag the crop frame directly over the 420×720 source art, type exact `top`, click **`↺`** to restore shared rule defaults (`Artifact` 200, weapons/`Transfiguration` 180, `Companion` 120, `Location`/`Technique` 165, `Food` 70, `Resonance` name rules, fallback 250), or pick presets while checking the live `46px` CardList row.
  - Missing/corrupt images show clickable PNG dropzones; healthy images show an overlay **`换图`** menu.

### Stage 3: `写入与发布` (Build, Verify, Sync & Release)

- **Left pane (Local build, acceptance & Eagle)**:
  - **`一键执行全部流程`**: fail-fast, resumable 5-step pipeline (`1. 预检 Dry-Run` -> `2. 写入并重建 DB` -> `3. 编译 Release x64` -> `4. 冒烟与快速回归` -> `5. 生成测试码`), plus 2×2 single-step buttons and **`撤销本次写入`**.
  - **Local acceptance**: Release readiness pill, **`启动 LumiTrackerApp`**, **`阶段 2 分享码`** (first Stage 2 code, never overwritten), and **`随机测试码`** (`生成测试码`).
  - **`Eagle 图库同步`**: **`检查状态`** (read-only) and **`同步缺失 PNG`** (idempotent incremental import into local Eagle).
- **Right pane (Packaging, release preview & QQ Docs)**:
  - **`打包与发布预演`**: **`打包 Patch`** (`skip_full`) / **`打包 Full`**, trilingual changelog editor (`----------` x2 separator validator), and read-only **`发布预演 Dry-Run`** (`cicd/scripts/publish.py --dry-run`). Live upload (`--execute`) and Git commits stay manual.
  - **`QQ 文档同步`**: row-count TSV copy buttons (`characters` / `actions` / `tokens`), `.xlsx` 6-table byte-for-byte zero-diff verifier (prefilled with `cards/【七圣】多语言文本&卡牌数据.xlsx`), and combined in-place edit + artifact insertion hints.
  - When syncing the `language` sheet after adding localization keys (such as `GameVersion`: `Genshin Version` / `对应原神版本` / `対応原神バージョン`), include the new row so `cards/generate.py` stays aligned.

## Rollback & Clearing Studio State

Card Studio never invokes Git; repository history remains developer-managed.

- **Before Apply (not yet written to `cards/`)**: click **`清空草稿`** in Stage 1, or manually delete `temp/card_studio/updates/<version>/` and refresh the browser (`F5`).
- **After Apply (already written to `cards/`)**: **do NOT delete `updates/<version>/` manually first** because `.rollback/` lives inside it. Click **`撤销本次写入`** in Stage 3 (restores overwritten `cards/` files byte-for-byte, removes created PNGs, rebuilds the previous runtime database, clears all 9 downstream checkpoints, and preserves Stage 2 edits in `batch.json`). Multi-batch rollbacks targeting the same `cards/` directory enforce LIFO order; an unconsumed `.rollback/` blocks re-applying until rolled back.
