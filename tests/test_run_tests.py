"""The parallel runner, tools/run_tests.py (#176)."""

import argparse
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("run_tests", ROOT / "tools" / "run_tests.py")
run_tests = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run_tests)

FAILING = """import unittest
class T(unittest.TestCase):
    def test_bad(self):
        self.assertEqual(1, 2)
"""
CRASHING = """import os, unittest
class T(unittest.TestCase):
    def test_gone(self):
        os._exit(1)
"""


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "tools" / "run_tests.py"), *args],
        capture_output=True,
        text=True,
        timeout=300,
    )


class RunTestsTests(unittest.TestCase):
    def test_every_test_goes_to_one_process(self) -> None:
        ids = [f"test_m{m}.T.test_{n}" for m in range(3) for n in range(7)]
        buckets = run_tests.deal(ids, 4)
        self.assertEqual(sorted(sum(buckets, [])), sorted(ids))
        self.assertEqual(len(buckets), 4)
        self.assertEqual(run_tests.deal(ids[:2], 8), [[ids[0]], [ids[1]]])

    def test_jobs_must_be_one_or_more(self) -> None:
        self.assertEqual(run_tests._jobs("3"), 3)
        for bad in ("0", "-2"):
            with self.assertRaises(argparse.ArgumentTypeError):
                run_tests._jobs(bad)

    def test_no_tests_found_is_not_a_pass(self) -> None:
        done = run("nothing_matches_*.py")
        self.assertEqual(done.returncode, run_tests.NO_TESTS)
        self.assertIn("NO TESTS RAN", done.stdout)

    def test_failures_crashes_and_broken_modules_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            tree = Path(name)
            (tree / "test_fail.py").write_text(FAILING)
            (tree / "test_broken.py").write_text("import no_such_module_here\n")
            (tree / "test_crash.py").write_text(CRASHING)
            done = run("--tests", name, "--jobs", "3")
        self.assertEqual(done.returncode, 1)
        self.assertIn("Could not load test_broken", done.stdout)
        self.assertIn("no_such_module_here", done.stdout)
        self.assertIn("AssertionError: 1 != 2", done.stdout)
        # Ended with code 1 before unittest's summary: still named.
        self.assertIn("test_crash.T.test_gone", done.stdout)

    def test_many_tests_reach_one_process(self) -> None:
        # More names than one Windows command line holds (#177 review).
        with tempfile.TemporaryDirectory() as name:
            tree = Path(name)
            methods = "".join(
                f"    def test_{'x' * 60}_{n}(self):\n        pass\n" for n in range(600)
            )
            (tree / "test_many.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n" + methods
            )
            done = run("--tests", name, "--jobs", "1")
        self.assertEqual(done.returncode, 0, done.stdout[-500:])
        self.assertIn("600 tests in 1 processes", done.stdout)

    def test_a_module_runs_through_child_processes(self) -> None:
        done = run("--jobs", "2", "test_vision.py")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertRegex(done.stdout, r"\d+ tests in 2 processes, .*: OK")


if __name__ == "__main__":
    unittest.main()
