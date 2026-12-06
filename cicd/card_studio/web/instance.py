"""Per-worktree discovery of a running loopback Studio instance."""

import json
from pathlib import Path
import urllib.request
import zlib

APP_ID = "lumitracker-card-studio"


def normalized_repo(repo_root):
    return str(Path(repo_root).resolve()).lower()


def preferred_port_for_repo(repo_root):
    return 17620 + zlib.crc32(normalized_repo(repo_root).encode("utf-8")) % 80


def find_running_instance(instance_file, repo_root):
    ports = []
    try:
        record = json.loads(Path(instance_file).read_text(encoding="utf-8"))
        port = int(record["port"])
        if 1 <= port <= 65535:
            ports.append(port)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    ports.append(preferred_port_for_repo(repo_root))
    for port in dict.fromkeys(ports):
        url = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(url + "/api/ping", timeout=0.5) as response:
                ping = json.load(response)
            if isinstance(ping, dict) and ping.get("app") == APP_ID and normalized_repo(ping["repo_root"]) == normalized_repo(repo_root):
                return url + "/"
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return None
