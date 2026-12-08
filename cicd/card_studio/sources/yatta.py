"""Yatta GCG API adapter: trilingual metadata, detail tokens, and 0-FP old-card diff."""

import concurrent.futures
import html
import re

from ..rules import (
    apply_name_short_defaults,
    normalize_name,
    parse_yatta_cost,
    recommend_snapshot_top,
)
from ..yatta_mapping import COST_PROPS, ELEMENT_TAGS, MONSTER_TAGS, TYPE_TAGS
from .http_utils import fetch_json

YATTA_API_BASE = "https://gi.yatta.moe/api/v2"
YATTA_ICON_BASE = "https://gi.yatta.moe/assets/UI/gcg"


def strip_markup(text, lookup=None, preserve_newlines=False):
    def replace_parameter(match):
        key, _, fallback = match.group(1).partition("|")
        if key in (lookup or {}):
            return str(lookup[key])
        if key.startswith("D__KEY__"):
            return {"D__KEY__DAMAGE": "?", "D__KEY__ELEMENT": "元素伤害"}.get(key, "")
        return fallback or key

    text = html.unescape(str(text if text is not None else ""))
    text = re.sub(r"\$\[([^\]]*)\]", replace_parameter, text)
    text = text.replace("\\n", "\n").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"<br\s*/?>|</(?:p|div|li|h[1-6])>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]*>", "", text)
    text = re.sub(r"\{SPRITE_PRESET#[^}]*\}", "", text)
    text = "\n".join(" ".join(line.split()) for line in text.splitlines()) if preserve_newlines else " ".join(text.split())
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[^\S\n]+([，。；：！？、])", r"\1", text)
    return re.sub(r"([，。；：！？、])[^\S\n]+", r"\1", text).strip()


def detail_lookup(detail, chs_catalog=None, detail_id=None):
    lookup = {}
    for cid, entry in (chs_catalog or {}).items():
        name = strip_markup(entry.get("name"))
        if name:
            lookup.update({f"A{cid}": name, f"C{cid}": name})
    cid = detail_id or detail.get("id")
    if cid and detail.get("name"):
        lookup[f"A{cid}"] = strip_markup(detail["name"], lookup)
    for key, entry in (detail.get("dictionary") or {}).items():
        if isinstance(entry, dict) and entry.get("name"):
            lookup[key] = strip_markup(entry["name"], lookup)
    params = {}
    for field in ("dictionary", "talent"):
        for entry in (detail.get(field) or {}).values():
            if isinstance(entry, dict):
                params.update({key: value for key, value in (entry.get("params") or {}).items() if not key.startswith("D__KEY__")})
    for key, value in params.items():
        lookup[key] = strip_markup(value, {**lookup, **params})
    return lookup


def node_lookup(node, lookup=None):
    params = node.get("params") or {}
    combined = {**(lookup or {}), **params}
    return {**(lookup or {}), **{key: strip_markup(value, combined) for key, value in params.items()}}


def node_description(node, lookup=None, preserve_newlines=False):
    for field in ("description", "desc", "effect"):
        value = node.get(field)
        if isinstance(value, str) and value.strip():
            return strip_markup(value, node_lookup(node, lookup), preserve_newlines)
    return ""


def detail_summary(detail, limit=400, lookup=None, preserve_newlines=False, skip_root_name=False):
    """Read effect fields only; dictionary entries are summarized separately."""
    parts = []
    root_name = strip_markup((detail or {}).get("name"), lookup) if skip_root_name else ""

    def collect(value, scoped, include_name=True):
        if isinstance(value, str):
            clean = strip_markup(value, scoped, preserve_newlines)
            if clean and clean not in parts:
                parts.append(clean)
        elif isinstance(value, list):
            for item in value:
                collect(item, scoped)
        elif isinstance(value, dict):
            scoped = node_lookup(value, scoped)
            if include_name:
                name = strip_markup(value.get("name"), scoped)
                if name and name != root_name:
                    collect(name, scoped)
            collect(node_description(value, scoped, preserve_newlines), scoped)
            for key, item in value.items():
                if key not in ("params", "dictionary", "tags", "props", "cost", "story", "relatedEntries") and isinstance(item, (dict, list)):
                    collect(item, scoped)

    collect(detail or {}, lookup, False)
    return ("\n" if preserve_newlines else " ").join(parts)[:limit]


def card_details(detail, lookup, character=False):
    tags = detail.get("tags") or {}
    story = detail.get("story") or {}
    result = {
        "tags": [strip_markup(tag.get("name", "") if isinstance(tag, dict) else tag, lookup) for tag in (tags.values() if isinstance(tags, dict) else tags)],
        "story_title": strip_markup(detail.get("storyTitle") or detail.get("story_title") or story.get("title"), lookup),
        "story_detail": strip_markup(detail.get("storyDetail") or detail.get("story_detail") or story.get("detail"), lookup, True),
    }
    if character:
        props = detail.get("props") or {}
        result.update(hp=detail.get("hp", props.get("GCG_PROP_HP")), energy=detail.get("energy", props.get("GCG_PROP_ENERGY")), skills=[])
        skills = detail.get("talent") or detail.get("skills") or {}
        for skill in (skills.values() if isinstance(skills, dict) else skills):
            if isinstance(skill, dict):
                scoped = node_lookup(skill, lookup)
                raw_tag = skill.get("tag")
                if not raw_tag:
                    stags = skill.get("tags") or {}
                    raw_tag = next(iter(stags.values()), "") if isinstance(stags, dict) else (stags[0] if isinstance(stags, list) and stags else "")
                result["skills"].append({"tag": strip_markup(raw_tag, scoped), "name": strip_markup(skill.get("name"), scoped), "description": node_description(skill, scoped, True)})
    else:
        result["description"] = detail_summary(detail, limit=None, lookup=lookup, preserve_newlines=True, skip_root_name=True)
    return result


def icon_url(icon_name):
    return f"{YATTA_ICON_BASE}/{icon_name}.png" if icon_name else ""


def fetch_bulk_all_langs(json_getter=fetch_json):
    """Fetch CHS, EN, and JP bulk GCG catalogs in parallel."""
    langs = ("chs", "en", "jp")
    result = {}

    def _one(lang):
        data = json_getter(f"{YATTA_API_BASE}/{lang}/gcg")
        return lang, (data or {}).get("data", {}).get("items", {})

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        for lang, items in pool.map(_one, langs):
            result[lang] = items or {}
    return result


def fetch_detail_items(card_ids, langs=("chs", "en", "jp"), json_getter=fetch_json):
    """Fetch per-card detail JSONs in parallel for both new characters and new actions."""
    tasks = [(str(cid), lang) for cid in card_ids for lang in langs]
    details = {}
    if not tasks:
        return details

    def _one(pair):
        cid, lang = pair
        try:
            data = json_getter(f"{YATTA_API_BASE}/{lang}/gcg/{cid}")
            return cid, lang, (data or {}).get("data")
        except Exception:
            return cid, lang, None

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for cid, lang, payload in pool.map(_one, tasks):
            if payload:
                details[(cid, lang)] = payload
    return details


def _parse_character_row(cid, chs_info, en_info, jp_info):
    tags = chs_info.get("tags") or {}
    element = ""
    for tag in tags:
        if tag in ELEMENT_TAGS:
            element = ELEMENT_TAGS[tag]
            break
    is_monster = "1" if any(tag in tags for tag in MONSTER_TAGS) else "0"
    icon = chs_info.get("icon", "")
    row = {
        "yatta_id": str(cid),
        "zh-HANS": normalize_name(chs_info.get("name", "")),
        "zh-HANS_short": "",
        "ja-JP": normalize_name((jp_info or {}).get("name", "")),
        "ja-JP_short": "",
        "en-US": ((en_info or {}).get("name", "") or "").strip(),
        "en-US_short": "",
        "element": element,
        "is_monster": is_monster,
        "share_id": "",
        "icon_name": icon,
        "avatar_name": f"avatar_{icon}" if icon else "",
    }
    return apply_name_short_defaults(row)


def _parse_action_row(cid, chs_info, en_info, jp_info):
    tags = chs_info.get("tags") or {}
    card_type = ""
    for tag in tags:
        if tag in TYPE_TAGS:
            card_type = TYPE_TAGS[tag]
            break
    if not card_type:
        card_type = "Event"
    cost_elem, cost_val = parse_yatta_cost(chs_info.get("props"))
    zh_name = normalize_name(chs_info.get("name", ""))
    snap_top, snap_tier, snap_reason = recommend_snapshot_top(card_type, zh_name)
    return {
        "yatta_id": str(cid),
        "zh-HANS": zh_name,
        "ja-JP": normalize_name((jp_info or {}).get("name", "")),
        "en-US": ((en_info or {}).get("name", "") or "").strip(),
        "type": card_type,
        "element": cost_elem,
        "cost": cost_val,
        "snapshot_top": str(snap_top),
        "snapshot_tier": snap_tier,
        "snapshot_reason": snap_reason,
        "share_id": "",
        "character_share_id": "",
        "icon_name": chs_info.get("icon", ""),
    }


def extract_detail_token_candidates(card_ids, detail_data, existing_token_names, existing_action_names, chs_catalog=None):
    """Extract NON_DISCOVERABLE C-entries from both action AND character Yatta detail dictionaries."""
    candidates = []
    seen_names = set(existing_token_names) | set(existing_action_names)
    for cid in card_ids:
        chs_detail = detail_data.get((str(cid), "chs"))
        if not chs_detail:
            continue
        parent_name = normalize_name(chs_detail.get("name", ""))
        lookup = detail_lookup(chs_detail, chs_catalog, cid)
        parent_is_blessing = "GCG_TAG_CARD_BLESSING" in (chs_detail.get("tags") or {})
        dictionary = chs_detail.get("dictionary") or {}
        for key, entry in dictionary.items():
            if not key.startswith("C"):
                continue
            tags = entry.get("tags") or {}
            if "GCG_TAG_NON_DISCOVERABLE" not in tags:
                continue
            zh_name = normalize_name(entry.get("name", ""))
            if not zh_name or zh_name in seen_names:
                continue
            seen_names.add(zh_name)
            cost_elem, cost_val = parse_yatta_cost(entry.get("cost"))
            token_type = "Transfiguration" if parent_is_blessing else "Token"
            if "GCG_TAG_VEHICLE" in tags:
                token_type = "Technique"
            snap_top, snap_tier, snap_reason = recommend_snapshot_top(token_type, zh_name)
            en_entry = ((detail_data.get((str(cid), "en")) or {}).get("dictionary") or {}).get(key) or {}
            jp_entry = ((detail_data.get((str(cid), "jp")) or {}).get("dictionary") or {}).get(key) or {}
            candidates.append({
                "source": "yatta_detail",
                "parent_yatta_id": str(cid),
                "parent_name": parent_name,
                "description": detail_summary(entry, 300, lookup, preserve_newlines=True),
                "parent_context": detail_summary(chs_detail, lookup=lookup),
                "dict_key": key,
                "zh-HANS": zh_name,
                "ja-JP": normalize_name(jp_entry.get("name", "")),
                "en-US": (en_entry.get("name", "") or "").strip(),
                "type": token_type,
                "element": cost_elem,
                "cost": cost_val,
                "snapshot_top": str(snap_top),
                "snapshot_tier": snap_tier,
                "snapshot_reason": snap_reason,
                "icon_name": f"token_{key}",
                "decision": "include",
                "decision_auto": True,
            })
    return candidates


def compute_existing_card_diffs(existing_characters, existing_actions, bulk_by_lang):
    """Compare local existing CSV rows against live Yatta catalog for cost/element/name changes."""
    chs_items = bulk_by_lang.get("chs") or {}
    en_items = bulk_by_lang.get("en") or {}
    jp_items = bulk_by_lang.get("jp") or {}
    by_name = {normalize_name(info.get("name", "")): (cid, info) for cid, info in chs_items.items()}
    patches = []

    for row in existing_actions:
        name_key = normalize_name(row.get("zh-HANS", ""))
        hit = by_name.get(name_key)
        if not hit:
            continue
        cid, info = hit
        if "action" not in str(info.get("type", "")).lower():
            continue
        y_elem, y_cost = parse_yatta_cost(info.get("props"))
        if str(row.get("element", "")).strip() != y_elem:
            patches.append({
                "id": f"action:{row['id']}:element",
                "card_kind": "action",
                "internal_id": int(row["id"]),
                "zh-HANS": row["zh-HANS"],
                "field": "element",
                "old_value": row.get("element", ""),
                "new_value": y_elem,
                "accepted": True,
            })
        if str(row.get("cost", "")).strip() != y_cost:
            patches.append({
                "id": f"action:{row['id']}:cost",
                "card_kind": "action",
                "internal_id": int(row["id"]),
                "zh-HANS": row["zh-HANS"],
                "field": "cost",
                "old_value": row.get("cost", ""),
                "new_value": y_cost,
                "accepted": True,
            })
        for lang_key, lang_items in (("en-US", en_items), ("ja-JP", jp_items)):
            remote_name = (lang_items.get(cid) or {}).get("name", "")
            if lang_key == "ja-JP":
                remote_name = normalize_name(remote_name)
            else:
                remote_name = str(remote_name or "").strip()
            local_name = str(row.get(lang_key, "")).strip()
            if remote_name and local_name and remote_name != local_name:
                patches.append({
                    "id": f"action:{row['id']}:{lang_key}",
                    "card_kind": "action",
                    "internal_id": int(row["id"]),
                    "zh-HANS": row["zh-HANS"],
                    "field": lang_key,
                    "old_value": local_name,
                    "new_value": remote_name,
                    "accepted": False,
                })

    for row in existing_characters:
        name_key = normalize_name(row.get("zh-HANS", ""))
        hit = by_name.get(name_key)
        if not hit:
            continue
        cid, info = hit
        if "character" not in str(info.get("type", "")).lower():
            continue
        tags = info.get("tags") or {}
        y_elem = next((ELEMENT_TAGS[t] for t in tags if t in ELEMENT_TAGS), "")
        if y_elem and str(row.get("element", "")).strip() != y_elem:
            patches.append({
                "id": f"character:{row['id']}:element",
                "card_kind": "character",
                "internal_id": int(row["id"]),
                "zh-HANS": row["zh-HANS"],
                "field": "element",
                "old_value": row.get("element", ""),
                "new_value": y_elem,
                "accepted": True,
            })

    return patches


def discover_new_cards(existing_names, bulk_by_lang, json_getter=fetch_json):
    """Identify new characters/actions, fill missing lang details, and extract sub-card tokens."""
    chs_items = dict(bulk_by_lang.get("chs") or {})
    en_items = dict(bulk_by_lang.get("en") or {})
    jp_items = dict(bulk_by_lang.get("jp") or {})

    new_ids = [
        cid for cid, info in chs_items.items()
        if normalize_name(info.get("name", "")) not in existing_names
    ]

    # Fill bulk lag for EN/JP via per-card detail endpoints.
    for lang, items in (("en", en_items), ("jp", jp_items)):
        missing = [cid for cid in new_ids if cid not in items]
        if missing:
            fetched = fetch_detail_items(missing, langs=(lang,), json_getter=json_getter)
            for cid in missing:
                if (cid, lang) in fetched:
                    items[cid] = fetched[(cid, lang)]

    characters = []
    actions = []
    other_tokens = []
    for cid in new_ids:
        chs_info = chs_items[cid]
        en_info = en_items.get(cid, {})
        jp_info = jp_items.get(cid, {})
        raw_type = str(chs_info.get("type", "")).lower()
        if "character" in raw_type:
            characters.append(_parse_character_row(cid, chs_info, en_info, jp_info))
        elif "action" in raw_type:
            actions.append(_parse_action_row(cid, chs_info, en_info, jp_info))
        else:
            row = _parse_action_row(cid, chs_info, en_info, jp_info)
            row["type"] = row["type"] or "Token"
            other_tokens.append(row)

    # Fetch detail APIs for BOTH new characters AND new actions to catch skill-created tokens.
    detail_ids = [c["yatta_id"] for c in characters] + [a["yatta_id"] for a in actions]
    details = fetch_detail_items(detail_ids, langs=("chs", "en", "jp"), json_getter=json_getter)
    for row in characters + actions:
        detail = details.get((row["yatta_id"], "chs")) or chs_items[row["yatta_id"]]
        lookup = detail_lookup(detail, chs_items, row["yatta_id"])
        row["effect_summary"] = detail_summary(detail, lookup=lookup)
        row["card_details"] = card_details(detail, lookup, row in characters)
    new_api_snapshot = {
        "chs": {cid: chs_items[cid] for cid in new_ids},
        "en": {cid: en_items.get(cid) for cid in new_ids},
        "jp": {cid: jp_items.get(cid) for cid in new_ids},
    }
    return characters, actions, other_tokens, details, new_api_snapshot
