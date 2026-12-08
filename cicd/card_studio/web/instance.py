"""Per-worktree discovery and graceful shutdown for loopback Card Studio."""

import json
from pathlib import Path
import time
import urllib.error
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


def stop_running_instance(instance_file, repo_root, timeout=3.0):
    url = find_running_instance(instance_file, repo_root)
    if not url:
        return {
            "ok": True,
            "was_running": False,
            "stopped": False,
            "url": "",
            "message": "Card Studio 当前未运行。",
        }
    req = urllib.request.Request(
        url + "api/shutdown",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        err_msg = f"关闭请求失败（HTTP {exc.code}）"
        try:
            body = json.loads(exc.read().decode("utf-8", errors="replace"))
            if isinstance(body, dict) and body.get("error"):
                err_msg = str(body["error"])
        except (OSError, ValueError):
            pass
        return {
            "ok": False,
            "was_running": True,
            "stopped": False,
            "url": url,
            "status": exc.code,
            "error": err_msg,
        }
    except OSError as exc:
        return {
            "ok": False,
            "was_running": True,
            "stopped": False,
            "url": url,
            "error": f"连接 Card Studio 失败：{exc}",
        }

    if not isinstance(payload, dict) or not payload.get("ok"):
        return {
            "ok": False,
            "was_running": True,
            "stopped": False,
            "url": url,
            "error": str((payload or {}).get("error") or "Card Studio 拒绝关闭。"),
        }

    deadline = time.monotonic() + min(max(float(timeout), 0.5), 5.0)
    while time.monotonic() < deadline:
        if find_running_instance(instance_file, repo_root) is None:
            break
        time.sleep(0.05)

    return {
        "ok": True,
        "was_running": True,
        "stopped": True,
        "url": url,
        "message": str(payload.get("message") or "Card Studio 服务已关闭。"),
    }
