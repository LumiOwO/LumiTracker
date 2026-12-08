"""Zero-leak local credential resolution (Settings override > env > legacy file > Git GCM)."""

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import REPO_ROOT, studio_runtime_dir
from .batch import save_json_atomic
from .rules import check_write

CREDENTIAL_KEYS = (
    "GITHUB_TOKEN",
    "GITEE_TOKEN",
    "TENCENT_DOCS_TOKEN",
    "TENCENT_DOCS_FILE_ID",
)

GIT_HOST_BY_KEY = {
    "GITHUB_TOKEN": "github.com",
    "GITEE_TOKEN": "gitee.com",
}

QQ_DOCS_URL_RE = re.compile(
    r"https?://docs\.qq\.com/(?:sheet|doc|smartsheet|slide|form|mind|flowchart|aio)/([A-Za-z0-9_-]+)",
    re.IGNORECASE,
)


def extract_qq_docs_file_id(raw_value):
    """Extract a Tencent Docs file_id from a full docs.qq.com URL or accept a bare ID."""
    text = str(raw_value or "").strip()
    if not text:
        return ""
    match = QQ_DOCS_URL_RE.search(text)
    if match:
        return match.group(1)
    # Strip query/fragment if user pasted a partial path segment.
    cleaned = text.split("?", 1)[0].split("#", 1)[0].strip().strip("/")
    if "/" in cleaned:
        cleaned = cleaned.rsplit("/", 1)[-1]
    return cleaned


def default_credentials_file(repo_root=REPO_ROOT):
    return studio_runtime_dir(repo_root) / "local_credentials.json"


def legacy_release_tokens_file(repo_root=REPO_ROOT):
    return Path(repo_root).resolve() / "agent/temp/release_tokens.json"


def _load_json_dict(path):
    target = Path(path)
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def probe_git_credential(host, timeout=3, runner=None):
    """Query Git Credential Manager in-memory without ever prompting interactively or persisting."""
    if not host:
        return ""
    run_fn = runner or subprocess.run
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    try:
        proc = run_fn(
            ["git", "credential", "fill"],
            input=f"protocol=https\nhost={host}\n\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    for line in (proc.stdout or "").splitlines():
        if line.startswith("password="):
            return line[len("password="):].strip()
    return ""


def resolve_credential(
    key,
    repo_root=REPO_ROOT,
    credentials_file=None,
    legacy_tokens_file=None,
    env=None,
    enable_git_fallback=True,
    git_probe_fn=None,
):
    """Resolve one credential following: Settings override > env > legacy file > Git GCM."""
    if key not in CREDENTIAL_KEYS:
        raise ValueError(f"Unsupported credential key: {key}")
    env_map = os.environ if env is None else env
    cred_path = Path(credentials_file) if credentials_file else default_credentials_file(repo_root)
    legacy_path = Path(legacy_tokens_file) if legacy_tokens_file else legacy_release_tokens_file(repo_root)

    overrides = _load_json_dict(cred_path)
    override_val = str(overrides.get(key) or "").strip()
    if key == "TENCENT_DOCS_FILE_ID":
        override_val = extract_qq_docs_file_id(override_val)

    # Compute automatic default separately so UI can show both default and override status.
    default_val = ""
    default_source = "none"

    env_val = str(env_map.get(key) or "").strip()
    if key == "TENCENT_DOCS_FILE_ID":
        env_val = extract_qq_docs_file_id(env_val)
    if env_val:
        default_val = env_val
        default_source = "env"

    if not default_val and key in ("GITHUB_TOKEN", "GITEE_TOKEN"):
        legacy = _load_json_dict(legacy_path)
        legacy_val = str(legacy.get(key) or "").strip()
        if legacy_val:
            default_val = legacy_val
            default_source = "legacy_file"

    if not default_val and enable_git_fallback and key in GIT_HOST_BY_KEY:
        probe = git_probe_fn or probe_git_credential
        git_val = str(probe(GIT_HOST_BY_KEY[key]) or "").strip()
        if git_val:
            default_val = git_val
            default_source = "git_gcm"

    if override_val:
        return {
            "value": override_val,
            "configured": True,
            "source": "override",
            "has_override": True,
            "default_configured": bool(default_val),
            "default_source": default_source,
        }
    return {
        "value": default_val,
        "configured": bool(default_val),
        "source": default_source,
        "has_override": False,
        "default_configured": bool(default_val),
        "default_source": default_source,
    }


def resolve_all_credentials(
    repo_root=REPO_ROOT,
    credentials_file=None,
    legacy_tokens_file=None,
    env=None,
    enable_git_fallback=True,
    git_probe_fn=None,
):
    return {
        key: resolve_credential(
            key,
            repo_root=repo_root,
            credentials_file=credentials_file,
            legacy_tokens_file=legacy_tokens_file,
            env=env,
            enable_git_fallback=enable_git_fallback,
            git_probe_fn=git_probe_fn,
        )
        for key in CREDENTIAL_KEYS
    }


def get_credentials_status(
    repo_root=REPO_ROOT,
    credentials_file=None,
    legacy_tokens_file=None,
    env=None,
    enable_git_fallback=True,
    git_probe_fn=None,
):
    """Return strictly non-secret boolean and source metadata for every external integration."""
    resolved = resolve_all_credentials(
        repo_root=repo_root,
        credentials_file=credentials_file,
        legacy_tokens_file=legacy_tokens_file,
        env=env,
        enable_git_fallback=enable_git_fallback,
        git_probe_fn=git_probe_fn,
    )
    keys_status = {
        key: {
            "configured": info["configured"],
            "source": info["source"],
            "has_override": info["has_override"],
            "default_configured": info["default_configured"],
            "default_source": info["default_source"],
        }
        for key, info in resolved.items()
    }
    return {
        "keys": keys_status,
        "github_configured": keys_status["GITHUB_TOKEN"]["configured"],
        "gitee_configured": keys_status["GITEE_TOKEN"]["configured"],
        "release_configured": (
            keys_status["GITHUB_TOKEN"]["configured"] and keys_status["GITEE_TOKEN"]["configured"]
        ),
        "qq_docs_configured": (
            keys_status["TENCENT_DOCS_TOKEN"]["configured"]
            and keys_status["TENCENT_DOCS_FILE_ID"]["configured"]
        ),
    }


def update_local_credentials(
    updates=None,
    clear=None,
    repo_root=REPO_ROOT,
    credentials_file=None,
    allow_shared_write=False,
):
    """Persist non-empty Settings overrides into gitignored local_credentials.json."""
    cred_path = check_write(
        Path(credentials_file) if credentials_file else default_credentials_file(repo_root),
        allow_shared_write=allow_shared_write,
    )
    data = _load_json_dict(cred_path)
    for key in (clear or ()):
        if key not in CREDENTIAL_KEYS:
            raise ValueError(f"Unsupported credential key to clear: {key}")
        data.pop(key, None)
    for key, raw_val in (updates or {}).items():
        if key not in CREDENTIAL_KEYS:
            raise ValueError(f"Unsupported credential key: {key}")
        if raw_val is None:
            continue
        val = str(raw_val).strip()
        if not val:
            continue
        if key == "TENCENT_DOCS_FILE_ID":
            val = extract_qq_docs_file_id(val)
            if not val:
                raise ValueError("无效的 QQ 文档链接或 File ID，请检查后重试。")
        data[key] = val
    # Retain only known non-empty keys.
    cleaned = {k: str(v).strip() for k, v in data.items() if k in CREDENTIAL_KEYS and str(v).strip()}
    if cleaned:
        save_json_atomic(cred_path, cleaned)
    elif cred_path.is_file():
        cred_path.unlink()
    return cred_path


def _probe_json_endpoint(url, headers=None, use_system_proxy=True, timeout=10, opener=None, retries=2):
    """Execute one read-only HTTP GET with transient retry returning (status, json_or_none, error_text)."""
    if opener is None:
        handler = urllib.request.ProxyHandler() if use_system_proxy else urllib.request.ProxyHandler({})
        opener = urllib.request.build_opener(handler)
    req_headers = {"Connection": "close", **(headers or {})}
    last_err = ""
    for attempt in range(max(1, int(retries) + 1)):
        req = urllib.request.Request(url, headers=req_headers, method="GET")
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
                try:
                    data = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    data = None
                return resp.status, data, ""
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read()
            except OSError:
                pass
            try:
                data = json.loads(raw.decode("utf-8", errors="replace"))
            except ValueError:
                data = None
            return exc.code, data, ""
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            last_err = str(reason)
            if attempt < int(retries):
                time.sleep(0.5 * (attempt + 1))
                continue
            return 0, None, last_err
    return 0, None, last_err


def _sanitize_error_message(message, secrets=()):
    text = str(message or "").strip()
    for secret in secrets:
        s = str(secret or "").strip()
        if s:
            text = text.replace(s, "***")
    return text[:220]


def verify_credentials(
    repo_root=REPO_ROOT,
    credentials_file=None,
    legacy_tokens_file=None,
    env=None,
    enable_git_fallback=True,
    git_probe_fn=None,
    github_repo="LumiOwO/LumiTracker",
    gitee_repo="LumiOwO/LumiTracker-Beta",
    http_probe_fn=None,
    qq_client_factory=None,
    timeout=10,
):
    """Manual on-demand read-only validity check for configured external credentials.

    Never returns or logs raw secrets or private document IDs.
    """
    resolved = resolve_all_credentials(
        repo_root=repo_root,
        credentials_file=credentials_file,
        legacy_tokens_file=legacy_tokens_file,
        env=env,
        enable_git_fallback=enable_git_fallback,
        git_probe_fn=git_probe_fn,
    )
    probe = http_probe_fn or _probe_json_endpoint
    results = {}

    # 1. GitHub (system proxy)
    gh = resolved["GITHUB_TOKEN"]
    if not gh["configured"]:
        results["GITHUB_TOKEN"] = {"configured": False, "ok": False, "status": "missing", "message": "未配置"}
    else:
        status, data, err = probe(
            f"https://api.github.com/repos/{github_repo}",
            headers={
                "Authorization": f"Bearer {gh['value']}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "LumiTracker-CardStudio",
            },
            use_system_proxy=True,
            timeout=timeout,
        )
        if status == 200 and isinstance(data, dict):
            perms = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
            if perms.get("push") or perms.get("admin"):
                results["GITHUB_TOKEN"] = {"configured": True, "ok": True, "status": "valid", "message": "有效（可发布）"}
            else:
                results["GITHUB_TOKEN"] = {
                    "configured": True, "ok": False, "status": "insufficient_scope",
                    "message": "权限不足（缺少仓库 push / repo 权限）",
                }
        elif status == 401:
            results["GITHUB_TOKEN"] = {"configured": True, "ok": False, "status": "invalid", "message": "Token 无效或已过期 (401)"}
        elif status == 403:
            results["GITHUB_TOKEN"] = {"configured": True, "ok": False, "status": "forbidden", "message": "访问被拒绝或触发限流 (403)"}
        elif status == 0:
            detail = _sanitize_error_message(err, (gh["value"],))
            results["GITHUB_TOKEN"] = {
                "configured": True, "ok": False, "status": "network_error",
                "message": f"连接 GitHub 失败（请检查系统代理）：{detail}" if detail else "连接 GitHub 失败（请检查系统代理）",
            }
        else:
            results["GITHUB_TOKEN"] = {"configured": True, "ok": False, "status": "error", "message": f"GitHub API 返回 HTTP {status}"}

    # 2. Gitee (direct connection without proxy)
    gt = resolved["GITEE_TOKEN"]
    if not gt["configured"]:
        results["GITEE_TOKEN"] = {"configured": False, "ok": False, "status": "missing", "message": "未配置"}
    else:
        encoded_tok = urllib.parse.quote(gt["value"], safe="")
        status, data, err = probe(
            f"https://gitee.com/api/v5/repos/{gitee_repo}?access_token={encoded_tok}",
            headers={"User-Agent": "LumiTracker-CardStudio"},
            use_system_proxy=False,
            timeout=timeout,
        )
        if status == 200 and isinstance(data, dict):
            perms = data.get("permission") if isinstance(data.get("permission"), dict) else {}
            if perms.get("push") or perms.get("admin"):
                results["GITEE_TOKEN"] = {"configured": True, "ok": True, "status": "valid", "message": "有效（可发布）"}
            else:
                results["GITEE_TOKEN"] = {
                    "configured": True, "ok": False, "status": "insufficient_scope",
                    "message": "权限不足（需勾选 projects 权限）",
                }
        elif status == 401:
            results["GITEE_TOKEN"] = {
                "configured": True, "ok": False, "status": "invalid",
                "message": "令牌无效 (401，请填私人令牌而非登录密码)",
            }
        elif status == 403:
            results["GITEE_TOKEN"] = {"configured": True, "ok": False, "status": "forbidden", "message": "Gitee 权限不足或被拒绝 (403)"}
        elif status == 0:
            detail = _sanitize_error_message(err, (gt["value"],))
            results["GITEE_TOKEN"] = {
                "configured": True, "ok": False, "status": "network_error",
                "message": f"直连 Gitee 失败：{detail}" if detail else "直连 Gitee 失败",
            }
        else:
            results["GITEE_TOKEN"] = {"configured": True, "ok": False, "status": "error", "message": f"Gitee API 返回 HTTP {status}"}

    # 3. QQ Docs (1 read-only query_file_info call when both token and file_id are configured)
    qq_tok = resolved["TENCENT_DOCS_TOKEN"]
    qq_fid = resolved["TENCENT_DOCS_FILE_ID"]
    if not qq_tok["configured"] or not qq_fid["configured"]:
        missing_parts = []
        if not qq_tok["configured"]:
            missing_parts.append("Token")
        if not qq_fid["configured"]:
            missing_parts.append("文档链接")
        results["QQ_DOCS"] = {
            "configured": False, "ok": False, "status": "missing",
            "message": f"未配置（缺少 {' / '.join(missing_parts)}）",
        }
    else:
        try:
            if qq_client_factory is not None:
                client = qq_client_factory(qq_tok["value"])
            else:
                from .qq_docs import TencentDocsMcpClient
                client = TencentDocsMcpClient(qq_tok["value"], timeout=timeout)
            info = client.query_file_info(qq_fid["value"])
            doc_type = str((info or {}).get("type") or "").lower()
            if doc_type and doc_type not in ("sheet", "tencentsheet"):
                results["QQ_DOCS"] = {
                    "configured": True, "ok": False, "status": "wrong_type",
                    "message": f"目标文件类型为 {doc_type}，不是在线表格",
                }
            else:
                results["QQ_DOCS"] = {"configured": True, "ok": True, "status": "valid", "message": "有效（可访问表格）"}
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code == 400006 or "400006" in str(exc):
                results["QQ_DOCS"] = {
                    "configured": True, "ok": False, "status": "expired",
                    "message": "Token 已过期 (400006)，请重新获取",
                }
            else:
                detail = _sanitize_error_message(str(exc), (qq_tok["value"], qq_fid["value"]))
                results["QQ_DOCS"] = {
                    "configured": True, "ok": False, "status": "error",
                    "message": f"校验失败：{detail}" if detail else "QQ 文档访问失败",
                }

    return {"ok": True, "results": results}
