"""Exercise verification guards and the real Windows batch entry points."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[2]
POWERSHELL = shutil.which("powershell.exe")
CMD = shutil.which("cmd.exe")
TEMP_ROOT = ROOT / "agent/temp"
WRAPPERS = {
    "verify_fast.bat": [],
    "verify_nobuild.bat": ["-SkipBuild"],
    "verify_all_videos.bat": ["-Suite", "all", "-Jobs", "4"],
}
STUB = """[IO.File]::WriteAllText($env:VERIFY_ARGS_FILE, (ConvertTo-Json -InputObject @($args) -Compress))
exit ([int]$env:VERIFY_EXIT_CODE)
"""
AST_CHECK = r"""
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:VERIFY_SOURCE, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$forward = @($ast.FindAll({ param($node)
    $node -is [System.Management.Automation.Language.IfStatementAst] -and
    $node.Extent.Text.Contains("'--jobs'")
}, $true))
if ($forward.Count -ne 1) { throw 'Expected one jobs forwarding statement.' }
$results = @()
foreach ($Jobs in @(1, 4, 61)) {
    foreach ($Benchmark in @($false, $true)) {
        $arguments = @('run', '--suite', 'fast')
        # Evaluate in the current scope so the assignment can be inspected.
        . ([scriptblock]::Create($forward[0].Extent.Text))
        $results += ,@($Jobs, $Benchmark, $arguments)
    }
}
$gate = @($ast.FindAll({ param($node)
    $node -is [System.Management.Automation.Language.CommandAst] -and
    $node.GetCommandName() -eq 'Invoke-Checked' -and
    $node.Extent.Text.Contains("'cicd\tests'")
}, $true))
if ($gate.Count -ne 1 -or -not $gate[0].Extent.Text.Contains('$toolingPython.Source')) {
    throw 'The cicd suite must use the checked tooling Python invocation.'
}
$discover = @($ast.FindAll({ param($node)
    $node -is [System.Management.Automation.Language.AssignmentStatementAst] -and
    $node.Left.Extent.Text -eq '$toolingPython'
}, $true))
if ($discover.Count -ne 1) { throw 'Expected one tooling Python discovery assignment.' }
$resolved = . ([scriptblock]::Create($discover[0].Right.Extent.Text))
if ($null -eq $resolved -or $resolved -is [array] -or -not ($resolved.Source -is [string])) {
    throw 'Tooling Python discovery must resolve to a single command with a string Source.'
}
ConvertTo-Json -InputObject $results -Depth 4 -Compress
"""


@unittest.skipUnless(os.name == "nt" and POWERSHELL and CMD, "Windows PowerShell and cmd are required")
class VerifyCliTests(unittest.TestCase):
    def setUp(self):
        TEMP_ROOT.mkdir(parents=True, exist_ok=True)
        self.workspace = tempfile.TemporaryDirectory(prefix="verify cli ! ", dir=TEMP_ROOT)
        self.addCleanup(self.workspace.cleanup)
        self.work = Path(self.workspace.name)
        self.cwd = self.work / "unrelated working directory !"
        self.cwd.mkdir()

    def run_powershell(self, *args, timeout=10, env=None):
        return subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", *args],
            cwd=self.cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", timeout=timeout,
        )

    def test_benchmark_parallelism_fails_before_build_in_three_seconds(self):
        start = time.monotonic()
        result = self.run_powershell("-File", str(ROOT / "cicd/scripts/verify.ps1"), "-Benchmark", "-Jobs", "2", timeout=3)
        self.assertLess(time.monotonic() - start, 3)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("-Benchmark requires -Jobs 1 for noise-free latency measurements.", result.stdout)
        self.assertNotIn("LumiTracker.sln", result.stdout)

    def test_jobs_range_fails_parameter_binding_immediately(self):
        for jobs in ("0", "62"):
            with self.subTest(jobs=jobs):
                start = time.monotonic()
                result = self.run_powershell("-File", str(ROOT / "cicd/scripts/verify.ps1"), "-Jobs", jobs, timeout=3)
                self.assertLess(time.monotonic() - start, 3)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("ParameterArgumentValidationError", result.stdout)
                self.assertIn("Jobs", result.stdout)
                self.assertNotIn("LumiTracker.sln", result.stdout)

    def test_ast_jobs_forwarding_and_checked_tooling_gate(self):
        script = self.work / "inspect.ps1"
        script.write_text(AST_CHECK, encoding="ascii")
        # Put two dummy python.exe applications ahead of PATH to prove discovery returns one string Source.
        py_a = self.work / "py_a"
        py_b = self.work / "py_b"
        py_a.mkdir()
        py_b.mkdir()
        (py_a / "python.exe").write_bytes(b"")
        (py_b / "python.exe").write_bytes(b"")
        env = dict(os.environ, VERIFY_SOURCE=str(ROOT / "cicd/scripts/verify.ps1"),
                   PATH=str(py_a) + os.pathsep + str(py_b) + os.pathsep + os.environ.get("PATH", ""))
        result = self.run_powershell("-File", str(script), env=env)
        self.assertEqual(result.returncode, 0, result.stdout)
        for jobs, benchmark, arguments in json.loads(result.stdout):
            expected = ["run", "--suite", "fast"]
            if jobs > 1 and not benchmark:
                expected += ["--jobs", str(jobs)]
            self.assertEqual(arguments, expected)

    def run_wrapper(self, wrapper, arguments, *, ci, exit_code, script=None, raw_tail=None, interactive_pause=False):
        stub = self.work / "verify stub !.ps1"
        stub.write_text(STUB, encoding="ascii")
        output = self.work / "arguments.json"
        if output.exists():
            output.unlink()
        env = dict(os.environ, LUMITRACKER_VERIFY_SCRIPT=str(stub),
                   VERIFY_ARGS_FILE=str(output), VERIFY_EXIT_CODE=str(exit_code))
        env.pop("CI", None)
        if ci is not None:
            env["CI"] = ci
        if script is not None:
            env.pop("LUMITRACKER_VERIFY_SCRIPT")
        batch = script if script is not None else ROOT / "cicd" / wrapper
        arg_tail = raw_tail if raw_tail is not None else subprocess.list2cmdline(arguments)
        # /s /c requires an outer quote pair around a quoted executable path.
        command = (subprocess.list2cmdline([CMD]) + ' /d /v:off /s /c ""' + str(batch)
                   + '" ' + arg_tail + '"')
        result = subprocess.run(
            command, cwd=self.cwd, env=env,
            input="\r\n" if interactive_pause else None,
            stdin=None if interactive_pause else subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", timeout=10,
        )
        self.assertEqual(result.returncode, exit_code, result.stdout)
        self.assertTrue(output.exists(), result.stdout)
        if interactive_pause:
            self.assertTrue(result.stdout.strip(), "Expected interactive pause prompt output.")
        else:
            self.assertEqual(result.stdout.strip(), "", "Unexpected output (including pause): " + result.stdout)
        return json.loads(output.read_text(encoding="utf-8-sig"))

    def test_all_real_wrappers_preserve_quoted_arguments_and_exit_codes(self):
        extra = ["-BaselineReport", r"path with spaces\!test3 & report.json", "-CompareSubset", "", "tail!"]
        for wrapper, defaults in WRAPPERS.items():
            for ci, pause_flags, exit_code in ((None, ["--no-pause"], 7), ("1", [], 0), ("1", ["--no-pause"], 7)):
                with self.subTest(wrapper=wrapper, ci=ci, pause_flags=pause_flags, exit_code=exit_code):
                    arguments = [*pause_flags, *extra[:2], *pause_flags, *extra[2:]]
                    actual = self.run_wrapper(wrapper, arguments, ci=ci, exit_code=exit_code)
                    self.assertEqual(actual, defaults + extra)

    def test_all_real_wrappers_accept_caret_escaped_ampersand_and_preserve_exit_across_pause(self):
        for wrapper, defaults in WRAPPERS.items():
            with self.subTest(wrapper=wrapper, mode="caret-ampersand"):
                actual = self.run_wrapper(
                    wrapper, [], ci=None, exit_code=7,
                    raw_tail="--no-pause -Jobs 0 -BaselineReport report^&name.json -CompareSubset",
                )
                self.assertEqual(actual, defaults + ["-Jobs", "0", "-BaselineReport", "report&name.json", "-CompareSubset"])
            with self.subTest(wrapper=wrapper, mode="interactive-pause"):
                actual = self.run_wrapper(
                    wrapper, ["-CompareSubset"], ci=None, exit_code=7,
                    interactive_pause=True,
                )
                self.assertEqual(actual, defaults + ["-CompareSubset"])

    def test_script_relative_lookup_works_in_a_path_with_spaces(self):
        scripts = self.work / "repo with spaces !" / "cicd"
        (scripts / "scripts").mkdir(parents=True)
        (scripts / "scripts/verify.ps1").write_text(STUB, encoding="ascii")
        for wrapper, defaults in WRAPPERS.items():
            with self.subTest(wrapper=wrapper):
                batch = scripts / wrapper
                shutil.copyfile(ROOT / "cicd" / wrapper, batch)
                actual = self.run_wrapper(wrapper, ["--no-pause"], ci=None, exit_code=7, script=batch)
                self.assertEqual(actual, defaults)


if __name__ == "__main__":
    unittest.main()
