"""Run the test suite in several processes at once (#176).

    python tools/run_tests.py [--jobs N] [pattern]

The suite runs one test after another, and the positions tests alone take
most of a minute. Here each module's tests are dealt out in turn to N
processes, so the slow ones run side by side. Each process runs its share
with its own Tk; the test names reach it in a file, not on its command
line, which Windows caps at 32,767 characters. Exit status: 0 when every
test passes, 1 on any failure, crash or module that does not import, 5
when no test was found (as unittest's own).
"""

import argparse
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
NO_TESTS = 5


def _cases(suite: unittest.TestSuite) -> list[unittest.TestCase]:
    found: list[unittest.TestCase] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            found.extend(_cases(item))
        else:
            found.append(item)
    return found


def deal(ids: list[str], jobs: int) -> list[list[str]]:
    """Each module's tests in turn to the next process, so no process
    gets a whole slow module."""
    buckets: list[list[str]] = [[] for _ in range(max(1, jobs))]
    for index, test in enumerate(sorted(ids)):
        buckets[index % len(buckets)].append(test)
    return [bucket for bucket in buckets if bucket]


def _child(names_file: str, tests: Path) -> int:
    """Run the tests named one per line in names_file."""
    sys.path[:0] = [str(ROOT / "src"), str(tests)]
    names = Path(names_file).read_text(encoding="utf-8").split()
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    result = unittest.TextTestRunner(verbosity=0).run(suite)
    return 0 if result.wasSuccessful() else 1


def _jobs(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("--jobs must be 1 or more")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=_jobs, default=min(8, os.cpu_count() or 1))
    parser.add_argument("--child", help=argparse.SUPPRESS)
    # Another tests folder: the runner's own tests use a made-up one.
    parser.add_argument("--tests", default=str(TESTS), help=argparse.SUPPRESS)
    parser.add_argument("pattern", nargs="?", default="test*.py")
    args = parser.parse_args()
    tests = Path(args.tests).resolve()
    if args.child:
        return _child(args.child, tests)
    sys.path[:0] = [str(ROOT / "src"), str(tests)]
    cases = _cases(
        unittest.defaultTestLoader.discover(
            str(tests), pattern=args.pattern, top_level_dir=str(tests)
        )
    )
    # A module that does not import becomes a stand-in test that raises
    # its error: show that error, and run the rest.
    broken = [case for case in cases if case.id().startswith("unittest.loader")]
    ids = [case.id() for case in cases if case not in broken]
    for case in broken:
        print(f"Could not load {case.id().rsplit('.', 1)[-1]}:")
        print(getattr(case, "_exception", "(no detail)"))
    if not ids and not broken:
        print("NO TESTS RAN")
        return NO_TESTS
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    started = time.perf_counter()
    failed = bool(broken)
    with tempfile.TemporaryDirectory() as work:
        running = []
        for number, bucket in enumerate(deal(ids, args.jobs)):
            names = Path(work) / f"names-{number}.txt"
            names.write_text("\n".join(bucket), encoding="utf-8")
            process = subprocess.Popen(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--tests",
                    str(tests),
                    "--child",
                    str(names),
                ],
                cwd=tests,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            running.append((process, bucket))
        for process, bucket in running:
            output, _ = process.communicate()
            if process.returncode == 0:
                continue
            failed = True
            print(output)
            if process.returncode != 1 or "\nRan " not in output:
                # Not a test failure: the process itself ended badly,
                # before unittest could say which tests ran.
                print(
                    f"A test process ended with code {process.returncode}, "
                    f"running {len(bucket)} tests from {bucket[0]} to {bucket[-1]}"
                )
    took = time.perf_counter() - started
    print(
        f"{len(ids)} tests in {len(running)} processes, {took:.1f} s: "
        + ("FAILED" if failed else "OK")
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
