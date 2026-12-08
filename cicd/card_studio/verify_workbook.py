"""Isolated QQ Docs workbook export and 6-CSV byte-for-byte zero-diff verification."""

import difflib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import STUDIO_RUNTIME_DIR
from .rules import check_write

WORKBOOK_FILENAME = "【七圣】多语言文本&卡牌数据.xlsx"
EXPECTED_TABLES = ("characters", "actions", "tokens", "artifacts", "share_code", "language")


def _check_direct_excel_read(xlsx_path, python_exe, timeout=30):
    """Verify the workbook opens directly with pandas/openpyxl without requiring COM resave."""
    code = (
        "import sys, pandas as pd; "
        "xls = pd.ExcelFile(sys.argv[1]); "
        "assert xls.sheet_names, 'empty workbook'"
    )
    proc = subprocess.run(
        [str(python_exe), "-B", "-c", code, str(xlsx_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return proc.returncode == 0, (proc.stderr or proc.stdout or "").strip()


def verify_workbook(
    workbook_path,
    cards_dir,
    python_exe=None,
    scratch_parent=None,
    timeout=120,
    save_verified_to=None,
    allow_shared_write=False,
):
    """Export workbook in an isolated temp dir and compare all 6 CSVs against cards/generated/."""
    workbook_path = Path(workbook_path).resolve()
    cards_dir = Path(cards_dir).resolve()
    generate_script = cards_dir / "generate.py"
    baseline_dir = cards_dir / "generated"

    if not workbook_path.is_file():
        raise FileNotFoundError(f"未找到表格文件：{workbook_path}")
    if not generate_script.is_file():
        raise FileNotFoundError(f"未找到导出脚本：{generate_script}")
    if not baseline_dir.is_dir():
        raise FileNotFoundError(f"未找到基准 CSV 目录：{baseline_dir}")

    scratch_root = Path(scratch_parent) if scratch_parent else (STUDIO_RUNTIME_DIR / "workbook-verify")
    scratch_root.mkdir(parents=True, exist_ok=True)
    exe = str(python_exe or sys.executable)

    with tempfile.TemporaryDirectory(prefix="wb-", dir=str(scratch_root)) as tmp_dir:
        tmp = Path(tmp_dir)
        staged_xlsx = tmp / WORKBOOK_FILENAME
        shutil.copy2(generate_script, tmp / "generate.py")
        shutil.copy2(workbook_path, staged_xlsx)
        orig_xlsx_bytes = staged_xlsx.read_bytes()
        (tmp / "generated").mkdir()

        proc = subprocess.run(
            [exe, "-B", "generate.py"],
            cwd=str(tmp),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        resaved_by_excel = staged_xlsx.read_bytes() != orig_xlsx_bytes
        if proc.returncode != 0:
            return {
                "ok": False,
                "returncode": proc.returncode,
                "resaved_by_excel": resaved_by_excel,
                "saved_local_copy": False,
                "direct_readable": False,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "tables": [],
                "error": f"generate.py 导出失败（退出码 {proc.returncode}）。",
            }

        exported_dir = tmp / "generated"
        tables = []
        all_match = True
        for name in EXPECTED_TABLES:
            filename = f"{name}.csv"
            base_file = baseline_dir / filename
            exp_file = exported_dir / filename
            if not exp_file.is_file():
                all_match = False
                tables.append({"table": name, "status": "missing_export", "match": False, "diff": []})
                continue
            if not base_file.is_file():
                all_match = False
                tables.append({"table": name, "status": "missing_baseline", "match": False, "diff": []})
                continue

            base_bytes = base_file.read_bytes()
            exp_bytes = exp_file.read_bytes()
            exact = base_bytes == exp_bytes
            diff_lines = []
            if not exact:
                all_match = False
                diff_lines = list(difflib.unified_diff(
                    base_bytes.decode("utf-8", errors="replace").splitlines(),
                    exp_bytes.decode("utf-8", errors="replace").splitlines(),
                    fromfile=f"baseline/{filename}",
                    tofile=f"exported/{filename}",
                    n=2,
                    lineterm="",
                ))[:80]
                if not diff_lines:
                    diff_lines = ["（文本内容一致，但字节不完全相同，例如 CRLF/LF 换行符或 UTF-8 BOM 差异）"]
            tables.append({
                "table": name,
                "status": "match" if exact else "diff",
                "match": exact,
                "diff": diff_lines,
            })

        direct_readable = False
        direct_read_error = ""
        saved_local_copy = False
        saved_path = ""
        if all_match and save_verified_to is not None:
            dest = check_write(Path(save_verified_to), allow_shared_write=allow_shared_write)
            direct_readable, direct_read_error = _check_direct_excel_read(staged_xlsx, exe)
            if not direct_readable:
                return {
                    "ok": False,
                    "returncode": 0,
                    "resaved_by_excel": resaved_by_excel,
                    "saved_local_copy": False,
                    "direct_readable": False,
                    "stdout": proc.stdout,
                    "stderr": proc.stderr,
                    "tables": tables,
                    "error": f"校验后的 .xlsx 无法通过 openpyxl 直接打开：{direct_read_error}",
                }
            # Copy the post-generate.py clean workbook atomically so future opens succeed immediately.
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp_dest = dest.parent / f".{dest.name}.tmp-{os.getpid()}"
            try:
                shutil.copy2(staged_xlsx, tmp_dest)
                os.replace(tmp_dest, dest)
            finally:
                if tmp_dest.exists():
                    tmp_dest.unlink()
            saved_local_copy = True
            saved_path = str(dest)

        return {
            "ok": all_match,
            "returncode": 0,
            "resaved_by_excel": resaved_by_excel,
            "saved_local_copy": saved_local_copy,
            "saved_path": saved_path,
            "direct_readable": direct_readable,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "tables": tables,
        }
