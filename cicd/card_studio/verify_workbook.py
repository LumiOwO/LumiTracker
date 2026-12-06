"""Isolated QQ Docs workbook export and 6-CSV byte-for-byte zero-diff verification."""

import difflib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import STUDIO_RUNTIME_DIR

WORKBOOK_FILENAME = "【七圣】多语言文本&卡牌数据.xlsx"
EXPECTED_TABLES = ("characters", "actions", "tokens", "artifacts", "share_code", "language")


def verify_workbook(workbook_path, cards_dir, python_exe=None, scratch_parent=None, timeout=120):
    """Export workbook in an isolated temp dir and compare all 6 CSVs against cards/generated/."""
    workbook_path = Path(workbook_path).resolve()
    cards_dir = Path(cards_dir).resolve()
    generate_script = cards_dir / "generate.py"
    baseline_dir = cards_dir / "generated"

    if not workbook_path.is_file():
        raise FileNotFoundError(f"Workbook not found: {workbook_path}")
    if not generate_script.is_file():
        raise FileNotFoundError(f"Exporter script not found: {generate_script}")
    if not baseline_dir.is_dir():
        raise FileNotFoundError(f"Baseline generated CSV directory not found: {baseline_dir}")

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
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "tables": [],
                "error": f"generate.py exited with code {proc.returncode}",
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
            tables.append({
                "table": name,
                "status": "match" if exact else "diff",
                "match": exact,
                "diff": diff_lines,
            })

        return {
            "ok": all_match,
            "returncode": 0,
            "resaved_by_excel": resaved_by_excel,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "tables": tables,
        }
