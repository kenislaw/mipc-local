"""The parallel runner, tools/run_tests.py (#176)."""

import argparse
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("run_tests", ROOT / "tools" / "run_tests.py")
run_tests = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run_tests)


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

    def test_a_module_runs_through_child_processes(self) -> None:
        done = run("--jobs", "2", "test_vision.py")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertRegex(done.stdout, r"\d+ tests in 2 processes, .*: OK")


if __name__ == "__main__":
    unittest.main()
