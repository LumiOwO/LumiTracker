# Card Update Runbook (Agent Co-Pilot)

Run commands from the **repository root**. For human desktop UI usage, see [cicd/card_studio/README.md](../cicd/card_studio/README.md). For app versioning, packaging, and upload gates, see [release.md](release.md).

## 1. Role & Hard Boundaries

All deterministic steps (multi-source fetch, image checks, diffing, transactional apply, DB/template/enum build, Release build, smoke/fast verification, test-code encoding, workbook diffing) live in **`cicd/card_studio/`**. The Agent handles **only** semantic review and scripted CLI orchestration.

- **Default fast path + escape hatch**: For routine updates where CLI `--json` succeeds and `anomalies` is empty, rely directly on CLI outputs and `patch_context.py` JSON (do not read `agent/README.md`, `cicd/card_studio/README.md`, `cicd/card_studio/` source code, raw `batch.json`, `new_cards_api_data.json`, or inspect/hash PNGs). **Escape hatch**: if a command fails, `--help` or JSON output contradicts this runbook, or an anomaly / ambiguous card requires deeper evidence, inspect `--help`, raw files, or source as needed.
- **Read-only on `batch.json`**: never edit `temp/card_studio/updates/<ver>/batch.json` directly; write suggestions solely via `agent/scripts/patch_context.py <ver> --write-hints -` into `review_hints.json`.
- **Never hand-edit `cards/generated/*.csv`** and **never guess missing `share_id`s**.
- **Never invoke external/irreversible writes without explicit per-run user authorization**: no `eagle-sync --execute`, no `qq-sync --execute`, no `publish.py --execute`, no `git commit` / `git push` (in either repo or nested `cards/`). Never inspect, print, or store raw user credentials/tokens/private doc URLs.
- **Never launch `cli studio` from the Agent shell**: Agent tool shells run on an isolated Windows desktop where child GUI windows (such as Stage 3 `LumiTrackerApp.exe`) are invisible on the user's desktop. Always let the user launch `cicd\card_studio.bat` on their desktop (provide a clickable `file:///` link to `cicd/card_studio.bat` at Checkpoint #1).
- **Keep runtime state separated**: Card Studio uses `temp/card_studio/`; Agent scratch stays under `agent/temp/`. Never write to `_shared` without explicit `--allow-shared-write`.

## 2. Execution Loop (Two Mandatory Human Checkpoints)

### Phase 1 — Autonomous Fetch & Semantic Review

1. Fetch all sources into `temp/card_studio/updates/<ver>/batch.json` (numeric versions like `7.2` automatically normalize to `v7.2` across CLI, `patch_context.py`, and Web UI):
   ```powershell
   python -B -m cicd.card_studio.cli fetch <ver> --json
   ```
   Omit `--announcement` unless the user gave a specific Miyoushe URL or `post_id`.
2. Read the compact context JSON:
   ```powershell
   python -B agent/scripts/patch_context.py <ver>
   ```
   The script supplies `announcement` (`七圣召唤` excerpts), `new_characters`, `new_actions`, enriched `token_candidates` (including `element`, `element_verified`, `obc_tags`, `description`, `parent_context`), `old_card_diffs`, `sources_status`, and pre-computed `anomalies`.
3. Perform **only the 4 semantic checks**:
   - **Announcement vs diffs**: cross-check Miyoushe `七圣召唤` balance notes against `new_characters`/`new_actions` and `old_card_diffs`; recommend `accepted: true` for real balance changes and `accepted: false` for historical translation diffs unless the user asks to adopt them.
   - **Hand-entering token triage**: newly fetched candidates default to `decision: "include"` with `decision_auto: true` (and any `pending` candidate is hard-blocked at `apply`). Verify **every** candidate (especially `decision_auto: true` or `pending`) against official parent skill, reaction, or global mechanic text (`description`, `parent_context`, announcement) — never skip triage just because `decision` is `"include"` and never guess from titles alone:
     - `include`: enters hand and is playable. Flag nonzero-cost OBC cards still on unverified `Same` element so the human sets the real elemental color. Consolidate identical-art playable sub-cards (e.g. `藏品`, `美露莘的声援`) under one canonical `tokens.csv` name.
     - `ignore_non_hand`: never enters hand (`GCG_TAG_VEHICLE` direct-equip skills like `咬咬鲨鱼`/`咔库库`, selection-only upgrades like `浮彩・xxx`, or duplicate aliases already in `actions.csv`).
     - `defer_variant`: real hand-entering variant currently indistinguishable under the current card descriptor (e.g. elemental color variants of `呼噜噜秘藏瓶`).
   - **Character `_short` review**: inspect long/compound character names flagged in `anomalies` and note concise short-name suggestions if needed.
   - **Real anomalies only**: surface degraded sources, missing art, unbound Talents, or unverified element colors from `anomalies`; never pad alerts with routine workflow boilerplate.
4. Write `review_hints.json` atomically via stdin:
   ```powershell
   python -B agent/scripts/patch_context.py <ver> --write-hints -
   ```

### Human Checkpoint #1 — Pause Before `apply`

Report a concise summary (new characters/actions, recommended token decisions, old-card diffs, real anomalies, announcement URL) together with a clickable `file:///` link to `cicd/card_studio.bat` (never launch `cli studio` from the Agent shell), and **STOP**. Wait for the human to either:
- Review and confirm share codes, token triage, and `snapshot_top` crops in Card Studio (`cicd\card_studio.bat`), OR
- Paste in-game share code(s) in chat: run `python -B -m cicd.card_studio.cli decode <ver> <codes...> --json` (read-only analysis; pass `--apply-to-batch` only when explicitly instructed) and wait for approval.

### Phase 2 — Post-Approval Local Closure

After human approval, run the single fail-fast, resumable local pipeline command:

```powershell
python -B -m cicd.card_studio.cli run-local <ver> --build --json
```

Omit `--build` if Release x64 MSBuild + App/OB `--smoke-resources` is not requested (without `--build` it runs `dry-run` -> `apply` -> `build-db --images` -> Stage 1A `fast` -> `encode-test`). In `--json` mode, subprocess logs are written to `run_local.log` (or `--log-file <path>`) with clean empty `stderr`, so do not pipe `2>&1` or inspect build scripts unless it fails. Report the returned JSON summary: generated test deck share code(s), `qq_doc_sync.md` path, and build / Stage 1A `fast` results.

### Human Checkpoint #2 — External Sync & Release Boundaries

- Read-only QQ Docs diff preview is allowed when local credentials are configured (`python -B -m cicd.card_studio.cli qq-sync --json`); wait for explicit authorization before running `qq-sync --execute --json` (which writes the 5 CSVs, validates in cloud, exports `.xlsx`, verifies 6/6 zero diff, and atomically overwrites the local clean `.xlsx` copy). Alternatively, wait for the human to supply a manually downloaded `.xlsx` and run:
  ```powershell
  python -B -m cicd.card_studio.cli verify-workbook "<path-to-cards.xlsx>" --save-verified --json
  ```
  Require 6/6 byte-for-byte zero diff.
- Read-only Eagle status check is allowed (`python -B -m cicd.card_studio.cli eagle-sync --json`). Stop before `--execute`, `publish.py --execute`, or Git commits unless explicitly authorized.

## 3. `review_hints.json` v2 Schema (Validated Atomically)

```json
{
  "summary_items": [{"level": "ok", "text": "公告与新卡效果已交叉核对"}],
  "token_decisions": [{"name": "烈风终坠", "decision": "include", "reason": "重光临晨生成入手牌", "group": "新卡衍生"}],
  "patch_decisions": [{"id": "action:123:cost", "accepted": true, "reason": "公告费用调整"}],
  "alerts": [{"id": "alert-1", "text": "需人工核实的新增异常"}]
}
```

Hard validator limits (`patch_context.py --write-hints` exits 1 without overwriting on any error):
- `summary_items`: 1–4 items, `level` in `ok|info|warn`, `text` non-empty <=45 chars (never repeat raw KPI counts). Legacy `summary` is derived automatically.
- `token_decisions`: `name` must exactly match a `token_candidates` entry in `batch.json`, `decision` in `include|ignore_non_hand|defer_variant`, `reason` <=120 chars, optional `group` <=60 chars.
- `patch_decisions`: `id` must exactly match a `patches` entry in `batch.json`, boolean `accepted`, `reason` <=120 chars.
- `alerts`: at most 5 items (`id` + `text` <=100 chars), actionable risks only.

## 4. Triage Persistence, Rollback & CLI Reference

- **OBC triage persistence**: stored in `cards/metadata.json` under `obc_triage` (`ignored_non_hand` / `deferred_variants`; optional `reason` is reference-only and has no runtime effect). Renaming an included OBC candidate automatically silences its original `obc_content_id`. When upgrading recognition features in `watcher/cv/recognition.py`, re-check `obc_triage.deferred_variants` to promote newly distinguishable cards.
- **Pure-file rollback**: `python -B -m cicd.card_studio.cli rollback <ver> --json` restores `cards/` from `.rollback/` without Git (enforces LIFO across sibling batches targeting the same `cards/`; an unconsumed `.rollback/` blocks re-applying until rolled back). Rebuild DB afterward via `build-db --images`.

| Subcommand (`python -B -m cicd.card_studio.cli ...`) | Purpose |
| --- | --- |
| `fetch <ver> [--announcement <url\|id>] --json` | Multi-source fetch + enrichment into `batch.json` |
| `rescan-obc <ver> --json` | Incremental OBC rescan for late-uploaded tokens/art |
| `decode <ver> <codes...> [--apply-to-batch] --json` | Decode share code(s), detect gaps & order conflicts |
| `dry-run <ver> --json` / `apply <ver> --json` | Pre-flight validate or transactionally write `cards/` |
| `run-local <ver> [--build] [--no-fast-verify] [--log-file <p>] --json` | One-shot resumable `dry-run`..`fast` + `encode-test` |
| `build-db [--images] [--font-path PATH] --json` | Rebuild `db.json`, `templates.npz`, enums, and optional runtime images. Offline font/SVG control templates (`DESCRIPTOR_VERSION = 3`) use `--font-path`, then `LUMITRACKER_FONT_PATH`, `cards/controls/font.local.json`, or a gitignored `cards/fonts/*.ttf` or `.otf` file. |
| `encode-test <ver> [--key <0..255>] --json` | Generate test deck share code(s) for all new cards |
| `rollback <ver> --json` | Pure-file restore of last `apply` snapshot |
| `verify-workbook <xlsx> [--save-verified] --json` | Isolated 6-table byte-for-byte QQ Docs verification (optional clean local overwrite) |
| `qq-sync [--execute] [--no-update-local-xlsx] --json` | Read-only 5-sheet QQ Docs MCP diff (or authorized sync + cloud check + 6/6 verify) |
| `eagle-sync [--execute] --json` | Preview (or authorized import) missing PNGs to Eagle |
| `studio-stop --json` | Gracefully shut down the running Card Studio instance for this worktree |

All batch commands accept `--cards-dir` and `--updates-dir` for isolated fixtures/sandboxes.
