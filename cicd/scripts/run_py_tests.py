"""Run isolated Python test scripts or balanced unittest discovery shards."""

import argparse
import os
import re
import subprocess
import sys
import time
import unittest
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def discover(directory, pattern):
    loader = unittest.TestLoader()
    suite = loader.discover(str(directory), pattern=pattern, top_level_dir=str(directory))
    if loader.errors:
        raise ValueError("\n".join(loader.errors))
    modules = defaultdict(lambda: defaultdict(list))
    for test in flatten(suite):
        modules[type(test).__module__][type(test)].append(test.id())

    sharded, whole = [], []
    for module, classes in modules.items():
        small = []
        for cls, ids in classes.items():
            if len(ids) <= 8:
                small.extend(ids)
                continue
            for start in range(0, len(ids), 6):
                chunk = ids[start:start + 6]
                label = f"{module}.{cls.__name__}[{start + 1}-{start + len(chunk)}]"
                sharded.append((label, chunk, len(chunk)))
        if small:
            whole.append((module, small, len(small)))
    return sharded + whole, suite.countTestCases()


def execute(targets, directory):
    flags = []
    if sys.flags.ignore_environment:
        flags.append("-E")
    if sys.flags.dont_write_bytecode:
        flags.append("-B")
    if directory:
        flags.extend(["-m", "unittest"])
    env = os.environ.copy()
    if directory:
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(Path.cwd()), env.get("PYTHONPATH"))))
    start = time.perf_counter()
    proc = subprocess.run([sys.executable, *flags, *targets], cwd=directory, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace")
    counts = re.findall(r"^Ran (\d+) tests? in ", proc.stdout, re.MULTILINE)
    return proc, int(counts[-1]) if counts else 0, time.perf_counter() - start


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=1)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--files", nargs="+")
    mode.add_argument("--discover", type=Path)
    parser.add_argument("--pattern", default="test_*.py")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    start = time.perf_counter()
    if args.discover:
        sys.path.insert(0, str(Path.cwd()))
    if args.files:
        units = [(Path(script).name, [script], None) for script in args.files]
        discovered = None
    else:
        try:
            units, discovered = discover(args.discover.resolve(), args.pattern)
        except (ImportError, ValueError) as exc:
            parser.error(str(exc))
        if not discovered:
            parser.error("No tests discovered")

    failed = executed = 0
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        pending = {pool.submit(execute, targets, args.discover): (label, expected)
                   for label, targets, expected in units}
        for future in as_completed(pending):
            label, expected = pending[future]
            proc, count, elapsed = future.result()
            executed += count
            ok = proc.returncode == 0 and (expected is None or count == expected)
            print(f"{'PASS' if ok else 'FAIL'} {label} ({count} tests, {elapsed:.2f}s)", flush=True)
            if not ok:
                failed += 1
                print(proc.stdout, flush=True)
                if expected is not None and count != expected:
                    print(f"Expected {expected} tests, executed {count}")
    totals = f"{len(units)} units, {failed} failed, {executed} executed"
    if discovered is not None:
        totals += f", {discovered} discovered"
    print(f"{totals} in {time.perf_counter() - start:.2f}s")
    return int(bool(failed) or (discovered is not None and discovered != executed))


if __name__ == "__main__":
    raise SystemExit(main())
