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
        with patch.dict(os.environ, {"ProgramFiles(x86)": str(x86), "ProgramFiles": str(native)}, clear=True), patch.object(PACKAGE.shutil, "which", return_value=None), patch.object(PACKAGE, "_find_inno_setup_registry", return_value=None):
            self.assertEqual(str(x86 / "Inno Setup 6/ISCC.exe"), PACKAGE.find_inno_setup())
            (x86 / "Inno Setup 6/ISCC.exe").unlink()
            self.assertEqual(str(native / "Inno Setup 6/ISCC.exe"), PACKAGE.find_inno_setup())
            (native / "Inno Setup 6/ISCC.exe").unlink()
            with self.assertRaises(FileNotFoundError):
                PACKAGE.find_inno_setup()
        with patch.dict(os.environ, {}, clear=True), patch.object(PACKAGE.shutil, "which", return_value=None), patch.object(PACKAGE, "_find_inno_setup_registry", return_value="reg-iscc"):
            self.assertEqual("reg-iscc", PACKAGE.find_inno_setup())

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
            "numpy/__init__.py", "numpy.libs/openblas.dll",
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

    def CreateCompleteStagedPublish(self, version="1.3.14-beta2"):
        publish = self.root / "isolated publish"
        root = publish / "LumiTracker"
        app = root / f"LumiTrackerApp-{version}"
        for rel in (
            "LumiTrackerApp.exe",
            "LumiTrackerOB.exe",
            "assets/images/empty.png",
            "python/python.exe",
            "watcher/main.py",
        ):
            p = app / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"fixture-data")
        launcher = root / "LumiTracker.exe"
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.write_bytes(b"fixture-launcher")
        return publish, root, app

    def test_protocol_gate_is_decoupled_from_business_files_and_guards_invariants(self):
        publish, root, app = self.CreateCompleteStagedPublish("1.4.0-beta1")
        py_files = PACKAGE.get_all_files(str(app / "python"))
        img_files = PACKAGE.get_all_files(str(app / "assets/images"))
        patch_only = PACKAGE.get_all_files(str(app)) - (py_files | img_files)
        # Valid staging passes both full and patch-only gates without hardcoding runtime filenames.
        PACKAGE.validate_staged_release(root, app, "1.4.0-beta1", False, py_files, img_files, patch_only)
        PACKAGE.validate_staged_release(root, app, "1.4.0-beta1", True, py_files, img_files, patch_only)

        for name, bucket, error in (
            ("fonts/demo.TtF", "patch", "Forbidden font"),
            ("assets/images/demo.OTF", "assets", "Forbidden font"),
            ("python/demo.TtF", "python", "Forbidden font"),
            ("assets/database/old.ANN", "patch", "Legacy ANN"),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, error):
                extra = {str(app / name)}
                PACKAGE.validate_staged_release(
                    root, app, "1.4.0-beta1", True,
                    py_files | extra if bucket == "python" else py_files,
                    img_files | extra if bucket == "assets" else img_files,
                    patch_only | extra if bucket == "patch" else patch_only,
                )

        # Full-distribution staging root also rejects leaked font files outside app dir.
        leaked_root_font = root / "leaked.ttf"
        leaked_root_font.write_bytes(b"fake-ttf")
        try:
            with self.assertRaisesRegex(ValueError, "Forbidden font"):
                PACKAGE.validate_staged_release(root, app, "1.4.0-beta1", False, py_files, img_files, patch_only)
        finally:
            leaked_root_font.unlink()

        # Future layout without OB or python/ still passes protocol gate cleanly.
        (app / "LumiTrackerOB.exe").unlink()
        PACKAGE.shutil.rmtree(app / "python")
        PACKAGE.validate_staged_release(
            root, app, "1.4.0-beta1", False,
            python_files=PACKAGE.SortedSet(),
            assets_files=img_files,
            patch_files=PACKAGE.get_all_files(str(app)) - img_files,
        )
        # Restore fixtures for negative protocol checks.
        (app / "LumiTrackerOB.exe").write_bytes(b"fixture-data")
        (app / "python").mkdir()
        (app / "python/python.exe").write_bytes(b"fixture-data")
        py_files = PACKAGE.get_all_files(str(app / "python"))
        patch_only = PACKAGE.get_all_files(str(app)) - (py_files | img_files)

        # Missing all top-level executables fails.
        for exe in list(app.glob("*.exe")):
            exe.unlink()
        with self.assertRaisesRegex(ValueError, "no launchable"):
            PACKAGE.validate_staged_release(root, app, "1.4.0-beta1", True, py_files, img_files, patch_only)
        (app / "LumiTrackerApp.exe").write_bytes(b"fixture-data")

        # Forbidden watcher/test directory fails.
        (app / "watcher/test").mkdir(parents=True)
        (app / "watcher/test/dummy.py").write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "watcher/test"):
            PACKAGE.validate_staged_release(root, app, "1.4.0-beta1", True, py_files, img_files, patch_only)
        PACKAGE.shutil.rmtree(app / "watcher/test")

        # Forbidden test assembly (by pattern) fails.
        (app / "Custom.Tests.dll").write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "Custom.Tests.dll"):
            PACKAGE.validate_staged_release(root, app, "1.4.0-beta1", True, py_files, img_files, patch_only)
        (app / "Custom.Tests.dll").unlink()

        # Stale sibling LumiTrackerApp-* fails in full mode.
        sibling = root / "LumiTrackerApp-1.3.14"
        sibling.mkdir()
        with self.assertRaisesRegex(ValueError, "must contain only LumiTrackerApp-1.4.0-beta1"):
            PACKAGE.validate_staged_release(root, app, "1.4.0-beta1", False, py_files, img_files, patch_only)
        sibling.rmdir()

        # Stale root Utils.bat fails in full mode.
        (root / "Utils.bat").write_bytes(b"old")
        with self.assertRaisesRegex(ValueError, "Utils.bat"):
            PACKAGE.validate_staged_release(root, app, "1.4.0-beta1", False, py_files, img_files, patch_only)
        (root / "Utils.bat").unlink()

        # Missing root LumiTracker.exe fails in full mode.
        (root / "LumiTracker.exe").unlink()
        with self.assertRaisesRegex(ValueError, "LumiTracker.exe"):
            PACKAGE.validate_staged_release(root, app, "1.4.0-beta1", False, py_files, img_files, patch_only)
        (root / "LumiTracker.exe").write_bytes(b"fixture-launcher")

        # Overlapping Patch and Assets paths fail.
        with self.assertRaisesRegex(ValueError, "Overlapping files"):
            PACKAGE.validate_staged_release(
                root, app, "1.4.0-beta1", True,
                python_files=py_files,
                assets_files=img_files,
                patch_files=patch_only | {str(app / "assets/images/empty.png")},
            )

    def test_dynamic_staged_smoke_probes_binaries_and_optional_python(self):
        _, _, app = self.CreateCompleteStagedPublish("1.4.0-beta1")
        calls = []

        def fake_runner(cmd, **kwargs):
            calls.append((cmd, kwargs["env"].get("LUMITRACKER_DATA_ROOT"), kwargs["env"].get("PYTHONDONTWRITEBYTECODE")))
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        PACKAGE.smoke_staged_release(app, runner=fake_runner)
        self.assertEqual(3, len(calls))
        self.assertEqual(["--smoke-resources"], calls[0][0][1:])
        self.assertEqual(["--smoke-resources"], calls[1][0][1:])
        self.assertTrue(calls[0][0][0].endswith("LumiTrackerApp.exe"))
        self.assertTrue(calls[1][0][0].endswith("LumiTrackerOB.exe"))
        self.assertEqual("-B", calls[2][0][1])
        self.assertIn("watcher.protocol.session", calls[2][0][-1])
        self.assertIn("FrameManager('YuanShen', '', False, ctx=ctx)", calls[2][0][-1])
        self.assertEqual("1", calls[2][2])
        self.assertTrue(calls[0][1])

        # Future Python-optional layout skips Python probe cleanly.
        PACKAGE.shutil.rmtree(app / "python")
        calls.clear()
        PACKAGE.smoke_staged_release(app, runner=fake_runner)
        self.assertEqual(2, len(calls))

        # Failing smoke probe raises RuntimeError before packaging.
        def failing_runner(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="missing runtime dll")

        with self.assertRaisesRegex(RuntimeError, "missing runtime dll"):
            PACKAGE.smoke_staged_release(app, runner=failing_runner)

    def test_prepare_publish_staging_preserves_python_baseline_and_cleans_stale(self):
        publish, root, app = self.CreateCompleteStagedPublish("1.4.0-beta1")
        # Run patch-only packaging to create initial Package-Python/Assets/Patch.
        PACKAGE.main(str(publish), skip_full=True, repo_root=ROOT, version="1.4.0-beta1")
        py_zips = list(publish.glob("Package-Python-*.zip"))
        self.assertEqual(1, len(py_zips))
        orig_py_name = py_zips[0].name
        (root / "Utils.bat").write_bytes(b"legacy")
        (publish / "LumiTracker_v1.3.14.7z").write_bytes(b"stale-7z")

        res = PACKAGE.prepare_publish_staging(publish)
        self.assertEqual([], list(publish.glob("Package-*.zip")))
        self.assertEqual([], list(publish.glob("Package-*.txt")))
        self.assertFalse((publish / "LumiTracker_v1.3.14.7z").exists())
        self.assertFalse((root / "Utils.bat").exists())
        self.assertFalse(app.exists())
        self.assertTrue((publish / PACKAGE.PYTHON_BASELINES_DIR / orig_py_name).is_file())
        self.assertGreaterEqual(len(res["removed"]), 7)

        # Recreate identical staged runtime and verify Python package is reused from .python-baselines.
        publish2, _, app2 = self.CreateCompleteStagedPublish("1.4.0-beta2")
        self.assertEqual(publish, publish2)
        PACKAGE.main(str(publish), skip_full=True, repo_root=ROOT, version="1.4.0-beta2")
        reused = list(publish.glob("Package-Python-*.zip"))
        self.assertEqual([orig_py_name], [p.name for p in reused])

    @unittest.skipUnless(os.name == "nt", "Windows Inno Setup invocation")
    def test_cli_propagates_compiler_exit_code(self):
        publish, _, _ = self.CreateCompleteStagedPublish("1.3.14-beta2")
        compiler = self.root / "failed-compiler.cmd"
        compiler.write_text("@exit /b 7\n", encoding="ascii")
        result = subprocess.run([sys.executable, "-B", str(ROOT / "cicd/packaging/package.py"), str(publish),
                                 "--repo-root", str(ROOT), "--version", "1.3.14-beta2", "--iscc", str(compiler)],
                                capture_output=True, text=True)
        self.assertEqual(7, result.returncode, result.stdout + result.stderr)
        self.assertIn("exit code 7", result.stderr)
        self.assertTrue((publish / "LumiTracker_v1.3.14-beta2.7z").is_file())

    def test_protocol_gate_rejects_missing_deps_json_assemblies(self):
        import json

        publish, _, app = self.CreateCompleteStagedPublish("1.4.0-beta2")
        deps = {
            "targets": {
                ".NETCoreApp,Version=v8.0": {
                    "SamplePkg/1.0.0": {
                        "runtime": {"lib/net8.0/SampleManaged.dll": {}},
                        "runtimeTargets": {
                            "runtimes/win-x64/native/SampleNative.dll": {"assetType": "native", "rid": "win-x64"}
                        },
                    }
                }
            }
        }
        (app / "LumiTrackerApp.deps.json").write_text(json.dumps(deps), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "SampleManaged.dll"):
            PACKAGE.main(str(publish), skip_full=True, repo_root=ROOT, version="1.4.0-beta2")

        # Once both declared managed and native assets exist, protocol gate passes.
        (app / "SampleManaged.dll").write_bytes(b"managed")
        native = app / "runtimes" / "win-x64" / "native" / "SampleNative.dll"
        native.parent.mkdir(parents=True, exist_ok=True)
        native.write_bytes(b"native")
        PACKAGE.main(str(publish), skip_full=True, repo_root=ROOT, version="1.4.0-beta2")


if __name__ == "__main__":
    unittest.main()
