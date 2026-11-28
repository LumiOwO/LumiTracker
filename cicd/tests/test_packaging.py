"""Packaging selection and compiler failure checks using the tooling interpreter."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("package", ROOT / "cicd/packaging/package.py")
PACKAGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PACKAGE)


class PackagingTests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / "agent/temp/packaging-tests"
        scratch.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=str(scratch), prefix="hyphenated-worktree-")
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_directory_selection_rejects_zero_and_ambiguous_matches(self):
        with self.assertRaisesRegex(ValueError, "found 0"):
            PACKAGE.select_app_dir(self.root)
        app = self.root / "LumiTrackerApp-1.3.14-beta2"
        app.mkdir()
        self.assertEqual((str(app), "1.3.14-beta2"), PACKAGE.select_app_dir(self.root))
        (self.root / "LumiTrackerApp-1.3.15").mkdir()
        with self.assertRaisesRegex(ValueError, "found 2"):
            PACKAGE.select_app_dir(self.root)
        self.assertEqual(str(app), PACKAGE.select_app_dir(self.root, "1.3.14-beta2")[0])
        with self.assertRaisesRegex(ValueError, "found 0"):
            PACKAGE.select_app_dir(self.root, "missing")

    def test_compiler_discovery_precedence(self):
        with patch.dict(os.environ, {"INNO_SETUP_COMPILER": "configured"}, clear=True), patch.object(PACKAGE.shutil, "which", return_value="on-path"):
            self.assertEqual("explicit", PACKAGE.find_inno_setup("explicit"))
            self.assertEqual("configured", PACKAGE.find_inno_setup())
        with patch.dict(os.environ, {}, clear=True), patch.object(PACKAGE.shutil, "which", return_value="on-path"):
            self.assertEqual("on-path", PACKAGE.find_inno_setup())
        x86, native = self.root / "x86", self.root / "native"
        for directory in (x86, native):
            compiler = directory / "Inno Setup 6/ISCC.exe"
            compiler.parent.mkdir(parents=True)
            compiler.touch()
        with patch.dict(os.environ, {"ProgramFiles(x86)": str(x86), "ProgramFiles": str(native)}, clear=True), patch.object(PACKAGE.shutil, "which", return_value=None):
            self.assertEqual(str(x86 / "Inno Setup 6/ISCC.exe"), PACKAGE.find_inno_setup())
            (x86 / "Inno Setup 6/ISCC.exe").unlink()
            self.assertEqual(str(native / "Inno Setup 6/ISCC.exe"), PACKAGE.find_inno_setup())

    def test_missing_script_and_compiler_raise(self):
        with self.assertRaises(FileNotFoundError):
            PACKAGE.run_inno_setup(self.root / "missing.iss", sys.executable, {})
        script = self.root / "setup.iss"
        script.touch()
        with self.assertRaises(FileNotFoundError):
            PACKAGE.run_inno_setup(script, self.root / "missing.exe", {})

    @unittest.skipUnless(os.name == "nt", "Windows Inno Setup invocation")
    def test_cli_propagates_compiler_exit_code(self):
        publish = self.root / "isolated publish"
        app = publish / "LumiTracker/LumiTrackerApp-1.3.14-beta2"
        (app / "python").mkdir(parents=True)
        (app / "python/python.exe").write_bytes(b"fixture runtime")
        (app / "assets/images").mkdir(parents=True)
        (app / "app.txt").write_text("fixture", encoding="ascii")
        compiler = self.root / "failed-compiler.cmd"
        compiler.write_text("@exit /b 7\n", encoding="ascii")
        result = subprocess.run([sys.executable, "-B", str(ROOT / "cicd/packaging/package.py"), str(publish),
                                 "--repo-root", str(ROOT), "--version", "1.3.14-beta2", "--iscc", str(compiler)],
                                capture_output=True, text=True)
        self.assertEqual(7, result.returncode, result.stdout + result.stderr)
        self.assertIn("exit code 7", result.stderr)
        self.assertTrue((publish / "LumiTracker_v1.3.14-beta2.7z").is_file())


if __name__ == "__main__":
    unittest.main()
