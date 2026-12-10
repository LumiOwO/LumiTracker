"""Public GitHub proxy mirror scanner and Gitee ghproxy.txt synchronizer (pure stdlib)."""

import argparse
import base64
import hashlib
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cicd.card_studio.credentials import resolve_credential

DEFAULT_GITEE_REPO = "LumiOwO/LumiTracker-Beta"
DEFAULT_GITEE_PATH = "ghproxy.txt"
DEFAULT_GITEE_BRANCH = "master"
DEFAULT_PROBE_URL = "https://github.com/LumiOwO/LumiTracker/releases/download/Packages/DownloadTest"
DEFAULT_EXPECTED_MD5 = "18b5491df4f3abef7dfc25f52f508d58"
DEFAULT_MAX_MIRRORS = 6
DEFAULT_MAX_PROBE_MS = 12000
DEFAULT_PROBE_TIMEOUT = 15.0
MAX_PROBE_BYTES = 32 * 1024 * 1024
USER_AGENT = "LumiTracker-GhProxy-Sync/1.0"
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+)$", re.IGNORECASE)
_ACCESS_TOKEN_PARAM_RE = re.compile(r"(access_token=)[^&\s\"']+", re.IGNORECASE)

# Built-in public mirror candidate pool (merged with current remote ghproxy.txt at scan time).
DEFAULT_CANDIDATE_MIRRORS = (
    "https://gh.catmak.name/",
    "https://ghproxy.vip/",
    "https://gh-proxy.org/",
    "https://tvv.tw/",
    "https://cdn.gh-proxy.com/",
    "https://gh.dpik.top/",
    "https://gh.nxnow.top/",
    "https://ghfast.top/",
    "https://ghproxy.net/",
    "https://gh-proxy.com/",
    "https://v6.gh-proxy.com/",
    "https://hk.gh-proxy.com/",
    "https://gh.llkk.cc/",
    "https://gh.ddlc.top/",
    "https://ghfile.geekertao.top/",
    "https://gh.jasonzeng.dev/",
    "https://gh.b52m.cn/",
    "https://github.moeyy.xyz/",
    "https://mirror.ghproxy.com/",
    "https://ghproxy.cn/",
    "https://ghps.cc/",
    "https://gh.api.99988866.xyz/",
    "https://cf.ghproxy.cc/",
    "https://github.tbedu.top/",
    "https://gh.con.sh/",
)


def build_direct_opener():
    """Return a urllib opener that bypasses any system/environment HTTP proxy."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _sanitize_secrets(text, secrets=()):
    out = str(text or "")
    for secret in secrets:
        token = str(secret or "").strip()
        if token:
            out = out.replace(token, "***")
            encoded = urllib.parse.quote(token, safe="")
            if encoded and encoded != token:
                out = out.replace(encoded, "***")
    return _ACCESS_TOKEN_PARAM_RE.sub(r"\1***", out)


def _set_response_socket_timeout(resp, seconds):
    """Tighten underlying socket timeout on stdlib HTTPResponse so trickling peers respect outer deadlines."""
    raw_sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
    if raw_sock is not None and hasattr(raw_sock, "settimeout"):
        try:
            raw_sock.settimeout(max(0.05, float(seconds)))
        except OSError:
            pass


def _read_bounded(resp, deadline, max_bytes, on_chunk=None):
    """Read response bytes using single-recv read1 when available while strictly enforcing wall-clock deadline."""
    read_fn = getattr(resp, "read1", resp.read)
    total = 0
    chunks = None if on_chunk is not None else []
    while True:
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            raise TimeoutError("download exceeded deadline")
        _set_response_socket_timeout(resp, remaining)
        chunk = read_fn(65536)
        if time.perf_counter() > deadline:
            raise TimeoutError("download exceeded deadline")
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"response exceeded max probe limit ({max_bytes} bytes)")
        if on_chunk is not None:
            on_chunk(chunk)
        else:
            chunks.append(chunk)
    return total if on_chunk is not None else b"".join(chunks)


def _get_header(resp, name):
    headers = getattr(resp, "headers", None)
    if headers is None:
        return ""
    if hasattr(headers, "get"):
        val = headers.get(name)
        if val is not None:
            return str(val)
        # Support plain dicts in tests with arbitrary header casing.
        lower = name.lower()
        for k, v in headers.items():
            if str(k).lower() == lower:
                return str(v)
    return ""


def normalize_mirror_prefix(raw):
    text = str(raw or "").strip()
    if not text or text.startswith("#"):
        return ""
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    if not text.endswith("/"):
        text += "/"
    return text


def parse_mirror_list(raw_text):
    seen = set()
    mirrors = []
    for line in str(raw_text or "").splitlines():
        norm = normalize_mirror_prefix(line)
        if norm and norm not in seen:
            seen.add(norm)
            mirrors.append(norm)
    return mirrors


def format_mirror_list(mirrors):
    cleaned = [normalize_mirror_prefix(m) for m in (mirrors or ())]
    cleaned = [m for m in cleaned if m]
    if not cleaned:
        return ""
    return "\n".join(cleaned) + "\n"


def _default_direct_http(method, url, headers=None, body=None, timeout=15.0):
    opener = build_direct_opener()
    req_headers = {"User-Agent": USER_AGENT, "Connection": "close", **(headers or {})}
    req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
    deadline = time.perf_counter() + max(0.1, float(timeout))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = _read_bounded(resp, deadline, MAX_PROBE_BYTES)
            return resp.status, dict(resp.headers.items()), raw
    except urllib.error.HTTPError as exc:
        raw = b""
        if exc.fp:
            try:
                raw = _read_bounded(exc.fp, deadline, 1024 * 1024)
            except Exception:
                raw = b""
        return exc.code, dict(exc.headers.items()), raw


def fetch_remote_mirrors(
    gitee_repo=DEFAULT_GITEE_REPO,
    gitee_path=DEFAULT_GITEE_PATH,
    gitee_branch=DEFAULT_GITEE_BRANCH,
    http_fn=_default_direct_http,
    timeout=10.0,
):
    """Fetch current ghproxy.txt directly from Gitee raw endpoint (read-only, no token needed)."""
    url = f"https://gitee.com/{gitee_repo}/raw/{gitee_branch}/{gitee_path}"
    status, _, raw = http_fn("GET", url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    if status != 200:
        raise RuntimeError(f"GET {url} returned HTTP {status}")
    return parse_mirror_list(raw.decode("utf-8", errors="replace"))


def probe_mirror(
    mirror,
    probe_url=DEFAULT_PROBE_URL,
    expected_md5=DEFAULT_EXPECTED_MD5,
    timeout=DEFAULT_PROBE_TIMEOUT,
    max_bytes=MAX_PROBE_BYTES,
    opener_factory=build_direct_opener,
):
    """Stream DownloadTest through one mirror directly (no proxy), verifying MD5, speed, and Range 206."""
    norm = normalize_mirror_prefix(mirror)
    if not norm:
        return {
            "mirror": str(mirror or ""),
            "ok": False,
            "status": 0,
            "bytes": 0,
            "md5": "",
            "md5_ok": False,
            "range_206": False,
            "elapsed_ms": 0,
            "speed_kbps": 0.0,
            "error": "invalid mirror prefix",
        }

    target_url = norm + probe_url
    opener = opener_factory()
    started = time.perf_counter()
    deadline = started + max(0.1, float(timeout))
    status = 0
    total_bytes = 0
    actual_md5 = ""
    md5_ok = False
    range_206 = False
    error = ""

    try:
        req = urllib.request.Request(
            target_url,
            headers={"User-Agent": USER_AGENT, "Connection": "close"},
            method="GET",
        )
        with opener.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status != 200:
                error = f"HTTP {status}"
            else:
                hasher = hashlib.md5()
                total_bytes = _read_bounded(resp, deadline, max_bytes, on_chunk=hasher.update)
                actual_md5 = hasher.hexdigest().lower()
                expected = str(expected_md5 or "").strip().lower()
                md5_ok = total_bytes > 0 and (not expected or actual_md5 == expected)
                if not md5_ok:
                    error = f"MD5 mismatch (got {actual_md5 or 'empty'}, bytes={total_bytes})"
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        error = f"HTTP {exc.code}"
    except Exception as exc:
        error = str(exc)[:180]

    elapsed_s = max(time.perf_counter() - started, 0.001)
    elapsed_ms = int(round(elapsed_s * 1000))
    speed_kbps = round((total_bytes / 1024.0) / elapsed_s, 1) if total_bytes > 0 else 0.0
    ok = status == 200 and md5_ok

    if ok:
        # Secondary Range probe matching PackageDownloader's strict Content-Range contract.
        range_timeout = min(6.0, max(0.1, float(timeout)))
        range_deadline = time.perf_counter() + range_timeout
        try:
            range_req = urllib.request.Request(
                target_url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Connection": "close",
                    "Range": "bytes=0-1023",
                },
                method="GET",
            )
            with opener.open(range_req, timeout=range_timeout) as rresp:
                r_status = int(getattr(rresp, "status", 0) or 0)
                cr_header = _get_header(rresp, "Content-Range").strip()
                m = _CONTENT_RANGE_RE.match(cr_header) if r_status == 206 else None
                if m:
                    r_from, r_to, r_total = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    expected_span = r_to - r_from + 1
                    if r_from == 0 and 0 <= r_to < r_total and r_total == total_bytes and expected_span <= 1024:
                        r_data = _read_bounded(rresp, range_deadline, expected_span + 1)
                        range_206 = len(r_data) == expected_span
        except Exception:
            range_206 = False

    return {
        "mirror": norm,
        "ok": ok,
        "status": status,
        "bytes": total_bytes,
        "md5": actual_md5,
        "md5_ok": md5_ok,
        "range_206": range_206,
        "elapsed_ms": elapsed_ms,
        "speed_kbps": speed_kbps,
        "error": error,
    }


def plan_ghproxy_sync(
    candidate_mirrors=DEFAULT_CANDIDATE_MIRRORS,
    extra_mirrors=(),
    gitee_repo=DEFAULT_GITEE_REPO,
    gitee_path=DEFAULT_GITEE_PATH,
    gitee_branch=DEFAULT_GITEE_BRANCH,
    probe_url=DEFAULT_PROBE_URL,
    expected_md5=DEFAULT_EXPECTED_MD5,
    max_mirrors=DEFAULT_MAX_MIRRORS,
    max_probe_ms=DEFAULT_MAX_PROBE_MS,
    timeout=DEFAULT_PROBE_TIMEOUT,
    max_workers=12,
    http_fn=_default_direct_http,
    probe_fn=None,
    current_mirrors=None,
):
    """Scan public GitHub mirrors directly and build a safe sync plan for Gitee ghproxy.txt."""
    warnings = []
    if current_mirrors is None:
        try:
            remote_mirrors = fetch_remote_mirrors(
                gitee_repo=gitee_repo,
                gitee_path=gitee_path,
                gitee_branch=gitee_branch,
                http_fn=http_fn,
                timeout=min(10.0, float(timeout)),
            )
        except Exception as exc:
            remote_mirrors = []
            warnings.append(f"读取 Gitee 现有 {gitee_path} 失败，将仅基于内置镜像池探测：{exc}")
    else:
        remote_mirrors = parse_mirror_list("\n".join(current_mirrors))

    # Merge remote + built-in + extra candidates while preserving order and deduplicating.
    merged = []
    seen = set()
    for raw in list(remote_mirrors) + list(candidate_mirrors or ()) + list(extra_mirrors or ()):
        norm = normalize_mirror_prefix(raw)
        if norm and norm not in seen:
            seen.add(norm)
            merged.append(norm)

    scanner = probe_fn or (
        lambda m: probe_mirror(
            m,
            probe_url=probe_url,
            expected_md5=expected_md5,
            timeout=timeout,
        )
    )

    results = []
    if merged:
        worker_count = max(1, min(int(max_workers), len(merged)))
        # Use daemon worker threads (not ThreadPoolExecutor) so a header-trickling peer
        # can never block subprocess exit via interpreter atexit thread joins.
        batches = max(1, (len(merged) + worker_count - 1) // worker_count)
        overall_timeout = max(1.0, (float(timeout) + min(6.0, float(timeout)) + 2.0) * batches)
        results_by_mirror = {}
        results_lock = threading.Lock()
        done_event = threading.Event()
        stop_event = threading.Event()
        sem = threading.Semaphore(worker_count)
        total_count = len(merged)

        def _run_one(mirror_url):
            acquired = False
            try:
                while not stop_event.is_set():
                    if sem.acquire(timeout=0.1):
                        acquired = True
                        break
                if not acquired or stop_event.is_set():
                    return
                try:
                    row = scanner(mirror_url)
                except Exception as exc:
                    row = {
                        "mirror": mirror_url,
                        "ok": False,
                        "status": 0,
                        "bytes": 0,
                        "md5": "",
                        "md5_ok": False,
                        "range_206": False,
                        "elapsed_ms": 0,
                        "speed_kbps": 0.0,
                        "error": str(exc)[:180],
                    }
                with results_lock:
                    results_by_mirror[mirror_url] = row
                    if len(results_by_mirror) >= total_count:
                        done_event.set()
            finally:
                if acquired:
                    sem.release()

        for mirror in merged:
            threading.Thread(target=_run_one, args=(mirror,), daemon=True).start()

        done_event.wait(timeout=overall_timeout)
        stop_event.set()
        with results_lock:
            snapshot = dict(results_by_mirror)
        for mirror in merged:
            if mirror in snapshot:
                results.append(snapshot[mirror])
            else:
                results.append({
                    "mirror": mirror,
                    "ok": False,
                    "status": 0,
                    "bytes": 0,
                    "md5": "",
                    "md5_ok": False,
                    "range_206": False,
                    "elapsed_ms": int(round(overall_timeout * 1000)),
                    "speed_kbps": 0.0,
                    "error": f"probe exceeded overall scan deadline ({overall_timeout:.1f}s)",
                })

    # Rank healthy mirrors: Range 206 support first, then lowest latency.
    results.sort(key=lambda r: (not r.get("ok"), not r.get("range_206"), r.get("elapsed_ms") or 10**9, r.get("mirror", "")))
    healthy = [r for r in results if r.get("ok")]
    fast_healthy = [r for r in healthy if int(r.get("elapsed_ms") or 0) <= int(max_probe_ms)]
    chosen_rows = (fast_healthy or healthy)[: max(1, int(max_mirrors))]
    selected_mirrors = [r["mirror"] for r in chosen_rows]

    skip_update = False
    if not selected_mirrors:
        skip_update = True
        warnings.append(
            f"未探测到可用 GitHub 镜像（0/{len(merged)} 通过 DownloadTest MD5 校验），"
            f"已保护性跳过更新 {gitee_repo}:{gitee_path}。"
        )
    elif not fast_healthy:
        warnings.append(
            f"可用镜像响应均超过 {max_probe_ms}ms，已保留 {len(selected_mirrors)} 个通过 MD5 校验的较慢镜像。"
        )

    changed = (not skip_update) and (selected_mirrors != remote_mirrors)
    return {
        "ok": True,
        "target_repo": gitee_repo,
        "target_path": gitee_path,
        "target_branch": gitee_branch,
        "probe_url": probe_url,
        "expected_md5": expected_md5,
        "current_mirrors": remote_mirrors,
        "selected_mirrors": selected_mirrors,
        "healthy_count": len(healthy),
        "scanned_count": len(merged),
        "changed": changed,
        "skip_update": skip_update,
        "proposed_content": format_mirror_list(selected_mirrors),
        "results": results,
        "warnings": warnings,
    }


def execute_ghproxy_sync(
    plan,
    gitee_token,
    http_fn=_default_direct_http,
    commit_message=None,
    timeout=15.0,
):
    """Commit updated ghproxy.txt to Gitee via Contents API (direct, idempotent, zero-healthy protected)."""
    selected = parse_mirror_list("\n".join(plan.get("selected_mirrors") or ()))
    if plan.get("skip_update") or not selected:
        return {
            "ok": True,
            "updated": False,
            "skipped": True,
            "reason": "no_healthy_mirrors",
            "selected_mirrors": [],
        }

    token = str(gitee_token or "").strip()
    if not token:
        raise ValueError("同步 Gitee ghproxy.txt 需要配置有效的 GITEE_TOKEN。")

    repo = str(plan.get("target_repo") or DEFAULT_GITEE_REPO)
    path = str(plan.get("target_path") or DEFAULT_GITEE_PATH).lstrip("/")
    branch = str(plan.get("target_branch") or DEFAULT_GITEE_BRANCH)
    proposed_content = format_mirror_list(selected)

    encoded_path = urllib.parse.quote(path, safe="/")
    encoded_tok = urllib.parse.quote(token, safe="")
    encoded_ref = urllib.parse.quote(branch, safe="")
    get_url = f"https://gitee.com/api/v5/repos/{repo}/contents/{encoded_path}?ref={encoded_ref}&access_token={encoded_tok}"

    try:
        status, _, raw = http_fn("GET", get_url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    except Exception as exc:
        raise RuntimeError(
            f"Gitee GET contents {repo}:{path} failed: {_sanitize_secrets(exc, (token,))[:200]}"
        ) from None
    current_sha = ""
    remote_mirrors = []
    if status == 200:
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise RuntimeError(f"Gitee Contents API returned invalid JSON: {exc}") from exc
        current_sha = str(data.get("sha") or "").strip()
        encoded_content = str(data.get("content") or "").strip()
        if encoded_content:
            try:
                decoded = base64.b64decode(encoded_content).decode("utf-8", errors="replace")
                remote_mirrors = parse_mirror_list(decoded)
            except ValueError:
                remote_mirrors = []
        if remote_mirrors == selected:
            return {
                "ok": True,
                "updated": False,
                "skipped": True,
                "reason": "already_up_to_date",
                "selected_mirrors": selected,
                "sha": current_sha,
            }
    elif status == 401:
        raise RuntimeError("Gitee API 鉴权失败（HTTP 401），请检查 GITEE_TOKEN（需具备 projects 权限）。")
    elif status != 404:
        snippet = _sanitize_secrets(raw.decode("utf-8", errors="replace"), (token,))[:200]
        raise RuntimeError(f"Gitee GET contents {repo}:{path} failed (HTTP {status}): {snippet}")

    message = (commit_message or "").strip() or (
        f"chore(updater): refresh {path} ({len(selected)} verified mirrors)"
    )
    put_url = f"https://gitee.com/api/v5/repos/{repo}/contents/{encoded_path}"
    payload = {
        "access_token": token,
        "content": base64.b64encode(proposed_content.encode("utf-8")).decode("ascii"),
        "message": message,
        "branch": branch,
    }
    method = "PUT" if current_sha else "POST"
    if current_sha:
        payload["sha"] = current_sha

    try:
        status, _, raw = http_fn(
            method,
            put_url,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            body=json.dumps(payload).encode("utf-8"),
            timeout=timeout,
        )
    except Exception as exc:
        raise RuntimeError(
            f"Gitee {method} contents {repo}:{path} failed: {_sanitize_secrets(exc, (token,))[:200]}"
        ) from None
    if status == 401:
        raise RuntimeError("Gitee API 鉴权失败（HTTP 401），请检查 GITEE_TOKEN（需具备 projects 权限）。")
    if status not in (200, 201):
        snippet = _sanitize_secrets(raw.decode("utf-8", errors="replace"), (token,))[:200]
        raise RuntimeError(f"Gitee {method} contents {repo}:{path} failed (HTTP {status}): {snippet}")

    commit_sha = ""
    try:
        resp_obj = json.loads(raw.decode("utf-8"))
        commit_sha = str(((resp_obj.get("commit") or {}).get("sha")) or "")
    except ValueError:
        pass

    return {
        "ok": True,
        "updated": True,
        "skipped": False,
        "reason": "updated",
        "target_repo": repo,
        "target_path": path,
        "target_branch": branch,
        "commit_sha": commit_sha,
        "previous_mirrors": remote_mirrors,
        "selected_mirrors": selected,
    }


def _print_plan_table(plan):
    print(
        f"ghproxy scan ({plan['target_repo']}@{plan['target_branch']}:{plan['target_path']}): "
        f"{plan['healthy_count']}/{plan['scanned_count']} healthy, "
        f"selected={len(plan['selected_mirrors'])}, changed={plan['changed']}"
    )
    for row in plan["results"]:
        tag = "OK  " if row["ok"] else "FAIL"
        r206 = "206" if row["range_206"] else "---"
        detail = f"{row['elapsed_ms']:5d}ms {row['speed_kbps']:7.1f}KB/s" if row["ok"] else row["error"]
        print(f"  [{tag}] [{r206}] {row['mirror']:<36} {detail}")
    print("Current remote ghproxy.txt:")
    for m in plan["current_mirrors"] or ["(empty)"]:
        print(f"  - {m}")
    print("Proposed ghproxy.txt:")
    for m in plan["selected_mirrors"] or ["(unchanged - skipped)"]:
        print(f"  + {m}")
    for warn in plan["warnings"]:
        print(f"  [WARN] {warn}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Scan public GitHub mirrors and sync Gitee ghproxy.txt.")
    parser.add_argument("--repo", default=DEFAULT_GITEE_REPO)
    parser.add_argument("--path", default=DEFAULT_GITEE_PATH)
    parser.add_argument("--branch", default=DEFAULT_GITEE_BRANCH)
    parser.add_argument("--max-mirrors", type=int, default=DEFAULT_MAX_MIRRORS)
    parser.add_argument("--max-probe-ms", type=int, default=DEFAULT_MAX_PROBE_MS)
    parser.add_argument("--timeout", type=float, default=DEFAULT_PROBE_TIMEOUT)
    parser.add_argument("--message", default="", help="Optional Gitee commit message.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--credentials-file", type=Path)
    parser.add_argument("--tokens-file", type=Path)
    parser.add_argument("--dry-run", action="store_true", default=True)
    parser.add_argument("--execute", action="store_true", help="Commit verified mirrors to Gitee ghproxy.txt.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    try:
        plan = plan_ghproxy_sync(
            gitee_repo=args.repo,
            gitee_path=args.path,
            gitee_branch=args.branch,
            max_mirrors=args.max_mirrors,
            max_probe_ms=args.max_probe_ms,
            timeout=args.timeout,
        )
        if not args.execute:
            if args.json:
                print(json.dumps({"dry_run": True, "plan": plan}, ensure_ascii=False, indent=2))
            else:
                _print_plan_table(plan)
                print("Dry-run only: Gitee ghproxy.txt was not modified.")
            return 0

        resolved = resolve_credential(
            "GITEE_TOKEN",
            repo_root=args.repo_root,
            credentials_file=args.credentials_file,
            legacy_tokens_file=args.tokens_file,
        )
        token = resolved["value"]
        result = execute_ghproxy_sync(plan, token, commit_message=args.message or None)
        if args.json:
            print(json.dumps({"dry_run": False, "plan": plan, "result": result}, ensure_ascii=False, indent=2))
        else:
            _print_plan_table(plan)
            if result["updated"]:
                print(f"Updated {args.repo}@{args.branch}:{args.path} (commit {result.get('commit_sha', '')[:10]}).")
            else:
                print(f"Skipped updating {args.repo}:{args.path} ({result.get('reason')}).")
        return 0
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ghproxy sync failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
