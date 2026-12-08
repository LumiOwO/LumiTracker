"""Agent-only helper: assemble concise announcement + diff context and write optional review_hints.json."""

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from cicd.card_studio import DEFAULT_UPDATES_ROOT
from cicd.card_studio.batch import load_batch, save_json_atomic
from cicd.card_studio.rules import check_write, normalize_batch_version


def _collect_anomalies(batch):
    """Deterministically surface source/image/binding/translation/name issues for Agent review."""
    anomalies = []
    for src, info in (batch.get("sources_status") or {}).items():
        if isinstance(info, dict) and info.get("ok") is False and not info.get("skipped"):
            anomalies.append({
                "kind": "source_failed",
                "source": src,
                "detail": str(info.get("error") or "fetch failed"),
            })

    image_checks = (
        ("characters", "card_image_health", "card"),
        ("characters", "avatar_image_health", "avatar"),
        ("actions", "card_image_health", "card"),
        ("tokens", "card_image_health", "card"),
        ("token_candidates", "card_image_health", "card"),
    )
    for group, health_key, slot in image_checks:
        for row in (batch.get(group) or []):
            if group == "token_candidates" and row.get("decision") == "ignore_non_hand":
                continue
            health = row.get(health_key)
            if isinstance(health, dict) and health.get("ok") is False:
                anomalies.append({
                    "kind": "image_issue",
                    "group": group,
                    "slot": slot,
                    "name": row.get("zh-HANS", ""),
                    "status": str(health.get("status") or "error"),
                    "detail": str(health.get("error") or ""),
                })

    for row in (batch.get("actions") or []):
        if row.get("type") == "Talent" and not str(row.get("character_share_id") or "").strip():
            anomalies.append({"kind": "unbound_talent", "name": row.get("zh-HANS", "")})

    for cand in (batch.get("token_candidates") or []):
        if cand.get("decision") == "ignore_non_hand":
            continue
        cost_str = str(cand.get("cost") or "").strip()
        elem_str = str(cand.get("element") or "").strip()
        if (
            cand.get("source") == "obc_ch234"
            and cost_str not in ("", "0")
            and elem_str == "Same"
            and not cand.get("element_verified")
        ):
            anomalies.append({
                "kind": "unverified_token_element",
                "name": cand.get("zh-HANS", ""),
                "cost": cost_str,
                "element": elem_str,
            })
        missing_langs = [lang for lang in ("en-US", "ja-JP") if not str(cand.get(lang) or "").strip()]
        if missing_langs:
            anomalies.append({
                "kind": "missing_token_translation",
                "name": cand.get("zh-HANS", ""),
                "missing": missing_langs,
            })

    for row in (batch.get("characters") or []):
        zh = str(row.get("zh-HANS") or "").strip()
        zh_short = str(row.get("zh-HANS_short") or "").strip()
        if zh and (not zh_short or zh_short == zh) and ("・" in zh or "·" in zh or len(zh) >= 5):
            anomalies.append({
                "kind": "long_character_name",
                "name": zh,
                "zh-HANS_short": zh_short,
            })
    return anomalies


def build_agent_context(batch):
    ann = batch.get("announcement") or {}
    return {
        "version": batch.get("version", ""),
        "game_version": batch.get("game_version", ""),
        "sources_status": batch.get("sources_status") or {},
        "announcement": {
            "title": ann.get("title", ""),
            "url": ann.get("url", ""),
            "tcg_excerpts": ann.get("tcg_excerpts") or [],
        },
        "new_characters": [
            {
                "zh-HANS": r.get("zh-HANS", ""),
                "zh-HANS_short": r.get("zh-HANS_short", ""),
                "ja-JP": r.get("ja-JP", ""),
                "ja-JP_short": r.get("ja-JP_short", ""),
                "en-US": r.get("en-US", ""),
                "en-US_short": r.get("en-US_short", ""),
                "element": r.get("element", ""),
                "is_monster": r.get("is_monster", "0"),
                "effect_summary": r.get("effect_summary", ""),
            }
            for r in (batch.get("characters") or [])
        ],
        "new_actions": [
            {
                "zh-HANS": r.get("zh-HANS", ""),
                "en-US": r.get("en-US", ""),
                "type": r.get("type", ""),
                "element": r.get("element", ""),
                "cost": r.get("cost", ""),
                "effect_summary": r.get("effect_summary", ""),
            }
            for r in (batch.get("actions") or [])
        ],
        "token_candidates": [
            {
                "zh-HANS": c.get("zh-HANS", ""),
                "en-US": c.get("en-US", ""),
                "ja-JP": c.get("ja-JP", ""),
                "source": c.get("source", ""),
                "parent_name": c.get("parent_name", ""),
                "description": c.get("description", ""),
                "parent_context": c.get("parent_context", ""),
                "type": c.get("type", ""),
                "element": c.get("element", ""),
                "element_verified": bool(c.get("element_verified", False)),
                "enrichment_source": c.get("enrichment_source", ""),
                "obc_tags": c.get("obc_tags") or [],
                "cost": c.get("cost", ""),
                "decision": c.get("decision", "pending"),
                "decision_auto": bool(c.get("decision_auto", False)),
            }
            for c in (batch.get("token_candidates") or [])
        ],
        "old_card_diffs": batch.get("patches") or [],
        "anomalies": _collect_anomalies(batch),
    }


def validate_hints(hints, batch=None):
    if not isinstance(hints, dict):
        raise ValueError("Hints must be a JSON object.")

    def text_field(item, key, limit=None, required=False):
        value = item.get(key)
        if not isinstance(value, str) or (required and not value.strip()) or (limit is not None and len(value) > limit):
            raise ValueError(f"Invalid {key}: expected {'non-empty ' if required else ''}text" + (f" of at most {limit} characters." if limit else "."))

    if "summary_items" in hints:
        items = hints["summary_items"]
        if not isinstance(items, list) or not 1 <= len(items) <= 4:
            raise ValueError("summary_items must contain 1 to 4 items.")
        normalized = []
        for item in items:
            item = {"level": "info", "text": item} if isinstance(item, str) else item
            if not isinstance(item, dict) or item.get("level") not in ("ok", "info", "warn"):
                raise ValueError("Invalid summary_items level.")
            text_field(item, "text", 45, True)
            normalized.append({"level": item["level"], "text": item["text"].strip()})
        hints["summary_items"] = normalized
        if "summary" not in hints:
            hints["summary"] = "；".join(item["text"] for item in normalized)
    text_field(hints, "summary", 200, True)
    decisions = ("include", "ignore_non_hand", "defer_variant")
    for field in ("token_decisions", "patch_decisions"):
        if field not in hints:
            continue
        if not isinstance(hints[field], list):
            raise ValueError(f"{field} must be a list.")
        for item in hints[field]:
            if not isinstance(item, dict):
                raise ValueError(f"Each {field} item must be an object.")
            text_field(item, "reason", 120)
            if field == "token_decisions":
                text_field(item, "name", required=True)
                if item.get("decision") not in decisions:
                    raise ValueError("Invalid token decision.")
                if "group" in item:
                    text_field(item, "group", 60)
            else:
                text_field(item, "id", required=True)
                if not isinstance(item.get("accepted"), bool):
                    raise ValueError("Patch accepted must be a boolean.")
    if "recommended_token_decisions" not in hints and "token_decisions" in hints:
        hints["recommended_token_decisions"] = {item["name"]: item["decision"] for item in hints["token_decisions"]}
    if "recommended_token_decisions" in hints:
        legacy = hints["recommended_token_decisions"]
        if not isinstance(legacy, dict) or any(not name.strip() or decision not in decisions for name, decision in legacy.items()):
            raise ValueError("Invalid recommended_token_decisions mapping.")
    if "alerts" in hints:
        alerts = hints["alerts"]
        if not isinstance(alerts, list) or len(alerts) > 5:
            raise ValueError("alerts must be a list of at most 5 items.")
        for item in alerts:
            if isinstance(item, str):
                item = {"text": item}
            elif isinstance(item, dict):
                text_field(item, "id", required=True)
            else:
                raise ValueError("Each alert must be text or an object.")
            text_field(item, "text", 100)
    if batch is not None:
        valid_tokens = {
            str(c.get("zh-HANS") or "").strip()
            for c in (batch.get("token_candidates") or [])
            if str(c.get("zh-HANS") or "").strip()
        }
        valid_patches = {
            str(p.get("id") or "").strip()
            for p in (batch.get("patches") or [])
            if str(p.get("id") or "").strip()
        }
        for item in (hints.get("token_decisions") or []):
            name = item["name"].strip()
            if name not in valid_tokens:
                raise ValueError(f"Unknown token_decisions name not in batch token_candidates: {name!r}")
        for name in (hints.get("recommended_token_decisions") or {}):
            if name.strip() not in valid_tokens:
                raise ValueError(f"Unknown recommended_token_decisions name not in batch token_candidates: {name!r}")
        for item in (hints.get("patch_decisions") or []):
            pid = item["id"].strip()
            if pid not in valid_patches:
                raise ValueError(f"Unknown patch_decisions id not in batch patches: {pid!r}")
    return hints


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", help="Batch version label (e.g. v7.3)")
    parser.add_argument("--updates-dir", type=Path)
    parser.add_argument("--write-hints", type=str, help="Optional JSON file path (or '-' for stdin) to save as review_hints.json")
    parser.add_argument("--allow-shared-write", action="store_true")
    args = parser.parse_args(argv)

    updates_dir = args.updates_dir or (DEFAULT_UPDATES_ROOT / normalize_batch_version(args.version))
    batch = load_batch(updates_dir)
    if batch is None:
        print(f"Error: batch.json not found in {updates_dir}", file=sys.stderr)
        return 1

    if args.write_hints:
        try:
            if args.write_hints == "-":
                raw = sys.stdin.read().lstrip("\ufeff")
            else:
                raw = Path(args.write_hints).read_text(encoding="utf-8-sig")
            hints = validate_hints(json.loads(raw), batch=batch)
        except (ValueError, OSError) as exc:
            print(f"Invalid review hints: {exc}", file=sys.stderr)
            return 1
        dest = check_write(Path(updates_dir) / "review_hints.json", args.allow_shared_write)
        save_json_atomic(dest, hints)
        print(f"Saved Agent review hints to {dest}")
        return 0

    print(json.dumps(build_agent_context(batch), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
