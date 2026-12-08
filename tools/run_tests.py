"""Run the test suite in several processes at once (#176).

    python tools/run_tests.py [--jobs N] [pattern]

The suite runs one test after another, and the positions tests alone take
most of a minute. Here each module's tests are dealt out in turn to N
processes, so the slow ones run side by side. Each process is its own
`python -m unittest`, with its own Tk. Exit status 0 only when every
process passes.
"""

import argparse
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"


def _ids(suite: unittest.TestSuite) -> list[str]:
    found: list[str] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            found.extend(_ids(item))
        else:
            found.append(item.id())
    return found


def deal(ids: list[str], jobs: int) -> list[list[str]]:
    """Each module's tests in turn to the next process, so no process
    gets a whole slow module."""
    buckets: list[list[str]] = [[] for _ in range(max(1, jobs))]
    for index, test in enumerate(sorted(ids)):
        buckets[index % len(buckets)].append(test)
    return [bucket for bucket in buckets if bucket]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1))
    parser.add_argument("pattern", nargs="?", default="test*.py")
    args = parser.parse_args()
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    sys.path[:0] = [str(ROOT / "src"), str(TESTS)]
    suite = unittest.defaultTestLoader.discover(
        str(TESTS), pattern=args.pattern, top_level_dir=str(TESTS)
    )
    ids = _ids(suite)
    broken = [test for test in ids if test.startswith("unittest.loader")]
    if broken:
        # A module that does not import: run it alone to show why.
        ids = [test for test in ids if test not in broken]
    started = time.perf_counter()
    running = [
        subprocess.Popen(
            [sys.executable, "-m", "unittest", "-q", *bucket],
            cwd=TESTS,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for bucket in deal(ids, args.jobs)
    ]
    failed = bool(broken)
    for process in running:
        output, _ = process.communicate()
        if process.returncode != 0:
            failed = True
            print(output)
    for test in broken:
        print(f"Could not load {test}: run python -m unittest discover -s tests")
    took = time.perf_counter() - started
    print(f"{len(ids)} tests in {len(running)} processes, {took:.1f} s: "
          + ("FAILED" if failed else "OK"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
