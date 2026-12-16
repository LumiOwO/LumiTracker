"""Deterministic normalization, pre-fill rules, validation, and path guards."""

import re
from pathlib import Path
from PIL import Image

from .yatta_mapping import COST_PROPS

CHAR_HEADERS = [
    "id", "zh-HANS", "zh-HANS_short", "ja-JP", "ja-JP_short",
    "en-US", "en-US_short", "element", "is_monster", "talent_id", "share_id",
]
ACTION_HEADERS = [
    "id", "zh-HANS", "ja-JP", "en-US", "type", "element", "cost", "snapshot_top", "share_id",
]
TOKEN_HEADERS = [
    "id", "zh-HANS", "ja-JP", "en-US", "type", "element", "cost", "snapshot_top",
]
SHARE_HEADERS = ["share_id", "name", "is_character", "internal_id"]
ARTIFACT_HEADERS = ["internal_id", "zh-HANS"]

ARTIFACT_ANCHOR_ID = 104
AVATAR_EXPECTED_SIZE = (256, 256)
CARD_EXPECTED_SIZE = (420, 720)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
WEBP_MAGIC = b"RIFF"

ELLIPSIS_PLACEHOLDER = "\u0000"
COLOR_TAG_RE = re.compile(r"</?color(?:=#[0-9A-Fa-f]{3,8})?>")
OBC_SUFFIX_RE = re.compile(r"【[^】]+】$")
UNKNOWN_PLACEHOLDER_RE = re.compile(r"^Unknown(\d+)$", re.IGNORECASE)

CHARACTER_ELEMENT_OPTIONS = ["Cryo", "Hydro", "Pyro", "Electro", "Anemo", "Geo", "Dendro"]
COST_ELEMENT_OPTIONS = [*CHARACTER_ELEMENT_OPTIONS, "Same", "Any"]
ACTION_TYPE_OPTIONS = [
    "Talent", "Token", "Catalyst", "Bow", "Claymore", "Polearm", "Sword", "Artifact",
    "Technique", "Location", "Companion", "Item", "ArcaneLegend", "Transfiguration",
    "Resonance", "Event", "Food",
]
ELEMENT_LABELS_ZH = {
    "Cryo": "冰", "Hydro": "水", "Pyro": "火", "Electro": "雷", "Anemo": "风",
    "Geo": "岩", "Dendro": "草", "Same": "同色", "Any": "任意",
}
ACTION_TYPE_LABELS_ZH = {
    "Talent": "天赋", "Token": "衍生牌", "Catalyst": "法器", "Bow": "弓", "Claymore": "大剑",
    "Polearm": "长柄武器", "Sword": "单手剑", "Artifact": "圣遗物", "Technique": "特技",
    "Location": "场地", "Companion": "伙伴", "Item": "道具", "ArcaneLegend": "秘传",
    "Transfiguration": "元素幻变", "Resonance": "元素共鸣", "Event": "事件", "Food": "料理",
}
ALLOWED_ELEMENTS = set(CHARACTER_ELEMENT_OPTIONS)
ALLOWED_COST_ELEMENTS = set(COST_ELEMENT_OPTIONS)
ALLOWED_ACTION_TYPES = set(ACTION_TYPE_OPTIONS)
WEAPON_TYPES = {"Bow", "Catalyst", "Claymore", "Polearm", "Sword"}


def check_write(path, allow_shared_write=False):
    resolved = Path(path).resolve()
    if not allow_shared_write and "_shared" in [part.lower() for part in resolved.parts]:
        raise PermissionError("Refusing shared output without --allow-shared-write: " + str(path))
    return resolved


def normalize_name(name, strip_obc_suffix=False):
    """Idempotently normalize punctuation differences across APIs and local CSVs."""
    if not name:
        return ""
    text = COLOR_TAG_RE.sub("", str(name)).strip()
    if strip_obc_suffix:
        text = OBC_SUFFIX_RE.sub("", text).strip()
    text = text.replace("…", ELLIPSIS_PLACEHOLDER)
    text = text.replace("...", ELLIPSIS_PLACEHOLDER)
    text = text.replace("···", ELLIPSIS_PLACEHOLDER)
    text = text.replace("·", "・")
    text = text.replace(ELLIPSIS_PLACEHOLDER, "···")
    return text


def is_unknown_placeholder(name):
    match = UNKNOWN_PLACEHOLDER_RE.fullmatch((name or "").strip())
    return int(match.group(1)) if match else None


def parse_yatta_cost(props):
    """Map Yatta GCG props dict to LumiTracker (element, cost) tuple."""
    props = props or {}
    elem_costs = [
        (COST_PROPS[prop], int(val))
        for prop, val in props.items()
        if prop in COST_PROPS and prop != "GCG_COST_DICE_VOID"
    ]
    void_cost = int(props.get("GCG_COST_DICE_VOID", 0) or 0)
    if elem_costs and void_cost:
        return elem_costs[0][0], f"{elem_costs[0][1]},{void_cost}"
    if elem_costs:
        return elem_costs[0][0], str(elem_costs[0][1])
    if void_cost:
        return "Any", str(void_cost)
    return "Same", "0"


def apply_name_short_defaults(row):
    """Fill blank character _short names by copying the corresponding full name."""
    for lang in ("zh-HANS", "ja-JP", "en-US"):
        short_key = f"{lang}_short"
        if not str(row.get(short_key) or "").strip():
            row[short_key] = str(row.get(lang) or "").strip()
    return row


SNAPSHOT_RULES = {
    "defaults": {
        "Artifact": 200, "Weapon": 180, "Bow": 180, "Catalyst": 180,
        "Claymore": 180, "Polearm": 180, "Sword": 180, "Transfiguration": 180,
        "Companion": 120, "Location": 165, "Technique": 165, "Food": 70,
    },
    "fallback": 250,
    "resonance": [
        {"contains": "交织之", "top": 250},
        {"contains": "与", "not_startswith": "元素共鸣", "top": 70},
        {"contains": "", "top": 165},
    ],
}


def recommend_snapshot_top(card_type, zh_name=""):
    """Return (snapshot_top, tier, reason) from verified historical card rules."""
    card_type = str(card_type or "").strip()
    zh_name = str(zh_name or "").strip()
    if card_type == "Artifact":
        return 200, 1, "Artifact (100% = 200)"
    if card_type == "Weapon" or card_type in WEAPON_TYPES:
        return 180, 1, f"Weapon/{card_type} (100% = 180)"
    if card_type == "Transfiguration":
        return 180, 1, "Transfiguration (100% = 180)"
    if card_type == "Item":
        return 250, 1, "Item (100% = 250)"
    if card_type == "Resonance":
        for rule in SNAPSHOT_RULES["resonance"]:
            if rule["contains"] in zh_name and not (rule.get("not_startswith") and zh_name.startswith(rule["not_startswith"])):
                return rule["top"], 1, "Resonance rule"
    if card_type == "Food":
        return SNAPSHOT_RULES["defaults"][card_type], 2, "Food default"
    if card_type == "Companion":
        return 120, 3, "Companion (upper-torso default 120, inspect)"
    if card_type in ("Location", "Technique"):
        return SNAPSHOT_RULES["defaults"][card_type], 3, f"{card_type} default"
    return 250, 3, f"{card_type or 'Card'} (visual crop inspection recommended)"


def string_to_variable_name(text):
    """Mirror build_database.py enum identifier normalization exactly."""
    cleaned = str(text or "").replace("'", "")
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", cleaned)
    return "".join(word.capitalize() for word in cleaned.split())


def check_enum_collisions(existing_en_names, new_en_items, kind="action"):
    """Detect invalid or colliding C#/Python enum identifiers before build_database."""
    errors = []
    seen = {}
    for idx, name in enumerate(existing_en_names):
        ident = string_to_variable_name(name)
        if ident:
            seen[ident] = f"existing {kind}[{idx}] '{name}'"
    for label, name in new_en_items:
        ident = string_to_variable_name(name)
        if not ident or not ident[0].isalpha():
            errors.append(f"Invalid {kind} enum identifier '{ident}' from en-US '{name}' ({label})")
            continue
        if ident in seen:
            errors.append(f"Duplicate {kind} enum identifier '{ident}' for {label} (conflicts with {seen[ident]})")
        else:
            seen[ident] = f"{label} '{name}'"
    return errors


def plan_artifacts_order(existing_artifacts, new_artifacts, anchor_id=ARTIFACT_ANCHOR_ID):
    """Pre-insert new artifacts immediately before anchor 104 (Echoes of Breaking Frost)."""
    base = [
        {"internal_id": int(row["internal_id"]), "zh-HANS": row["zh-HANS"], "is_new": False}
        for row in existing_artifacts
    ]
    insert_at = next((idx for idx, row in enumerate(base) if row["internal_id"] == anchor_id), len(base))
    new_entries = [
        {
            "internal_id": row.get("planned_internal_id"),
            "temp_key": row.get("temp_key") or row.get("icon_name") or row["zh-HANS"],
            "share_id": str(row.get("share_id") or ""),
            "zh-HANS": row["zh-HANS"],
            "is_new": True,
        }
        for row in new_artifacts
    ]
    return base[:insert_at] + new_entries + base[insert_at:]


def inspect_image_health(image_path, kind="card"):
    """Validate new-card PNG magic, dimensions, and avatar alpha channel."""
    path = Path(image_path)
    if not path.is_file():
        return {"ok": False, "status": "missing", "error": f"File not found: {path.name}"}
    try:
        magic = path.read_bytes()[:12]
    except OSError as exc:
        return {"ok": False, "status": "error", "error": str(exc)}
    if magic[:4] == WEBP_MAGIC and magic[8:12] == b"WEBP":
        return {"ok": False, "status": "webp", "format": "WEBP", "error": "WebP-disguised .png file"}
    if not magic.startswith(PNG_MAGIC):
        return {"ok": False, "status": "invalid", "error": "Not a valid PNG file"}
    try:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            img.load()
            width, height = img.size
            mode = img.mode
            fmt = img.format
    except Exception as exc:
        return {"ok": False, "status": "invalid", "error": str(exc)}

    expected = AVATAR_EXPECTED_SIZE if kind == "avatar" else CARD_EXPECTED_SIZE
    warnings = []
    if (width, height) != expected:
        warnings.append(f"Expected {expected[0]}x{expected[1]}, got {width}x{height}")
    has_alpha = mode in ("RGBA", "LA") or ("A" in mode)
    if kind == "avatar" and width != height:
        return {
            "ok": False,
            "status": "non_square",
            "format": fmt,
            "width": width,
            "height": height,
            "mode": mode,
            "has_alpha": has_alpha,
            "error": f"Avatar must be square, got {width}x{height}",
        }
    if kind == "avatar" and not has_alpha:
        warnings.append("Avatar PNG has no alpha channel")
    return {
        "ok": True,
        "status": "warn" if warnings else "ok",
        "format": fmt,
        "width": width,
        "height": height,
        "mode": mode,
        "has_alpha": has_alpha,
        "warnings": warnings,
    }


def normalize_batch_version(version_label):
    """Normalize numeric version labels like '7.2' or 'V7.2' to 'v7.2'; keep named labels verbatim."""
    text = str(version_label or "").strip()
    if re.fullmatch(r"[vV]?\d+(?:\.\d+)*", text):
        return "v" + text.lstrip("vV")
    return text


def extract_game_version_label(version_label):
    """Strip leading 'v' from batch version labels like 'v7.3' -> '7.3'."""
    text = str(version_label or "").strip()
    if re.fullmatch(r"[vV]\d+(?:\.\d+)*", text):
        return text[1:]
    return text


def talent_character_yatta_id(talent_yatta_id):
    """Derive 4-digit character Yatta ID from a 6-digit talent ID (2<char_id><slot>)."""
    tid = str(talent_yatta_id or "").strip()
    if len(tid) == 6 and tid.startswith("2") and tid.isdigit():
        return tid[1:-1]
    return ""
