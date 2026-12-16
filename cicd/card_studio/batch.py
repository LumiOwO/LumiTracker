"""Batch workspace state, multi-source fetch orchestration, and OBC rescanning."""

import concurrent.futures
import contextlib
import csv
import datetime
import json
import os
import threading
import uuid
from pathlib import Path

from .rules import (
    ARTIFACT_ANCHOR_ID,
    check_write,
    extract_game_version_label,
    inspect_image_health,
    normalize_name,
    plan_artifacts_order,
    recommend_snapshot_top,
    talent_character_yatta_id,
)
from .sources import cardsquare, miyoushe, obc, token_enrich, yatta
from .sources.http_utils import download_png, fetch_json
from .yatta_mapping import ELEMENT_TAGS

APP_ONLY_VERSION = "_app_release"

DEFAULT_WORKFLOW_STATE = {
    "fetched": False,
    "share_ids_reviewed": False,
    "snapshots_reviewed": False,
    "triage_reviewed": False,
    "artifacts_reviewed": False,
    "patches_reviewed": False,
    "dry_run_ok": False,
    "applied": False,
    "db_built": False,
    "fast_verified": False,
    "workbook_verified": False,
    "qq_sync_pending": False,
    "eagle_synced": False,
    "built": False,
    "packaged": False,
    "packaged_mode": "",
    "release_dry_run_ok": False,
    "release_published": False,
}


def is_app_only_batch(batch):
    return isinstance(batch, dict) and (batch.get("mode") == "app_only" or batch.get("version") == APP_ONLY_VERSION)


def make_app_only_batch(app_props_key=""):
    return {
        "schema_version": 2, "mode": "app_only", "version": APP_ONLY_VERSION,
        "game_version": "", "app_props_key": str(app_props_key or ""),
        "characters": [], "actions": [], "tokens": [], "token_candidates": [],
        "patches": [], "test_decks": [], "changelog_draft": "", "patch_notes_draft": "",
        "manual_checklist": {}, "workflow_state": dict(DEFAULT_WORKFLOW_STATE),
    }


def utc_now_iso():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def read_csv_rows(path):
    path = Path(path)
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


_MISSING = object()


def load_json_file(path, default=_MISSING):
    path = Path(path)
    if not path.is_file():
        return {} if default is _MISSING else default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json_atomic(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def set_workflow_flags(batch, updates, only_if_unapplied=False):
    """Apply workflow checkpoint updates cleanly on a batch dict."""
    if not isinstance(batch, dict):
        return False
    wf = batch.setdefault("workflow_state", dict(DEFAULT_WORKFLOW_STATE))
    if only_if_unapplied and wf.get("applied"):
        return False
    changed = False
    for key, val in updates.items():
        if wf.get(key) != val:
            wf[key] = val
            changed = True
    return changed


def read_cards_metadata(cards_dir):
    return load_json_file(Path(cards_dir) / "metadata.json", default={"game_version": "", "history": []})


def read_obc_triage(cards_dir):
    meta = read_cards_metadata(cards_dir)
    embedded = meta.get("obc_triage")
    if isinstance(embedded, dict):
        return {
            "schema_version": embedded.get("schema_version", 1),
            "ignored_non_hand": dict(embedded.get("ignored_non_hand") or {}),
            "deferred_variants": dict(embedded.get("deferred_variants") or {}),
        }
    return load_json_file(
        Path(cards_dir) / "obc_triage.json",
        default={"schema_version": 1, "ignored_non_hand": {}, "deferred_variants": {}},
    )


def load_batch(updates_dir):
    updates_dir = Path(updates_dir)
    batch_path = updates_dir / "batch.json"
    if not batch_path.is_file():
        return None
    data = json.loads(batch_path.read_text(encoding="utf-8"))
    data.setdefault("mode", "app_only" if data.get("version") == APP_ONLY_VERSION else "cards")
    data.setdefault("app_props_key", "")
    state = dict(DEFAULT_WORKFLOW_STATE)
    state.update(data.get("workflow_state") or {})
    data["workflow_state"] = state
    data.setdefault("changelog_draft", "")
    data.setdefault("patch_notes_draft", "")
    data.setdefault("manual_checklist", {})
    data.setdefault("test_decks", [])
    return data


def save_batch(updates_dir, batch, allow_shared_write=False):
    updates_dir = check_write(updates_dir, allow_shared_write)
    for row in (batch.get("actions") or []) + (batch.get("tokens") or []) + (batch.get("token_candidates") or []):
        row["snapshot_default"] = recommend_snapshot_top(row.get("type"), row.get("zh-HANS"))[0]
    batch["updated_at"] = utc_now_iso()
    save_json_atomic(updates_dir / "batch.json", batch)
    if not is_app_only_batch(batch):
        _write_batch_csv_mirrors(updates_dir, batch)
    return updates_dir / "batch.json"


def _write_batch_csv_mirrors(updates_dir, batch):
    """Keep human-readable staging CSVs synced with batch.json."""
    char_cols = [
        "yatta_id", "zh-HANS", "zh-HANS_short", "ja-JP", "ja-JP_short",
        "en-US", "en-US_short", "element", "is_monster", "share_id", "icon_name", "avatar_name",
    ]
    action_cols = [
        "yatta_id", "zh-HANS", "ja-JP", "en-US", "type", "element", "cost",
        "snapshot_top", "share_id", "character_share_id", "icon_name",
    ]
    token_cols = [
        "zh-HANS", "ja-JP", "en-US", "type", "element", "cost", "snapshot_top", "icon_name",
    ]
    for filename, cols, rows in (
        ("characters.csv", char_cols, batch.get("characters") or []),
        ("actions.csv", action_cols, batch.get("actions") or []),
        ("tokens.csv", token_cols, _included_tokens(batch)),
    ):
        with (updates_dir / filename).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=cols, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)


def _included_tokens(batch):
    included = list(batch.get("tokens") or [])
    seen = {normalize_name(row.get("zh-HANS", "")) for row in included}
    for cand in batch.get("token_candidates") or []:
        if cand.get("decision") == "include":
            key = normalize_name(cand.get("zh-HANS", ""))
            if key and key not in seen:
                seen.add(key)
                included.append(cand)
    return included


def refresh_batch_image_health(updates_dir, batch):
    images_dir = Path(updates_dir) / "images"
    for row in batch.get("characters") or []:
        row["card_image_health"] = inspect_image_health(images_dir / f"{row.get('icon_name', '')}.png", kind="card")
        row["avatar_image_health"] = inspect_image_health(images_dir / f"{row.get('avatar_name', '')}.png", kind="avatar")
    for row in batch.get("actions") or []:
        row["card_image_health"] = inspect_image_health(images_dir / f"{row.get('icon_name', '')}.png", kind="card")
    for row in (batch.get("tokens") or []) + (batch.get("token_candidates") or []):
        row["card_image_health"] = inspect_image_health(images_dir / f"{row.get('icon_name', '')}.png", kind="card")
    return batch


def _icon_last_segment(icon):
    return icon.rsplit("_", 1)[-1] if icon else ""


def _auto_fill_share_and_talents(characters, actions, existing_share_rows, chs_items):
    next_sid = 1
    existing_share_by_name = {}
    for row in existing_share_rows:
        if row.get("share_id"):
            next_sid = max(next_sid, int(row["share_id"]) + 1)
        if row.get("name"):
            existing_share_by_name[normalize_name(row["name"])] = str(row["share_id"])

    for char in characters:
        if not str(char.get("share_id") or "").strip():
            char["share_id"] = str(next_sid)
            next_sid += 1
    for action in actions:
        if not str(action.get("share_id") or "").strip():
            action["share_id"] = str(next_sid)
            next_sid += 1

    char_by_yatta_id = {}
    char_candidates = {}
    for char in characters:
        yid = str(char.get("yatta_id") or "").strip()
        entry = (str(char["share_id"]), char.get("element", ""), yid)
        if yid:
            char_by_yatta_id[yid] = entry
        seg = _icon_last_segment(char.get("icon_name", ""))
        if seg:
            char_candidates.setdefault(seg, []).append(entry)
    for cid, info in (chs_items or {}).items():
        if "character" not in str(info.get("type", "")).lower():
            continue
        sid = existing_share_by_name.get(normalize_name(info.get("name", "")))
        if not sid:
            continue
        element = next((ELEMENT_TAGS[t] for t in (info.get("tags") or {}) if t in ELEMENT_TAGS), "")
        cid_str = str(cid or "").strip()
        if cid_str and cid_str not in char_by_yatta_id:
            char_by_yatta_id[cid_str] = (sid, element, "")
        seg = _icon_last_segment(info.get("icon", ""))
        if seg:
            char_candidates.setdefault(seg, []).append((sid, element, ""))

    for action in actions:
        if action.get("type") != "Talent" or str(action.get("character_share_id") or "").strip():
            continue
        # Prefer exact 6-digit talent -> 4-digit character Yatta ID mapping; fall back to icon suffix.
        chosen = None
        char_yid = talent_character_yatta_id(action.get("yatta_id"))
        if char_yid:
            chosen = char_by_yatta_id.get(char_yid)
        if chosen is None:
            seg = _icon_last_segment(action.get("icon_name", ""))
            candidates = char_candidates.get(seg, [])
            if candidates:
                matched = [c for c in candidates if c[1] == action.get("element")]
                chosen = matched[0] if len(matched) == 1 else (candidates[0] if not matched and len(candidates) == 1 else None)
        if chosen is not None:
            action["character_share_id"] = chosen[0]
            if chosen[2]:
                action["character_yatta_id"] = chosen[2]


def _download_with_priority(candidates, dest_path, downloader=download_png):
    """Try ordered (source_name, url, headers, allow_webp_convert) candidates until one succeeds."""
    last_error = "No image URL available"
    for source_name, url, headers, allow_webp in candidates:
        if not url:
            continue
        try:
            res = downloader(url, dest_path, headers=headers, allow_webp_convert=allow_webp)
            if res.get("ok"):
                return {
                    "ok": True,
                    "source": source_name,
                    "url": url,
                    "converted_webp": bool(res.get("converted_webp")),
                }
            last_error = res.get("error") or f"{source_name} rejected image"
        except Exception as exc:
            last_error = f"{source_name}: {exc}"
    return {"ok": False, "source": "missing", "url": "", "error": last_error}


def _write_todo_md(updates_dir, batch):
    lines = [f"# TODO List for {batch.get('version', '')}", ""]
    ann = batch.get("announcement") or {}
    if ann.get("url"):
        lines.append(f"- Official announcement: [{ann.get('title') or ann.get('post_id')}]({ann['url']})")
    lines.append(
        f"- Summary: {len(batch.get('characters') or [])} characters, "
        f"{len(batch.get('actions') or [])} actions, "
        f"{len(batch.get('token_candidates') or [])} candidate tokens, "
        f"{len(batch.get('patches') or [])} existing-card diff candidates."
    )
    unmatched = [
        a["zh-HANS"] for a in (batch.get("actions") or [])
        if a.get("type") == "Talent" and not str(a.get("character_share_id") or "").strip()
    ]
    if unmatched:
        lines.append(f"- [ ] Fill missing `character_share_id` for talents: {', '.join(unmatched)}")
    lines.append("- [ ] Decode in-game share code(s) in Card Studio to confirm `share_id` order.")
    lines.append("- [ ] Inspect Tier-3 visual `snapshot_top` crops and character `_short` names.")
    lines.append("- [ ] Review candidate tokens (include / ignore / defer) and artifact insertion anchor.")
    (Path(updates_dir) / "TODO-list.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def fetch_batch(
    version,
    cards_dir,
    updates_dir,
    announcement_input="",
    allow_shared_write=False,
    use_cardsquare=True,
    use_obc=True,
    use_announcement=True,
    json_getter=fetch_json,
    image_downloader=download_png,
    log_cb=None,
    batch_lock=None,
):
    """Run full multi-source fetch into updates_dir/batch.json with graceful degradation."""
    log = log_cb or (lambda msg: None)
    cards_dir = Path(cards_dir).resolve()
    updates_dir = check_write(updates_dir, allow_shared_write)
    existing_before = load_batch(updates_dir) or {}
    if existing_before.get("workflow_state", {}).get("applied") or (updates_dir / ".rollback").exists():
        raise ValueError("Cannot re-fetch an already applied batch; rollback the apply first.")
    for child in ("images", "batch.json", "characters.csv", "actions.csv", "tokens.csv",
                  "new_cards_api_data.json", "TODO-list.md"):
        check_write(updates_dir / child, allow_shared_write)

    images_dir = updates_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    generated_dir = cards_dir / "generated"

    existing_chars = read_csv_rows(generated_dir / "characters.csv")
    existing_actions = read_csv_rows(generated_dir / "actions.csv")
    existing_tokens = read_csv_rows(generated_dir / "tokens.csv")
    existing_shares = read_csv_rows(generated_dir / "share_code.csv")
    existing_artifacts = read_csv_rows(generated_dir / "artifacts.csv")
    triage_data = read_obc_triage(cards_dir)

    existing_char_names = {normalize_name(r.get("zh-HANS", "")) for r in existing_chars}
    existing_action_names = {normalize_name(r.get("zh-HANS", "")) for r in existing_actions}
    existing_token_names = {normalize_name(r.get("zh-HANS", "")) for r in existing_tokens}
    existing_all_names = existing_char_names | existing_action_names | existing_token_names

    sources_status = {}

    log("[1/4] Fetching Yatta trilingual GCG catalog...")
    yatta_bulk = {"chs": {}, "en": {}, "jp": {}}
    try:
        yatta_bulk = yatta.fetch_bulk_all_langs(json_getter=json_getter)
        sources_status["yatta"] = {
            "ok": bool(yatta_bulk.get("chs")),
            "counts": {k: len(v) for k, v in yatta_bulk.items()},
        }
    except Exception as exc:
        sources_status["yatta"] = {"ok": False, "error": str(exc)}
        log(f"[warn] Yatta fetch failed: {exc}")

    cs_index = None
    if use_cardsquare:
        log("[2/4] Fetching MiHoYo Card Square roles (256x256 avatars + 420x720 char cards)...")
        try:
            cs_index = cardsquare.fetch_roles_index(json_getter=json_getter)
            sources_status["cardsquare"] = {"ok": True, "count": cs_index["count"]}
        except Exception as exc:
            sources_status["cardsquare"] = {"ok": False, "error": str(exc)}
            log(f"[warn] Card Square fetch failed (degrading gracefully): {exc}")
    else:
        sources_status["cardsquare"] = {"ok": False, "skipped": True}

    obc_catalog = None
    if use_obc:
        log("[3/4] Fetching MiHoYo OBC TCG gallery (420x720 PNGs + incremental tokens)...")
        try:
            obc_catalog = obc.fetch_obc_catalog(json_getter=json_getter)
            sources_status["obc"] = {"ok": True, "counts": obc_catalog["counts"]}
        except Exception as exc:
            sources_status["obc"] = {"ok": False, "error": str(exc)}
            log(f"[warn] OBC fetch failed (degrading gracefully): {exc}")
    else:
        sources_status["obc"] = {"ok": False, "skipped": True}

    announcement = {"post_id": "", "title": "", "url": "", "recent_posts": [], "tcg_excerpts": []}
    if use_announcement:
        log("[4/4] Discovering MiHoYo official update announcement...")
        try:
            announcement = miyoushe.fetch_announcement(announcement_input, json_getter=json_getter)
            sources_status["miyoushe"] = {
                "ok": bool(announcement.get("post_id")),
                "post_id": announcement.get("post_id", ""),
                "excerpts": len(announcement.get("tcg_excerpts") or []),
            }
        except Exception as exc:
            sources_status["miyoushe"] = {"ok": False, "error": str(exc)}
            log(f"[warn] Miyoushe announcement fetch failed (degrading gracefully): {exc}")
    else:
        sources_status["miyoushe"] = {"ok": False, "skipped": True}

    characters, actions, other_tokens, details, new_api_snapshot = yatta.discover_new_cards(
        existing_all_names, yatta_bulk, json_getter=json_getter
    )
    save_json_atomic(updates_dir / "new_cards_api_data.json", new_api_snapshot)

    _auto_fill_share_and_talents(characters, actions, existing_shares, yatta_bulk.get("chs"))
    patches = yatta.compute_existing_card_diffs(existing_chars, existing_actions, yatta_bulk)

    # 3-source token candidate merge (Yatta action+char details + OBC ch234 incremental).
    detail_ids = [c["yatta_id"] for c in characters] + [a["yatta_id"] for a in actions]
    yatta_token_cands = yatta.extract_detail_token_candidates(
        detail_ids, details, existing_token_names, existing_action_names, yatta_bulk.get("chs")
    )
    batch_action_names = {normalize_name(a["zh-HANS"]) for a in actions}
    obc_token_cands, noise_filtered = obc.find_incremental_token_candidates(
        obc_catalog, existing_action_names, existing_token_names, batch_action_names, triage_data
    )

    # Merge OBC art & content_id into matching Yatta token candidates; append remaining OBC candidates.
    token_candidates = []
    seen_cand_names = {}
    obc_action_map = (obc_catalog or {}).get("action_by_name") or {}
    for cand in yatta_token_cands:
        key = normalize_name(cand["zh-HANS"])
        obc_hit = obc_action_map.get(key)
        if obc_hit:
            cand["obc_content_id"] = obc_hit["content_id"]
            cand["obc_title"] = obc_hit.get("title") or cand["zh-HANS"]
            cand["obc_icon_url"] = obc_hit["icon_url"]
            cand["obc_tags"] = obc_hit["tags"]
        seen_cand_names[key] = cand
        token_candidates.append(cand)
    for cand in obc_token_cands:
        key = normalize_name(cand["zh-HANS"])
        if key not in seen_cand_names:
            seen_cand_names[key] = cand
            token_candidates.append(cand)

    token_enrich.enrich_obc_token_candidates(
        token_candidates,
        yatta_bulk=yatta_bulk,
        existing_details=details,
        json_getter=json_getter,
        log_cb=log,
    )

    # Prepare multi-source image download tasks.
    download_jobs = []
    obc_char_map = (obc_catalog or {}).get("char_by_name") or {}

    for row in characters:
        role = cardsquare.lookup_role(cs_index, row.get("yatta_id"), row.get("zh-HANS"))
        obc_hit = obc_char_map.get(normalize_name(row.get("zh-HANS", "")))
        row["image_urls"] = {
            "cardsquare_card": (role or {}).get("card_url", ""),
            "cardsquare_avatar": (role or {}).get("avatar_url", ""),
            "obc_card": (obc_hit or {}).get("icon_url", ""),
            "yatta_card": yatta.icon_url(row.get("icon_name", "")),
        }
        card_dest = images_dir / f"{row['icon_name']}.png"
        avatar_dest = images_dir / f"{row['avatar_name']}.png"
        check_write(card_dest, allow_shared_write)
        check_write(avatar_dest, allow_shared_write)
        download_jobs.append((
            row, "card_image_source", card_dest,
            [
                ("cardsquare", row["image_urls"]["cardsquare_card"], cardsquare.CARDSQUARE_HEADERS, False),
                ("obc", row["image_urls"]["obc_card"], obc.OBC_HEADERS, False),
                ("yatta", row["image_urls"]["yatta_card"], None, True),
            ],
        ))
        download_jobs.append((
            row, "avatar_image_source", avatar_dest,
            [
                ("cardsquare", row["image_urls"]["cardsquare_avatar"], cardsquare.CARDSQUARE_HEADERS, False),
            ],
        ))

    for row in actions:
        obc_hit = obc_action_map.get(normalize_name(row.get("zh-HANS", "")))
        row["image_urls"] = {
            "obc_card": (obc_hit or {}).get("icon_url", ""),
            "yatta_card": yatta.icon_url(row.get("icon_name", "")),
        }
        card_dest = images_dir / f"{row['icon_name']}.png"
        check_write(card_dest, allow_shared_write)
        download_jobs.append((
            row, "card_image_source", card_dest,
            [
                ("obc", row["image_urls"]["obc_card"], obc.OBC_HEADERS, False),
                ("yatta", row["image_urls"]["yatta_card"], None, True),
            ],
        ))

    for cand in token_candidates:
        icon_url = cand.get("obc_icon_url") or ""
        if icon_url:
            dest = images_dir / f"{cand['icon_name']}.png"
            check_write(dest, allow_shared_write)
            download_jobs.append((
                cand, "card_image_source", dest,
                [("obc", icon_url, obc.OBC_HEADERS, False)],
            ))

    if download_jobs:
        log(f"Downloading {len(download_jobs)} card/avatar images in parallel...")

        def _run_dl(job):
            row, field, dest, candidates = job
            res = _download_with_priority(candidates, dest, downloader=image_downloader)
            return row, field, res

        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            for row, field, res in pool.map(_run_dl, download_jobs):
                row[field] = res.get("source", "missing")
                if res.get("converted_webp"):
                    row["converted_webp"] = True

    new_artifacts = [row for row in actions if row.get("type") == "Artifact"]
    artifacts_plan = {
        "anchor_internal_id": ARTIFACT_ANCHOR_ID,
        "has_new_artifacts": bool(new_artifacts),
        "ordered_entries": plan_artifacts_order(existing_artifacts, new_artifacts, ARTIFACT_ANCHOR_ID),
    }

    lock_cm = batch_lock if batch_lock is not None else contextlib.nullcontext()
    with lock_cm:
        existing_batch = load_batch(updates_dir) or {}
        if existing_batch.get("workflow_state", {}).get("applied") or (updates_dir / ".rollback").exists():
            raise ValueError("Cannot re-fetch an already applied batch; rollback the apply first.")
        # Full re-fetch replaces card/patch drafts, so reset all downstream checkpoints cleanly.
        workflow = dict(DEFAULT_WORKFLOW_STATE)
        workflow["fetched"] = True

        batch = {
            "schema_version": 1,
            "version": version,
            "game_version": extract_game_version_label(version),
            "fetched_at": utc_now_iso(),
            "updated_at": utc_now_iso(),
            "cards_dir": str(cards_dir),
            "updates_dir": str(updates_dir),
            "sources_status": sources_status,
            "announcement": announcement,
            "characters": characters,
            "actions": actions,
            "tokens": other_tokens,
            "token_candidates": token_candidates,
            "obc_noise_filtered": noise_filtered,
            "patches": patches,
            "artifacts_plan": artifacts_plan,
            "share_codes": existing_batch.get("share_codes") or {"input_codes": [], "analysis": None},
            "workflow_state": workflow,
        }
        refresh_batch_image_health(updates_dir, batch)
        save_batch(updates_dir, batch, allow_shared_write=allow_shared_write)
        _write_todo_md(updates_dir, batch)
    log(
        f"Fetch complete: {len(characters)} chars, {len(actions)} actions, "
        f"{len(token_candidates)} candidate tokens (filtered {noise_filtered} OBC noise), "
        f"{len(patches)} old-card diffs."
    )
    return batch


def rescan_obc_batch(
    version,
    cards_dir,
    updates_dir,
    allow_shared_write=False,
    json_getter=fetch_json,
    image_downloader=download_png,
    log_cb=None,
    batch_lock=None,
):
    """Lightweight post-release incremental OBC scan for newly uploaded token art/cards."""
    log = log_cb or (lambda msg: None)
    cards_dir = Path(cards_dir).resolve()
    updates_dir = check_write(updates_dir, allow_shared_write)
    images_dir = updates_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    generated_dir = cards_dir / "generated"

    existing_action_names = {normalize_name(r.get("zh-HANS", "")) for r in read_csv_rows(generated_dir / "actions.csv")}
    existing_token_names = {normalize_name(r.get("zh-HANS", "")) for r in read_csv_rows(generated_dir / "tokens.csv")}
    triage_data = read_obc_triage(cards_dir)

    snapshot_batch = load_batch(updates_dir) or {
        "schema_version": 1,
        "version": version,
        "game_version": extract_game_version_label(version),
        "fetched_at": utc_now_iso(),
        "cards_dir": str(cards_dir),
        "updates_dir": str(updates_dir),
        "sources_status": {},
        "announcement": {"post_id": "", "title": "", "url": "", "recent_posts": [], "tcg_excerpts": []},
        "characters": [],
        "actions": [],
        "tokens": [],
        "token_candidates": [],
        "obc_noise_filtered": 0,
        "patches": [],
        "artifacts_plan": {"anchor_internal_id": ARTIFACT_ANCHOR_ID, "has_new_artifacts": False, "ordered_entries": []},
        "share_codes": {"input_codes": [], "analysis": None},
        "workflow_state": dict(DEFAULT_WORKFLOW_STATE),
    }

    log("Scanning MiHoYo OBC ch234 for newly uploaded tokens...")
    obc_catalog = obc.fetch_obc_catalog(json_getter=json_getter)

    batch_action_names = {normalize_name(a.get("zh-HANS", "")) for a in (snapshot_batch.get("actions") or [])}
    existing_cand_ids = {str(c.get("obc_content_id") or "") for c in (snapshot_batch.get("token_candidates") or [])}
    existing_cand_names = {normalize_name(c.get("zh-HANS", "")) for c in (snapshot_batch.get("token_candidates") or [])}

    fresh_cands, noise_filtered = obc.find_incremental_token_candidates(
        obc_catalog, existing_action_names, existing_token_names, batch_action_names, triage_data
    )
    added = []
    for cand in fresh_cands:
        cid = str(cand.get("obc_content_id") or "")
        key = normalize_name(cand.get("zh-HANS", ""))
        if (cid and cid in existing_cand_ids) or key in existing_cand_names:
            continue
        if cand.get("obc_icon_url"):
            dest = images_dir / f"{cand['icon_name']}.png"
            check_write(dest, allow_shared_write)
            res = _download_with_priority([("obc", cand["obc_icon_url"], obc.OBC_HEADERS, False)], dest, downloader=image_downloader)
            cand["card_image_source"] = res.get("source", "missing")
        added.append(cand)

    # Also backfill missing OBC art on already-listed token candidates.
    obc_action_map = obc_catalog.get("action_by_name") or {}
    backfill_updates = {}
    for cand in snapshot_batch.get("token_candidates") or []:
        icon_name = cand.get("icon_name", "")
        dest = images_dir / f"{icon_name}.png"
        if not dest.is_file():
            hit = obc_action_map.get(normalize_name(cand.get("zh-HANS", "")))
            if hit and hit.get("icon_url"):
                check_write(dest, allow_shared_write)
                res = _download_with_priority([("obc", hit["icon_url"], obc.OBC_HEADERS, False)], dest, downloader=image_downloader)
                if res.get("ok"):
                    backfill_updates[icon_name] = {
                        "obc_content_id": hit["content_id"],
                        "obc_title": hit.get("title") or cand.get("zh-HANS", ""),
                        "obc_icon_url": hit["icon_url"],
                        "obc_tags": hit.get("tags") or [],
                        "card_image_source": "obc",
                    }

    if added:
        yatta_bulk = None
        try:
            yatta_bulk = yatta.fetch_bulk_all_langs(json_getter=json_getter)
        except Exception:
            yatta_bulk = None
        token_enrich.enrich_obc_token_candidates(
            added,
            yatta_bulk=yatta_bulk,
            json_getter=json_getter,
            log_cb=log,
        )

    # Reload latest batch after network calls to preserve concurrent draft autosaves.
    lock_cm = batch_lock if batch_lock is not None else contextlib.nullcontext()
    with lock_cm:
        batch = load_batch(updates_dir) or snapshot_batch
        batch.setdefault("sources_status", {})["obc"] = {"ok": True, "counts": obc_catalog["counts"]}
        cur_cands = batch.setdefault("token_candidates", [])
        cur_ids = {str(c.get("obc_content_id") or "") for c in cur_cands}
        cur_names = {normalize_name(c.get("zh-HANS", "")) for c in cur_cands}
        merged_added = 0
        for cand in added:
            cid = str(cand.get("obc_content_id") or "")
            key = normalize_name(cand.get("zh-HANS", ""))
            if (cid and cid in cur_ids) or key in cur_names:
                continue
            cur_cands.append(cand)
            if cid:
                cur_ids.add(cid)
            if key:
                cur_names.add(key)
            merged_added += 1

        backfilled = 0
        for cand in cur_cands:
            upd = backfill_updates.get(cand.get("icon_name", ""))
            if upd:
                cand["obc_content_id"] = upd["obc_content_id"]
                cand.setdefault("obc_title", upd["obc_title"])
                cand["obc_icon_url"] = upd["obc_icon_url"]
                if upd["obc_tags"] and not cand.get("obc_tags"):
                    cand["obc_tags"] = upd["obc_tags"]
                cand["card_image_source"] = upd["card_image_source"]
                backfilled += 1

        batch["obc_noise_filtered"] = noise_filtered
        batch["workflow_state"]["fetched"] = True
        if merged_added or backfilled:
            set_workflow_flags(batch, {"dry_run_ok": False}, only_if_unapplied=True)
        refresh_batch_image_health(updates_dir, batch)
        save_batch(updates_dir, batch, allow_shared_write=allow_shared_write)
    log(f"OBC rescan complete: +{merged_added} new candidate tokens, {backfilled} missing images backfilled.")
    return {"added": merged_added, "backfilled": backfilled, "noise_filtered": noise_filtered, "batch": batch}
