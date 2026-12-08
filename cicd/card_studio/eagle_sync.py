"""Optional Eagle Local API (localhost:41595) dynamic mirror sync with dry-run & dedup."""

import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

from .batch import read_csv_rows
from .rules import normalize_name

DEFAULT_EAGLE_BASE = "http://127.0.0.1:41595"
ROOT_FOLDER_NAME = "七圣"


class EagleClient:
    def __init__(self, base_url=DEFAULT_EAGLE_BASE, token=None, timeout=3):
        self.base_url = base_url.rstrip("/")
        self.token = token if token is not None else os.environ.get("EAGLE_API_TOKEN", "")
        self.timeout = timeout

    def _url(self, endpoint, params=None):
        query = dict(params or {})
        if self.token:
            query["token"] = self.token
        url = f"{self.base_url}/api/{endpoint.lstrip('/')}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        return url

    def get_json(self, endpoint, params=None):
        req = urllib.request.Request(self._url(endpoint, params), method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def post_json(self, endpoint, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self._url(endpoint),
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=max(self.timeout, 15)) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def probe_online(self):
        """Fast reachability-only probe using a single application/info request."""
        try:
            info = self.get_json("application/info")
            return {
                "reachable": True,
                "version": (info.get("data") or {}).get("version", ""),
            }
        except Exception as exc:
            return {"reachable": False, "error": str(exc)}

    def probe_status(self):
        try:
            info = self.get_json("application/info")
            folders = self.get_json("folder/list")
            folder_map = resolve_tcg_folders(folders.get("data") or [])
            return {
                "reachable": True,
                "version": (info.get("data") or {}).get("version", ""),
                "folders": folder_map,
            }
        except Exception as exc:
            return {"reachable": False, "error": str(exc), "folders": {}}

    def list_folder_item_names(self, folder_id):
        names = set()
        offset = 0
        limit = 500
        while True:
            resp = self.get_json("item/list", {"folders": folder_id, "limit": limit, "offset": offset})
            items = resp.get("data") or []
            for item in items:
                if item.get("name"):
                    names.add(str(item["name"]))
            if len(items) < limit:
                break
            offset += limit
        return names

    def add_items_from_paths(self, folder_id, items):
        return self.post_json("item/addFromPaths", {"folderId": folder_id, "items": items})


def resolve_tcg_folders(folder_tree, root_name=ROOT_FOLDER_NAME):
    """Dynamically resolve folder IDs for 七圣/{characters,avatars,actions,actions/tokens}."""
    root = next((node for node in folder_tree if node.get("name") == root_name), None)
    if not root:
        return {}
    resolved = {"root": root["id"]}
    for child in root.get("children") or []:
        name = child.get("name")
        if name in ("characters", "avatars", "actions"):
            resolved[name] = child["id"]
        if name == "actions":
            for grand in child.get("children") or []:
                if grand.get("name") == "tokens":
                    resolved["tokens"] = grand["id"]
    return resolved


def collect_cards_assets(cards_dir):
    """Collect expected local PNG paths matching Eagle's exact naming convention."""
    cards_dir = Path(cards_dir).resolve()
    generated = cards_dir / "generated"
    by_folder = {"characters": [], "avatars": [], "actions": [], "tokens": []}

    for row in read_csv_rows(generated / "characters.csv"):
        stem_c = f"character_{row['id']}_{row['zh-HANS']}"
        stem_a = f"avatar_{row['id']}_{row['zh-HANS']}"
        c_path = cards_dir / "characters" / f"{stem_c}.png"
        a_path = cards_dir / "avatars" / f"{stem_a}.png"
        if c_path.is_file():
            by_folder["characters"].append({"name": stem_c, "path": str(c_path)})
        if a_path.is_file():
            by_folder["avatars"].append({"name": stem_a, "path": str(a_path)})

    for row in read_csv_rows(generated / "actions.csv"):
        stem = f"action_{row['id']}_{row['zh-HANS']}"
        path = cards_dir / "actions" / f"{stem}.png"
        if path.is_file():
            by_folder["actions"].append({"name": stem, "path": str(path)})

    for row in read_csv_rows(generated / "tokens.csv"):
        stem = f"token_{row['id']}_{row['zh-HANS']}"
        path = cards_dir / "actions" / "tokens" / f"{stem}.png"
        if path.is_file():
            by_folder["tokens"].append({"name": stem, "path": str(path)})

    return by_folder


def plan_and_sync_eagle(cards_dir, execute=False, client=None, lightweight=False):
    """Compute idempotent Eagle additions; default dry-run performs strictly read-only GETs."""
    if lightweight and not execute:
        probe_client = client or EagleClient(timeout=0.35)
        status = probe_client.probe_online()
        if not status["reachable"]:
            return {
                "ok": True,
                "skipped": True,
                "lightweight": True,
                "reason": f"Eagle is not running or unreachable ({status.get('error', '')}).",
                "planned": {},
                "added": 0,
            }
        return {
            "ok": True,
            "skipped": False,
            "dry_run": True,
            "lightweight": True,
            "eagle_version": status.get("version", ""),
            "planned": {},
            "added": 0,
        }

    client = client or EagleClient()
    status = client.probe_status()
    if not status["reachable"]:
        return {
            "ok": True,
            "skipped": True,
            "reason": f"Eagle is not running or unreachable ({status.get('error', '')}).",
            "planned": {},
            "added": 0,
        }

    folders = status["folders"]
    required = ("characters", "avatars", "actions", "tokens")
    missing_folders = [key for key in required if key not in folders]
    if missing_folders:
        return {
            "ok": False,
            "skipped": False,
            "reason": f"Missing expected Eagle folder(s) under '{ROOT_FOLDER_NAME}': {missing_folders}",
            "folders": folders,
            "planned": {},
            "added": 0,
        }

    local_assets = collect_cards_assets(cards_dir)
    planned = {}
    total_to_add = 0
    for key in required:
        existing_names = client.list_folder_item_names(folders[key])
        existing_norm = {normalize_name(name) for name in existing_names}
        missing = [item for item in local_assets[key] if normalize_name(item["name"]) not in existing_norm]
        planned[key] = {
            "folder_id": folders[key],
            "local_count": len(local_assets[key]),
            "eagle_count": len(existing_names),
            "to_add": missing,
        }
        total_to_add += len(missing)

    added = 0
    if execute and total_to_add > 0:
        for key in required:
            items = planned[key]["to_add"]
            if items:
                payload_items = [{"path": item["path"], "name": item["name"], "tags": []} for item in items]
                client.add_items_from_paths(folders[key], payload_items)
                added += len(items)

    return {
        "ok": True,
        "skipped": False,
        "dry_run": not execute,
        "eagle_version": status.get("version", ""),
        "total_to_add": total_to_add,
        "added": added,
        "planned": planned,
    }
