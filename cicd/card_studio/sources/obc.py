"""MiHoYo OBC Wiki (channel 231) adapter for 420x720 lossless PNG art and incremental tokens."""

import json
import re

from ..rules import normalize_name, recommend_snapshot_top
from ..yatta_mapping import OBC_TYPE_TAG_MAP
from .http_utils import fetch_json

OBC_CHANNEL_URL = (
    "https://api-static.mihoyo.com/common/blackboard/ys_obc/v1/home/content/list"
    "?app_sn=ys_obc&channel_id=231"
)
OBC_HEADERS = {"Referer": "https://baike.mihoyo.com/"}
COST_TAG_RE = re.compile(r"花费/花费(\d+)")


def _parse_filter_tags(item):
    ext = item.get("ext")
    if isinstance(ext, str) and ext:
        try:
            ext = json.loads(ext)
        except Exception:
            ext = {}
    if not isinstance(ext, dict):
        return []
    for channel_key in ("c_234", "c_233", "c_235"):
        section = ext.get(channel_key)
        if not isinstance(section, dict):
            continue
        raw_text = (section.get("filter") or {}).get("text", [])
        if isinstance(raw_text, str):
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, list):
                    return parsed
            except Exception:
                return []
        if isinstance(raw_text, list):
            return raw_text
    return []


def fetch_obc_catalog(json_getter=fetch_json):
    """Fetch OBC TCG card gallery channels 233 (chars), 234 (actions/tokens), 235 (monsters)."""
    payload = json_getter(OBC_CHANNEL_URL, headers=OBC_HEADERS)
    if not payload or payload.get("retcode") != 0:
        raise RuntimeError(f"OBC API returned unexpected response: {(payload or {}).get('retcode')}")
    root_list = (payload.get("data") or {}).get("list") or []
    children = (root_list[0].get("children") or []) if root_list else []
    channels = {ch.get("id"): ch.get("list") or [] for ch in children}

    def _normalize_entries(raw_items):
        out = []
        for item in raw_items:
            cid = str(item.get("content_id") or "")
            title = str(item.get("title") or "").strip()
            norm = normalize_name(title, strip_obc_suffix=True)
            tags = _parse_filter_tags(item)
            out.append({
                "content_id": cid,
                "title": title,
                "norm_name": norm,
                "icon_url": item.get("icon") or "",
                "tags": tags,
            })
        return out

    chars = _normalize_entries(channels.get(233, []) + channels.get(235, []))
    actions = _normalize_entries(channels.get(234, []))
    char_by_name = {entry["norm_name"]: entry for entry in chars if entry["norm_name"]}
    action_by_name = {}
    for entry in actions:
        if entry["norm_name"] and entry["norm_name"] not in action_by_name:
            action_by_name[entry["norm_name"]] = entry

    return {
        "characters": chars,
        "actions": actions,
        "char_by_name": char_by_name,
        "action_by_name": action_by_name,
        "counts": {"characters": len(chars), "actions": len(actions)},
    }


def _infer_obc_type_and_cost(tags):
    card_type = "Token"
    for tag in tags:
        if tag in OBC_TYPE_TAG_MAP:
            card_type = OBC_TYPE_TAG_MAP[tag]
            break
    cost = "0"
    for tag in tags:
        match = COST_TAG_RE.fullmatch(tag)
        if match:
            cost = match.group(1)
            break
    return card_type, cost


def _is_obc_noise(tags):
    """Filter deterministic non-hand OBC entries (empty-tag passives, auto-chess, adventure sites)."""
    if not tags:
        return True, "empty_tags_passive"
    if "特殊模式/自行巧局" in tags:
        return True, "auto_chess_mode"
    if "标签/场地" in tags and "类型/支援牌" in tags:
        return True, "adventure_location"
    return False, ""


def find_incremental_token_candidates(
    obc_catalog,
    existing_action_names,
    existing_token_names,
    batch_action_names,
    triage_data=None,
):
    """Find untriaged OBC ch234 cards not yet in local actions/tokens or batch actions."""
    if not obc_catalog:
        return [], 0
    triage_data = triage_data or {}
    ignored = set((triage_data.get("ignored_non_hand") or {}).keys())
    deferred = set((triage_data.get("deferred_variants") or {}).keys())
    known_names = set(existing_action_names) | set(existing_token_names) | set(batch_action_names)

    candidates = []
    filtered_noise_count = 0
    for entry in obc_catalog.get("actions", []):
        cid = entry["content_id"]
        if cid in ignored or cid in deferred:
            continue
        if entry["norm_name"] in known_names:
            continue
        is_noise, _ = _is_obc_noise(entry["tags"])
        if is_noise:
            filtered_noise_count += 1
            continue
        card_type, cost_val = _infer_obc_type_and_cost(entry["tags"])
        snap_top, snap_tier, snap_reason = recommend_snapshot_top(card_type, entry["norm_name"])
        candidates.append({
            "source": "obc_ch234",
            "obc_content_id": cid,
            "obc_title": entry["norm_name"],
            "zh-HANS": entry["norm_name"],
            "ja-JP": "",
            "en-US": "",
            "type": card_type,
            "element": "Same",
            "cost": cost_val,
            "snapshot_top": str(snap_top),
            "snapshot_tier": snap_tier,
            "snapshot_reason": snap_reason,
            "icon_name": f"obc_{cid}",
            "obc_icon_url": entry["icon_url"],
            "obc_tags": entry["tags"],
            "decision": "include",
            "decision_auto": True,
        })
    return candidates, filtered_noise_count
