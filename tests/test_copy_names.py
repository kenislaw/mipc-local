"""Copies named in UTC, so the hour clocks go back loses nothing (#186)."""

import calendar
import os
import tempfile
import time
import unittest
from pathlib import Path

from mipc_local.archive import (
    copy_env,
    prune,
    recorded_at,
    saved_copies,
    segment_pattern,
)
from mipc_local.review import local_clips


class CopyNameTests(unittest.TestCase):
    def test_new_names_are_utc_and_old_ones_still_read(self) -> None:
        self.assertTrue(segment_pattern(Path("x")).endswith("%Y%m%d-%H%M%SZ.mp4"))
        self.assertEqual(copy_env()["TZ"], "UTC0")
        utc = calendar.timegm((2026, 11, 1, 5, 30, 0, 0, 0, 0))
        self.assertEqual(recorded_at("20261101-053000Z.mp4"), utc)
        local = time.mktime((2026, 12, 8, 9, 0, 0, 0, 0, -1))
        self.assertEqual(recorded_at("20261208-090000.mp4"), local)
        for bad in ("20261301-000000Z.mp4", "20261208-0900.mp4", "x.mp4", "20261208-090000z.mp4"):
            self.assertIsNone(recorded_at(bad), bad)

    def test_the_repeated_hour_gives_two_names(self) -> None:
        # Two starts an hour apart in the hour that repeats get the same
        # local name, but different UTC ones.
        first = calendar.timegm((2026, 11, 1, 5, 30, 0, 0, 0, 0))
        second = first + 3600
        names = {time.strftime("%Y%m%d-%H%M%SZ.mp4", time.gmtime(t)) for t in (first, second)}
        self.assertEqual(len(names), 2)

    def test_mixed_names_are_in_recording_order_and_read_by_footage(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            older = time.mktime((2026, 12, 8, 9, 0, 0, 0, 0, -1))
            newer = older + 600
            a = folder / time.strftime("%Y%m%d-%H%M%S.mp4", time.localtime(older))
            b = folder / time.strftime("%Y%m%d-%H%M%SZ.mp4", time.gmtime(newer))
            for path in (a, b):
                path.write_bytes(b"x" * 2048)
            self.assertEqual(saved_copies(folder), (a, b))
            self.assertEqual([c.start for c in local_clips(folder)], [older, newer])

    def test_age_is_by_the_recorded_start_not_the_file_time(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            now = time.time()
            old = folder / time.strftime("%Y%m%d-%H%M%SZ.mp4", time.gmtime(now - 40 * 86400))
            fresh = folder / time.strftime("%Y%m%d-%H%M%SZ.mp4", time.gmtime(now - 86400))
            for path in (old, fresh):
                path.write_bytes(b"x" * 2048)
            # Finalized today: its file time is new, its recording is not.
            os.utime(old, (now, now))
            prune(folder, now=now, free_bytes=lambda _root: 10**15)
            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists())


if __name__ == "__main__":
    unittest.main()
