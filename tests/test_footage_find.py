"""Finding footage: days, zoom, the motion list and its orange (#172)."""

import contextlib
import os
import tempfile
import tkinter as tk
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from mipc_local.motionlog import JOIN_S, MOTION_FILE, MotionLog, read_motion
from mipc_local.review import (
    MIN_VIEW_S,
    TICK_PX,
    Clip,
    FootageWindow,
    Mark,
    bar_pieces,
    bar_ticks,
    day_label,
    day_start,
    footage_days,
    local_motion,
    next_day,
    view_zoom,
)


def at(day: int, hour: int, minute: int = 0, second: int = 0) -> float:
    return datetime(2026, 12, day, hour, minute, second).timestamp()


class MotionLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name)

    def tearDown(self) -> None:
        self.folder.cleanup()

    def test_readings_join_into_one_stretch_per_motion(self) -> None:
        log = MotionLog(lambda: self.path)
        t = 1_800_000_000.0
        log.feed(0, t)
        log.feed(12, t + 1)
        log.feed(30, t + 2)
        log.feed(0, t + 3)
        # Still for longer than JOIN_S: that stretch is written.
        log.feed(0, t + 3 + JOIN_S + 0.5)
        log.feed(9, t + 20)
        log.flush()
        self.assertEqual(
            read_motion(self.path), ((t + 1, t + 2, 30), (t + 20, t + 20, 9))
        )

    def test_the_cameras_own_turn_is_not_motion(self) -> None:
        log = MotionLog(lambda: self.path)
        log.feed(80, 1_800_000_000.0, quiet=True)
        log.feed(3, 1_800_000_001.0)
        log.flush()
        self.assertFalse((self.path / MOTION_FILE).exists())

    def test_no_folder_no_file_and_bad_lines_are_skipped(self) -> None:
        gone = self.path / "gone"
        log = MotionLog(lambda: gone)
        log.feed(50, 1_800_000_000.0)
        log.flush()
        self.assertFalse(gone.exists())
        (self.path / MOTION_FILE).write_text(
            "1800000000.0 1800000004.0 22\nnot a line\n5 4 3\n\n", encoding="utf-8"
        )
        self.assertEqual(read_motion(self.path), ((1800000000.0, 1800000004.0, 22),))


class PruneTests(unittest.TestCase):
    def test_old_lines_go_once_a_day_and_the_log_is_swapped_whole(self) -> None:
        from mipc_local import motionlog

        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            now = 1_800_000_000.0
            old = f"{now - 40 * 86400:.1f} {now - 40 * 86400 + 1:.1f} 9\n"
            (folder / MOTION_FILE).write_text(old * 12000, encoding="utf-8")
            log = MotionLog(lambda: folder)
            with mock.patch.object(motionlog, "_prune", wraps=motionlog._prune) as prune:
                log.feed(20, now)
                log.flush()
                log.feed(20, now + 60)
                log.flush()
            self.assertEqual(prune.call_count, 1)
            self.assertEqual(
                read_motion(folder), ((now, now, 20), (now + 60, now + 60, 20))
            )
            self.assertFalse((folder / (MOTION_FILE + ".new")).exists())


class PruneOnceTests(unittest.TestCase):
    def test_a_log_still_large_after_pruning_is_not_pruned_again_that_day(self) -> None:
        from mipc_local import motionlog

        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            now = 1_800_000_000.0
            old = f"{now - 40 * 86400:.1f} {now - 40 * 86400 + 1:.1f} 9\n"
            recent = f"{now - 86400:.1f} {now - 86400 + 1:.1f} 9\n"
            (folder / MOTION_FILE).write_text(old * 100 + recent * 12000, encoding="utf-8")
            log = MotionLog(lambda: folder)
            with mock.patch.object(motionlog, "_prune", wraps=motionlog._prune) as prune:
                log.feed(20, now)
                log.flush()
                log.feed(20, now + 60)
                log.flush()
            self.assertEqual(prune.call_count, 1)
            spans = read_motion(folder)
            self.assertEqual(len(spans), 12002)
            self.assertGreater((folder / MOTION_FILE).stat().st_size, motionlog.PRUNE_BYTES)


class ClipCacheTests(unittest.TestCase):
    def test_a_copy_is_read_once_until_it_changes(self) -> None:
        from mipc_local import review

        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            path = folder / "20261208-090000.mp4"
            path.write_bytes(b"x" * 2048)
            with mock.patch.object(review, "_clip_end", wraps=review._clip_end) as read:
                review.local_clips(folder)
                review.local_clips(folder)
                self.assertEqual(read.call_count, 1)
                # Grown while it records: read again.
                path.write_bytes(b"x" * 4096)
                review.local_clips(folder)
                self.assertEqual(read.call_count, 2)


class BrokenLogTests(unittest.TestCase):
    def test_a_log_that_is_not_utf8_does_not_stop_a_flush(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / MOTION_FILE).write_bytes(bytes([255, 254]) + b" not text\n" * 30000)
            log = MotionLog(lambda: folder)
            log.feed(20, 1_800_000_000.0)
            log.flush()  # no exception: the window can still close (#188)
            self.assertIsNone(log.start)
            # The bad lines are dropped, the good one is kept and shown.
            self.assertEqual(read_motion(folder), ((1_800_000_000.0, 1_800_000_000.0, 20),))
            self.assertLess((folder / MOTION_FILE).stat().st_size, 100)


class BarTests(unittest.TestCase):
    def test_days_newest_first_and_a_copy_across_midnight_is_on_both(self) -> None:
        clips = (
            Clip(Path("a"), at(6, 23, 50), at(7, 0, 5)),
            Clip(Path("b"), at(8, 9), at(8, 9, 15)),
        )
        self.assertEqual(
            footage_days(clips), (day_start(at(8, 0)), day_start(at(7, 0)), day_start(at(6, 0)))
        )
        self.assertEqual(next_day(day_start(at(6, 12))), day_start(at(7, 12)))
        label = day_label(
            day_start(at(8, 0)), clips, (Mark(at(8, 9, 1), at(8, 9, 2), True),)
        )
        self.assertIn("15 min recorded, 1 motion", label)

    def test_zoom_keeps_the_pointer_and_stays_in_the_day(self) -> None:
        day = day_start(at(8, 0))
        length = next_day(day) - day
        anchor = at(8, 18)
        origin, span = view_zoom(day, length, anchor, 0.5, day, length)
        self.assertEqual(span, length / 2)
        self.assertAlmostEqual((anchor - origin) / span, (anchor - day) / length)
        # Never past the day's end, never under MIN_VIEW_S, never over a day.
        origin, span = view_zoom(origin, span, at(8, 23, 59), 1 / 10_000, day, length)
        self.assertEqual(span, MIN_VIEW_S)
        self.assertLessEqual(origin + span, day + length)
        self.assertEqual(view_zoom(origin, span, anchor, 1000, day, length), (day, length))

    def test_ticks_are_apart_and_on_the_clock(self) -> None:
        day = day_start(at(8, 0))
        ticks = bar_ticks(day, next_day(day) - day, 960)
        self.assertEqual(ticks[0], (0, "00:00"))
        self.assertIn("12:00", [label for _x, label in ticks])
        self.assertEqual(ticks[-1][1], "24:00")
        gaps = [b[0] - a[0] for a, b in zip(ticks, ticks[1:])]
        self.assertTrue(all(gap >= TICK_PX - 1 for gap in gaps))
        close = bar_ticks(at(8, 9, 2, 30), 600, 960)
        self.assertEqual(close[0][1], "09:03")

    def test_a_piece_off_the_bar_is_not_drawn(self) -> None:
        day = day_start(at(8, 0))
        clips = (
            Clip(Path("a"), at(7, 9), at(7, 10)),
            Clip(Path("b"), at(8, 9), at(8, 10)),
        )
        pieces = bar_pieces(clips, (), 960, day, next_day(day) - day)
        files = [p for p in pieces if p.kind == "file"]
        self.assertEqual(len(files), 1)
        self.assertGreater(files[0].x, 300)

    def test_a_motion_across_two_copies_is_one_mark(self) -> None:
        clips = (
            Clip(Path("a"), at(8, 9), at(8, 9, 10)),
            Clip(Path("b"), at(8, 9, 10), at(8, 9, 20)),
        )
        marks = local_motion(clips, ((at(8, 9, 9, 50), at(8, 9, 10, 20), 20),))
        self.assertEqual(marks, (Mark(at(8, 9, 9, 50), at(8, 9, 10, 20), True),))

    def test_a_stretch_at_a_copys_first_moment_and_one_begun_before_it(self) -> None:
        clips = (
            Clip(Path("a"), at(8, 9), at(8, 9, 15)),
            Clip(Path("b"), at(8, 10), at(8, 10, 15)),
        )
        marks = local_motion(
            clips,
            ((at(8, 10), at(8, 10), 9), (at(8, 8, 59, 50), at(8, 9, 0, 10), 9)),
        )
        self.assertEqual(
            marks,
            (Mark(at(8, 10), at(8, 10), True), Mark(at(8, 9), at(8, 9, 0, 10), True)),
        )

    def test_zoom_from_no_span_does_not_divide_by_zero(self) -> None:
        day = day_start(at(8, 0))
        length = next_day(day) - day
        origin, span = view_zoom(at(8, 12), 0.0, at(8, 12), 2.0, day, length)
        self.assertEqual(span, MIN_VIEW_S)
        self.assertAlmostEqual(origin, at(8, 12) - MIN_VIEW_S / 2)

    def test_motion_counts_only_where_a_copy_covers_it(self) -> None:
        clips = (Clip(Path("a"), at(8, 9), at(8, 10)),)
        marks = local_motion(
            clips, ((at(8, 9, 30), at(8, 9, 31), 20), (at(8, 11), at(8, 11, 1), 20))
        )
        self.assertEqual(marks, (Mark(at(8, 9, 30), at(8, 9, 31), True),))


class FootageFindTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"no display: {exc}")
        self.root.withdraw()
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        for name, start in (
            ("20261207-090000.mp4", at(7, 9)),
            ("20261208-090000.mp4", at(8, 9)),
            ("20261208-100000.mp4", at(8, 10)),
        ):
            path = self.folder / name
            path.write_bytes(b"x" * 2048)
            os.utime(path, (start + 900, start + 900))
        (self.folder / MOTION_FILE).write_text(
            f"{at(7, 9, 5):.1f} {at(7, 9, 6):.1f} 12\n"
            f"{at(8, 9, 1):.1f} {at(8, 9, 3):.1f} 30\n"
            f"{at(8, 10, 2):.1f} {at(8, 10, 4):.1f} 18\n",
            encoding="utf-8",
        )
        self.window = FootageWindow(self.root, None, folder=self.folder)
        self.played: list[tuple[float, float]] = []
        self.window._play = lambda clip, offset: self.played.append((clip.start, offset))
        self.root.update()

    def tearDown(self) -> None:
        self.window.close()
        self.root.destroy()
        self.tmp.cleanup()

    def test_the_newest_day_shows_with_its_orange_and_its_list(self) -> None:
        window = self.window
        self.assertEqual(len(window.day_box.cget("values")), 2)
        self.assertEqual(window._day_at, day_start(at(8, 0)))
        self.assertIn("2 motions", window.day.get())
        self.assertEqual(len(window.bar.find_withtag("motion")), 2)
        self.assertTrue(window.bar.find_withtag("tick"))
        self.assertEqual(window.events.size(), 2)
        self.assertEqual(window.events_title.get(), "Motion: 2 this day")
        self.assertTrue(window.events.get(0).startswith("09:01:00"))

    def test_a_listed_motion_plays_from_just_before_it(self) -> None:
        window = self.window
        window.events.selection_set(1)
        window._on_event()
        # 3 s before 10:02:00 in the copy that starts at 10:00.
        self.assertEqual(self.played, [(at(8, 10), 117.0)])

    def test_next_and_previous_motion_cross_days(self) -> None:
        window = self.window
        window._cursor = at(8, 0)
        window._jump_motion(-1)
        self.assertEqual(self.played[-1], (at(7, 9), 297.0))
        self.assertEqual(window._day_at, day_start(at(7, 0)))
        window._cursor = at(7, 9, 6)
        window._jump_motion(1)
        self.assertEqual(self.played[-1], (at(8, 9), 57.0))
        self.assertEqual(window._day_at, day_start(at(8, 0)))
        window._cursor = at(8, 10, 2)
        window._jump_motion(1)
        self.assertEqual(window.status.get(), "No later motion")

    def test_days_step_and_zoom_and_whole_day(self) -> None:
        window = self.window
        window._step_day(-1)
        self.assertEqual(window._day_at, day_start(at(7, 0)))
        self.assertEqual(window._cursor, at(7, 9))
        window._step_day(-1)
        self.assertEqual(window.status.get(), "No earlier day with footage")
        window._step_day(1)
        whole = window._span
        window._on_wheel(mock.Mock(delta=120, x=window._x_of(at(8, 9))))
        self.assertEqual(window._span, whole / 2)
        self.assertIn("Bar shows", window.showing.get())
        window._whole_day()
        self.assertEqual(window._span, whole)
        self.assertEqual(window.showing.get(), "Bar shows 00:00 to 24:00")

    def test_a_day_chosen_while_playing_stays_until_playback_runs_off(self) -> None:
        window = self.window
        window._alive = True
        window._run.set()
        window._frame_at = 0.0
        window._cursor = at(8, 9, 1)
        window._clock()
        window._step_day(-1)
        window._clock()
        self.assertEqual(window._day_at, day_start(at(7, 0)))
        # Back on the playing day, zoomed: playing past the bar moves it on.
        window._step_day(1)
        window._zoom(1 / 64, at(8, 9, 1))
        window._clock()
        window._cursor = window._origin + window._span + 30
        window._clock()
        self.assertTrue(window._origin <= window._cursor <= window._origin + window._span)
        window._alive = False
        window._run.clear()

    def test_a_click_at_the_bar_edge_plays_no_other_day(self) -> None:
        window = self.window
        window._on_bar(mock.Mock(x=1))
        self.assertEqual(self.played, [])
        self.assertEqual(window.status.get(), "No recording in that gap.")

    def test_next_motion_after_a_jump_is_the_following_one(self) -> None:
        window = self.window
        window._cursor = at(8, 9, 1) - 3
        window._jump_motion(1)
        self.assertEqual(self.played[-1], (at(8, 10), 117.0))

    def test_a_zoom_away_while_playing_stays(self) -> None:
        window = self.window
        window._alive = True
        window._run.set()
        window._frame_at = 0.0
        window._cursor = at(8, 9, 1)
        window._clock()
        window._zoom(1 / 64, at(8, 20))
        view = (window._origin, window._span)
        window._clock()
        self.assertEqual((window._origin, window._span), view)
        window._alive = False
        window._run.clear()

    def test_skip_while_playing_plays_from_ten_seconds_on(self) -> None:
        window = self.window
        window._alive = True
        window._run.set()
        window._frame_at = 0.0
        window._cursor = at(8, 9, 1)
        window._skip(10)
        self.assertEqual(self.played, [(at(8, 9), 70.0)])
        window._alive = False
        window._run.clear()

    def test_previous_just_after_a_motion_starts_goes_to_the_one_before(self) -> None:
        window = self.window
        window._cursor = at(8, 10, 2) + 2
        window._jump_motion(-1)
        self.assertEqual(self.played[-1], (at(8, 9), 57.0))

    def test_a_jump_counts_from_where_playback_is_now(self) -> None:
        import time as _time

        window = self.window
        window._alive = True
        window._run.set()
        window._cursor = at(8, 8)
        # Playing since 09:01:00, an hour ago, with pictures arriving.
        now = _time.monotonic()
        window._play_base = at(8, 9, 1)
        window._play_started = now - 3600
        window._frame_at = now
        window._jump_motion(1)
        self.assertEqual(self.played[-1], (at(8, 10), 117.0))
        window._alive = False
        window._run.clear()

    def test_a_rescan_keeps_a_chosen_cursor(self) -> None:
        window = self.window
        window._step_day(-1)
        window.refresh()
        self.assertEqual(window._cursor, at(7, 9))

    def test_skip_moves_the_cursor_when_nothing_plays(self) -> None:
        window = self.window
        window._cursor = at(8, 9, 30)
        window._skip(10)
        self.assertEqual(window._cursor, at(8, 9, 30, 10))
        window._skip(-20)
        self.assertEqual(window._cursor, at(8, 9, 29, 50))
        self.assertEqual(self.played, [])

    def test_a_rescan_keeps_the_day_and_zoom(self) -> None:
        window = self.window
        window._step_day(-1)
        window._zoom(0.25)
        view = (window._origin, window._span)
        window.refresh()
        self.assertEqual(window._day_at, day_start(at(7, 0)))
        self.assertEqual((window._origin, window._span), view)


class AppMotionLogTests(unittest.TestCase):
    def test_a_frame_during_a_move_is_quiet(self) -> None:
        from mipc_local.app import Viewer

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"no display: {exc}")
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(root, config_file=Path(folder) / "config.json")
                frame = bytes(32 * 32 * 3)
                with mock.patch.object(view._motion_log, "feed") as feed:
                    view._show_rgb(frame, 32, 32)
                    self.assertFalse(feed.call_args.kwargs["quiet"])
                    view._route = {"going": "Going"}
                    view._show_rgb(frame, 32, 32)
                    self.assertTrue(feed.call_args.kwargs["quiet"])
                    view._route = None
                    view._turned_until = 10 ** 12
                    view._show_rgb(frame, 32, 32)
                    self.assertTrue(feed.call_args.kwargs["quiet"])
                    view._turned_until = 0.0
                    view._night_busy = True
                    view._show_rgb(frame, 32, 32)
                    self.assertTrue(feed.call_args.kwargs["quiet"])
                    view._night_busy = False
                    for name, value in (
                        ("_nudging", True),
                        ("_night_quiet_until", __import__("time").monotonic() + 100),
                        ("_calibrating", object()),
                    ):
                        old = getattr(view, name)
                        setattr(view, name, value)
                        view._show_rgb(frame, 32, 32)
                        self.assertTrue(feed.call_args.kwargs["quiet"], name)
                        setattr(view, name, old)
                    view._show_rgb(frame, 32, 32)
                    self.assertFalse(feed.call_args.kwargs["quiet"])
                import time as _time

                # A restart turns the camera through its range; a new
                # image setting changes the whole picture.
                view.camera_restarted()
                self.assertGreater(view._turned_until, _time.monotonic() + 60)
                view._turned_until = 0.0
                with mock.patch.object(view, "_run_hardware", return_value=True):
                    view._apply_image("Image sent")
                self.assertGreater(view._turned_until, _time.monotonic() + 1)
                view._turned_until = 0.0
                # A stretch still open is written when Watch stops.
                with mock.patch.object(view._motion_log, "flush") as flush:
                    view._stop_watch()
                    self.assertEqual(flush.call_count, 1)
                view._route = None
                # Stopped part way, the camera still finishes its step.
                view._route = {"step": (300, 0), "old_far": None, "going": "Going"}
                view._route_cancel()
                self.assertGreater(view._turned_until, __import__("time").monotonic() + 2)
                # A move whose call failed may still be turning too.
                view._turned_until = 0.0

                class Broken:
                    def nudge(self, x, y):
                        raise RuntimeError("timed out")

                view.session = Broken()
                view.nudge(40, 0)
                self.assertGreater(view._turned_until, __import__("time").monotonic())
                view.session = None
        finally:
            with contextlib.suppress(tk.TclError):
                root.destroy()


    def test_closing_the_window_writes_the_open_stretch(self) -> None:
        from mipc_local.app import Viewer

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"no display: {exc}")
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                footage = Path(folder) / "footage"
                footage.mkdir()
                view = Viewer(root, config_file=Path(folder) / "config.json")
                view.footage_dir.set(str(footage))
                view._motion_log.feed(30, 1_800_000_000.0)
                view._close()
                self.assertEqual(
                    read_motion(footage), ((1_800_000_000.0, 1_800_000_000.0, 30),)
                )
        finally:
            with contextlib.suppress(tk.TclError):
                root.destroy()


if __name__ == "__main__":
    unittest.main()
