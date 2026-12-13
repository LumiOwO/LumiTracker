"""Exercise the verification runner in subprocesses."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "cicd/scripts/run_py_tests.py"


class RunnerTests(unittest.TestCase):
    def setUp(self):
        temp_root = ROOT / "agent/temp"
        temp_root.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=temp_root)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def Run(self, *args):
        return subprocess.run([sys.executable, "-B", str(RUNNER), *args], capture_output=True, text=True)

    def test_serial_files_and_failure(self):
        first, second = self.root / "first.py", self.root / "second.py"
        first.write_text("import sys\nassert sys.flags.dont_write_bytecode\n", encoding="utf-8")
        second.write_text("raise RuntimeError('failure marker')", encoding="utf-8")
        result = self.Run("--jobs", "1", "--files", first, second)
        self.assertEqual(result.returncode, 1)
        self.assertIn("PASS first.py", result.stdout)
        self.assertIn("failure marker", result.stdout)
        self.assertEqual(self.Run("--files", first).returncode, 0)

    def test_count_mismatch(self):
        script = self.root / "test_count.py"
        script.write_text("import unittest, sys\nclass Counts(unittest.TestCase):\n"
                          "    def test_exit(self):\n"
                          "        import os\n"
                          "        os._exit(0)\n", encoding="utf-8")
        result = self.Run("--discover", self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("0 executed, 1 discovered", result.stdout)

    def test_shards(self):
        script = self.root / "test_large.py"
        script.write_text("import unittest\nclass Large(unittest.TestCase):\n" +
                          "".join(f"    def test_{i}(self): pass\n" for i in range(23)), encoding="utf-8")
        args = ("--discover", self.root, "--jobs", "3")
        result = self.Run(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("4 units, 0 failed, 23 executed, 23 discovered", result.stdout)
        script.write_text(script.read_text() + "    def test_bad(self): self.fail('broken')\n", encoding="utf-8")
        result = self.Run(*args)
        self.assertEqual(result.returncode, 1)
        self.assertIn("broken", result.stdout)
