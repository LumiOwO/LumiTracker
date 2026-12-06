"""MiHoYo Card Square (/roles) adapter for 256x256 character avatars and 420x720 cards."""

from ..rules import normalize_name
from .http_utils import fetch_json

CARDSQUARE_ROLES_URL = "https://api-takumi.mihoyo.com/event/cardsquare/roles"
CARDSQUARE_HEADERS = {
    "Referer": "https://webstatic.mihoyo.com/",
    "Origin": "https://webstatic.mihoyo.com",
}


def fetch_roles_index(json_getter=fetch_json):
    """Return {'by_id': {...}, 'by_name': {...}, 'count': N} from MiHoYo Card Square."""
    payload = json_getter(CARDSQUARE_ROLES_URL, headers=CARDSQUARE_HEADERS)
    if not payload or payload.get("retcode") != 0:
        raise RuntimeError(f"Card Square API returned unexpected response: {(payload or {}).get('retcode')}")
    roles = (payload.get("data") or {}).get("roles") or []
    by_id = {}
    by_name = {}
    for item in roles:
        basic = item.get("basic") or {}
        item_id = str(basic.get("item_id") or "").strip()
        name = normalize_name(basic.get("name", ""))
        entry = {
            "item_id": item_id,
            "name": name,
            "card_url": basic.get("icon") or "",
            "avatar_url": basic.get("icon_small") or "",
        }
        if item_id:
            by_id[item_id] = entry
        if name:
            by_name[name] = entry
    return {"by_id": by_id, "by_name": by_name, "count": len(roles)}


def lookup_role(index, yatta_id="", zh_name=""):
    if not index:
        return None
    if yatta_id and str(yatta_id) in index.get("by_id", {}):
        return index["by_id"][str(yatta_id)]
    key = normalize_name(zh_name)
    if key and key in index.get("by_name", {}):
        return index["by_name"][key]
    return None
