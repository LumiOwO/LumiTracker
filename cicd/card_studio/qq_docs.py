"""Deterministic Tencent Docs (QQ Docs) 5-sheet CSV-first sync via official HTTP MCP endpoints."""

import csv
import io
import json
import os
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from . import REPO_ROOT, STUDIO_RUNTIME_DIR
from .credentials import resolve_all_credentials
from .rules import check_write
from .verify_workbook import WORKBOOK_FILENAME, verify_workbook

MANAGE_MCP_URL = "https://docs.qq.com/openapi/mcp"
SHEET_MCP_URL = "https://docs.qq.com/api/v6/sheet/mcp"
OFFICIAL_TOKEN_URL = "https://docs.qq.com/scenario/open-claw.html?nlc=1"

SYNC_SHEETS = ("language", "characters", "actions", "tokens", "artifacts")

SHEET_SPECS = {
    "characters": {
        "csv_name": "characters.csv",
        "key_col": "id",
        "numeric_cols": {"id", "is_monster", "share_id", "talent_id"},
        "order_sensitive": False,
    },
    "actions": {
        "csv_name": "actions.csv",
        "key_col": "id",
        "numeric_cols": {"id", "cost", "snapshot_top", "share_id"},
        "order_sensitive": False,
    },
    "tokens": {
        "csv_name": "tokens.csv",
        "key_col": "id",
        "numeric_cols": {"id", "cost", "snapshot_top"},
        "order_sensitive": False,
    },
    "artifacts": {
        "csv_name": "artifacts.csv",
        "key_col": "internal_id",
        "numeric_cols": {"internal_id"},
        "order_sensitive": True,
    },
    "language": {
        "csv_name": "language.csv",
        "key_col": "Key",
        "numeric_cols": set(),
        "order_sensitive": False,
    },
}

INT_RE = re.compile(r"^-?\d+$")
CELL_READ_LIMIT = 20000
CELL_WRITE_CHUNK = 400


class TencentDocsError(RuntimeError):
    """Structured Tencent Docs MCP / sync error with actionable guidance."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def _default_http(method, url, headers=None, body=None, timeout=60):
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, dict(resp.headers.items()), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read() if exc.fp else b""
        return exc.code, dict(exc.headers.items()), raw


def _parse_mcp_http_payload(status, headers, raw):
    if status >= 400:
        snippet = raw.decode("utf-8", errors="replace")[:300]
        raise TencentDocsError(f"Tencent Docs MCP HTTP {status}: {snippet}", code=status)
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return {}
    ctype = ""
    for k, v in (headers or {}).items():
        if k.lower() == "content-type":
            ctype = str(v).lower()
            break
    if "text/event-stream" in ctype or text.startswith("event:") or text.startswith("data:"):
        last_obj = None
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                obj = json.loads(payload)
                if isinstance(obj, dict):
                    last_obj = obj
            except ValueError:
                continue
        if last_obj is None:
            raise TencentDocsError(f"Unparseable SSE response from Tencent Docs MCP: {text[:200]}")
        return last_obj
    try:
        return json.loads(text)
    except ValueError as exc:
        raise TencentDocsError(f"Invalid JSON from Tencent Docs MCP: {text[:200]}") from exc


def _check_mcp_error(payload, tool_name=""):
    if not isinstance(payload, dict):
        return
    if "error" in payload and payload["error"]:
        err = payload["error"]
        if isinstance(err, dict):
            code = err.get("code")
            msg = err.get("message") or str(err)
        else:
            code = payload.get("ret") or payload.get("code")
            msg = str(err)
        _raise_for_tdoc_code(code, msg, tool_name)
    result = payload.get("result")
    if isinstance(result, dict):
        if result.get("isError"):
            text = _extract_tool_text(result)
            _raise_for_tdoc_code(_extract_error_code(text), text or "MCP tool returned error", tool_name)


def _extract_error_code(text):
    for code in (400006, 400007, 400008, 400016):
        if str(code) in str(text):
            return code
    return None


def _raise_for_tdoc_code(code, msg, tool_name=""):
    code_int = None
    try:
        code_int = int(code) if code is not None else None
    except (TypeError, ValueError):
        code_int = None
    if code_int == 400006 or "400006" in str(msg):
        raise TencentDocsError(
            f"QQ 文档个人 Token 已过期或无效（400006），请前往 {OFFICIAL_TOKEN_URL} 重新生成并在右上角 ⚙ 设置中更新。",
            code=400006,
        )
    if code_int == 400007 or "400007" in str(msg):
        raise TencentDocsError(
            f"QQ 文档接口需要会员权限（400007，操作：{tool_name or '未知'}）：{msg}",
            code=400007,
        )
    if code_int == 400008 or "400008" in str(msg):
        raise TencentDocsError(
            f"QQ 文档接口额度已耗尽（400008，操作：{tool_name or '未知'}）：{msg}",
            code=400008,
        )
    prefix = f"{tool_name}: " if tool_name else ""
    raise TencentDocsError(f"{prefix}{msg}", code=code_int)


def _extract_tool_text(result):
    content = result.get("content")
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        return "\n".join(parts).strip()
    return ""


def _unwrap_tool_result(payload, tool_name):
    _check_mcp_error(payload, tool_name)
    result = payload.get("result")
    if not isinstance(result, dict):
        return payload
    if isinstance(result.get("structuredContent"), dict):
        inner = result["structuredContent"]
    else:
        text = _extract_tool_text(result)
        if text:
            try:
                inner = json.loads(text)
            except ValueError:
                inner = {"text": text}
        else:
            inner = result
    if isinstance(inner, dict) and inner.get("error"):
        _raise_for_tdoc_code(
            inner.get("ret_code") or inner.get("code") or _extract_error_code(inner["error"]),
            inner["error"],
            tool_name,
        )
    return inner


class TencentDocsMcpClient:
    """Minimal pure-stdlib Streamable HTTP JSON-RPC client for Tencent Docs MCP endpoints."""

    def __init__(
        self,
        token,
        http_fn=_default_http,
        manage_url=MANAGE_MCP_URL,
        sheet_url=SHEET_MCP_URL,
        timeout=60,
    ):
        self.token = str(token or "").strip()
        if not self.token:
            raise ValueError("Tencent Docs token is required.")
        self.http_fn = http_fn
        self.manage_url = manage_url
        self.sheet_url = sheet_url
        self.timeout = timeout
        self._sessions = {}
        self._initialized = set()
        self._rpc_id = 0

    def _next_id(self):
        self._rpc_id += 1
        return self._rpc_id

    def _headers(self, endpoint):
        headers = {
            "Authorization": self.token,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "LumiTracker-CardStudio/1.0",
        }
        sid = self._sessions.get(endpoint)
        if sid:
            headers["Mcp-Session-Id"] = sid
        return headers

    def _post_rpc(self, endpoint, rpc_body):
        raw_body = json.dumps(rpc_body, ensure_ascii=False).encode("utf-8")
        status, resp_headers, raw = self.http_fn(
            "POST", endpoint, headers=self._headers(endpoint), body=raw_body, timeout=self.timeout
        )
        for k, v in (resp_headers or {}).items():
            if k.lower() == "mcp-session-id" and v:
                self._sessions[endpoint] = str(v)
        return _parse_mcp_http_payload(status, resp_headers, raw)

    def _ensure_initialized(self, endpoint):
        if endpoint in self._initialized:
            return
        init_payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "lumitracker-card-studio", "version": "1.0.0"},
            },
        }
        resp = self._post_rpc(endpoint, init_payload)
        _check_mcp_error(resp, "initialize")
        self._initialized.add(endpoint)
        try:
            self._post_rpc(endpoint, {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        except TencentDocsError:
            # Some stateless HTTP MCP endpoints return 202/400 on notification; ignore safely.
            pass

    def call_tool(self, service, tool_name, arguments):
        endpoint = self.sheet_url if service == "sheet" else self.manage_url
        self._ensure_initialized(endpoint)
        rpc_body = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
        resp = self._post_rpc(endpoint, rpc_body)
        return _unwrap_tool_result(resp, tool_name)

    def query_file_info(self, file_id):
        return self.call_tool("manage", "manage.query_file_info", {"file_id": file_id})

    def get_sheet_info(self, file_id):
        return self.call_tool("sheet", "get_sheet_info", {"file_id": file_id})

    def get_cell_data(self, file_id, sheet_id, start_row, start_col, end_row, end_col):
        return self.call_tool(
            "sheet",
            "get_cell_data",
            {
                "file_id": file_id,
                "sheet_id": sheet_id,
                "start_row": int(start_row),
                "start_col": int(start_col),
                "end_row": int(end_row),
                "end_col": int(end_col),
                "return_csv": False,
            },
        )

    def set_range_value(self, file_id, sheet_id, values):
        return self.call_tool(
            "sheet",
            "set_range_value",
            {"file_id": file_id, "sheet_id": sheet_id, "values": values},
        )

    def clear_range_cells(self, file_id, sheet_id, start_row, start_col, end_row, end_col):
        return self.call_tool(
            "sheet",
            "clear_range_cells",
            {
                "file_id": file_id,
                "sheet_id": sheet_id,
                "start_row": int(start_row),
                "start_col": int(start_col),
                "end_row": int(end_row),
                "end_col": int(end_col),
            },
        )

    def insert_dimension(self, file_id, sheet_id, index, count, direction="before"):
        return self.call_tool(
            "sheet",
            "insert_dimension",
            {
                "file_id": file_id,
                "sheet_id": sheet_id,
                "dimension_type": "row",
                "index": int(index),
                "count": int(count),
                "direction": direction,
            },
        )

    def validate_file_data(self, file_id):
        return self.call_tool("sheet", "validate_file_data", {"file_id": file_id, "is_latest": True})

    def export_file(self, file_id):
        return self.call_tool("manage", "manage.export_file", {"file_id": file_id})

    def export_progress(self, task_id):
        return self.call_tool("manage", "manage.export_progress", {"task_id": task_id})

    def download_url(self, url):
        status, _, raw = self.http_fn("GET", url, headers={"User-Agent": "LumiTracker-CardStudio/1.0"}, timeout=120)
        if status != 200:
            raise TencentDocsError(f"Failed to download exported workbook (HTTP {status}).", code=status)
        return raw


def _normalize_cell_value(cell):
    """Convert a sheet.get_cell_data cell object into canonical CSV string text."""
    if cell is None:
        return ""
    vtype = str(cell.get("value_type") or "").upper()
    if vtype == "NUMBER":
        num = cell.get("number_value")
        if num is None:
            return ""
        if isinstance(num, float) and num.is_integer():
            return str(int(num))
        return str(num)
    if vtype == "BOOL":
        return "TRUE" if cell.get("bool_value") else "FALSE"
    if vtype == "FORMULA":
        return str(cell.get("formula") or cell.get("string_value") or "")
    val = cell.get("string_value")
    if val is None:
        return ""
    return str(val)


def _encode_cell(row, col, raw_value, numeric_col=False):
    text = "" if raw_value is None else str(raw_value)
    if numeric_col and INT_RE.fullmatch(text.strip()):
        return {
            "row": int(row),
            "col": int(col),
            "value_type": "NUMBER",
            "number_value": int(text.strip()),
        }
    return {
        "row": int(row),
        "col": int(col),
        "value_type": "STRING",
        "string_value": text,
    }


def read_local_sheet_table(cards_dir, sheet_name):
    """Read local CSV/TSV truth for one of the 5 workbook sheets."""
    cards_dir = Path(cards_dir).resolve()
    spec = SHEET_SPECS[sheet_name]
    csv_path = cards_dir / "generated" / spec["csv_name"]
    if not csv_path.is_file():
        raise FileNotFoundError(f"Local CSV not found: {csv_path}")

    if sheet_name == "language":
        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, delimiter="\t")
            fieldnames = list(reader.fieldnames or [])
            lang_cols = [c for c in fieldnames if c.startswith(".")]
            columns = ["Key", ".en-US"] + lang_cols
            rows = []
            for raw in reader:
                key = str(raw.get("Key") or "").strip()
                if not key:
                    continue
                row = {"Key": key, ".en-US": str(raw.get("") or "")}
                for c in lang_cols:
                    row[c] = str(raw.get(c) or "")
                rows.append(row)
            return columns, rows

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        columns = list(reader.fieldnames or [])
        rows = []
        for raw in reader:
            cleaned = {c: str(raw.get(c) or "") for c in columns}
            if any(v != "" for v in cleaned.values()):
                rows.append(cleaned)
        return columns, rows


def _read_resx_map(resx_path):
    tree = ET.parse(resx_path)
    out = {}
    for data in tree.findall(".//data"):
        name = data.attrib.get("name")
        val_el = data.find("value")
        if name:
            out[name] = "" if val_el is None or val_el.text is None else val_el.text
    return out


def check_language_resx_drift(repo_root, cards_dir):
    """Read-only comparison between Lang*.resx and cards/generated/language.csv."""
    repo_root = Path(repo_root).resolve()
    cards_dir = Path(cards_dir).resolve()
    cfg_dir = repo_root / "src/LumiTracker.Config"
    resx_files = {
        ".en-US": cfg_dir / "Lang.resx",
        ".zh-Hans": cfg_dir / "Lang.zh-HANS.resx",
        ".ja-JP": cfg_dir / "Lang.ja-JP.resx",
    }
    if not all(p.is_file() for p in resx_files.values()):
        return {"ok": True, "available": False, "missing_in_csv": [], "value_diffs": [], "csv_only": []}
    lang_csv = cards_dir / "generated/language.csv"
    if not lang_csv.is_file():
        return {"ok": False, "available": True, "error": f"Missing {lang_csv}", "missing_in_csv": [], "value_diffs": [], "csv_only": []}

    resx_maps = {col: _read_resx_map(path) for col, path in resx_files.items()}
    _, csv_rows = read_local_sheet_table(cards_dir, "language")
    csv_by_key = {row["Key"]: row for row in csv_rows}

    all_resx_keys = list(resx_maps[".en-US"].keys())
    missing_in_csv = []
    value_diffs = []
    for key in all_resx_keys:
        resx_entry = {col: resx_maps[col].get(key, "") for col in (".en-US", ".zh-Hans", ".ja-JP")}
        if key not in csv_by_key:
            missing_in_csv.append({"Key": key, **resx_entry})
            continue
        csv_row = csv_by_key[key]
        changed = {}
        for col, expected in resx_entry.items():
            actual = csv_row.get(col, "")
            if actual != expected:
                changed[col] = {"csv": actual, "resx": expected}
        if changed:
            value_diffs.append({"Key": key, "changes": changed})

    resx_key_set = set(all_resx_keys)
    csv_only = [row["Key"] for row in csv_rows if row["Key"] not in resx_key_set]
    in_sync = not missing_in_csv and not value_diffs and not csv_only
    return {
        "ok": in_sync,
        "available": True,
        "in_sync": in_sync,
        "missing_in_csv": missing_in_csv,
        "value_diffs": value_diffs,
        "csv_only": csv_only,
    }


def sync_resx_to_language_csv(repo_root, cards_dir, allow_shared_write=False):
    """Apply missing/updated Lang*.resx entries into cards/generated/language.csv (CSV-first helper)."""
    drift = check_language_resx_drift(repo_root, cards_dir)
    if not drift.get("available"):
        raise FileNotFoundError("Localization .resx files not found.")
    lang_csv = check_write(Path(cards_dir).resolve() / "generated/language.csv", allow_shared_write=allow_shared_write)
    existing_raw = lang_csv.read_bytes()
    line_term = "\r\n" if b"\r\n" in existing_raw else ("\n" if b"\n" in existing_raw else os.linesep)
    with lang_csv.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter="\t")
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)

    by_key = {str(r.get("Key") or ""): r for r in rows}
    updated = 0
    added = 0
    for diff in drift["value_diffs"]:
        row = by_key.get(diff["Key"])
        if row is None:
            continue
        for col, vals in diff["changes"].items():
            csv_col = "" if col == ".en-US" else col
            row[csv_col] = vals["resx"]
        updated += 1
    for item in drift["missing_in_csv"]:
        new_row = {col: "" for col in fieldnames}
        new_row["Project"] = "LumiTracker.Config"
        new_row["File"] = "Lang"
        new_row["Key"] = item["Key"]
        new_row[""] = item[".en-US"]
        if ".zh-Hans" in new_row:
            new_row[".zh-Hans"] = item[".zh-Hans"]
        if ".ja-JP" in new_row:
            new_row[".ja-JP"] = item[".ja-JP"]
        rows.append(new_row)
        added += 1

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, delimiter="\t", lineterminator=line_term)
    writer.writeheader()
    writer.writerows(rows)
    with lang_csv.open("w", encoding="utf-8", newline="") as out_f:
        out_f.write(buf.getvalue())
    return {"ok": True, "added": added, "updated": updated, "path": str(lang_csv)}


def _read_remote_sheet_grid(client, file_id, sheet_meta):
    """Read all populated rows of a remote worksheet in chunks respecting the 20,000-cell cap."""
    sheet_id = sheet_meta["sheet_id"]
    used = sheet_meta.get("used_range") or {}
    row_count = int(used.get("row_count") or sheet_meta.get("row_count") or 0)
    col_count = int(used.get("col_count") or sheet_meta.get("col_count") or 0)
    if row_count <= 0 or col_count <= 0:
        return [], []

    # Cap columns to a sensible upper bound when used_range is missing and full grid is returned.
    effective_cols = min(col_count, 50)
    rows_per_chunk = max(1, CELL_READ_LIMIT // max(1, effective_cols))
    grid = {}
    max_nonempty_row = -1
    for start_row in range(0, row_count, rows_per_chunk):
        end_row = min(row_count - 1, start_row + rows_per_chunk - 1)
        resp = client.get_cell_data(file_id, sheet_id, start_row, 0, end_row, effective_cols - 1)
        for cell in resp.get("cells") or []:
            r = int(cell.get("row", -1))
            c = int(cell.get("col", -1))
            val = _normalize_cell_value(cell)
            if r >= 0 and c >= 0 and val != "":
                grid.setdefault(r, {})[c] = val
                if r > max_nonempty_row:
                    max_nonempty_row = r
    if max_nonempty_row < 0:
        return [], []
    header_map = grid.get(0, {})
    max_col = max(header_map.keys()) if header_map else -1
    headers = [header_map.get(c, "") for c in range(max_col + 1)]
    rows = []
    for r in range(1, max_nonempty_row + 1):
        rmap = grid.get(r, {})
        if not any(rmap.get(c, "") != "" for c in range(len(headers))):
            continue
        rows.append((r, {headers[c]: rmap.get(c, "") for c in range(len(headers)) if headers[c]}))
    return headers, rows


def _plan_sheet_diff(sheet_name, local_cols, local_rows, remote_headers, remote_rows):
    """Compute deterministic appends, in-place cell updates, artifact insertions, and conflicts."""
    spec = SHEET_SPECS[sheet_name]
    key_col = spec["key_col"]
    numeric_cols = spec["numeric_cols"]

    col_index = {h: idx for idx, h in enumerate(remote_headers) if h}
    conflicts = []
    missing_cols = [c for c in local_cols if c not in col_index]
    if missing_cols:
        conflicts.append({
            "type": "missing_columns",
            "message": f"{sheet_name} 表在远端缺少必需列：{', '.join(missing_cols)}。",
        })
        return {
            "sheet": sheet_name,
            "ok": False,
            "appends": [],
            "cell_updates": [],
            "row_insertions": [],
            "conflicts": conflicts,
        }

    remote_by_key = {}
    remote_key_order = []
    last_remote_row = 0
    for r_idx, r_dict in remote_rows:
        last_remote_row = max(last_remote_row, r_idx)
        key = str(r_dict.get(key_col) or "").strip()
        if not key:
            conflicts.append({"type": "blank_key", "row": r_idx, "message": f"{sheet_name} 表远端第 {r_idx + 1} 行主键 {key_col} 为空。"})
            continue
        if key in remote_by_key:
            conflicts.append({"type": "duplicate_remote_key", "key": key, "row": r_idx, "message": f"{sheet_name} 表远端存在重复主键 {key_col}={key}。"})
            continue
        remote_by_key[key] = (r_idx, r_dict)
        remote_key_order.append(key)

    local_by_key = {}
    local_key_order = []
    for row in local_rows:
        key = str(row.get(key_col) or "").strip()
        if not key:
            continue
        local_by_key[key] = row
        local_key_order.append(key)

    for r_key in remote_key_order:
        if r_key not in local_by_key:
            r_row_idx, r_dict = remote_by_key[r_key]
            remote_label = str(r_dict.get("zh-HANS") or r_dict.get(".zh-Hans") or r_dict.get("name") or "").strip()
            name_hint = f"「{remote_label}」" if remote_label else ""
            conflicts.append({
                "type": "remote_only_row",
                "key": r_key,
                "row": r_row_idx,
                "remote_name": remote_label,
                "message": f"{sheet_name} 表远端存在本地缺失的行：{key_col}={r_key}{name_hint}（可能为协作者新增或本地漏收录）。",
            })

    cell_updates = []
    appends = []
    row_insertions = []

    if spec["order_sensitive"]:
        # Verify relative ordering of all shared keys matches before planning row insertions.
        shared_local = [k for k in local_key_order if k in remote_by_key]
        shared_remote = [k for k in remote_key_order if k in local_by_key]
        if shared_local != shared_remote:
            conflicts.append({
                "type": "order_mismatch",
                "message": f"{sheet_name} 表远端已有行顺序与本地 CSV 不一致，请人工核对后再同步。",
            })
        else:
            # Check in-place cell updates for existing keys (indexed against pre-insertion row).
            for key in shared_local:
                r_idx, r_dict = remote_by_key[key]
                l_row = local_by_key[key]
                for col in local_cols:
                    old_val = str(r_dict.get(col) or "")
                    new_val = str(l_row.get(col) or "")
                    if old_val != new_val:
                        cell_updates.append({
                            "row": r_idx,
                            "col": col_index[col],
                            "key": key,
                            "column": col,
                            "old": old_val,
                            "new": new_val,
                            "numeric": col in numeric_cols,
                        })
            # Walk local order using actual remote row indices (sparse-row safe).
            shift = 0
            for idx_local, key in enumerate(local_key_order):
                if key in remote_by_key:
                    continue
                next_existing_key = next((k for k in local_key_order[idx_local + 1:] if k in remote_by_key), None)
                row_data = local_by_key[key]
                if next_existing_key is not None:
                    target_row = remote_by_key[next_existing_key][0] + shift
                    row_insertions.append({
                        "target_row": target_row,
                        "key": key,
                        "values": [
                            _encode_cell(target_row, col_index[col], row_data.get(col, ""), numeric_col=(col in numeric_cols))
                            for col in local_cols
                            if str(row_data.get(col, "")) != ""
                        ],
                    })
                    shift += 1
                else:
                    target_row = last_remote_row + shift + 1 + len(appends)
                    appends.append({
                        "target_row": target_row,
                        "key": key,
                        "values": [
                            _encode_cell(target_row, col_index[col], row_data.get(col, ""), numeric_col=(col in numeric_cols))
                            for col in local_cols
                            if str(row_data.get(col, "")) != ""
                        ],
                    })
    else:
        next_append_row = last_remote_row + 1
        for key in local_key_order:
            l_row = local_by_key[key]
            if key in remote_by_key:
                r_idx, r_dict = remote_by_key[key]
                for col in local_cols:
                    old_val = str(r_dict.get(col) or "")
                    new_val = str(l_row.get(col) or "")
                    if old_val != new_val:
                        cell_updates.append({
                            "row": r_idx,
                            "col": col_index[col],
                            "key": key,
                            "column": col,
                            "old": old_val,
                            "new": new_val,
                            "numeric": col in numeric_cols,
                        })
            else:
                appends.append({
                    "target_row": next_append_row,
                    "key": key,
                    "values": [
                        _encode_cell(next_append_row, col_index[col], l_row.get(col, ""), numeric_col=(col in numeric_cols))
                        for col in local_cols
                        if str(l_row.get(col, "")) != ""
                    ],
                })
                next_append_row += 1

    return {
        "sheet": sheet_name,
        "ok": not conflicts,
        "local_count": len(local_rows),
        "remote_count": len(remote_rows),
        "appends": appends,
        "cell_updates": cell_updates,
        "row_insertions": row_insertions,
        "conflicts": conflicts,
    }


def _overlay_resx_into_language_rows(local_rows, language_drift):
    """Build effective language table rows by overlaying Lang*.resx additions/updates onto language.csv."""
    if not language_drift or not language_drift.get("available") or language_drift.get("in_sync"):
        return [dict(r) for r in local_rows], [], []
    diff_by_key = {
        item["Key"]: {col: vals["resx"] for col, vals in (item.get("changes") or {}).items()}
        for item in (language_drift.get("value_diffs") or [])
    }
    rows = []
    updated_keys = []
    for row in local_rows:
        item = dict(row)
        key = item.get("Key", "")
        if key in diff_by_key:
            for col, val in diff_by_key[key].items():
                item[col] = val
            updated_keys.append(key)
        rows.append(item)
    added_keys = []
    for miss in (language_drift.get("missing_in_csv") or []):
        new_row = {"Key": miss["Key"]}
        for col in (".en-US", ".zh-Hans", ".ja-JP"):
            new_row[col] = miss.get(col, "")
        rows.append(new_row)
        added_keys.append(miss["Key"])
    return rows, added_keys, updated_keys


def diff_remote_workbook(cards_dir, client, file_id, repo_root=REPO_ROOT, progress_cb=None):
    """Strictly read-only remote inspection and 5-sheet diff (merging Lang*.resx into language)."""
    emit = progress_cb or (lambda pct, detail: None)
    emit(5, "查询文档元数据")
    file_info = client.query_file_info(file_id)
    doc_type = str(file_info.get("type") or "").lower()
    if doc_type and doc_type not in ("sheet", "tencentsheet"):
        raise TencentDocsError(f"目标 QQ 文档类型为 '{doc_type}'，仅支持在线表格（sheet）。")

    emit(12, "读取工作表列表")
    info_resp = client.get_sheet_info(file_id)
    remote_sheets = {s.get("sheet_name"): s for s in (info_resp.get("sheets") or []) if s.get("sheet_name")}
    language_drift = check_language_resx_drift(repo_root, cards_dir)

    plans = {}
    total_appends = 0
    total_updates = 0
    total_insertions = 0
    total_conflicts = 0
    for idx, name in enumerate(SYNC_SHEETS, start=1):
        emit(12 + int(idx * 80 / len(SYNC_SHEETS)), f"比对 {name} ({idx}/{len(SYNC_SHEETS)})")
        if name not in remote_sheets:
            plans[name] = {
                "sheet": name,
                "ok": False,
                "sheet_id": "",
                "appends": [],
                "cell_updates": [],
                "row_insertions": [],
                "conflicts": [{"type": "missing_sheet", "message": f"远端 QQ 文档缺少工作表「{name}」。"}],
            }
            total_conflicts += 1
            continue
        meta = remote_sheets[name]
        local_cols, local_rows = read_local_sheet_table(cards_dir, name)
        remote_headers, remote_rows = _read_remote_sheet_grid(client, file_id, meta)
        if name == "language" and language_drift.get("available") and not language_drift.get("in_sync"):
            # Guard 3-way conflicts: if remote differs from language.csv on a key that Lang*.resx also changed,
            # flag a conflict rather than silently overwriting a collaborator's online translation.
            base_plan = _plan_sheet_diff(name, local_cols, local_rows, remote_headers, remote_rows)
            remote_changed_pairs = {(u["key"], u["column"]): u["old"] for u in base_plan.get("cell_updates") or []}
            effective_rows, resx_added, resx_updated = _overlay_resx_into_language_rows(local_rows, language_drift)
            plan = _plan_sheet_diff(name, local_cols, effective_rows, remote_headers, remote_rows)
            extra_conflicts = []
            for diff_item in (language_drift.get("value_diffs") or []):
                k = diff_item["Key"]
                for col, vals in (diff_item.get("changes") or {}).items():
                    resx_val = vals.get("resx", "")
                    if (k, col) in remote_changed_pairs and remote_changed_pairs[(k, col)] != resx_val:
                        extra_conflicts.append({
                            "type": "resx_remote_conflict",
                            "key": k,
                            "column": col,
                            "message": (
                                f"language '{k}' ({col}) 在远端与 Lang*.resx 均发生修改"
                                f"（远端={remote_changed_pairs[(k, col)]!r}, resx={resx_val!r}），请人工合并。"
                            ),
                        })
            if extra_conflicts:
                plan["conflicts"] = list(plan.get("conflicts") or []) + extra_conflicts
                plan["ok"] = False
            plan["resx_sync_needed"] = bool(resx_added or resx_updated)
            plan["resx_added_keys"] = resx_added
            plan["resx_updated_keys"] = resx_updated
        else:
            plan = _plan_sheet_diff(name, local_cols, local_rows, remote_headers, remote_rows)
            if name == "language":
                plan["resx_sync_needed"] = False
                plan["resx_added_keys"] = []
                plan["resx_updated_keys"] = []
        plan["sheet_id"] = meta["sheet_id"]
        plans[name] = plan
        total_appends += len(plan["appends"])
        total_updates += len(plan["cell_updates"])
        total_insertions += len(plan["row_insertions"])
        total_conflicts += len(plan["conflicts"])

    emit(100, "比对完成")
    return {
        "ok": total_conflicts == 0,
        "file_info": {
            "title": file_info.get("title", ""),
            "type": doc_type or "sheet",
            "last_modify_time": file_info.get("last_modify_time", 0),
            "last_modify_name": file_info.get("last_modify_name", ""),
        },
        "has_changes": (total_appends + total_updates + total_insertions) > 0
        or bool(plans.get("language", {}).get("resx_sync_needed")),
        "has_conflicts": total_conflicts > 0,
        "total_appends": total_appends,
        "total_cell_updates": total_updates,
        "total_insertions": total_insertions,
        "total_conflicts": total_conflicts,
        "sheets": plans,
        "language_resx_drift": language_drift,
    }


def _apply_sheet_plan(client, file_id, plan, log_cb=None):
    log = log_cb or (lambda msg: None)
    sheet_id = plan["sheet_id"]
    sheet_name = plan["sheet"]

    # 1. Apply in-place updates BEFORE row insertions so pre-insertion row indices remain exact.
    if plan["cell_updates"]:
        to_write = []
        to_clear = []
        for upd in plan["cell_updates"]:
            if upd["new"] == "":
                to_clear.append((upd["row"], upd["col"]))
            else:
                to_write.append(_encode_cell(upd["row"], upd["col"], upd["new"], numeric_col=upd["numeric"]))
        for idx in range(0, len(to_write), CELL_WRITE_CHUNK):
            client.set_range_value(file_id, sheet_id, to_write[idx:idx + CELL_WRITE_CHUNK])
        for r, c in to_clear:
            client.clear_range_cells(file_id, sheet_id, r, c, r, c)
        log(f"  [{sheet_name}] updated {len(plan['cell_updates'])} cell(s)")

    # 2. Apply mid-table row insertions in ascending target_row order (each shifts subsequent rows by +1).
    if plan["row_insertions"]:
        for ins in sorted(plan["row_insertions"], key=lambda item: item["target_row"]):
            client.insert_dimension(file_id, sheet_id, index=ins["target_row"], count=1, direction="before")
            if ins["values"]:
                client.set_range_value(file_id, sheet_id, ins["values"])
        log(f"  [{sheet_name}] inserted {len(plan['row_insertions'])} row(s)")

    # 3. Apply bottom appends in chunks.
    if plan["appends"]:
        append_cells = []
        for row in plan["appends"]:
            append_cells.extend(row["values"])
        for idx in range(0, len(append_cells), CELL_WRITE_CHUNK):
            client.set_range_value(file_id, sheet_id, append_cells[idx:idx + CELL_WRITE_CHUNK])
        log(f"  [{sheet_name}] appended {len(plan['appends'])} row(s)")


def export_and_verify_workbook(
    client,
    file_id,
    cards_dir,
    download_dir,
    update_local_xlsx=True,
    allow_shared_write=False,
    poll_interval=3.0,
    max_polls=40,
    sleep_fn=time.sleep,
    log_cb=None,
    verify_fn=verify_workbook,
):
    """Export online workbook to .xlsx, run 6/6 zero-diff check, and save clean local copy on pass."""
    log = log_cb or (lambda msg: None)
    log("Exporting online workbook (.xlsx) ...")
    exp = client.export_file(file_id)
    task_id = str(exp.get("task_id") or "").strip()
    if not task_id:
        raise TencentDocsError(f"manage.export_file did not return task_id: {exp}")

    file_url = ""
    for attempt in range(max_polls):
        prog = client.export_progress(task_id)
        pct = int(prog.get("progress") or 0)
        if pct >= 100 and prog.get("file_url"):
            file_url = str(prog["file_url"])
            break
        if attempt + 1 < max_polls:
            sleep_fn(poll_interval)
    if not file_url:
        raise TencentDocsError(f"等待 QQ 文档导出任务（{task_id}）超时，请稍后重试。")

    download_dir = Path(download_dir).resolve()
    download_dir.mkdir(parents=True, exist_ok=True)
    exported_path = check_write(download_dir / "exported_qq_docs.xlsx", allow_shared_write=allow_shared_write)
    exported_path.write_bytes(client.download_url(file_url))
    log(f"Downloaded exported workbook ({exported_path.stat().st_size} bytes). Running 6-table verification...")

    save_target = (Path(cards_dir).resolve() / WORKBOOK_FILENAME) if update_local_xlsx else None
    verify_res = verify_fn(
        exported_path,
        cards_dir,
        save_verified_to=save_target,
        allow_shared_write=allow_shared_write,
    )
    return {"exported_path": str(exported_path), "verify": verify_res}


def sync_qq_docs(
    cards_dir,
    repo_root=REPO_ROOT,
    execute=False,
    update_local_xlsx=True,
    credentials_file=None,
    allow_shared_write=False,
    download_dir=None,
    client=None,
    file_id=None,
    expected_modify_time=None,
    log_cb=None,
    progress_cb=None,
    sleep_fn=time.sleep,
    verify_fn=verify_workbook,
    on_before_resx_sync=None,
):
    """Full QQ Docs sync entrypoint: dry-run diff by default; explicit execute writes + verifies 6/6."""
    log = log_cb or (lambda msg: None)
    emit = progress_cb or (lambda pct, detail: None)
    if client is None or not file_id:
        creds = resolve_all_credentials(
            repo_root=repo_root,
            credentials_file=credentials_file,
            enable_git_fallback=False,
        )
        token = creds["TENCENT_DOCS_TOKEN"]["value"]
        resolved_file_id = file_id or creds["TENCENT_DOCS_FILE_ID"]["value"]
        if not token or not resolved_file_id:
            missing = []
            if not token:
                missing.append("TENCENT_DOCS_TOKEN")
            if not resolved_file_id:
                missing.append("TENCENT_DOCS_FILE_ID")
            return {
                "ok": False,
                "configured": False,
                "dry_run": not execute,
                "error": (
                    f"尚未配置 QQ 文档本地凭证（缺少 {', '.join(missing)}），"
                    "请在右上角 ⚙ 设置中配置，或展开下方手动 TSV 备选流程。"
                ),
            }
        client = client or TencentDocsMcpClient(token)
        file_id = resolved_file_id

    log("Reading remote Tencent Docs workbook (5 tabs) ...")
    read_scale = 0.3 if execute else 1.0
    diff_res = diff_remote_workbook(
        cards_dir,
        client,
        file_id,
        repo_root=repo_root,
        progress_cb=lambda pct, detail: emit(int(pct * read_scale), detail),
    )
    if not execute:
        return {"configured": True, "dry_run": True, **diff_res}

    if diff_res["has_conflicts"]:
        return {
            "configured": True,
            "dry_run": False,
            **diff_res,
            "ok": False,
            "error": "检测到远端协作冲突，已阻止自动覆盖，请先查看冲突详情。",
        }

    if expected_modify_time is not None:
        current_mod = diff_res["file_info"].get("last_modify_time")
        if current_mod and int(current_mod) != int(expected_modify_time):
            return {
                "configured": True,
                "dry_run": False,
                **diff_res,
                "ok": False,
                "error": "远端 QQ 文档在上次预检后已被修改，请重新执行「远程 Diff 预检」后再同步。",
            }

    lang_plan = diff_res["sheets"].get("language") or {}
    if lang_plan.get("resx_sync_needed"):
        if callable(on_before_resx_sync):
            on_before_resx_sync()
        emit(35, "同步 Lang*.resx 到 language.csv")
        resx_res = sync_resx_to_language_csv(repo_root, cards_dir, allow_shared_write=allow_shared_write)
        log(f"Synced Lang*.resx -> cards/generated/language.csv (added={resx_res['added']}, updated={resx_res['updated']}).")
        diff_res["language_resx_drift"] = check_language_resx_drift(repo_root, cards_dir)

    if diff_res["has_changes"]:
        log("Applying batched CSV-first updates to Tencent Docs ...")
        dirty_sheets = [
            name for name in SYNC_SHEETS
            if diff_res["sheets"][name]["cell_updates"]
            or diff_res["sheets"][name]["row_insertions"]
            or diff_res["sheets"][name]["appends"]
        ]
        for idx, name in enumerate(dirty_sheets, start=1):
            emit(35 + int(idx * 30 / max(1, len(dirty_sheets))), f"写入 {name} ({idx}/{len(dirty_sheets)})")
            _apply_sheet_plan(client, file_id, diff_res["sheets"][name], log_cb=log)
        emit(70, "云端结构校验")
        val_res = client.validate_file_data(file_id)
        if isinstance(val_res, dict) and val_res.get("is_valid") is False:
            raise TencentDocsError(
                f"云端表格写入后结构校验未通过：{val_res.get('err_msg') or val_res}"
            )
        log("Cloud workbook validation passed.")
    else:
        log("Remote workbook already matches all 5 local CSVs; proceeding to export verification.")

    emit(78, "导出在线 .xlsx 并校验 6 表")
    out_dir = Path(download_dir) if download_dir else (STUDIO_RUNTIME_DIR / "qq-docs-export")
    export_res = export_and_verify_workbook(
        client,
        file_id,
        cards_dir,
        out_dir,
        update_local_xlsx=update_local_xlsx,
        allow_shared_write=allow_shared_write,
        sleep_fn=sleep_fn,
        log_cb=log,
        verify_fn=verify_fn,
    )
    emit(100, "同步与 6 表校验完成")
    verify_ok = bool((export_res.get("verify") or {}).get("ok"))
    return {
        "configured": True,
        "dry_run": False,
        **diff_res,
        "ok": verify_ok,
        "exported_path": export_res["exported_path"],
        "verify": export_res["verify"],
        "saved_local_copy": bool((export_res.get("verify") or {}).get("saved_local_copy")),
    }
