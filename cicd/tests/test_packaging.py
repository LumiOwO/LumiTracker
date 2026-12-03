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

    def CreateRuntime(self):
        runtime = self.root / "publish/LumiTracker/LumiTrackerApp-1.3.14/python"
        runtime.mkdir(parents=True)
        return runtime

    def test_prune_removes_tooling_and_preserves_runtime(self):
        runtime = self.CreateRuntime()
        packages = "Lib/site-packages/"
        removed = ["Scripts/pip.exe", "__pycache__/module.cpython-39.pyc", "orphan.pyc",
                   "old.pyo", packages + "distutils-precedence.pth"]
        removed += [packages + name + "/fixture.py" for name in (
            "pip", "setuptools", "wheel", "pkg_resources", "_distutils_hack",
            "pip-24.0.dist-info", "setuptools-59.2.dist-info", "wheel-0.43.dist-info",
            "numpy/tests", "numpy/core/tests", "numpy/core/nested/tests",
            "numpy/testing", "numpy/f2py", "numpy/distutils", "numpy/doc",
            "numpy/core/include", "numpy/_core/include", "numpy/core/lib", "numpy/random/lib")]
        removed += [packages + "cv2/data/haarcascade.xml"]
        removed += [packages + "numpy/example" + extension for extension in
                    (".pyi", ".lib", ".a", ".h", ".hpp", ".pxd", ".c", ".cpp", ".chm")]
        kept = ["python.exe", "python39.dll", "python39.zip", "python39._pth", "select.pyd"]
        kept += [packages + name for name in (
            "cv2/cv2.pyd", "cv2/config.py", "cv2/__init__.py", "numpy/core/_multiarray_umath.pyd",
            "numpy/__init__.py", "numpy.libs/openblas.dll", "annoy/annoylib.pyd",
            "windows_capture/windows_capture.pyd", "overrides/__init__.py",
            "numpy-1.26.4.dist-info/METADATA", "opencv_python_headless-4.10.0.84.dist-info/RECORD")]
        for name in removed + kept:
            path = runtime / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
        PACKAGE.prune_staged_python(runtime)
        PACKAGE.prune_staged_python(runtime)
        self.assertEqual(set(kept), {path.relative_to(runtime).as_posix()
                                    for path in runtime.rglob("*") if path.is_file()})
        for name in kept:
            self.assertEqual(b"fixture", (runtime / name).read_bytes())

    def test_prune_rejects_non_staged_runtime(self):
        runtime = self.root / "python"
        runtime.mkdir()
        with self.assertRaisesRegex(ValueError, "Not a staged"):
            PACKAGE.prune_staged_python(runtime)

    @unittest.skipUnless(os.name == "nt", "Windows junction safety")
    def test_prune_rejects_root_junction(self):
        runtime = self.CreateRuntime()
        runtime.rmdir()
        target = self.root / "runtime-target"
        target.mkdir()
        sentinel = target / "orphan.pyc"
        sentinel.write_bytes(b"preserve")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(runtime), str(target)],
                       check=True, capture_output=True)
        with self.assertRaisesRegex(ValueError, "reparse-point"):
            PACKAGE.prune_staged_python(runtime)
        self.assertEqual(b"preserve", sentinel.read_bytes())

    @unittest.skipUnless(os.name == "nt", "Windows junction safety")
    def test_prune_rejects_internal_junction_before_any_deletion(self):
        runtime = self.CreateRuntime()
        script = runtime / "Scripts/pip.exe"
        script.parent.mkdir()
        script.write_bytes(b"preserve")
        target = self.root / "library-target"
        sentinel = target / "site-packages/pip/__init__.py"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_bytes(b"preserve")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(runtime / "Lib"), str(target)],
                       check=True, capture_output=True)
        with self.assertRaisesRegex(ValueError, "reparse-point"):
            PACKAGE.prune_staged_python(runtime)
        self.assertEqual(b"preserve", sentinel.read_bytes())
        self.assertEqual(b"preserve", script.read_bytes())

    def CreateWatcher(self):
        watcher = self.root / "publish/LumiTracker/LumiTrackerApp-1.3.14/watcher"
        watcher.mkdir(parents=True)
        return watcher

    def test_prune_watcher_removes_bytecode_and_preserves_sources(self):
        watcher = self.CreateWatcher()
        removed = ["__pycache__/main.cpython-39.pyc", "capture/__pycache__/base.cpython-39.pyc",
                   "stray.pyc", "capture/stray.pyo"]
        kept = ["main.py", "capture/base.py", "db/runtime.py"]
        for name in removed + kept:
            path = watcher / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
        PACKAGE.prune_staged_watcher(watcher)
        PACKAGE.prune_staged_watcher(watcher)
        self.assertEqual(set(kept), {path.relative_to(watcher).as_posix()
                                    for path in watcher.rglob("*") if path.is_file()})
        for name in kept:
            self.assertEqual(b"fixture", (watcher / name).read_bytes())

    def test_prune_watcher_rejects_non_staged_directory(self):
        watcher = self.root / "watcher"
        watcher.mkdir()
        with self.assertRaisesRegex(ValueError, "Not a staged"):
            PACKAGE.prune_staged_watcher(watcher)

    @unittest.skipUnless(os.name == "nt", "Windows junction safety")
    def test_prune_watcher_rejects_junction_before_any_deletion(self):
        watcher = self.CreateWatcher()
        local_pyc = watcher / "stray.pyc"
        local_pyc.write_bytes(b"preserve")
        target = self.root / "watcher-target"
        sentinel = target / "__pycache__/base.cpython-39.pyc"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_bytes(b"preserve")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(watcher / "capture"), str(target)],
                       check=True, capture_output=True)
        with self.assertRaisesRegex(ValueError, "reparse-point"):
            PACKAGE.prune_staged_watcher(watcher)
        self.assertEqual(b"preserve", sentinel.read_bytes())
        self.assertEqual(b"preserve", local_pyc.read_bytes())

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
