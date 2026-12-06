"""Transactional card dataset updater (batch.json or legacy CSV) + QQ Docs paste export."""

import csv
import io
import json
import os
import shutil
import stat
import time
from pathlib import Path
from typing import NamedTuple, Optional
from PIL import Image

from .batch import load_batch, read_cards_metadata, read_csv_rows, read_obc_triage, save_json_atomic, utc_now_iso
from .rules import (
    ACTION_HEADERS,
    ALLOWED_ACTION_TYPES,
    ALLOWED_COST_ELEMENTS,
    ALLOWED_ELEMENTS,
    ARTIFACT_ANCHOR_ID,
    ARTIFACT_HEADERS,
    CHAR_HEADERS,
    SHARE_HEADERS,
    TOKEN_HEADERS,
    apply_name_short_defaults,
    check_enum_collisions,
    check_write,
    extract_game_version_label,
    is_unknown_placeholder,
    normalize_name,
    recommend_snapshot_top,
)


ROLLBACK_DIR_NAME = ".rollback"
ROLLBACK_MANIFEST_NAME = "manifest.json"


class PartialRecoveryError(RuntimeError):
    """Raised when apply fails AND in-memory rollback fails on one or more files."""

    def __init__(self, original_error, restore_errors):
        self.original_error = original_error
        self.restore_errors = list(restore_errors)
        details = "; ".join(self.restore_errors)
        super().__init__(
            f"Apply failed ({original_error}) and in-memory recovery failed for {len(self.restore_errors)} path(s); "
            f"keeping {ROLLBACK_DIR_NAME}/ snapshot for manual retry: {details}"
        )


def save_rollback_snapshot(update_dir, plan, allow_shared_write=False):
    snapshot_dir = check_write(Path(update_dir) / ROLLBACK_DIR_NAME, allow_shared_write)
    if snapshot_dir.exists():
        raise RuntimeError(
            f"Unconsumed {ROLLBACK_DIR_NAME}/ snapshot already exists in {update_dir}; "
            "rollback before applying again."
        )
    files_dir = snapshot_dir / "files"
    files_dir.mkdir(parents=True)
    overwritten = []
    created = []
    for idx, write in enumerate(plan.writes):
        destination = str(write.destination.resolve())
        if write.destination.exists():
            meta = write.destination.stat()
            backup = f"files/{idx:04d}_{write.destination.name}"
            (snapshot_dir / backup).write_bytes(write.destination.read_bytes())
            overwritten.append({
                "destination": destination, "backup": backup,
                "mode": meta.st_mode, "mtime_ns": meta.st_mtime_ns,
            })
        else:
            created.append(destination)
    save_json_atomic(snapshot_dir / ROLLBACK_MANIFEST_NAME, {
        "schema_version": 1, "created_at": utc_now_iso(), "created_ns": time.time_ns(),
        "cards_dir": str(plan.cards_dir.resolve()),
        "overwritten": overwritten, "created": created,
    })


def find_newer_rollback_sibling(update_dir, cards_dir, updates_root=None):
    """Return the newest sibling batch name holding a newer rollback snapshot for the same cards_dir."""
    target_dir = Path(update_dir).resolve()
    target_manifest = target_dir / ROLLBACK_DIR_NAME / ROLLBACK_MANIFEST_NAME
    if not target_manifest.is_file():
        return None
    target_data = json.loads(target_manifest.read_text(encoding="utf-8"))
    target_cards = Path(cards_dir).resolve()
    target_key = (
        str(target_data.get("created_at") or ""),
        int(target_data.get("created_ns") or target_manifest.stat().st_mtime_ns),
    )
    root = Path(updates_root).resolve() if updates_root is not None else target_dir.parent
    if not root.is_dir():
        return None
    newest = None
    for child in root.iterdir():
        if not child.is_dir() or child.resolve() == target_dir:
            continue
        sib_manifest = child / ROLLBACK_DIR_NAME / ROLLBACK_MANIFEST_NAME
        if not sib_manifest.is_file():
            continue
        try:
            sib_data = json.loads(sib_manifest.read_text(encoding="utf-8"))
            sib_cards = Path(sib_data["cards_dir"]).resolve()
        except (OSError, ValueError, KeyError):
            continue
        if sib_cards != target_cards:
            continue
        sib_key = (
            str(sib_data.get("created_at") or ""),
            int(sib_data.get("created_ns") or sib_manifest.stat().st_mtime_ns),
        )
        if sib_key > target_key and (newest is None or sib_key > newest[0]):
            newest = (sib_key, child.name)
    return newest[1] if newest is not None else None


def has_rollback_snapshot(update_dir) -> dict:
    manifest_path = Path(update_dir) / ROLLBACK_DIR_NAME / ROLLBACK_MANIFEST_NAME
    if not manifest_path.is_file():
        return {"available": False}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    return {
        "available": True, "created_at": manifest["created_at"],
        "cards_dir": manifest["cards_dir"],
        "overwritten_count": len(manifest["overwritten"]),
        "created_count": len(manifest["created"]),
    }


def rollback_last_apply(update_dir, expected_cards_dir=None, allow_shared_write=False, updates_root=None) -> dict:
    update_dir = check_write(update_dir, allow_shared_write)
    snapshot_dir = check_write(update_dir / ROLLBACK_DIR_NAME, allow_shared_write)
    manifest = json.loads((snapshot_dir / ROLLBACK_MANIFEST_NAME).read_text(encoding="utf-8"))
    cards_dir = Path(manifest["cards_dir"]).resolve()
    if expected_cards_dir is not None and Path(expected_cards_dir).resolve() != cards_dir:
        raise ValueError("Rollback snapshot belongs to a different cards directory.")
    newer_sibling = find_newer_rollback_sibling(update_dir, cards_dir, updates_root=updates_root)
    if newer_sibling:
        raise ValueError(
            f"Cannot rollback older batch before newer applied batch '{newer_sibling}'; "
            f"rollback '{newer_sibling}' first."
        )
    check_write(cards_dir, allow_shared_write)
    overwritten = manifest["overwritten"]
    created = [check_write(path, allow_shared_write) for path in manifest["created"]]
    restores = []
    for item in overwritten:
        destination = check_write(item["destination"], allow_shared_write)
        backup = snapshot_dir / item["backup"]
        if not backup.is_file():
            raise FileNotFoundError(f"Rollback backup not found: {backup}")
        restores.append((destination, backup, item))
    batch_path = check_write(update_dir / "batch.json", allow_shared_write)
    batch = json.loads(batch_path.read_text(encoding="utf-8")) if batch_path.is_file() else None

    for destination, backup, item in restores:
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            destination.chmod(stat.S_IWRITE | stat.S_IREAD)
        destination.write_bytes(backup.read_bytes())
        try:
            destination.chmod(stat.S_IMODE(item["mode"]))
            os.utime(destination, ns=(destination.stat().st_atime_ns, item["mtime_ns"]))
        except OSError:
            pass
    deleted = 0
    empty_candidates = set()
    for destination in created:
        if destination.exists():
            destination.unlink()
            deleted += 1
            for parent in destination.parents:
                if parent == cards_dir or cards_dir not in parent.parents:
                    break
                empty_candidates.add(parent)
    for parent in sorted(empty_candidates, key=lambda path: len(path.parts), reverse=True):
        if parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
    if batch is not None:
        state = batch.setdefault("workflow_state", {})
        for key in (
            "dry_run_ok",
            "applied",
            "db_built",
            "built",
            "fast_verified",
            "workbook_verified",
            "eagle_synced",
            "packaged",
            "release_dry_run_ok",
        ):
            state[key] = False
        save_json_atomic(batch_path, batch)
    for qq_name in ("qq_doc_paste.json", "qq_doc_sync.md"):
        qq_file = check_write(update_dir / qq_name, allow_shared_write)
        qq_file.unlink(missing_ok=True)
    shutil.rmtree(snapshot_dir)
    return {"ok": True, "cards_dir": str(cards_dir), "restored": len(overwritten), "deleted": deleted}


def reset_batch_draft(update_dir, allow_shared_write=False) -> dict:
    update_dir = check_write(update_dir, allow_shared_write)
    batch = load_batch(update_dir)
    if (batch is not None and batch["workflow_state"].get("applied") is True) or (update_dir / ROLLBACK_DIR_NAME).exists():
        raise ValueError("Cannot reset draft after apply; rollback the apply first.")
    if update_dir.is_dir() and ((update_dir / "batch.json").is_file() or (update_dir / "images").is_dir()):
        shutil.rmtree(update_dir)
    return {"ok": True, "removed": str(update_dir)}


class PlannedWrite(NamedTuple):
    destination: Path
    source: Optional[Path] = None
    content: Optional[bytes] = None


class UpdatePlan(NamedTuple):
    cards_dir: Path
    writes: tuple
    has_artifact: bool
    summary: dict
    qq_paste: dict


def csv_bytes(rows, headers, include_header=True):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=headers, extrasaction="ignore")
    if include_header:
        writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def plan_csv_append(path, rows, headers):
    path = Path(path)
    existing = path.read_bytes() if path.exists() else b""
    return PlannedWrite(path, content=existing + csv_bytes(rows, headers, not path.exists()))


def _next_id(rows):
    if not rows:
        return 0
    return int(rows[-1]["id"]) + 1


def _validate_csv_rows(path, required_fields, is_token=False):
    if not path.is_file():
        if is_token:
            return []
        raise FileNotFoundError(f"Required file not found: {path}")
    with path.open("r", encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        missing = set(required_fields) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Missing CSV headers in {path}: {', '.join(sorted(missing))}")
        rows = list(reader)
    if is_token and not rows:
        return []
    for idx, row in enumerate(rows):
        if None in row:
            raise ValueError(f"Unexpected extra CSV cells in {path} at row {idx + 2}")
        for field in required_fields:
            if not row.get(field) or not str(row.get(field)).strip():
                raise ValueError(f"Validation Error in {path} at row {idx + 2}: '{field}' is missing or blank.")
    return rows


def _validate_row_fields(rows, required_fields, label):
    for idx, row in enumerate(rows):
        for field in required_fields:
            if not str(row.get(field) or "").strip():
                raise ValueError(f"Validation Error in {label} row #{idx + 1} ('{row.get('zh-HANS', '')}'): '{field}' is blank.")


def _validate_snapshot_top(raw_val, label):
    text = "" if raw_val is None else str(raw_val).strip()
    if not text:
        raise ValueError(f"Validation Error in {label}: 'snapshot_top' is blank.")
    try:
        top = int(text)
    except ValueError as exc:
        raise ValueError(f"Validation Error in {label}: invalid snapshot_top {raw_val!r}.") from exc
    if top < 0 or top > 570:
        raise ValueError(f"Validation Error in {label}: snapshot_top {top} out of range 0..570.")
    return str(top)


def _validate_cost_and_element(cost_raw, elem_raw, label, require_cost=False, require_element=False):
    elem = str(elem_raw or "").strip()
    cost = "" if cost_raw is None else str(cost_raw).strip()
    if require_element and not elem:
        raise ValueError(f"Validation Error in {label}: 'element' is blank.")
    if elem and elem not in ALLOWED_COST_ELEMENTS:
        raise ValueError(f"Validation Error in {label}: unsupported cost element {elem!r}.")
    if not cost:
        if require_cost:
            raise ValueError(f"Validation Error in {label}: 'cost' is blank.")
        return
    if "," in cost:
        parts = [p.strip() for p in cost.split(",")]
        if len(parts) < 2 or any(not p for p in parts):
            raise ValueError(f"Validation Error in {label}: invalid mixed cost {cost!r}.")
        for part in parts:
            try:
                val = int(part)
            except ValueError as exc:
                raise ValueError(f"Validation Error in {label}: invalid mixed cost {cost!r}.") from exc
            if val < 0:
                raise ValueError(f"Validation Error in {label}: negative part in mixed cost {cost!r}.")
        if elem and elem not in ALLOWED_ELEMENTS:
            raise ValueError(
                f"Validation Error in {label}: mixed cost {cost!r} requires a specific element, not {elem!r}."
            )
    else:
        try:
            val = int(cost)
        except ValueError as exc:
            raise ValueError(f"Validation Error in {label}: invalid cost {cost!r}.") from exc
        if val < -1:
            raise ValueError(f"Validation Error in {label}: cost {val} cannot be less than -1.")


def _validate_png_file(image_path, item_label):
    if not image_path.is_file():
        return f"Missing image for {item_label}: {image_path}"
    try:
        with Image.open(image_path) as img:
            if img.format != "PNG":
                raise ValueError(f"expected PNG format, got {img.format}")
            img.verify()
        with Image.open(image_path) as img:
            img.load()
    except (OSError, ValueError, SyntaxError) as exc:
        return f"Invalid image for {item_label} ({image_path}): {exc}"
    return None


def _load_batch_inputs(update_dir):
    batch = load_batch(update_dir)
    if batch is not None:
        chars = [dict(r) for r in (batch.get("characters") or [])]
        actions = [dict(r) for r in (batch.get("actions") or [])]
        tokens = [dict(r) for r in (batch.get("tokens") or [])]
        seen_tok = {normalize_name(r.get("zh-HANS", "")) for r in tokens}
        for cand in batch.get("token_candidates") or []:
            if cand.get("decision") == "include":
                key = normalize_name(cand.get("zh-HANS", ""))
                if key and key not in seen_tok:
                    seen_tok.add(key)
                    tokens.append(dict(cand))
        return {
            "mode": "batch_json",
            "batch": batch,
            "characters": chars,
            "actions": actions,
            "tokens": tokens,
            "patches": [p for p in (batch.get("patches") or []) if p.get("accepted")],
            "token_candidates": batch.get("token_candidates") or [],
            "artifacts_plan": batch.get("artifacts_plan") or {},
            "game_version": batch.get("game_version") or extract_game_version_label(batch.get("version", "")),
        }

    # Legacy CSV-only fallback (preserves full compatibility with CSV fixtures).
    chars = _validate_csv_rows(update_dir / "characters.csv", ["share_id", "zh-HANS", "icon_name", "avatar_name"])
    actions = _validate_csv_rows(update_dir / "actions.csv", ["share_id", "zh-HANS", "type", "icon_name"])
    tokens = _validate_csv_rows(update_dir / "tokens.csv", ["zh-HANS", "type", "icon_name"], is_token=True)
    return {
        "mode": "legacy_csv",
        "batch": None,
        "characters": chars,
        "actions": actions,
        "tokens": tokens,
        "patches": [],
        "token_candidates": [],
        "artifacts_plan": {},
        "game_version": "",
    }


def compute_artifact_insertions(entries, new_ids):
    """Compute human-friendly neighbor bounds for each newly inserted artifact row."""
    insertions = []
    new_set = {int(i) for i in new_ids}
    for idx, entry in enumerate(entries):
        aid = int(entry["internal_id"])
        if aid not in new_set:
            continue
        prev_item = entries[idx - 1] if idx > 0 else None
        next_item = next(
            (entries[j] for j in range(idx + 1, len(entries)) if int(entries[j]["internal_id"]) not in new_set),
            entries[idx + 1] if idx + 1 < len(entries) else None,
        )
        insertions.append({
            "id": aid,
            "zh-HANS": entry.get("zh-HANS", ""),
            "prev": {"id": int(prev_item["internal_id"]), "zh-HANS": prev_item.get("zh-HANS", "")} if prev_item else None,
            "next": {"id": int(next_item["internal_id"]), "zh-HANS": next_item.get("zh-HANS", "")} if next_item else None,
        })
    return insertions


def _build_qq_paste_data(
    new_chars,
    updated_existing_chars,
    new_actions,
    updated_existing_actions,
    new_tokens,
    final_artifacts,
    has_artifact_change,
    artifacts_insertions=None,
    updated_existing_tokens=None,
):
    def _tsv(rows, headers):
        return "\n".join("\t".join(str(row.get(col, "")) for col in headers) for row in rows)

    return {
        "characters_append_tsv": _tsv(new_chars, CHAR_HEADERS),
        "characters_modified": updated_existing_chars,
        "actions_append_tsv": _tsv(new_actions, ACTION_HEADERS),
        "actions_modified": updated_existing_actions,
        "tokens_append_tsv": _tsv(new_tokens, TOKEN_HEADERS),
        "tokens_modified": list(updated_existing_tokens or []),
        "artifacts_full_tsv": _tsv(final_artifacts, ARTIFACT_HEADERS) if has_artifact_change else "",
        "artifacts_insertions": list(artifacts_insertions or []),
    }


def _render_qq_sync_markdown(qq_paste, game_version):
    lines = [f"# QQ Docs Sync Guide ({game_version or 'update'})", ""]
    if qq_paste["characters_append_tsv"]:
        lines += ["## 1. Append to `characters` sheet (Tab-separated, Ctrl+C/V)", "```tsv", qq_paste["characters_append_tsv"], "```", ""]
    if qq_paste["characters_modified"]:
        lines.append("## 2. Existing `characters` rows modified (update in place)")
        for item in qq_paste["characters_modified"]:
            lines.append(f"- Row id={item['id']} ({item['zh-HANS']}): {item['changes']}")
        lines.append("")
    if qq_paste["actions_append_tsv"]:
        lines += ["## 3. Append to `actions` sheet (Tab-separated, Ctrl+C/V)", "```tsv", qq_paste["actions_append_tsv"], "```", ""]
    if qq_paste["actions_modified"]:
        lines.append("## 4. Existing `actions` rows modified (update in place)")
        for item in qq_paste["actions_modified"]:
            lines.append(f"- Row id={item['id']} ({item['zh-HANS']}): {item['changes']}")
        lines.append("")
    if qq_paste["tokens_append_tsv"]:
        lines += ["## 5. Append to `tokens` sheet (Tab-separated, Ctrl+C/V)", "```tsv", qq_paste["tokens_append_tsv"], "```", ""]
    if qq_paste.get("tokens_modified"):
        lines.append("## 5b. Existing `tokens` rows modified (update in place)")
        for item in qq_paste["tokens_modified"]:
            lines.append(f"- Row id={item['id']} ({item['zh-HANS']}): {item['changes']}")
        lines.append("")
    if qq_paste.get("artifacts_insertions"):
        lines.append("## 6. Insert new row(s) into `artifacts` sheet")
        for ins in qq_paste["artifacts_insertions"]:
            p = ins.get("prev")
            n = ins.get("next")
            if p and n:
                pos = f"between {p['id']} ({p['zh-HANS']}) and {n['id']} ({n['zh-HANS']})"
            elif n:
                pos = f"before {n['id']} ({n['zh-HANS']})"
            elif p:
                pos = f"after {p['id']} ({p['zh-HANS']})"
            else:
                pos = "into sheet"
            lines.append(f"- Insert {ins['id']}\t{ins['zh-HANS']} {pos}")
        lines.append("")
    elif qq_paste["artifacts_full_tsv"]:
        lines += ["## 6. Replace `artifacts` sheet body (includes new artifact before 104)", "```tsv", qq_paste["artifacts_full_tsv"], "```", ""]
    if len(lines) <= 2:
        lines.append("No CSV row changes in this batch.")
    return "\n".join(lines) + "\n"


def plan_update(cards_dir, update_dir):
    """Validate batch inputs and compute full in-memory PlannedWrites without mutating disk."""
    cards_dir = Path(cards_dir).resolve()
    update_dir = Path(update_dir).resolve()
    images_dir = update_dir / "images"
    generated_dir = cards_dir / "generated"

    inputs = _load_batch_inputs(update_dir)
    characters = inputs["characters"]
    actions = inputs["actions"]
    tokens = inputs["tokens"]
    accepted_patches = inputs["patches"]
    token_candidates = inputs["token_candidates"]
    artifacts_plan = inputs["artifacts_plan"]
    game_version = inputs["game_version"]

    _validate_row_fields(characters, ["share_id", "zh-HANS", "icon_name", "avatar_name"], "characters")
    _validate_row_fields(actions, ["share_id", "zh-HANS", "type", "icon_name"], "actions")
    _validate_row_fields(tokens, ["zh-HANS", "type", "icon_name"], "tokens")
    if inputs["mode"] == "batch_json":
        _validate_row_fields(characters, ["en-US"], "characters")
        _validate_row_fields(actions, ["en-US"], "actions")
        _validate_row_fields(tokens, ["en-US"], "tokens")

    for row in characters:
        if inputs["mode"] == "batch_json":
            apply_name_short_defaults(row)

    for row in actions + tokens:
        raw_snap = row.get("snapshot_top")
        raw_top = "" if raw_snap is None else str(raw_snap).strip()
        if raw_top != "":
            row["snapshot_top"] = _validate_snapshot_top(raw_top, f"card '{row.get('zh-HANS', '')}'")
        elif inputs["mode"] == "batch_json":
            top_val, _, _ = recommend_snapshot_top(row.get("type", ""), row.get("zh-HANS", ""))
            row["snapshot_top"] = str(top_val)
        else:
            row["snapshot_top"] = "250"

    # Validate images before computing file mutations.
    img_errors = []
    empty_fallback = cards_dir / "empty.png"
    for category, rows in (("Character", characters), ("Action", actions), ("Token", tokens)):
        for row in rows:
            is_placeholder = is_unknown_placeholder(row.get("zh-HANS", "")) is not None
            fields = ("icon_name", "avatar_name") if category == "Character" else ("icon_name",)
            for field in fields:
                src = images_dir / f"{row[field]}.png"
                if is_placeholder and not src.is_file() and empty_fallback.is_file():
                    continue
                err = _validate_png_file(src, f"{category} '{row['zh-HANS']}' ({field})")
                if err:
                    img_errors.append(err)
    if img_errors:
        raise ValueError("Image validation failed:\n  " + "\n  ".join(img_errors))

    # Load existing tables.
    existing_chars = read_csv_rows(generated_dir / "characters.csv")
    existing_actions = read_csv_rows(generated_dir / "actions.csv")
    existing_tokens = read_csv_rows(generated_dir / "tokens.csv")
    existing_shares = read_csv_rows(generated_dir / "share_code.csv")
    existing_artifacts = read_csv_rows(generated_dir / "artifacts.csv")

    existing_share_by_sid = {}
    placeholder_share_by_sid = {}
    max_existing_sid = 0
    for row in existing_shares:
        if row.get("share_id"):
            sid = int(row["share_id"].strip())
            max_existing_sid = max(max_existing_sid, sid)
            existing_share_by_sid[sid] = row
            if is_unknown_placeholder(row.get("name", "")) is not None:
                placeholder_share_by_sid[sid] = row

    # Validate share_ids: allow filling existing UnknownNNN placeholders in place,
    # and require strictly consecutive newly appended share_ids.
    appended_sids = []
    seen_batch_sids = set()
    for list_name, card_list in (("Characters", characters), ("Actions", actions)):
        for idx, row in enumerate(card_list):
            sid_str = str(row.get("share_id", "")).strip()
            try:
                sid = int(sid_str)
            except ValueError as exc:
                raise ValueError(f"Validation Error in {list_name} row #{idx + 1}: invalid share_id '{sid_str}'.") from exc
            if sid in seen_batch_sids:
                raise ValueError(f"Duplicate share_id '{sid}' inside batch for '{row.get('zh-HANS')}'.")
            seen_batch_sids.add(sid)
            if sid in existing_share_by_sid:
                if sid in placeholder_share_by_sid:
                    expected_is_char = 1 if list_name == "Characters" else 0
                    if int(placeholder_share_by_sid[sid]["is_character"]) != expected_is_char:
                        raise ValueError(f"Placeholder share_id '{sid}' kind mismatch for '{row.get('zh-HANS')}'.")
                    row["_fill_placeholder_internal_id"] = int(placeholder_share_by_sid[sid]["internal_id"])
                else:
                    raise ValueError(f"Duplicate share_id '{sid}' found for card '{row.get('zh-HANS')}'.")
            else:
                appended_sids.append(sid)

    sorted_appended = sorted(appended_sids)
    if sorted_appended:
        start_sid = (max_existing_sid + 1) if existing_shares else sorted_appended[0]
        expected_seq = list(range(start_sid, start_sid + len(sorted_appended)))
        if sorted_appended != expected_seq:
            raise ValueError(
                f"Validation Error: added share_ids must be consecutive starting at {start_sid} "
                f"({start_sid}..{start_sid + len(sorted_appended) - 1}), "
                f"found gaps or duplicates: {appended_sids}."
            )

    characters.sort(key=lambda r: int(r["share_id"]))
    actions.sort(key=lambda r: int(r["share_id"]))

    writes = []
    modified_existing_chars = []
    modified_existing_actions = []
    modified_existing_tokens = []

    # Apply accepted old-card patches in memory first so post-patch validation covers final tables.
    char_by_id = {int(r["id"]): r for r in existing_chars}
    action_by_id = {int(r["id"]): r for r in existing_actions}
    token_by_id = {int(r["id"]): r for r in existing_tokens}
    existing_actions_mutated = False
    existing_chars_mutated = False
    existing_tokens_mutated = False
    patched_char_ids = set()
    patched_action_ids = set()
    patched_token_ids = set()
    patched_char_en_ids = set()
    patched_action_en_ids = set()
    patched_token_en_ids = set()
    required_patch_fields = {"element", "cost", "type", "en-US", "ja-JP", "snapshot_top", "is_monster"}
    for patch in accepted_patches:
        kind = patch.get("card_kind")
        iid = int(patch["internal_id"])
        field = patch["field"]
        new_val = "" if patch.get("new_value") is None else str(patch["new_value"])
        if field == "zh-HANS":
            raise ValueError(
                "Old-card 'zh-HANS' rename is not supported via patch because image filenames, "
                "share_code.csv, and artifacts.csv key on Chinese names."
            )
        if field in required_patch_fields and not new_val.strip():
            raise ValueError(f"Validation Error in patch {kind}#{iid}: '{field}' cannot be blank.")
        if kind == "action" and iid in action_by_id:
            if field not in ACTION_HEADERS:
                raise ValueError(f"Unsupported action patch field: {field!r}")
            old_val = action_by_id[iid].get(field, "")
            if old_val != new_val:
                action_by_id[iid][field] = new_val
                existing_actions_mutated = True
                patched_action_ids.add(iid)
                if field == "en-US":
                    patched_action_en_ids.add(iid)
                modified_existing_actions.append({
                    "id": iid, "zh-HANS": action_by_id[iid]["zh-HANS"],
                    "changes": f"{field}: {old_val} -> {new_val}",
                })
        elif kind == "character" and iid in char_by_id:
            if field not in CHAR_HEADERS:
                raise ValueError(f"Unsupported character patch field: {field!r}")
            old_val = char_by_id[iid].get(field, "")
            if old_val != new_val:
                char_by_id[iid][field] = new_val
                existing_chars_mutated = True
                patched_char_ids.add(iid)
                if field == "en-US":
                    patched_char_en_ids.add(iid)
                modified_existing_chars.append({
                    "id": iid, "zh-HANS": char_by_id[iid]["zh-HANS"],
                    "changes": f"{field}: {old_val} -> {new_val}",
                })
        elif kind == "token" and iid in token_by_id:
            if field not in TOKEN_HEADERS:
                raise ValueError(f"Unsupported token patch field: {field!r}")
            old_val = token_by_id[iid].get(field, "")
            if old_val != new_val:
                token_by_id[iid][field] = new_val
                existing_tokens_mutated = True
                patched_token_ids.add(iid)
                if field == "en-US":
                    patched_token_en_ids.add(iid)
                modified_existing_tokens.append({
                    "id": iid, "zh-HANS": token_by_id[iid]["zh-HANS"],
                    "changes": f"{field}: {old_val} -> {new_val}",
                })

    # Validate merged field values on new rows and patched existing rows before generating writes.
    new_char_refs = {id(r) for r in characters}
    for row in characters + [char_by_id[i] for i in sorted(patched_char_ids)]:
        label = f"Character '{row.get('zh-HANS', '')}'"
        elem = str(row.get("element") or "").strip()
        if inputs["mode"] == "batch_json" and id(row) in new_char_refs and "element" in row and not elem:
            raise ValueError(f"Validation Error in {label}: 'element' is blank.")
        if elem and elem not in ALLOWED_ELEMENTS:
            raise ValueError(f"Validation Error in {label}: unsupported element {elem!r}.")
        is_m = str(row.get("is_monster") or "").strip()
        if is_m and is_m not in ("0", "1"):
            raise ValueError(f"Validation Error in {label}: invalid is_monster {is_m!r}.")
        if row in [char_by_id[i] for i in patched_char_en_ids] and not str(row.get("en-US") or "").strip():
            raise ValueError(f"Validation Error in {label}: patched 'en-US' cannot be blank.")

    new_act_tok_refs = {id(r) for r in actions + tokens}
    for row in actions + tokens + [action_by_id[i] for i in sorted(patched_action_ids)] + [token_by_id[i] for i in sorted(patched_token_ids)]:
        label = f"Action/Token '{row.get('zh-HANS', '')}'"
        ctype = str(row.get("type") or "").strip()
        if ctype and ctype not in ALLOWED_ACTION_TYPES:
            raise ValueError(f"Validation Error in {label}: unsupported card type {ctype!r}.")
        is_new_batch_row = inputs["mode"] == "batch_json" and id(row) in new_act_tok_refs
        _validate_cost_and_element(
            row.get("cost"),
            row.get("element"),
            label,
            require_cost=is_new_batch_row and ("cost" in row),
            require_element=is_new_batch_row and ("element" in row),
        )
        raw_snap = row.get("snapshot_top")
        if raw_snap is not None and str(raw_snap).strip() != "":
            _validate_snapshot_top(raw_snap, label)
    for iid in sorted(patched_action_en_ids):
        if not str(action_by_id[iid].get("en-US") or "").strip():
            raise ValueError(f"Validation Error in Action #{iid}: patched 'en-US' cannot be blank.")
    for iid in sorted(patched_token_en_ids):
        if not str(token_by_id[iid].get("en-US") or "").strip():
            raise ValueError(f"Validation Error in Token #{iid}: patched 'en-US' cannot be blank.")

    # Post-patch enum collision checks across the final merged character & action/token tables.
    filled_char_ids = {row["_fill_placeholder_internal_id"] for row in characters if "_fill_placeholder_internal_id" in row}
    filled_action_ids = {row["_fill_placeholder_internal_id"] for row in actions if "_fill_placeholder_internal_id" in row}
    enum_errors = []
    char_targets = [
        (f"Character {r['zh-HANS']}", r.get("en-US", ""))
        for r in characters if str(r.get("en-US") or "").strip()
    ] + [
        (f"Patched Character #{iid} {char_by_id[iid].get('zh-HANS', '')}", char_by_id[iid].get("en-US", ""))
        for iid in sorted(patched_char_en_ids) if iid not in filled_char_ids
    ]
    if char_targets:
        base_char_en = [
            r.get("en-US", "") for r in existing_chars
            if int(r["id"]) not in filled_char_ids
            and int(r["id"]) not in patched_char_en_ids
            and is_unknown_placeholder(r.get("zh-HANS", "")) is None
        ]
        enum_errors += check_enum_collisions(base_char_en, char_targets, kind="character")

    act_targets = [
        (f"Action/Token {r['zh-HANS']}", r.get("en-US", ""))
        for r in actions + tokens if str(r.get("en-US") or "").strip()
    ] + [
        (f"Patched Action #{iid} {action_by_id[iid].get('zh-HANS', '')}", action_by_id[iid].get("en-US", ""))
        for iid in sorted(patched_action_en_ids) if iid not in filled_action_ids
    ] + [
        (f"Patched Token #{iid} {token_by_id[iid].get('zh-HANS', '')}", token_by_id[iid].get("en-US", ""))
        for iid in sorted(patched_token_en_ids)
    ]
    if act_targets:
        base_act_en = [
            r.get("en-US", "") for r in existing_actions
            if int(r["id"]) not in filled_action_ids
            and int(r["id"]) not in patched_action_en_ids
            and is_unknown_placeholder(r.get("zh-HANS", "")) is None
        ] + [
            r.get("en-US", "") for r in existing_tokens
            if int(r["id"]) not in patched_token_en_ids
        ]
        enum_errors += check_enum_collisions(base_act_en, act_targets, kind="action")
    if enum_errors:
        raise ValueError("Enum identifier validation failed:\n  " + "\n  ".join(enum_errors))

    # Pre-assign internal IDs for actions (accounting for in-place placeholder fills).
    next_action_id = _next_id(existing_actions)
    for row in actions:
        if "_fill_placeholder_internal_id" in row:
            row["id"] = row["_fill_placeholder_internal_id"]
        else:
            row["id"] = next_action_id
            next_action_id += 1

    # Validate talent references against known existing + newly added character share_ids.
    known_char_sids = {str(r.get("share_id", "")).strip() for r in existing_chars if r.get("share_id")}
    known_char_sids |= {str(r.get("share_id", "")).strip() for r in characters}
    talent_ids_by_char_sid = {}
    for row in actions:
        if row.get("type") == "Talent":
            csid = str(row.get("character_share_id", "")).strip()
            if not csid:
                raise ValueError(f"Talent card '{row.get('zh-HANS')}' is missing 'character_share_id'.")
            if csid not in known_char_sids:
                raise ValueError(
                    f"Talent card '{row.get('zh-HANS')}' has character_share_id '{csid}' "
                    "which does not match any existing or newly added character."
                )
            talent_ids_by_char_sid.setdefault(csid, []).append(int(row["id"]))

    # Update existing character talent_ids when new talents target old characters.
    for row in existing_chars:
        csid = str(row.get("share_id", "")).strip()
        new_tids = talent_ids_by_char_sid.get(csid)
        if not new_tids:
            continue
        old_tids_str = str(row.get("talent_id", ""))
        existing_tids = [t.strip() for t in old_tids_str.split(",") if t.strip()]
        for tid in new_tids:
            if str(tid) not in existing_tids:
                existing_tids.append(str(tid))
        updated_str = ",".join(existing_tids)
        if updated_str != old_tids_str:
            row["talent_id"] = updated_str
            existing_chars_mutated = True
            modified_existing_chars.append({
                "id": int(row["id"]), "zh-HANS": row["zh-HANS"],
                "changes": f"talent_id: '{old_tids_str}' -> '{updated_str}'",
            })

    # Assign character internal IDs and image copies.
    next_char_id = _next_id(existing_chars)
    appended_chars = []
    share_updates = []
    share_fills = {}

    for row in characters:
        fill_id = row.pop("_fill_placeholder_internal_id", None)
        char_id = fill_id if fill_id is not None else next_char_id
        if fill_id is None:
            next_char_id += 1
        row["id"] = char_id
        row["talent_id"] = ",".join(str(t) for t in talent_ids_by_char_sid.get(str(row["share_id"]), []))
        zh_name = row["zh-HANS"]

        src_card = images_dir / f"{row['icon_name']}.png"
        if not src_card.is_file() and is_unknown_placeholder(zh_name) is not None and empty_fallback.is_file():
            src_card = empty_fallback
        src_avatar = images_dir / f"{row['avatar_name']}.png"
        if not src_avatar.is_file() and is_unknown_placeholder(zh_name) is not None and empty_fallback.is_file():
            src_avatar = empty_fallback
        writes.append(PlannedWrite(cards_dir / "characters" / f"character_{char_id}_{zh_name}.png", source=src_card))
        writes.append(PlannedWrite(cards_dir / "avatars" / f"avatar_{char_id}_{zh_name}.png", source=src_avatar))

        share_entry = {"share_id": row["share_id"], "name": zh_name, "is_character": 1, "internal_id": char_id}
        if fill_id is not None:
            char_by_id[char_id].update({k: row.get(k, "") for k in CHAR_HEADERS})
            existing_chars_mutated = True
            share_fills[int(row["share_id"])] = share_entry
            modified_existing_chars.append({"id": char_id, "zh-HANS": zh_name, "changes": "filled Unknown placeholder"})
        else:
            appended_chars.append(row)
            share_updates.append(share_entry)

    char_csv = generated_dir / "characters.csv"
    all_chars = existing_chars + appended_chars
    if appended_chars or existing_chars_mutated:
        writes.append(PlannedWrite(char_csv, content=csv_bytes(all_chars, CHAR_HEADERS)))

    # Process actions (append vs in-place placeholder fill).
    appended_actions = []
    has_artifact = False
    new_artifact_id_map = {}
    for row in actions:
        fill_id = row.pop("_fill_placeholder_internal_id", None)
        act_id = int(row["id"])
        zh_name = row["zh-HANS"]
        if row.get("type") == "Artifact":
            has_artifact = True
            new_artifact_id_map[row.get("icon_name") or zh_name] = act_id
            new_artifact_id_map[zh_name] = act_id
            new_artifact_id_map[str(row["share_id"])] = act_id

        src_card = images_dir / f"{row['icon_name']}.png"
        if not src_card.is_file() and is_unknown_placeholder(zh_name) is not None and empty_fallback.is_file():
            src_card = empty_fallback
        writes.append(PlannedWrite(cards_dir / "actions" / f"action_{act_id}_{zh_name}.png", source=src_card))

        share_entry = {"share_id": row["share_id"], "name": zh_name, "is_character": 0, "internal_id": act_id}
        if fill_id is not None:
            action_by_id[act_id].update({k: row.get(k, "") for k in ACTION_HEADERS})
            existing_actions_mutated = True
            share_fills[int(row["share_id"])] = share_entry
            modified_existing_actions.append({"id": act_id, "zh-HANS": zh_name, "changes": "filled Unknown placeholder"})
        else:
            appended_actions.append(row)
            share_updates.append(share_entry)

    action_csv = generated_dir / "actions.csv"
    if existing_actions_mutated:
        writes.append(PlannedWrite(action_csv, content=csv_bytes(existing_actions + appended_actions, ACTION_HEADERS)))
    elif appended_actions:
        writes.append(plan_csv_append(action_csv, appended_actions, ACTION_HEADERS))

    # Process tokens.
    next_token_id = _next_id(existing_tokens)
    for row in tokens:
        row["id"] = next_token_id
        zh_name = row["zh-HANS"]
        src_img = images_dir / f"{row['icon_name']}.png"
        writes.append(PlannedWrite(cards_dir / "actions" / "tokens" / f"token_{next_token_id}_{zh_name}.png", source=src_img))
        next_token_id += 1
    token_csv = generated_dir / "tokens.csv"
    if existing_tokens_mutated:
        writes.append(PlannedWrite(token_csv, content=csv_bytes(existing_tokens + tokens, TOKEN_HEADERS)))
    elif tokens:
        writes.append(plan_csv_append(token_csv, tokens, TOKEN_HEADERS))

    # Process share_code.csv.
    share_csv = generated_dir / "share_code.csv"
    if share_fills:
        final_shares = []
        for row in existing_shares:
            sid = int(row["share_id"])
            final_shares.append(share_fills.get(sid, row))
        final_shares.extend(sorted(share_updates, key=lambda r: int(r["share_id"])))
        writes.append(PlannedWrite(share_csv, content=csv_bytes(final_shares, SHARE_HEADERS)))
    elif share_updates:
        share_updates.sort(key=lambda r: int(r["share_id"]))
        writes.append(plan_csv_append(share_csv, share_updates, SHARE_HEADERS))

    # Derive artifacts.csv authoritatively from final Artifact actions in batch_json mode,
    # using artifacts_plan.ordered_entries and existing artifacts.csv only for ordering hints.
    final_artifacts = []
    artifacts_changed = False
    artifacts_insertions = []
    if inputs["mode"] == "batch_json":
        all_artifact_by_id = {
            int(r["id"]): str(r["zh-HANS"])
            for r in (existing_actions + appended_actions)
            if r.get("type") == "Artifact"
        }
        new_artifact_ids = {int(r["id"]) for r in actions if r.get("type") == "Artifact"}
        if all_artifact_by_id or existing_artifacts:
            ordered_ids = []
            seen_aids = set()
            for entry in (artifacts_plan.get("ordered_entries") or []):
                if entry.get("is_new"):
                    aid = (
                        new_artifact_id_map.get(entry.get("temp_key"))
                        or new_artifact_id_map.get(str(entry.get("share_id") or ""))
                        or new_artifact_id_map.get(entry.get("zh-HANS"))
                    )
                else:
                    try:
                        aid = int(entry["internal_id"])
                    except (KeyError, TypeError, ValueError):
                        aid = None
                if aid is not None and aid in all_artifact_by_id and aid not in seen_aids:
                    ordered_ids.append(aid)
                    seen_aids.add(aid)
            for row in existing_artifacts:
                try:
                    aid = int(row["internal_id"])
                except (KeyError, TypeError, ValueError):
                    continue
                if aid in all_artifact_by_id and aid not in seen_aids:
                    ordered_ids.append(aid)
                    seen_aids.add(aid)
            missing_aids = sorted(aid for aid in all_artifact_by_id if aid not in seen_aids)
            if missing_aids:
                if ARTIFACT_ANCHOR_ID in ordered_ids:
                    anchor_idx = ordered_ids.index(ARTIFACT_ANCHOR_ID)
                    ordered_ids[anchor_idx:anchor_idx] = missing_aids
                else:
                    ordered_ids.extend(missing_aids)
            final_artifacts = [
                {"internal_id": aid, "zh-HANS": all_artifact_by_id[aid]}
                for aid in ordered_ids
            ]
            prev_art_ids = {
                int(r["internal_id"]) for r in existing_artifacts
                if str(r.get("internal_id", "")).strip().isdigit()
            }
            inserted_ids = new_artifact_ids | (set(all_artifact_by_id) - prev_art_ids)
            artifacts_insertions = compute_artifact_insertions(final_artifacts, inserted_ids)
            new_art_bytes = csv_bytes(final_artifacts, ARTIFACT_HEADERS)
            art_csv = generated_dir / "artifacts.csv"
            old_art_bytes = art_csv.read_bytes() if art_csv.is_file() else b""
            if new_art_bytes != old_art_bytes:
                artifacts_changed = True
                writes.append(PlannedWrite(art_csv, content=new_art_bytes))

    # Persist dataset metadata (game_version, history, and embedded obc_triage) in cards/metadata.json.
    if inputs["mode"] == "batch_json":
        triage = read_obc_triage(cards_dir)
        triage.setdefault("schema_version", 1)
        ignored = triage.setdefault("ignored_non_hand", {})
        deferred = triage.setdefault("deferred_variants", {})
        triage_dirty = False
        for cand in token_candidates:
            cid = str(cand.get("obc_content_id") or "").strip()
            decision = cand.get("decision")
            if not cid:
                continue
            orig_title = str(cand.get("obc_title") or cand.get("zh-HANS") or "").strip()
            reason = str(cand.get("triage_reason") or cand.get("reason") or "").strip()
            if decision == "ignore_non_hand":
                entry = {"title": orig_title, "tags": cand.get("obc_tags") or []}
                if reason:
                    entry["reason"] = reason
                ignored[cid] = entry
                deferred.pop(cid, None)
                triage_dirty = True
            elif decision == "defer_variant":
                entry = {"title": orig_title, "tags": cand.get("obc_tags") or []}
                if cand.get("obc_icon_url"):
                    entry["obc_icon_url"] = cand["obc_icon_url"]
                if reason:
                    entry["reason"] = reason
                deferred[cid] = entry
                ignored.pop(cid, None)
                triage_dirty = True
            elif decision == "include":
                # If an included OBC candidate was renamed to a unified canonical token name,
                # silence its original obc_content_id so future scans do not re-surface it.
                raw_obc_title = str(cand.get("obc_title") or "").strip()
                final_name = str(cand.get("zh-HANS") or "").strip()
                if raw_obc_title and final_name and normalize_name(raw_obc_title) != normalize_name(final_name):
                    ignored[cid] = {
                        "title": raw_obc_title,
                        "tags": cand.get("obc_tags") or [],
                        "reason": f"renamed_to:{final_name}",
                    }
                    deferred.pop(cid, None)
                    triage_dirty = True

        if game_version or triage_dirty:
            metadata = read_cards_metadata(cards_dir)
            if game_version:
                metadata["game_version"] = game_version
                history = list(metadata.get("history") or [])
                if not history or history[-1].get("game_version") != game_version:
                    history.append({
                        "game_version": game_version,
                        "characters_added": len(characters),
                        "actions_added": len(actions),
                        "tokens_added": len(tokens),
                        "patches_applied": len(accepted_patches),
                    })
                metadata["history"] = history
            if triage_dirty:
                metadata["obc_triage"] = triage
            meta_bytes = (json.dumps(metadata, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            writes.append(PlannedWrite(cards_dir / "metadata.json", content=meta_bytes))

    # Copy images before committing CSVs/JSONs so rollback covers all output types cleanly.
    writes.sort(key=lambda w: w.source is None)
    destinations = set()
    for write in writes:
        dest = write.destination.resolve()
        if dest in destinations:
            raise ValueError("Duplicate planned destination: " + str(dest))
        destinations.add(dest)
        if dest.exists() and not dest.is_file():
            raise ValueError("Destination is not a file: " + str(dest))
        for parent in dest.parents:
            if parent.exists() and not parent.is_dir():
                raise ValueError("Destination parent is not a directory: " + str(parent))

    qq_paste = _build_qq_paste_data(
        appended_chars, modified_existing_chars,
        appended_actions, modified_existing_actions,
        tokens, final_artifacts, artifacts_changed,
        artifacts_insertions=artifacts_insertions,
        updated_existing_tokens=modified_existing_tokens,
    )
    summary = {
        "mode": inputs["mode"],
        "game_version": game_version,
        "characters_added": len(appended_chars),
        "actions_added": len(appended_actions),
        "tokens_added": len(tokens),
        "placeholders_filled": len(share_fills),
        "patches_applied": len(accepted_patches),
        "artifacts_updated": artifacts_changed,
        "csv_and_meta_writes": sum(w.source is None for w in writes),
        "image_writes": sum(w.source is not None for w in writes),
    }
    return UpdatePlan(cards_dir, tuple(writes), has_artifact, summary, qq_paste)


def _create_parents(directory, created_dirs):
    missing = []
    while not directory.exists():
        missing.append(directory)
        directory = directory.parent
    for folder in reversed(missing):
        folder.mkdir()
        created_dirs.append(folder)


def apply_planned_writes(plan, allow_shared_write=False, on_before_write=None):
    """Apply an UpdatePlan transactionally with in-memory byte/mode/timestamp rollback."""
    check_write(plan.cards_dir, allow_shared_write)
    writes = [w._replace(destination=check_write(w.destination, allow_shared_write)) for w in plan.writes]
    backups = {}
    touched = []
    created_dirs = []
    try:
        for write in writes:
            path = write.destination
            if path.exists():
                backups[path] = (path.read_bytes(), path.stat())
        for write in writes:
            if on_before_write is not None:
                on_before_write(write)
            path = write.destination
            _create_parents(path.parent, created_dirs)
            touched.append(path)
            if write.source is not None:
                shutil.copy2(write.source, path)
            else:
                path.write_bytes(write.content)
    except BaseException as exc:
        restore_errors = []
        for path in reversed(touched):
            try:
                if path in backups:
                    content, meta = backups[path]
                    if path.exists():
                        path.chmod(stat.S_IWRITE | stat.S_IREAD)
                    path.write_bytes(content)
                    path.chmod(stat.S_IMODE(meta.st_mode))
                    os.utime(path, ns=(meta.st_atime_ns, meta.st_mtime_ns))
                elif path.exists():
                    path.chmod(stat.S_IWRITE | stat.S_IREAD)
                    path.unlink()
            except OSError as restore_exc:
                restore_errors.append(f"{path}: {restore_exc}")
        for folder in reversed(created_dirs):
            try:
                folder.rmdir()
            except OSError:
                pass
        if restore_errors:
            raise PartialRecoveryError(exc, restore_errors) from exc
        raise


def write_qq_sync_artifacts(update_dir, plan, allow_shared_write=False):
    update_dir = check_write(update_dir, allow_shared_write)
    save_json_atomic(update_dir / "qq_doc_paste.json", plan.qq_paste)
    md = _render_qq_sync_markdown(plan.qq_paste, plan.summary.get("game_version", ""))
    (update_dir / "qq_doc_sync.md").write_text(md, encoding="utf-8")


def format_plan_report(plan, dry_run=False, allow_shared_write=False):
    lines = []
    images = sum(w.source is not None for w in plan.writes)
    data_writes = len(plan.writes) - images
    prefix = "Dry run" if dry_run else "Planned update"
    lines.append(f"{prefix}: {data_writes} data/CSV edits, {images} PNG writes.")
    for w in plan.writes:
        op = "overwrite" if w.destination.exists() else "create"
        kind = "PNG" if w.source is not None else w.destination.suffix.lstrip(".").upper() or "FILE"
        lines.append(f"  {op} {kind}: {w.destination}")
    if dry_run:
        try:
            check_write(plan.cards_dir, allow_shared_write)
            for w in plan.writes:
                check_write(w.destination, allow_shared_write)
        except PermissionError:
            lines.append("Shared output: applying this plan requires --allow-shared-write.")
        lines.append("Dry run complete. No files or directories changed.")
    if plan.has_artifact and not plan.summary.get("artifacts_updated"):
        lines.append(
            f"WARNING: Artifact card(s) detected; verify '{plan.cards_dir / 'generated/artifacts.csv'}'."
        )
    return "\n".join(lines)
