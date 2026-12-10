import contextlib
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

import mipc_local.app as app_module

from mipc_local.app import KEEP_AWAKE_S, Viewer
from mipc_local.session import Session


class Reads:
    """A session that counts the small reads it is sent."""

    def __init__(self) -> None:
        self.reads = 0
        self.fail = False

    def keep_awake(self) -> None:
        self.reads += 1
        if self.fail:
            raise OSError("no answer")


class KeepAwakeTests(unittest.TestCase):
    """After about a minute without a request the camera takes 0.8 s to
    answer the next one, a press too (#252)."""

    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.viewer = Viewer(self.root, config_file=Path(self.folder.name) / "config.json")
        self.session = Reads()
        self.viewer.session = self.session

    def tearDown(self) -> None:
        with contextlib.suppress(tk.TclError):
            self.root.destroy()
        self.folder.cleanup()

    def test_a_quiet_camera_is_sent_a_small_read(self) -> None:
        self.viewer._asked_at = time.monotonic() - KEEP_AWAKE_S - 1
        self.viewer._keep_awake(self.session)
        self.assertEqual(self.session.reads, 1)
        # It counts as a request: the next is KEEP_AWAKE_S away.
        self.viewer._keep_awake(self.session)
        self.assertEqual(self.session.reads, 1)

    def test_a_recent_request_keeps_it_awake_already(self) -> None:
        self.viewer._asked_at = time.monotonic() - KEEP_AWAKE_S + 5
        self.viewer._keep_awake(self.session)
        self.assertEqual(self.session.reads, 0)

    def test_every_window_request_counts(self) -> None:
        self.viewer._asked_at = time.monotonic() - KEEP_AWAKE_S - 1
        self.viewer._camera_call(lambda: None)
        self.viewer._keep_awake(self.session)
        self.assertEqual(self.session.reads, 0)

    def test_never_while_another_request_holds_the_camera(self) -> None:
        self.viewer._asked_at = time.monotonic() - KEEP_AWAKE_S - 1
        with self.viewer._camera:
            self.viewer._keep_awake(self.session)
        self.assertEqual(self.session.reads, 0)
        self.assertFalse(self.viewer._camera.locked())

    def test_not_for_a_camera_no_longer_connected(self) -> None:
        self.viewer._asked_at = time.monotonic() - KEEP_AWAKE_S - 1
        gone = Reads()
        self.viewer._keep_awake(gone)
        self.assertEqual(gone.reads, 0)

    def test_a_failed_read_is_quiet_and_frees_the_camera(self) -> None:
        self.session.fail = True
        self.viewer._asked_at = time.monotonic() - KEEP_AWAKE_S - 1
        self.viewer._keep_awake(self.session)
        self.assertEqual(self.session.reads, 1)
        self.assertFalse(self.viewer._camera.locked())

    def test_the_ping_thread_keeps_it_awake(self) -> None:
        self.viewer._asked_at = time.monotonic() - KEEP_AWAKE_S - 1
        gen = self.viewer._ping_gen
        sleeps = []

        def sleep(seconds):
            # One pass of the loop, then the connection is over.
            sleeps.append(seconds)
            self.viewer._ping_gen += 1

        with (
            mock.patch.object(app_module, "ping_once", return_value=3),
            mock.patch.object(app_module.time, "sleep", sleep),
        ):
            self.viewer._ping_loop(gen, "camera", self.session)
        self.assertEqual(self.session.reads, 1)
        self.assertEqual(sleeps, [2])


    def test_a_failed_connect_keeps_the_ping_of_the_session_in_use(self) -> None:
        # The attempt ends the ping, and the keep-awake read with it: the
        # session kept gets them back (#262).
        class Kept(Reads):
            host = "camera"

            def stream_url(self, token="p0"):
                return ""

        kept = Kept()
        with (
            mock.patch.object(self.viewer, "_start_ping") as ping,
            mock.patch.object(self.viewer, "_sync_copy"),
        ):
            self.viewer._restore_session(kept, "The camera refused the request")
        ping.assert_called_once_with()
        self.assertIs(self.viewer.session, kept)
        with mock.patch.object(self.viewer, "_start_ping") as ping:
            self.viewer._restore_session(None, "The camera refused the request")
        ping.assert_not_called()


    def test_nothing_starts_once_the_window_closed(self) -> None:
        # Closed during the sign-in: no ping, Watch or copy afterwards (#267).
        class Kept(Reads):
            host = "camera"

            def stream_url(self, token="p0"):
                return ""

        self.viewer._destroyed = True
        self.viewer.watch.set(True)
        with (
            mock.patch.object(self.viewer, "_start_ping") as ping,
            mock.patch.object(self.viewer, "_start_watch") as watch,
            mock.patch.object(self.viewer, "_sync_copy") as copy,
        ):
            self.viewer._restore_session(Kept(), "The camera refused the request")
        ping.assert_not_called()
        watch.assert_not_called()
        copy.assert_not_called()
        self.viewer._destroyed = False


class SessionKeepAwakeTests(unittest.TestCase):
    def test_the_read_is_the_camera_info(self) -> None:
        calls = []

        class Client:
            def run_rpc(self, name, data):
                calls.append((name, data))
                return {}

        session = Session.__new__(Session)
        session._client = Client()
        session.keep_awake()
        self.assertEqual(calls, [("ccm_info_get", {})])

    def test_nothing_is_sent_before_connect(self) -> None:
        session = Session.__new__(Session)
        session._client = None
        session.keep_awake()


if __name__ == "__main__":
    unittest.main()
