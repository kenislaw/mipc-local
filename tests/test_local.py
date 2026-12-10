"""Checks that do not need a camera."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest import mock
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, cast

from PIL import Image

import mipc_local.play as play
import mipc_local.review as review
from mipc_local.app import Viewer
from mipc_local.config import load_config, save_config, window_size
from mipc_local.guard import LanOnlyError, assert_lan_host, pin_stream
from mipc_local.play import find_ffmpeg
from mipc_local.review import (
    CardAudio,
    Clip,
    FootageWindow,
    local_at,
    local_clips,
)
from mipc_local.session import (
    REQUEST_TIMEOUT,
    PasswordError,
    Session,
    SnapshotError,
    StreamError,
)
from mipc_local.web import app_page, login_page


def install(obj: object, name: str, value: object) -> None:
    setattr(obj, name, value)


def login_value(body: bytes) -> str:
    marker = b'name="login" value="'
    start = body.index(marker) + len(marker)
    end = body.index(b'"', start)
    return body[start:end].decode("ascii")


def tiny_jpeg():
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), "red").save(buf, "JPEG")
    return buf.getvalue()


def tiny_jpeg_at(width, height):
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "red").save(buf, "JPEG")
    return buf.getvalue()


class GuardTests(unittest.TestCase):
    def test_private_and_port(self):
        self.assertEqual(assert_lan_host("192.168.1.20"), "192.168.1.20")
        self.assertEqual(assert_lan_host("10.0.0.5"), "10.0.0.5")
        self.assertEqual(assert_lan_host("172.16.0.1:8080"), "172.16.0.1:8080")
        self.assertEqual(assert_lan_host("127.0.0.1"), "127.0.0.1")
        self.assertEqual(assert_lan_host("169.254.1.1"), "169.254.1.1")

    def test_rejects_public_and_vendor_shaped_input(self):
        for raw in (
            "8.8.8.8",
            "119.23.57.95",
            "172.32.0.1",
            "http://192.168.1.20/ccm",
            "user@192.168.1.20",
            "",
            "192.168.1.20 extra",
            "192.0.2.1",
            "0.0.0.1",
            "255.255.255.255",
            "198.51.100.1",
        ):
            with self.assertRaises(LanOnlyError):
                assert_lan_host(raw)

    def test_hostname_must_resolve_private(self):
        def public(_host, _port):
            return [(None, None, None, None, ("8.8.8.8", 0))]

        def private(_host, _port):
            return [
                (None, None, None, None, ("2001:db8::1", 0)),
                (None, None, None, None, ("192.168.0.8", 0)),
            ]

        with self.assertRaises(LanOnlyError):
            assert_lan_host("camera.lan", resolver=public)
        self.assertEqual(assert_lan_host("Camera.LAN", resolver=private), "192.168.0.8")

    def test_pin_stream_keeps_an_ip_and_rewrites_a_name(self) -> None:
        def one(
            _host: str, _port: object
        ) -> list[tuple[object, ...]]:
            return [(None, None, None, None, ("192.168.1.9", 0))]

        same = "rtmp://192.168.1.9/live"
        self.assertEqual(pin_stream(same, one), same)
        self.assertEqual(
            pin_stream("rtmp://cam.example:1935/live/main", one),
            "rtmp://192.168.1.9:1935/live/main",
        )
        with self.assertRaises(LanOnlyError) as caught:
            pin_stream("http://192.168.1.9/live", one)
        self.assertNotIn("http://", str(caught.exception))
        self.assertNotIn("192.168.1.9", str(caught.exception))


class TimeoutClient:
    def __init__(self, host):
        self.host = host
        self.seen = {}
        self._r = self

    def request(self, method, url, **kwargs):
        self.seen = kwargs

    def login(self, username, password):
        self._r.request("GET", "http://unused", params={})

    def get_device_sn(self):
        return "abc"


class ImageClient:
    def __init__(self, host):
        self.host = host

    def login(self, username, password):
        return None

    def get_device_sn(self):
        return "abc"

    def get_image(self):
        return tiny_jpeg()

    def get_rtmp_stream(self, token="p0"):
        self.token = token
        return "rtmp://8.8.8.8/live"

    def control_ptz(self, tilt_x, tilt_y, speed_x=48, speed_y=16):
        self.moved = (tilt_x, tilt_y)


class PasswordClient:
    def __init__(self, host):
        self.host = host
        self.shared_secret = "1"
        self.calls = []
        self.reason = ""
        self.body = None

    def login(self, username, password):
        return None

    def get_device_sn(self):
        return "abc"

    def nid(self):
        return "nid"

    def run_rpc(self, msg, data):
        self.calls.append((msg, data))
        if self.body is not None:
            return self.body
        ret = {"code": "", "reason": self.reason, "sub": "", "desc": ""}
        return {"data": {"ret": ret}}


class SessionTests(unittest.TestCase):
    def test_connect_sets_timeout_and_hides_password(self):
        session = Session("192.168.1.9", "admin", "secret", client_factory=TimeoutClient)
        self.assertEqual(session.connect(), "abc")
        self.assertEqual(session._client.seen["timeout"], REQUEST_TIMEOUT)
        self.assertFalse(session._client.seen["allow_redirects"])
        self.assertFalse(session._client.trust_env)
        self.assertNotIn("secret", repr(session))
        import logging

        muted = logging.WARNING
        self.assertGreaterEqual(
            logging.getLogger("mipc_camera_client").level, muted
        )
        self.assertGreaterEqual(logging.getLogger("urllib3").level, muted)

    def test_snapshot_and_public_stream(self):
        session = Session("10.1.1.1", "admin", "secret", client_factory=ImageClient)
        session.connect()
        data = session.snapshot()
        self.assertTrue(data.startswith(b"\xff\xd8"))
        with self.assertRaises(LanOnlyError):
            session.stream_url()
        session._client.get_rtmp_stream = (
            lambda token="p0": "rtmp://192.168.1.9/live"
        )
        self.assertEqual(session.stream_url(), "rtmp://192.168.1.9/live")
        seen: dict[str, str] = {}

        def grab(token: str = "p0") -> str:
            seen["token"] = token
            return "rtmp://192.168.1.9/live"

        session._client.get_rtmp_stream = grab
        self.assertEqual(session.stream_url("p1"), "rtmp://192.168.1.9/live")
        self.assertEqual(seen["token"], "p1")
        with self.assertRaises(StreamError):
            session.stream_url("p2")
        session.nudge(1, -1)
        self.assertEqual(session._client.moved, (1, -1))

    def test_stream_url_pins_the_checked_address(self) -> None:
        def one(
            _host: str, _port: object
        ) -> list[tuple[object, ...]]:
            return [(None, None, None, None, ("192.168.1.9", 0))]

        session = Session(
            "10.1.1.1",
            "admin",
            "secret",
            client_factory=ImageClient,
            resolver=one,
        )
        session.connect()

        def named(_token: str = "p0") -> str:
            return "rtmp://cam.example:1935/live/main"

        install(session._client, "get_rtmp_stream", named)
        self.assertEqual(
            session.stream_url(),
            "rtmp://192.168.1.9:1935/live/main",
        )

        def web(_token: str = "p0") -> str:
            return "http://192.168.1.9/live"

        install(session._client, "get_rtmp_stream", web)
        with self.assertRaises(StreamError) as caught:
            session.stream_url()
        self.assertNotIn("http://", str(caught.exception))
        self.assertNotIn("192.168.1.9", str(caught.exception))

    def test_refuses_empty_login_and_early_snapshot(self):
        with self.assertRaises(LanOnlyError):
            Session("192.168.0.2", "", "x")
        session = Session("192.168.0.2", "admin", "secret", client_factory=ImageClient)
        with self.assertRaises(SnapshotError):
            session.snapshot()

    def test_set_password_sends_hashes_not_plaintext(self):
        session = Session(
            "192.168.1.9", "admin", "secret", client_factory=PasswordClient
        )
        with self.assertRaises(PasswordError):
            session.set_password("secret", "next-one")
        session.connect()
        with self.assertRaises(PasswordError):
            session.set_password("", "next-one")
        with self.assertRaises(PasswordError):
            session.set_password("secret", "short")
        self.assertEqual(session.password, "secret")
        session.set_password("secret", "next-one")
        self.assertEqual(session.password, "next-one")
        msg, data = session._client.calls[-1]
        self.assertEqual(msg, "ccm_pwd_set")
        self.assertEqual(data["duser_username"], "abc")
        self.assertEqual(data["dsess_nid"], "nid")
        self.assertEqual(data["dsess_sn"], "abc")
        self.assertEqual(data["duser_guest"], 0)
        self.assertEqual(data["duser_level"], "")
        self.assertNotIn("secret", data.values())
        self.assertNotIn("next-one", data.values())
        self.assertNotEqual(data["duser_old_pwd"], data["duser_pwd"])
        self.assertEqual(len(data["duser_old_pwd"]), 32)
        session._client.reason = "accounts.pass.invalid"
        with self.assertRaises(PasswordError) as caught:
            session.set_password("secret", "next-one")
        self.assertEqual(str(caught.exception), "accounts.pass.invalid")
        session._client.reason = ""
        session._client.body = {
            "data": {"ret": {"sub": "accounts.user.invalid"}}
        }
        with self.assertRaises(PasswordError) as nested:
            session.set_password("secret", "next-one")
        self.assertEqual(str(nested.exception), "accounts.user.invalid")
        session._client.body = {}
        with self.assertRaises(PasswordError) as missed:
            session.set_password("secret", "next-one")
        self.assertEqual(
            str(missed.exception), "Camera did not confirm the password"
        )
        self.assertEqual(session.password, "next-one")


class LayoutTests(unittest.TestCase):
    def test_camera_group_matches_password_width(self):
        import tkinter as tk

        from mipc_local.app import Viewer

        root = tk.Tk()
        root.geometry("1000x700")
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root, config_file=Path(folder) / "config.json"
                )
            root.update()
            frames = {}

            def walk(widget):
                if widget.winfo_class() == "TLabelframe":
                    frames[widget.cget("text")] = widget.winfo_width()
                for child in widget.winfo_children():
                    walk(child)

            walk(root)
            password = frames["Change password"]
            camera = frames["Camera"]
            self.assertAlmostEqual(camera, password, delta=40)
            self.assertLess(camera, root.winfo_width() * 0.4)
            controls = view.root.grid_slaves(row=0, column=0)[0]
            self.assertEqual(
                int(controls.grid_columnconfigure(0)["weight"]), 1
            )
            self.assertEqual(
                int(controls.grid_columnconfigure(1)["weight"]), 3
            )
        finally:
            root.destroy()

    def test_picture_does_not_resize_the_window(self):
        import tkinter as tk

        from mipc_local.app import Viewer

        jpeg = tiny_jpeg_at(1280, 720)
        root = tk.Tk()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(root, config_file=Path(folder) / "config.json")
            root.update()
            self.assertTrue(root.geometry().startswith("1000x700"))
            opened = (root.winfo_width(), root.winfo_height())
            view._show(jpeg)
            root.update()
            view._show(jpeg)
            root.update()
            self.assertEqual(
                (root.winfo_width(), root.winfo_height()), opened
            )
            self.assertLessEqual(
                view._photo.width(), view.stage.winfo_width()
            )
            self.assertLessEqual(
                view._photo.height(), view.stage.winfo_height()
            )
            root.geometry("1200x800")
            root.update()
            view._show(jpeg)
            root.update()
            self.assertEqual(root.winfo_width(), 1200)
            self.assertEqual(root.winfo_height(), 800)
            self.assertGreater(view._photo.width(), 0)
            self.assertLessEqual(
                view._photo.width(), view.stage.winfo_width()
            )
        finally:
            root.destroy()

    def test_restores_the_saved_window(self):
        import tkinter as tk

        from mipc_local.app import Viewer

        root = tk.Tk()
        try:
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "config.json"
                save_config(
                    path, "192.168.1.20", "admin", width=1100, height=760
                )
                Viewer(root, config_file=path)
                root.update()
                self.assertTrue(root.geometry().startswith("1100x760"))
                save_config(
                    path, "192.168.1.20", "admin", width=100, height=100
                )
                fresh = tk.Tk()
                try:
                    Viewer(fresh, config_file=path)
                    fresh.update()
                    self.assertTrue(fresh.geometry().startswith("1000x700"))
                finally:
                    fresh.destroy()
        finally:
            root.destroy()

    def test_destroy_cancels_the_window_timer(self) -> None:
        root = tk.Tk()
        destroyed = False
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root, config_file=Path(folder) / "config.json"
                )
            ran: list[str] = []
            pending = view._window_job
            if pending is not None:
                root.after_cancel(pending)
            view._window_job = root.after(
                60_000, lambda: ran.append("ran")
            )
            root.destroy()
            destroyed = True
            self.assertEqual(ran, [])
            self.assertIsNone(view._window_job)
        finally:
            if not destroyed:
                root.destroy()


class PlayTests(unittest.TestCase):
    def test_decode_uses_first_gpu_and_keeps_each_frame(self):
        from mipc_local.play import decode_command, frame_bytes

        url = "rtmp://192.168.1.9/live"
        command = decode_command("ffmpeg", url)
        self.assertEqual(command[command.index("-hwaccel_device") + 1], "0")
        # ffmpeg's own decoder on the GPU, and one thread on the way out:
        # cuvid held 11 frames of this camera's stream; with ffmpeg's own
        # decoder the output's threads held 2 more (#258). -filter_threads
        # is a global option; -threads acts on the output after -i.
        self.assertEqual(command[command.index("-hwaccel") + 1], "cuda")
        self.assertEqual(command[command.index("-c:v") + 1], "h264")
        self.assertEqual(command[command.index("-filter_threads") + 1], "1")
        self.assertEqual(command[command.index("-threads") + 1], "1")
        self.assertGreater(command.index("-threads"), command.index("-i"))
        self.assertEqual(command[command.index("-i") + 1], url)
        self.assertIn("-an", command)
        mode = command[command.index("-fps_mode") + 1]
        self.assertEqual(mode, "passthrough")
        self.assertEqual(command[command.index("-pix_fmt") + 1], "rgb24")
        self.assertEqual(command[-3:], ["-f", "rawvideo", "-"])
        self.assertEqual(frame_bytes(1280, 720), 1280 * 720 * 3)
        self.assertEqual(command[command.index("-loglevel") + 1], "info")
        buffer = command.index("-rtmp_buffer")
        self.assertEqual(command[buffer + 1], "250")
        self.assertLess(buffer, command.index("-i"))
        flags = command.index("-flags")
        self.assertEqual(command[flags + 1], "low_delay")
        self.assertLess(flags, command.index("-i"))

    def test_public_stream_never_reaches_the_command(self):
        from mipc_local.play import decode_command

        with self.assertRaises(LanOnlyError) as caught:
            decode_command("ffmpeg", "rtmp://8.8.8.8/live/secret")
        self.assertNotIn("secret", str(caught.exception))
        self.assertNotIn("rtmp://", str(caught.exception))
        with self.assertRaises(LanOnlyError) as http:
            decode_command("ffmpeg", "http://192.168.1.9/live")
        self.assertNotIn("http://", str(http.exception))
        self.assertNotIn("192.168.1.9", str(http.exception))

    def test_parse_size_and_short_read(self):
        from io import BytesIO

        from mipc_local.play import (
            next_frame,
            parse_size,
            parse_video_size,
            read_frame,
            watch_stderr,
        )

        self.assertEqual(parse_size("1280,720\n"), (1280, 720))
        self.assertEqual(parse_size("640x360"), (640, 360))
        self.assertIsNone(parse_size(""))
        self.assertIsNone(parse_size("10,10"))
        self.assertIsNone(parse_size("nope"))
        banner = (
            "Stream #0:0: Video: h264 (Main), yuv420p, 1280x720, 15 fps\n"
            "Stream #0:1: Audio: aac, 16000 Hz, mono\n"
        )
        self.assertEqual(parse_video_size(banner), (1280, 720))
        self.assertIsNone(parse_video_size("no video"))
        found: dict[str, tuple[int, int]] = {}
        extra = b"rtmp://192.168.1.9/live/secret\n"
        log = BytesIO(banner.encode("ascii") + extra)
        watch_stderr(log, found)
        self.assertEqual(found["size"], (1280, 720))
        self.assertNotIn("secret", str(found))
        stream = BytesIO(b"cdef")
        pending = bytearray(b"ab")
        self.assertEqual(next_frame(pending, stream, 4), b"abcd")
        self.assertEqual(bytes(pending), b"")
        self.assertEqual(stream.read(), b"ef")
        held = bytearray(b"abcdef")
        self.assertEqual(next_frame(held, BytesIO(b""), 4), b"abcd")
        self.assertEqual(bytes(held), b"ef")
        self.assertIsNone(next_frame(bytearray(b"ab"), BytesIO(b""), 4))
        self.assertEqual(read_frame(BytesIO(b"abcdef"), 4), b"abcd")
        self.assertIsNone(read_frame(BytesIO(b"ab"), 4))

    def test_status_hides_stream_url(self):
        from mipc_local.app import _status_text

        exc = RuntimeError("fail rtmp://192.168.1.9/live/secret")
        text = _status_text(exc)
        self.assertNotIn("rtmp://", text)
        self.assertNotIn("secret", text)
        self.assertIn("[camera]", text)
        self.assertEqual(text, "fail [camera]")
        refused = _status_text(RuntimeError('login [{"sid":"x"}]'))
        self.assertEqual(refused, "The camera refused the request")
        self.assertNotIn("sid", refused)
        from mipc_local.app import _PRIVATE, hide_in_status

        sample = "testcam0001"
        plain = _status_text(RuntimeError("device " + sample))
        self.assertIn(sample, plain)
        hide_in_status(sample.upper())
        try:
            serial = _status_text(RuntimeError("device " + sample))
            self.assertEqual(serial, "The camera refused the request")
        finally:
            _PRIVATE.discard(sample)
        hide_in_status(None)
        hide_in_status("ab")
        self.assertEqual(_PRIVATE, set())

    def test_notice_sits_in_the_middle(self):
        from mipc_local.app import notice_origin

        self.assertEqual(
            notice_origin(100, 200, 1000, 700, 260, 90), (470, 505)
        )
        self.assertEqual(notice_origin(0, 0, 10, 10, 260, 90), (0, 0))

    def test_missing_ffmpeg_is_none(self):
        from mipc_local.play import find_ffmpeg

        self.assertIsNone(
            find_ffmpeg(which=lambda _name: None, candidates=())
        )
        self.assertEqual(
            find_ffmpeg(which=lambda _name: "ffmpeg", candidates=()),
            "ffmpeg",
        )

    def test_ffmpeg_candidate_when_path_misses(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "ffmpeg.exe"
            binary.write_bytes(b"")
            gone = str(binary) + ".missing"
            found = find_ffmpeg(
                which=lambda _name: None,
                candidates=(gone, str(binary)),
            )
            self.assertEqual(found, str(binary))
            self.assertEqual(
                find_ffmpeg(
                    which=lambda _name: "ffmpeg",
                    candidates=(str(binary),),
                ),
                "ffmpeg",
            )
            self.assertIsNone(
                find_ffmpeg(
                    which=lambda _name: None,
                    candidates=(gone,),
                )
            )

    def test_copy_uses_one_stream_and_prunes_old_files(self):
        from mipc_local.archive import (
            copy_command,
            copy_pipe_command,
            decode_pipe_command,
            prune,
            segment_seconds,
        )

        self.assertEqual(segment_seconds(30), 1800)
        with self.assertRaises(ValueError):
            segment_seconds(7)
        url = "rtmp://192.168.1.9/live"
        pattern = "D:/clips/%H%M%S.mp4"
        command = copy_command("ffmpeg", url, pattern, 1800)
        self.assertEqual(command[command.index("-i") + 1], url)
        self.assertEqual(command.count("-i"), 1)
        self.assertEqual(
            command[command.index("-segment_time") + 1], "1800"
        )
        self.assertEqual(command[-1], pattern)
        self.assertEqual(command[command.index("-c") + 1], "copy")
        self.assertIn("frag_keyframe", " ".join(command))
        self.assertNotIn("libx264", command)
        piped = copy_pipe_command("ffmpeg", url, pattern, 1800)
        self.assertEqual(piped.count("-i"), 1)
        self.assertEqual(piped[piped.index("-i") + 1], url)
        self.assertNotIn("rtmp://", piped[-1])
        # The files keep sound and picture; the pipe has the picture
        # only, in NUT, so no output waits on the other (#119).
        self.assertEqual(piped[: len(command)], command)
        self.assertEqual(
            piped[len(command):],
            ["-map", "0:v", "-c", "copy", "-f", "nut", "pipe:1"],
        )
        pipe = decode_pipe_command("ffmpeg")
        self.assertEqual(pipe[pipe.index("-i") + 1], "pipe:0")
        self.assertEqual(pipe[pipe.index("-i") - 2 : pipe.index("-i")], ["-f", "nut"])
        flags = pipe.index("-flags")
        self.assertEqual(pipe[flags + 1], "low_delay")
        self.assertLess(flags, pipe.index("-i"))
        self.assertEqual(pipe[pipe.index("-hwaccel") + 1], "cuda")
        self.assertEqual(pipe[pipe.index("-c:v") + 1], "h264")
        self.assertEqual(pipe[pipe.index("-filter_threads") + 1], "1")
        self.assertEqual(pipe[pipe.index("-threads") + 1], "1")
        self.assertGreater(pipe.index("-threads"), pipe.index("-i"))
        self.assertNotIn("rtmp://", pipe)
        self.assertNotIn("-rtmp_buffer", pipe)
        piped_at = piped.index("-rtmp_buffer")
        copy_at = command.index("-rtmp_buffer")
        self.assertEqual(piped[piped_at + 1], "250")
        self.assertEqual(command[copy_at + 1], "250")
        self.assertLess(piped_at, piped.index("-i"))
        self.assertLess(copy_at, command.index("-i"))
        self.assertEqual(piped.count("-rtmp_buffer"), 1)
        self.assertEqual(command.count("-rtmp_buffer"), 1)
        with self.assertRaises(LanOnlyError) as caught:
            copy_command(
                "ffmpeg", "rtmp://8.8.8.8/live/secret", "a.mp4", 1800
            )
        self.assertNotIn("secret", str(caught.exception))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old = root / "20000101-000000.mp4"
            new = root / "20330101-000000.mp4"
            mine = root / "holiday.mp4"
            old.write_bytes(b"old")
            new.write_bytes(b"new")
            mine.write_bytes(b"owner's own video")
            old_time = 1_000_000.0
            # The age comes from the name (#186): a day after 2033-01-01.
            new_time = time.mktime((2033, 1, 2, 0, 0, 0, 0, 0, -1))
            os.utime(old, (old_time, old_time))
            os.utime(new, (new_time, new_time))
            os.utime(mine, (old_time, old_time))
            removed = prune(root, now=new_time, keep_days=30, reserve=0)
            self.assertEqual(removed, 1)
            self.assertFalse(old.exists())
            self.assertTrue(new.exists())
            # Other files fill the drive: the last day of copies stays.
            # The age comes from the name, 2033-01-01 00:00 local time.
            started = time.mktime((2033, 1, 1, 0, 0, 0, 0, 0, -1))
            hour = 60 * 60
            for hours, expected in ((23, 0), (25, 1)):
                gone = prune(
                    root,
                    now=started + hours * hour,
                    keep_days=30,
                    reserve=10,
                    free_bytes=lambda _path: 0,
                )
                self.assertEqual(gone, expected, hours)
            self.assertFalse(new.exists())
            self.assertTrue(mine.exists())


class WatchPaceTests(unittest.TestCase):
    def test_five_second_rate_and_ping_text(self):
        from mipc_local.app import (
            Pace,
            parse_ping,
            ping_once,
            watch_status,
        )

        self.assertEqual(parse_ping("time=4ms TTL=64"), 4)
        self.assertEqual(parse_ping("time<1ms"), 0)
        self.assertIsNone(parse_ping("timed out"))
        seen: list[str] = []

        def runner(host: str) -> str:
            seen.append(host)
            return "time=3ms"

        self.assertEqual(ping_once("192.168.1.9", runner), 3)
        self.assertEqual(seen, ["192.168.1.9"])
        self.assertIsNone(ping_once("8.8.8.8", runner))
        self.assertEqual(seen, ["192.168.1.9"])
        pace = Pace()
        live = 0.0
        average = 0.0
        start = 1000.0
        for index in range(76):
            live, average = pace.add(start + index / 15)
        self.assertAlmostEqual(average, 15.0, delta=0.2)
        self.assertAlmostEqual(live, 15.0, delta=0.2)
        text = watch_status(14.2, 14.8, 3, True)
        self.assertIn("14.2 fps", text)
        self.assertIn("5s 14.8", text)
        self.assertIn("ping 3 ms", text)
        self.assertIn("copy paused", text)
        self.assertEqual(watch_status(0, 0, None, False), "Watching")
        missed = watch_status(14.0, 14.0, None, False, True)
        self.assertIn("ping --", missed)

    def test_good_frame_does_not_wait(self):
        from mipc_local.app import watch_wait

        self.assertEqual(watch_wait(False), 0.0)
        self.assertEqual(watch_wait(True), 0.4)

    def test_a_missed_copy_waits_before_the_direct_decoder(self):
        import tkinter as tk

        import mipc_local.play as play
        from mipc_local.app import STREAM_HOLD_S, Viewer, use_copy

        self.assertEqual(STREAM_HOLD_S, 15)
        self.assertTrue(use_copy(True, False))
        self.assertFalse(use_copy(True, True))
        self.assertFalse(use_copy(False, False))
        root = tk.Tk()
        previous = play.find_ffmpeg
        play.find_ffmpeg = lambda: "ffmpeg"
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(root, config_file=Path(folder) / "c.json")
            log: list[tuple] = []

            def stream(_gen: int, copying: bool) -> bool:
                log.append(("stream", copying))
                if len(log) > 1:
                    view._watch_stop.set()
                    return True
                return False

            view._stream_loop = stream
            view._hold_stream = lambda: log.append(("hold",))
            view._one_snapshot = lambda _gen: log.append(("snap",))
            view._jpeg_loop = lambda *_args: log.append(("jpeg",))
            view._watch_gen = 1
            view._watch_loop(1)
            self.assertEqual(
                log,
                [
                    ("stream", True),
                    ("hold",),
                    ("snap",),
                    ("stream", False),
                ],
            )
        finally:
            play.find_ffmpeg = previous
            root.destroy()

    def test_a_dropped_copy_that_ran_copies_again(self) -> None:
        root = tk.Tk()
        root.withdraw()
        previous = play.find_ffmpeg
        play.find_ffmpeg = lambda *_args, **_kw: "ffmpeg"
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(root, config_file=Path(folder) / "c.json")
            view.copy_pc.set(True)
            log: list[bool] = []

            def stream(_gen: int, copying: bool) -> bool:
                log.append(copying)
                if len(log) == 3:
                    view._watch_stop.set()
                    return True
                # The first stream shows a picture, then drops.
                view._stream_went_live = len(log) == 1
                return False

            view._stream_loop = stream
            view._hold_stream = lambda: None
            view._one_snapshot = lambda _gen: None
            view._watch_gen = 1
            view._watch_loop(1)
            # Ran then dropped: copy again. Never live: one direct try.
            self.assertEqual(log, [True, True, False])
        finally:
            play.find_ffmpeg = previous
            root.destroy()

    def test_stream_commands_time_out_a_silent_camera(self) -> None:
        from mipc_local.archive import copy_command, copy_pipe_command
        from mipc_local.play import READ_TIMEOUT_US, decode_command
        from mipc_local.review import card_command

        self.assertEqual(READ_TIMEOUT_US, "5000000")
        url = "rtmp://192.168.1.9/live"
        for command in (
            decode_command("ffmpeg", url),
            copy_command("ffmpeg", url, "a.mp4", 1800),
            copy_pipe_command("ffmpeg", url, "a.mp4", 1800),
            card_command("ffmpeg", url, None),
        ):
            at = command.index("-rw_timeout")
            self.assertEqual(command[at + 1], READ_TIMEOUT_US)
            self.assertLess(at, command.index("-i"))

    def test_stream_reads_tk_before_the_camera_lock(self) -> None:
        root = tk.Tk()
        root.withdraw()
        previous = play.find_ffmpeg
        play.find_ffmpeg = lambda *_args, **_kw: "ffmpeg"
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(root, config_file=Path(folder) / "c.json")
            seen: list[bool] = []

            class Picture:
                def get(self) -> str:
                    seen.append(view._camera.locked())
                    return "Main 1280x720"

            class Fake:
                def stream_url(self, token: str) -> str:
                    seen.append(view._camera.locked())
                    return "rtmp://192.168.1.9/live/" + token

            view.picture = Picture()  # type: ignore[assignment]
            view.session = Fake()
            view._decode_stream = lambda *_args: True  # type: ignore[method-assign]
            view._watch_gen = 1
            self.assertTrue(view._stream_loop(1, False))
            # Tk read outside the lock, the camera call inside it.
            self.assertEqual(seen, [False, True])
        finally:
            play.find_ffmpeg = previous
            root.destroy()

    def test_camera_calls_leave_the_window_thread(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(root, config_file=Path(folder) / "c.json")
            where: list[str] = []

            def call() -> int:
                where.append(threading.current_thread().name)
                return 7

            self.assertEqual(view._camera_call(call), 7)
            self.assertEqual(where, ["mipc-camera"])

            def fail() -> None:
                raise RuntimeError("offline")

            with self.assertRaises(RuntimeError):
                view._camera_call(fail)
            self.assertFalse(view._camera.locked())
        finally:
            root.destroy()

    def test_a_stopped_watch_does_not_extend_the_gap(self) -> None:
        root = tk.Tk()
        root.withdraw()
        previous = play.find_ffmpeg

        def found(
            which: Callable[[str], str | None] = shutil.which,
            candidates: tuple[str, ...] | None = None,
        ) -> str | None:
            del which, candidates
            return "ffmpeg"

        play.find_ffmpeg = found
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(root, config_file=Path(folder) / "c.json")
            log: list[str] = []

            def stream(_gen: int, _copying: bool) -> bool:
                view._watch_gen += 1
                return False

            def hold() -> None:
                log.append("hold")

            def snap(_gen: int) -> None:
                log.append("snap")

            install(view, "_stream_loop", stream)
            install(view, "_hold_stream", hold)
            install(view, "_one_snapshot", snap)
            view._watch_gen = 1
            view._watch_stop.clear()
            view._stream_free_at = 0
            view._watch_loop(1)
            self.assertEqual(log, [])
        finally:
            play.find_ffmpeg = previous
            root.destroy()

    def test_an_open_that_is_still_starting_keeps_the_gap(self) -> None:
        root = tk.Tk()
        root.withdraw()
        release = threading.Event()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(root, config_file=Path(folder) / "c.json")
            started = threading.Event()

            def hang() -> None:
                started.set()
                release.wait(2)

            thread = threading.Thread(target=hang)
            thread.start()
            self.assertTrue(started.wait(2))
            view._watch_thread = thread
            view._player = None
            view._decode = None
            view._stream_free_at = 0
            view._stop_watch()
            self.assertGreater(
                view._stream_free_at, time.monotonic() + 10
            )
        finally:
            release.set()
            root.destroy()

    def test_copy_waits_out_the_gap_and_drops_a_late_open(self) -> None:
        class Cam:
            def stream_url(self, token: str = "p0") -> str:
                del token
                return "rtmp://192.168.1.9/live"

        class Dummy:
            stderr = None

        root = tk.Tk()
        root.withdraw()
        previous_open = play.open_player
        previous_find = play.find_ffmpeg
        previous_stop = play.stop_player

        def found(
            which: Callable[[str], str | None] = shutil.which,
            candidates: tuple[str, ...] | None = None,
        ) -> str | None:
            del which, candidates
            return "ffmpeg"

        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(root, config_file=Path(folder) / "c.json")
                view.footage_dir.set(folder)
            view.watch.set(False)
            view.session = Cam()
            play.find_ffmpeg = found
            opened: list[float] = []
            envs: list[dict[str, str] | None] = []

            def open_player(
                command: list[str],
                stdin: BinaryIO | int | None = None,
                env: dict[str, str] | None = None,
            ) -> subprocess.Popen[bytes]:
                del command, stdin
                envs.append(env)
                opened.append(time.monotonic())
                view._copy_gen += 1
                raise OSError("stopped")

            play.open_player = open_player
            start = time.monotonic()
            view._stream_free_at = start + 0.25
            view._copy_gen = 1
            view._copy_stop.clear()
            view._copy_loop(1)
            self.assertEqual(len(opened), 1)
            self.assertGreaterEqual(opened[0], start + 0.2)
            # The copy names its files in UTC (#186).
            self.assertEqual(envs[0]["TZ"], "UTC0")
            stopped: list[subprocess.Popen[bytes]] = []

            def open_late(
                command: list[str],
                stdin: BinaryIO | int | None = None,
                env: dict[str, str] | None = None,
            ) -> subprocess.Popen[bytes]:
                del command, stdin, env
                view._copy_gen += 1
                return cast(subprocess.Popen[bytes], Dummy())

            def halt(player: subprocess.Popen[bytes]) -> None:
                stopped.append(player)

            play.open_player = open_late
            play.stop_player = halt
            view._stream_free_at = 0
            view._copy_gen = 1
            view._copy_stop.clear()
            view._copy_player = None
            view._copy_loop(1)
            self.assertIsNone(view._copy_player)
            self.assertEqual(len(stopped), 1)
        finally:
            play.open_player = previous_open
            play.find_ffmpeg = previous_find
            play.stop_player = previous_stop
            root.destroy()


class ConfigTests(unittest.TestCase):
    def test_round_trip_has_no_password(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            save_config(path, "192.168.1.20", "admin")
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(set(raw), {"host", "username"})
            self.assertEqual(load_config(path), {"host": "192.168.1.20", "username": "admin"})
            path.write_text(
                '{"host":"10.0.0.1","password":"no"}\n', encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                load_config(path)

    def test_a_broken_file_is_replaced_in_one_step(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text('{"host": "10.0.0.', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(path)
            save_config(path, "192.168.1.20", "admin")
            self.assertEqual(load_config(path)["host"], "192.168.1.20")
            path.write_text(
                '{"host":"10.0.0.1","password":"no"}\n', encoding="utf-8"
            )
            save_config(path, "192.168.1.20", "admin")
            self.assertNotIn("password", path.read_text(encoding="utf-8"))
            first = Path(folder) / "config.json.broken"
            second = Path(folder) / "config.json.broken.1"
            self.assertEqual(
                first.read_text(encoding="utf-8"), '{"host": "10.0.0.'
            )
            self.assertIn('"password"', second.read_text(encoding="utf-8"))
            self.assertEqual(
                sorted(p.name for p in Path(folder).iterdir()),
                ["config.json", "config.json.broken", "config.json.broken.1"],
            )

    def test_a_failed_save_leaves_the_old_file_whole(self) -> None:
        import mipc_local.config as config

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            save_config(path, "192.168.1.20", "admin")
            before = path.read_bytes()

            def refuse(_src: object, _dst: object) -> None:
                raise PermissionError("in use")

            real = config.os.replace
            config.os.replace = refuse  # type: ignore[assignment]
            try:
                with self.assertRaises(OSError):
                    save_config(path, "10.0.0.5", "other")
            finally:
                config.os.replace = real  # type: ignore[assignment]
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(
                [p.name for p in Path(folder).iterdir()], ["config.json"]
            )

    def test_the_window_keeps_a_broken_file_and_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            text = '{"host": "192.168.1.20", "footage_dir": "D:/x",}\n'
            path.write_text(text, encoding="utf-8")
            root = tk.Tk()
            root.withdraw()
            try:
                view = Viewer(root, config_file=path)
                self.assertIn("config.json.broken", view.status.get())
                view._remember()
            finally:
                root.destroy()
            broken = Path(folder) / "config.json.broken"
            self.assertEqual(broken.read_text(encoding="utf-8"), text)
            self.assertEqual(load_config(path)["host"], "")

    def test_window_size_is_kept_and_password_still_blocks(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            save_config(path, "192.168.1.20", "admin", width=1100, height=720)
            loaded = load_config(path)
            self.assertEqual(loaded["window_width"], 1100)
            self.assertEqual(loaded["window_height"], 720)
            self.assertNotIn("password", loaded)
            save_config(path, "10.0.0.5", "admin")
            kept = load_config(path)
            self.assertEqual(kept["host"], "10.0.0.5")
            self.assertEqual(kept["window_width"], 1100)
            self.assertIsNone(
                window_size({"window_width": 100, "window_height": 100})
            )
            self.assertIsNone(
                window_size({"window_width": True, "window_height": 800})
            )
            path.write_text(
                '{"host":"10.0.0.1","window_width":1100,'
                '"window_height":720,"password":"no"}\n',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_config(path)

    def test_copy_choice_is_kept_without_a_password(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            save_config(
                path, "192.168.1.20", "admin", segment=15, copy=False
            )
            loaded = load_config(path)
            self.assertEqual(loaded["segment_minutes"], 15)
            self.assertFalse(loaded["copy_to_pc"])
            self.assertNotIn("password", loaded)
            save_config(path, "10.0.0.5", "admin")
            kept = load_config(path)
            self.assertEqual(kept["host"], "10.0.0.5")
            self.assertEqual(kept["segment_minutes"], 15)
            self.assertFalse(kept["copy_to_pc"])
            save_config(path, "10.0.0.5", "admin", segment=7)
            self.assertNotIn("segment_minutes", load_config(path))
            save_config(path, "10.0.0.5", "admin", segment=45)
            self.assertEqual(load_config(path)["segment_minutes"], 45)

    def test_sliders_folder_and_picture_skip_the_password(self):
        from mipc_local.config import default_sliders

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            levels = default_sliders()
            levels["brightness"] = 33
            save_config(
                path,
                "192.168.1.20",
                "admin",
                sliders=levels,
                footage_dir=str(Path(folder)),
                picture_size="small",
            )
            loaded = load_config(path)
            self.assertEqual(loaded["sliders"]["brightness"], 33)
            self.assertEqual(loaded["sliders"]["sharpness"], 40)
            self.assertEqual(loaded["footage_dir"], str(Path(folder)))
            self.assertEqual(loaded["picture_size"], "small")
            self.assertNotIn("password", loaded)
            save_config(path, "10.0.0.5", "admin")
            kept = load_config(path)
            self.assertEqual(kept["sliders"]["brightness"], 33)
            self.assertEqual(kept["picture_size"], "small")
            save_config(
                path,
                "10.0.0.5",
                "admin",
                footage_dir="http://camera/no",
                picture_size="huge",
                sliders={"brightness": True},
            )
            dropped = load_config(path)
            self.assertNotIn("footage_dir", dropped)
            self.assertNotIn("picture_size", dropped)
            self.assertNotIn("sliders", dropped)
            self.assertNotIn("password", dropped)


class HardwareTests(unittest.TestCase):
    def test_empty_mode_is_auto_and_levels_round_trip(self):
        from mipc_local.hardware import (
            ImageSetup,
            disk_set,
            disk_text,
            flicker_label,
            flicker_value,
            image_set,
            record_task_set,
            night_mode,
            parse_disk,
            parse_image,
            parse_mic,
        )

        image = parse_image(
            {
                "conf": {
                    "mode": "",
                    "brightness": 50,
                    "contrast": 60,
                    "color_saturation": 70,
                    "sharpness": 6,
                }
            }
        )
        self.assertEqual(image.mode, "auto")
        self.assertEqual(image.sharpness, 6)
        sent = image_set(
            "nid",
            "abc",
            ImageSetup("night", 51, 60, 70, 6),
        )
        self.assertEqual(sent["dconf_mode"], "night")
        self.assertEqual(sent["dconf_brightness"], 51)
        self.assertEqual(sent["dreset"], 0)
        self.assertEqual(sent["dsess_sn"], "abc")
        self.assertNotIn("format", sent.values())
        with self.assertRaises(Exception):
            night_mode("on")
        self.assertEqual(flicker_label(1), "50 Hz")
        self.assertEqual(flicker_value("60 Hz"), 0)
        mic = parse_mic(
            {
                "conf": [
                    {
                        "entity": {
                            "name": "asc3",
                            "token": "asc3",
                            "use_counts": 0,
                        },
                        "token": "dev3",
                        "level": 66,
                        "silent": 0,
                    }
                ]
            }
        )
        self.assertEqual(mic.name, "asc3")
        self.assertEqual(mic.level, 66)
        disk = parse_disk(
            {
                "disks": [
                    {
                        "stat": "mount",
                        "size": 60902,
                        "available_size": 358,
                        "conf": {"enable": 1},
                    }
                ]
            }
        )
        self.assertTrue(disk.present)
        self.assertEqual(
            disk_text(disk), "SD card: 358 MB free of 59.5 GB"
        )
        record = disk_set("nid", "abc", False)
        self.assertEqual(record["dtype"], "")
        self.assertEqual(record["dconf_enable"], 0)
        self.assertNotIn("format", record.values())
        from mipc_local.hardware import HardwareError, disk_action

        body = disk_action("nid", "abc", "format", True)
        self.assertEqual(body["dtoken"], "sd")
        self.assertEqual(body["dtype"], "format")
        self.assertEqual(body["dconf"], 1)
        self.assertEqual(body["dconf_enable"], 1)
        with self.assertRaises(HardwareError):
            disk_action("nid", "abc", "wipe", True)
        self.assertEqual(parse_disk({"disks": []}).present, False)
        task = record_task_set("nid", "abc", True)
        self.assertEqual(task["dtask_sch_enable"], 1)
        self.assertEqual(task["dtask_sch_full_time"], 1)
        self.assertNotIn("dtype", task)

    def test_motion_sends_only_fields_that_read_back(self):
        from mipc_local.hardware import (
            AlarmSetup,
            MotionSetup,
            alarm_set,
            motion_set,
            parse_alarm,
            parse_motion,
        )

        motion = parse_motion(
            {
                "conf": {
                    "io_in_mode": "Open",
                    "io_out_mode": "Close",
                    "motion_level": 90,
                    "motion_level_night": 80,
                    "motion_track_switch": 1,
                    "face_detect_switch": 0,
                    "audio_level": 60,
                    "motion_debounce_time": 8000,
                    "pir_debounce_time": 8000,
                }
            }
        )
        self.assertEqual(motion.track, 1)
        self.assertEqual(motion.face, 0)
        self.assertEqual(motion.io_out, "Close")
        sent = motion_set("nid", "abc", motion)
        self.assertEqual(sent["dconf_motion_level"], 90)
        self.assertEqual(sent["dconf_motion_level_night"], 80)
        self.assertEqual(sent["dconf_motion_track_switch"], 1)
        self.assertNotIn("dconf_audio_level", sent)
        self.assertNotIn("dconf_motion_debounce_time", sent)
        self.assertNotIn("dconf_pir_debounce_time", sent)
        with self.assertRaises(Exception):
            motion_set(
                "nid",
                "abc",
                MotionSetup(90, 90, 2, 0, "Open", "Open"),
            )
        with self.assertRaises(Exception):
            parse_motion({"conf": {"io_in_mode": "Colse"}})
        alarm = parse_alarm(
            {
                "enable": 0,
                "sch": {"enable": 0, "full_time": 0},
                "actions": [
                    {
                        "name": "motion_alert",
                        "enable": 1,
                        "srcs": [{"devs": ["motion"]}],
                    }
                ],
            }
        )
        body = alarm_set(
            "nid", "abc", AlarmSetup(0, alarm.actions)
        )
        self.assertEqual(body["denable"], 0)
        self.assertEqual(body["dactions_name"], "motion_alert")
        self.assertEqual(body["dactions_srcs_devs"], "motion")
        self.assertNotIn("dsch", body)
        self.assertNotIn("dsch_enable", body)

    def test_session_keeps_the_microphone_identity(self):
        from mipc_local.hardware import HardwareError, ImageSetup

        class Client:
            def __init__(self, host):
                self.calls = []

            def login(self, username, password):
                return None

            def nid(self):
                return "nid"

            def get_device_sn(self):
                return "abc"

            def run_rpc(self, name, data):
                self.calls.append((name, dict(data)))
                bodies = {
                    "ccm_img_get": {
                        "conf": {
                            "mode": "auto",
                            "brightness": 50,
                            "contrast": 60,
                            "color_saturation": 70,
                            "sharpness": 6,
                        }
                    },
                    "ccm_misc_get": {"info": {"flip": 0, "power_freq": 1}},
                    "ccm_speaker_get": {"conf": {"level": 50}},
                    "ccm_mic_get": {
                        "conf": [
                            {
                                "entity": {
                                    "name": "asc3",
                                    "token": "asc3",
                                    "use_counts": 0,
                                },
                                "token": "dev3",
                                "level": 66,
                                "silent": 0,
                            }
                        ]
                    },
                    "ccm_disk_get": {"disks": []},
                    "ccm_alert_dev_get": {
                        "conf": {
                            "io_in_mode": "Open",
                            "io_out_mode": "Open",
                            "motion_level": 90,
                            "motion_level_night": 90,
                            "motion_track_switch": 0,
                            "face_detect_switch": 0,
                        }
                    },
                    "ccm_alert_action_get": {
                        "enable": 0,
                        "actions": [
                            {
                                "name": "motion_alert",
                                "token": "motion_alert",
                                "enable": 1,
                                "srcs": [{"devs": ["motion"]}],
                            },
                            {
                                "name": "io_alert",
                                "token": "io_alert",
                                "enable": 1,
                                "srcs": [{"devs": ["io"]}],
                            },
                        ],
                    },
                }
                body = dict(bodies.get(name, {}))
                body["ret"] = {"code": "", "reason": "", "sub": ""}
                return {"data": body}

        idle = Session(
            "192.168.1.9", "admin", "secret", client_factory=Client
        )
        with self.assertRaises(HardwareError):
            idle.read_hardware()
        session = Session(
            "192.168.1.9", "admin", "secret", client_factory=Client
        )
        session.connect()
        state = session.read_hardware()
        self.assertEqual(state.image.mode, "auto")
        self.assertEqual(state.misc.power_freq, 1)
        self.assertFalse(state.disk.present)
        self.assertEqual(state.motion.day, 90)
        self.assertEqual(state.motion.track, 0)
        self.assertEqual(state.alarm.enabled, 0)
        session.set_image(ImageSetup("night", 50, 60, 70, 6))
        name, data = session._client.calls[-1]
        self.assertEqual(name, "ccm_img_set")
        self.assertEqual(data["dconf_mode"], "night")
        session.set_mic(60, True)
        name, data = session._client.calls[-1]
        self.assertEqual(name, "ccm_mic_set")
        self.assertEqual(data["dconf_entity_name"], "asc3")
        self.assertEqual(data["dconf_silent"], 1)
        self.assertEqual(data["dconf_level"], 60)
        session.set_record(True)
        names = [call[0] for call in session._client.calls[-2:]]
        self.assertEqual(
            names, ["ccm_disk_ctl", "ccm_record_task_set"]
        )
        disk_body = session._client.calls[-2][1]
        task_body = session._client.calls[-1][1]
        self.assertEqual(disk_body["dtype"], "")
        self.assertEqual(task_body["dtask_sch_full_time"], 1)
        self.assertEqual(task_body["dtask_sch_enable"], 1)
        session.set_motion(80, 70, True, False)
        name, data = session._client.calls[-1]
        self.assertEqual(name, "ccm_alert_dev_set")
        self.assertEqual(data["dconf_motion_level"], 80)
        self.assertEqual(data["dconf_motion_level_night"], 70)
        self.assertEqual(data["dconf_motion_track_switch"], 1)
        self.assertEqual(data["dconf_face_detect_switch"], 0)
        self.assertEqual(data["dconf_io_in_mode"], "Open")
        self.assertEqual(data["dconf_io_out_mode"], "Open")
        self.assertNotIn("dconf_audio_level", data)
        session.set_alarm(True)
        name, data = session._client.calls[-1]
        self.assertEqual(name, "ccm_alert_action_set")
        self.assertEqual(data["denable"], 1)
        self.assertEqual(data["dactions_name"], "motion_alert")
        self.assertEqual(data["dactions_1_name"], "io_alert")

    def test_record_spans_reads_the_camera_list(self):
        from mipc_local.hardware import HardwareError

        class BoxClient:
            def __init__(self, host):
                self.calls = []

            def login(self, username, password):
                return None

            def nid(self):
                return "nid"

            def get_device_sn(self):
                return "abc"

            def run_rpc(self, name, data):
                self.calls.append((name, dict(data)))
                return {
                    "data": {"ret": {"code": "", "reason": "", "sub": ""}}
                }

        session = Session(
            "192.168.1.9", "admin", "secret", client_factory=BoxClient
        )
        session.connect()
        with self.assertRaises(HardwareError):
            session.record_spans(20, 10)
        session.record_spans(1_700_000_000, 1_700_000_060)
        name, data = session._client.calls[-1]
        self.assertEqual(name, "ccm_box_get")
        self.assertEqual(data["dflag"], 8)
        self.assertEqual(data["dstart_time"], 1_700_000_000_000)
        self.assertEqual(data["dend_time"], 1_700_000_060_000)
        self.assertEqual(data["dsn"], "abc")
        names = [call[0] for call in session._client.calls]
        self.assertNotIn("ccm_replay", names)
        self.assertNotIn("ccm_play", names)

    def test_replay_url_opens_one_card_segment(self):
        from mipc_local.hardware import HardwareError

        session = Session(
            "192.168.1.9", "admin", "secret", client_factory=PasswordClient
        )
        session.connect()
        session._client.body = {
            "data": {"url": "rtmp://192.168.1.9/card"}
        }
        self.assertEqual(session.replay_url(4, 9), "rtmp://192.168.1.9/card")
        name, data = session._client.calls[-1]
        self.assertEqual(name, "ccm_replay")
        self.assertEqual(data["dtoken"], "abc_4_9")
        self.assertEqual(data["dsetup_trans_proto"], "rtmp")
        self.assertNotIn(
            "ccm_play", [call[0] for call in session._client.calls]
        )
        session._client.body = {"data": {"url": "rtmp://8.8.8.8/card"}}
        with self.assertRaises(LanOnlyError):
            session.replay_url(4, 9)
        before = len(session._client.calls)
        with self.assertRaises(HardwareError):
            session.replay_url("a/b", "9")
        self.assertEqual(len(session._client.calls), before)
        session._client.body = {"data": {}}
        with self.assertRaises(StreamError):
            session.replay_url(4, 9)


class WindowTests(unittest.TestCase):
    def test_connect_forgets_which_way_the_gears_were_turned(self) -> None:
        # A new session may be another camera, or this one moved by hand
        # or by the vendor app: no slack on the first press (#203).
        import tkinter as tk

        from mipc_local.app import Viewer

        class Fake:
            def __init__(self, host: str, username: str, password: str) -> None:
                self.host = host

            def connect(self) -> str:
                return "abc"

            def snapshot(self) -> bytes:
                return tiny_jpeg()

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(root, session_factory=Fake, config_file=Path(folder) / "config.json")
                view.watch.set(False)
                view._last_way = [1, -1]
                view.host.set("192.168.1.20")
                view.username.set("admin")
                view.password.set("secret")
                view.connect()
                self.assertEqual(view.status.get(), "Connected")
                self.assertEqual(view._last_way, [0, 0])
        finally:
            root.destroy()

    def test_window_connects_without_network(self):
        import tkinter as tk

        from mipc_local.app import Viewer

        jpeg = tiny_jpeg()

        class Fake:
            def __init__(self, host, username, password):
                self.host = host

            def connect(self):
                return "abc"

            def snapshot(self):
                return jpeg

            def nudge(self, tilt_x, tilt_y):
                return None

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(root, session_factory=Fake, config_file=Path(folder) / "config.json")
                titles = []

                def walk(widget):
                    if widget.winfo_class() == "TLabelframe":
                        titles.append(widget.cget("text"))
                    for child in widget.winfo_children():
                        walk(child)

                walk(view.root)
                self.assertEqual(
                    titles,
                    [
                        "Camera",
                        "Picture",
                        "Change password",
                        "Hardware",
                    ],
                )
                bottom = view.root.grid_slaves(row=2, column=0)[0]
                self.assertEqual(
                    int(bottom.grid_columnconfigure(0)["weight"]), 1
                )
                self.assertEqual(
                    int(bottom.grid_columnconfigure(1)["weight"]), 3
                )
                self.assertTrue(view.watch.get())
                view._toggle_watch()
                self.assertFalse(view.watch.get())
                self.assertEqual(view.status.get(), "Connect first")
                view.host.set("192.168.1.20")
                view.username.set("admin")
                view.password.set("secret")
                view.watch.set(True)
                view.connect()
                self.assertEqual(view.status.get(), "Connected")
                self.assertEqual(view.password.get(), "")
                self.assertEqual(view._signed_password, "secret")
                self.assertTrue(view.watch.get())
                view.picture.set("Smaller")
                view._apply_picture()
                self.assertTrue(view.watch.get())
                self.assertEqual(view.status.get(), "Picture size saved.")
                saved = json.loads((Path(folder) / "config.json").read_text(encoding="utf-8"))
                self.assertNotIn("password", saved)
                view.snapshot()
                self.assertTrue(view._jpeg.startswith(b"\xff\xd8"))
                view.new_password.set("next-one")
                view.confirm_password.set("other")
                view.change_password()
                self.assertEqual(
                    view.status.get(), "New password does not match"
                )
                view.confirm_password.set("next-one")
                view.session.set_password = lambda old, new: setattr(
                    view, "_set", (old, new)
                )
                view.change_password()
                self.assertEqual(view._set, ("secret", "next-one"))
                self.assertEqual(view.password.get(), "next-one")
                self.assertEqual(view.new_password.get(), "")
                saved = json.loads(
                    (Path(folder) / "config.json").read_text(encoding="utf-8")
                )
                self.assertNotIn("password", saved)
        finally:
            root.destroy()

    def test_connect_keeps_a_save_error(self):
        import tkinter as tk

        from mipc_local.app import Viewer

        class Fake:
            def __init__(self, host, username, password):
                self.host = host

            def connect(self):
                return "abc"

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                blocked = Path(folder) / "not-a-dir"
                blocked.write_text("x", encoding="utf-8")
                view = Viewer(
                    root,
                    session_factory=Fake,
                    config_file=blocked / "config.json",
                )
                view.host.set("192.168.1.20")
                view.username.set("admin")
                view.password.set("secret")
                view.connect()
                status = view.status.get()
                self.assertNotEqual(status, "Connected")
                self.assertNotIn("secret", status)
                self.assertTrue(status)
                self.assertEqual(
                    blocked.read_text(encoding="utf-8"), "x"
                )
                self.assertEqual(view.password.get(), "")
        finally:
            root.destroy()

    def test_enter_submits_connect_and_clears_the_password(self):
        import tkinter as tk

        from mipc_local.app import Viewer

        class Fake:
            def __init__(self, host, username, password):
                self.host = host

            def connect(self):
                return "abc"

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root,
                    session_factory=Fake,
                    config_file=Path(folder) / "config.json",
                )
                view.host.set("192.168.1.20")
                view.username.set("admin")
                view.password.set("secret")
                entries = []

                def walk(widget):
                    if widget.winfo_class() == "TEntry":
                        if str(widget.cget("show")) == "*":
                            entries.append(widget)
                    for child in widget.winfo_children():
                        walk(child)

                walk(view.root)
                self.assertGreaterEqual(len(entries), 1)
                self.assertIn("break", entries[0].bind("<Return>"))
                self.assertEqual(view._enter_connect(None), "break")
                self.assertEqual(view.status.get(), "Connected")
                self.assertEqual(view.password.get(), "")
                self.assertEqual(view._signed_password, "secret")
                saved = (Path(folder) / "config.json").read_text(
                    encoding="utf-8"
                )
                self.assertNotIn("secret", saved)
                self.assertNotIn("password", saved)
        finally:
            root.destroy()

    def test_failed_connect_keeps_the_password(self):
        import tkinter as tk

        from mipc_local.app import Viewer

        class Fake:
            def __init__(self, host, username, password):
                self.host = host

            def connect(self):
                raise RuntimeError("offline")

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root,
                    session_factory=Fake,
                    config_file=Path(folder) / "config.json",
                )
                view.host.set("192.168.1.20")
                view.username.set("admin")
                view.password.set("secret")
                view.connect()
                self.assertEqual(view.password.get(), "secret")
                self.assertEqual(view._signed_password, "")
                self.assertEqual(view.status.get(), "offline")
                self.assertNotIn("secret", view.status.get())
        finally:
            root.destroy()

    def test_failed_reconnect_keeps_the_session(self) -> None:
        class Fake:
            def __init__(
                self, host: str, username: str, password: str
            ) -> None:
                self.host = host

            def connect(self) -> None:
                raise RuntimeError("offline")

        class Old:
            def stream_url(self) -> str:
                return "rtmp://192.168.1.9/live"

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root,
                    session_factory=Fake,
                    config_file=Path(folder) / "config.json",
                )
                old = Old()
                view.session = old
                view.host.set("10.0.0.8")
                view.username.set("admin")
                view.password.set("secret")
                started: list[str] = []
                copied: list[str] = []

                def start_watch() -> None:
                    started.append("watch")

                def sync_copy() -> None:
                    copied.append("copy")

                install(view, "_start_watch", start_watch)
                install(view, "_sync_copy", sync_copy)
                view.connect()
                self.assertIs(view.session, old)
                self.assertEqual(view.host.get(), "10.0.0.8")
                self.assertEqual(view.password.get(), "secret")
                self.assertEqual(view.status.get(), "offline")
                self.assertEqual(started, ["watch"])
                self.assertEqual(copied, [])
                view.watch.set(False)
                started.clear()
                view.connect()
                self.assertIs(view.session, old)
                self.assertEqual(started, [])
                self.assertEqual(copied, ["copy"])
        finally:
            root.destroy()

    def test_failed_phone_login_restores_the_fields(self) -> None:
        made: list[str] = []

        class Fake:
            def __init__(
                self, host: str, username: str, password: str
            ) -> None:
                made.append(host)
                self.host = host

            def connect(self) -> None:
                raise RuntimeError("offline")

        class Old:
            pass

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root,
                    session_factory=Fake,
                    config_file=Path(folder) / "config.json",
                )
                old = Old()
                view.session = old
                view.host.set("192.168.1.20")
                view.username.set("admin")
                view.password.set("")
                view._signed_password = "secret"
                same = view.web_login(
                    "192.168.1.20", "admin", "secret"
                )
                self.assertTrue(same)
                self.assertIs(view.session, old)
                self.assertEqual(view.host.get(), "192.168.1.20")
                other = view.web_login(
                    "10.0.0.9", "other", "secret"
                )
                self.assertFalse(other)
                self.assertIs(view.session, old)
                self.assertEqual(view.host.get(), "192.168.1.20")
                self.assertEqual(view.username.get(), "admin")
                self.assertEqual(view.password.get(), "")
                self.assertEqual(view._signed_password, "secret")
                self.assertFalse(
                    view.web_login("192.168.1.20", "admin", "s\u00e9cret")
                )
                self.assertEqual(made, [])
                # A field holding a name: the session keeps the IP.
                old.host = "192.168.1.20"
                view.host.set("cam.lan")
                self.assertTrue(view.web_login("cam.lan", "admin", "secret"))
                self.assertTrue(
                    view.web_login("192.168.1.20", "admin", "secret")
                )
                self.assertFalse(view.web_login("", "admin", "secret"))
                view.session = None
                self.assertFalse(
                    view.web_login("192.168.1.20", "admin", "secret")
                )
                self.assertEqual(made, [])
        finally:
            root.destroy()

    def test_connect_hides_the_signed_in_serial(self) -> None:
        from mipc_local.app import _PRIVATE

        class Fake:
            def __init__(
                self, host: str, username: str, password: str
            ) -> None:
                self.host = host

            def connect(self) -> str:
                return "testcam0002"

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root,
                    session_factory=Fake,
                    config_file=Path(folder) / "config.json",
                )
                view.host.set("192.168.1.20")
                view.username.set("admin")
                view.password.set("secret")
                view.connect()
                self.assertIsInstance(view.session, Fake)
                self.assertIn("testcam0002", _PRIVATE)
        finally:
            _PRIVATE.discard("testcam0002")
            root.destroy()

    def test_hardware_change_stays_with_its_session(self) -> None:
        class Client:
            def __init__(self) -> None:
                self.calls: list[str] = []

            def set_record(self, enabled: bool) -> None:
                self.calls.append(threading.current_thread().name)

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(root, config_file=Path(folder) / "c.json")
            old, new = Client(), Client()
            view.session = old
            view._run_hardware(lambda: view.session.set_record(True), "Done")
            self.assertEqual(old.calls, ["mipc-camera"])
            self.assertEqual(view.status.get(), "Done")
            view._camera.acquire()

            def reconnect() -> None:
                view.session = new
                view._camera.release()

            threading.Timer(0.2, reconnect).start()
            view._run_hardware(lambda: view.session.set_record(True), "Done")
            self.assertEqual(old.calls, ["mipc-camera"])
            self.assertEqual(new.calls, [])
            self.assertIn("Reconnected", view.status.get())
        finally:
            root.destroy()

    def test_browser_password_change_needs_the_current_one(self) -> None:
        class Client:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str]] = []

            def set_password(self, old: str, new: str) -> None:
                self.calls.append((old, new))

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root, config_file=Path(folder) / "config.json"
                )
                client = Client()
                view.session = client
                view._signed_password = "secret"
                form = {"new": "next", "confirm": "next", "current": "x"}
                view._web_action("password", form)
                self.assertEqual(client.calls, [])
                form["current"] = "secret"
                view._web_action("password", form)
                self.assertEqual(client.calls, [("secret", "next")])
                self.assertEqual(view._signed_password, "next")
        finally:
            root.destroy()

    def test_scales_show_percent_and_range(self):
        import tkinter as tk

        from mipc_local.app import Viewer

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root, config_file=Path(folder) / "config.json"
                )
                view.brightness.set(40)
                root.update()
                shown = []

                def walk(widget):
                    kind = widget.winfo_class()
                    if kind == "TLabel":
                        variable = widget.cget("textvariable")
                        if variable:
                            shown.append(str(root.globalgetvar(variable)))
                        else:
                            shown.append(str(widget.cget("text")))
                    elif kind == "TButton":
                        shown.append(str(widget.cget("text")))
                    for child in widget.winfo_children():
                        walk(child)

                walk(view.root)
                self.assertIn("40%", shown)
                self.assertNotIn("0-100", shown)
                self.assertIn("Increment", shown)
                self.assertIn("Defaults", shown)
                self.assertIn("Folder", shown)
                self.assertIn("Format", shown)
                self.assertIn("Repair", shown)
                self.assertIn("Mount", shown)
                self.assertIn("Unmount", shown)
                self.assertEqual(view.picture.get(), "Main 1280x720")
                self.assertEqual(view.sharpness.get(), 40)
                self.assertEqual(view.mic_level.get(), 60)
                self.assertEqual(view.motion_day.get(), 90)
                self.assertEqual(view.speaker_level.get(), 0)
                self.assertNotIn(
                    "Not on/off. Higher catches smaller motion.",
                    shown,
                )
                joined = "\n".join(shown)
                # The SD card and motion help is a hover tip now, not a
                # line in the panel (#169).
                self.assertNotIn("Higher catches smaller motion.", joined)
                self.assertNotIn("No debounce, PIR, or alarm jack.", joined)
                self.assertNotIn("Format erases the card", joined)
                tips = {}
                for tip in view._tips:
                    try:
                        tips[tip.widget.cget("text")] = tip.text
                    except tk.TclError:
                        pass  # a slider: its label carries the same tip
                for name in ("Record", "Format", "Repair", "Mount", "Unmount",
                             "Day sensitivity", "Night sensitivity",
                             "Track", "Face", "Alarm", "Defaults"):
                    self.assertTrue(tips.get(name), name)
                self.assertIn("Higher catches smaller motion", tips["Day sensitivity"])
                self.assertIn("turns to follow it", tips["Track"])
                self.assertIn("does not name a person", tips["Face"])
                self.assertIn("no PIR", tips["Alarm"])
                self.assertIn("the camera marks no motion", tips["Record"])
                self.assertIn("cannot be undone", tips["Format"])
                self.assertIn("day sensitivity 90", tips["Defaults"])
                self.assertIn("The card stays continuous.", joined)
                self.assertIn(
                    "50 Hz in Europe. 60 Hz in North America.", joined
                )
                self.assertIn(
                    "Auto is the camera's sensor. PC decides from the picture.", joined
                )
                self.assertIn("Smaller is the second stream.", joined)
        finally:
            root.destroy()

    def test_footage_button_opens_one_timeline(self):
        import tkinter as tk
        from datetime import datetime

        from mipc_local.app import Viewer

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                view = Viewer(root, config_file=base / "config.json")
                view.footage_dir.set(str(base))
                view._open_footage()
                root.update()
                self.assertTrue(
                    view._footage.status.get().startswith("No saved footage in ")
                )
                self.assertTrue(view.watch.get())
                older = base / "20261206-100000.mp4"
                newer = base / "20261206-110000.mp4"
                older.write_bytes(b"x" * 1024)
                newer.write_bytes(b"y" * 1024)
                first = datetime(2026, 12, 6, 10, 0, 0).timestamp()
                second = datetime(2026, 12, 6, 11, 0, 0).timestamp()
                os.utime(older, (first + 600, first + 600))
                os.utime(newer, (second + 600, second + 600))
                view._open_footage()
                root.update()
                window = view._footage
                self.assertTrue(window.bar.find_withtag("file"))
                self.assertTrue(window.bar.find_withtag("gap"))
                self.assertEqual(
                    window.status.get(), "Grey has no recording."
                )
                started: list[list[str]] = []

                class Hold:
                    def __init__(self, target, args, daemon) -> None:
                        started.append(args[4])

                    def start(self) -> None:
                        return None

                class Pointer:
                    def __init__(self, x: int) -> None:
                        self.x = x

                import mipc_local.review as review_mod

                window._ffmpeg_lookup = lambda: "ffmpeg"
                old_thread = review_mod.threading.Thread
                review_mod.threading.Thread = Hold
                try:
                    # The bar shows the day (#172): click by time.
                    window._on_bar(Pointer(int(window._x_of(first + 60))))
                    self.assertEqual(len(started), 1)
                    text = " ".join(started[0]).lower()
                    names = [Path(part).name.lower() for part in started[0]]
                    self.assertNotIn("rtmp", text)
                    self.assertNotIn("mpv", names)
                    self.assertNotIn("mpv.exe", names)
                    self.assertIn("rawvideo", started[0])
                    self.assertIn(str(older.resolve()), started[0])
                    self.assertEqual(
                        window.status.get(),
                        "Opening the copy on this PC...",
                    )
                    self.assertTrue(view.watch.get())
                    self.assertIsNone(view._player)
                    window._on_bar(Pointer(int(window._x_of(first + 1800))))
                    # Playing: the gap note says it goes on (#157).
                    self.assertEqual(
                        window.status.get(),
                        "No recording in that gap. Still playing.",
                    )
                    self.assertEqual(len(started), 1)
                finally:
                    review_mod.threading.Thread = old_thread
                titled = [
                    child
                    for child in root.winfo_children()
                    if child.winfo_class() == "Toplevel"
                    and child.title() == "Footage"
                ]
                self.assertEqual(len(titled), 1)
                view._open_footage()
                root.update()
                titled = [
                    child
                    for child in root.winfo_children()
                    if child.winfo_class() == "Toplevel"
                    and child.title() == "Footage"
                ]
                self.assertEqual(len(titled), 1)
                window.window.destroy()
                root.update()
                view._open_footage()
                root.update()
                self.assertTrue(view._footage.window.winfo_exists())
        finally:
            root.destroy()

    def test_motion_percent_tracks_a_changed_picture(self):
        from mipc_local.app import watch_status
        from mipc_local.play import MOTION_MARK, MotionMeter, motion_percent, motion_word

        still = bytes(12)
        self.assertEqual(motion_percent(still, still), 0)
        self.assertEqual(motion_percent(None, still), 0)
        self.assertEqual(motion_percent(still, bytes(9)), 0)
        self.assertEqual(motion_percent(still, bytes([255]) * 12), 100)
        self.assertEqual(motion_word(MOTION_MARK - 1), "still")
        self.assertEqual(motion_word(MOTION_MARK), f"motion {MOTION_MARK}%")
        text = watch_status(14.0, 14.0, None, False, False, 40)
        self.assertIn("sampled motion 40%", text)
        quiet = watch_status(14.0, 14.0, None, False, False, MOTION_MARK - 1)
        self.assertIn("sampled still", quiet)
        self.assertNotIn("motion", quiet)
        marked = watch_status(14.0, 14.0, None, False, False, MOTION_MARK)
        self.assertIn(f"sampled motion {MOTION_MARK}%", marked)
        self.assertNotIn("motion", watch_status(0, 0, None, False))
        meter = MotionMeter()
        still = bytes(300)
        self.assertEqual(meter.read(still, 0.0), 0)
        moved = bytes([255]) * 300
        self.assertEqual(meter.read(moved, 0.2), 100)
        self.assertEqual(meter.read(still, 0.4), 100)
        self.assertEqual(meter.read(still, 1.5), 0)
        width = height = 64
        quiet = bytes(width * height * 3)
        block = bytearray(quiet)
        # 32 pixels square: four cells, enough to be motion (#149).
        for y in range(32):
            for x in range(32):
                index = (y * width + x) * 3
                block[index:index + 3] = b"\xff\xff\xff"
        raw = bytes(block)
        from mipc_local.play import motion_peak

        percent, box = motion_peak(quiet, raw, width, height)
        self.assertGreaterEqual(percent, 20)
        self.assertEqual(box, (0, 0, 32, 32))
        area = MotionMeter()
        self.assertEqual(area.read(quiet, 0.0, width, height), 0)
        self.assertIsNone(area.box)
        self.assertGreaterEqual(area.read(raw, 0.2, width, height), 20)
        self.assertEqual(area.box, (0, 0, 32, 32))

    def test_card_start_waits_less_than_the_live_hold(self):
        import time
        import tkinter as tk

        from mipc_local.app import CARD_HOLD_S, Viewer

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root, config_file=Path(folder) / "config.json"
                )
                view._stream_free_at = time.monotonic() + 100
                waited = view._begin_card()
                self.assertLessEqual(waited, float(CARD_HOLD_S))
                self.assertGreater(waited, float(CARD_HOLD_S) - 1)
        finally:
            root.destroy()

    def test_footage_list_uses_the_camera_lock(self):
        import tkinter as tk

        from mipc_local.app import Viewer, _SpanSource

        class Listed:
            def __init__(self):
                self.held = False

            def record_spans(self, start_seconds, end_seconds):
                self.held = view._camera.locked()
                return {"segs_sdc": {"stm": [], "etm": []}}

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root, config_file=Path(folder) / "config.json"
                )
                source = _SpanSource(view)
                with self.assertRaises(RuntimeError):
                    source.record_spans(1, 2)
                listed = Listed()
                view.session = listed
                source.record_spans(1_700_000_000, 1_700_000_010)
                self.assertTrue(listed.held)
        finally:
            root.destroy()

    def test_picture_change_resumes_copy_when_watch_is_off(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root, config_file=Path(folder) / "c.json"
                )

            class Cam:
                def stream_url(self, token: str = "p0") -> str:
                    del token
                    return "rtmp://192.168.1.9/live"

            view.watch.set(False)
            view.copy_pc.set(True)
            view.session = Cam()
            calls: list[str] = []

            def start_copy() -> None:
                calls.append("copy")

            def start_watch() -> None:
                calls.append("watch")

            install(view, "_start_copy", start_copy)
            install(view, "_start_watch", start_watch)
            view._apply_picture()
            self.assertEqual(calls, ["copy"])
            self.assertEqual(
                view.status.get(), "Picture size saved."
            )
        finally:
            root.destroy()

    def test_snapshot_clears_the_motion_box(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root, config_file=Path(folder) / "c.json"
                )
            view._motion_box = (0, 0, 16, 16)
            view._frame_size = (1280, 720)
            view._show(tiny_jpeg())
            self.assertIsNone(view._motion_box)
            jpeg = view._jpeg
            assert isinstance(jpeg, bytes)
            self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        finally:
            root.destroy()


class ReviewTests(unittest.TestCase):
    def test_unpack_matches_the_page_samples(self):
        from mipc_local.review import unpack_values

        self.assertEqual(unpack_values("AA--", 1), [0])
        self.assertEqual(unpack_values("EA--", 1), [1])
        self.assertEqual(unpack_values("AAAAAAEQ", 2), [0, 1])
        self.assertEqual(unpack_values("gA--", 1), [8])

    def test_event_bit_eight_is_the_only_motion_mark(self):
        from mipc_local.review import (
            Clip,
            motion_intervals,
            parse_box_segments,
        )

        start = 1_700_000_000_000
        end = start + 5_000
        moment = start / 1000.0

        def parsed(flag):
            return parse_box_segments(
                {
                    "data": {
                        "segs_sdc": {
                            "record_num": 1,
                            "stm": [start],
                            "etm": [end],
                            "f": flag,
                        }
                    }
                }
            )

        motion = parsed("gA--")
        self.assertTrue(motion.flag_known)
        self.assertTrue(motion.marks[0].motion)
        quiet = parsed("AA--")
        self.assertFalse(quiet.marks[0].motion)
        listed = parsed([8])
        self.assertTrue(listed.marks[0].motion)
        missing = parsed("")
        self.assertFalse(missing.flag_known)
        clip = Clip(Path("clip.mp4"), moment, moment + 5)
        self.assertEqual(len(motion_intervals((clip,), motion)), 1)
        self.assertEqual(motion_intervals((clip,), quiet), ())
        self.assertEqual(motion_intervals((clip,), missing), ())
        self.assertEqual(
            motion_intervals(
                (Clip(Path("clip.mp4"), moment + 30, moment + 40),),
                motion,
            ),
            (),
        )

    def test_tick_stays_visible_and_local_only(self):
        from mipc_local.review import (
            Clip,
            Mark,
            SegmentList,
            bar_pieces,
            motion_intervals,
        )

        files = (Clip(Path("a.mp4"), 1_700_000_000.0, 1_700_000_100.0),)
        tick = SegmentList(
            (Mark(1_700_000_010.0, 1_700_000_010.0, True),), True
        )
        found = motion_intervals(files, tick)
        self.assertEqual(found[0].start, found[0].end)
        outside = SegmentList((Mark(10.0, 10.0, True),), True)
        self.assertEqual(motion_intervals(files, outside), ())
        pieces = bar_pieces(
            files, found, 200, files[0].start, 100.0
        )
        motion = [piece for piece in pieces if piece.kind == "motion"]
        self.assertEqual(motion[0].width, 3)
        self.assertEqual(motion[0].color, "#e07a1f")

    def test_file_command_reads_a_local_mp4(self):
        from mipc_local.review import file_command

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "clip.mp4"
            handler = b"\x00" * 8 + b"soun"
            hdlr = (8 + len(handler)).to_bytes(4, "big") + b"hdlr"
            hdlr += handler
            moov = (8 + len(hdlr)).to_bytes(4, "big") + b"moov" + hdlr
            path.write_bytes(moov)
            command = file_command("ffmpeg", path, root, 1.5)
            self.assertLess(command.index("-ss"), command.index("-re"))
            self.assertLess(command.index("-re"), command.index("-i"))
            self.assertEqual(command[command.index("-map") + 1], "0:v:0")
            self.assertIn(str(path.resolve()), command)
            text = " ".join(command).lower()
            self.assertNotIn("rtmp", text)
            self.assertNotIn("http", text)
            self.assertNotIn("cuvid", text)
            pipe = "\\\\.\\pipe\\mipc-replay-1-2"
            with_sound = file_command("ffmpeg", path, root, 1.5, pipe)
            self.assertIn("-y", with_sound)
            self.assertIn("s16le", with_sound)
            self.assertIn(pipe, with_sound)
            self.assertNotIn("-an", with_sound)
            self.assertNotIn("rtmp", " ".join(with_sound).lower())
            silent = root / "silent.mp4"
            silent.write_bytes(b"x")
            quiet = file_command(
                "ffmpeg", silent, root, 0, pipe
            )
            self.assertNotIn("s16le", quiet)
            self.assertIn("-an", quiet)
            with self.assertRaises(ValueError):
                file_command("ffmpeg", path, root, 0, "\\\\.\\pipe\\other")
            other = root.parent / "mipc-local-outside.mp4"
            other.write_bytes(b"x")
            try:
                with self.assertRaises(ValueError):
                    file_command("ffmpeg", other, root, 0)
            finally:
                other.unlink(missing_ok=True)

    def test_local_copy_covers_a_saved_minute(self):
        from datetime import datetime

        from mipc_local.review import local_at, local_clips

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            start = datetime(2026, 12, 6, 15, 12, 18).timestamp()
            path = root / "20261206-151218.mp4"
            path.write_bytes(b"x" * 2048)
            os.utime(path, (start + 30, start + 30))
            clips = local_clips(root)
            self.assertEqual(len(clips), 1)
            hit = local_at(clips, start + 10)
            self.assertIsNotNone(hit)
            self.assertEqual(hit[0].path, path)
            self.assertEqual(hit[1], 10.0)
            self.assertIsNone(local_at(clips, start + 40))
            (root / "20261206-160000.mp4").write_bytes(b"")
            (root / "notes.mp4").write_bytes(b"x" * 2048)
            self.assertEqual(len(local_clips(root)), 1)

    def test_a_late_file_time_does_not_fill_a_gap(self):
        from datetime import datetime

        from mipc_local.review import gap_intervals, local_clips, media_seconds

        payload = (
            b"\x00\x00\x00\x00"
            + b"\x00" * 8
            + (1000).to_bytes(4, "big")
            + (10_000).to_bytes(4, "big")
        )
        movie = (8 + len(payload)).to_bytes(4, "big") + b"mvhd" + payload
        header = (8 + len(movie)).to_bytes(4, "big") + b"moov" + movie
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "20261206-100000.mp4"
            path.write_bytes(header + b"x" * 1024)
            start = datetime(2026, 12, 6, 10, 0, 0).timestamp()
            os.utime(path, (start + 50_000, start + 50_000))
            self.assertEqual(media_seconds(path), 10.0)
            whole = Path.read_bytes

            def refuse(_self: Path) -> bytes:
                raise AssertionError("read the whole clip")

            Path.read_bytes = refuse  # type: ignore[method-assign]
            try:
                self.assertEqual(media_seconds(path), 10.0)
            finally:
                Path.read_bytes = whole  # type: ignore[method-assign]
            clips = local_clips(root)
            self.assertEqual(clips[0].end, start + 10)
            later = root / "20261206-110000.mp4"
            later.write_bytes(b"y" * 1024)
            second = datetime(2026, 12, 6, 11, 0, 0).timestamp()
            os.utime(later, (second + 60, second + 60))
            gaps = gap_intervals(local_clips(root))
            self.assertEqual(len(gaps), 1)
            self.assertGreater(gaps[0][1] - gaps[0][0], 60)

    def test_overlap_keeps_the_later_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            start = datetime(2026, 12, 6, 10, 0, 0).timestamp()
            first = root / "20261206-100000.mp4"
            second = root / "20261206-100100.mp4"
            first.write_bytes(b"x" * 2048)
            second.write_bytes(b"y" * 2048)
            os.utime(first, (start + 180, start + 180))
            os.utime(second, (start + 90, start + 90))
            clips = local_clips(root)
            self.assertEqual(clips[0].end, start + 60)
            self.assertEqual(clips[1].path, second)
            early = local_at(clips, start + 10)
            self.assertIsNotNone(early)
            assert early is not None
            self.assertEqual(early[0].path, first)
            self.assertEqual(early[1], 10.0)
            hit = local_at(clips, start + 60)
            self.assertIsNotNone(hit)
            assert hit is not None
            self.assertEqual(hit[0].path, second)
            self.assertEqual(hit[1], 0.0)
            later = local_at(clips, start + 70)
            self.assertIsNotNone(later)
            assert later is not None
            self.assertEqual(later[0].path, second)
            self.assertEqual(later[1], 10.0)

    def test_seek_prefers_the_later_clip(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                window = FootageWindow(
                    root, session=None, folder=Path(folder)
                )
                base = Path(folder)
                window._clips = (
                    Clip(base / "a.mp4", 0.0, 60.0),
                    Clip(base / "b.mp4", 60.0, 90.0),
                )
                chosen = window._seek_target(60.0)
                self.assertIsNotNone(chosen)
                assert chosen is not None
                self.assertEqual(chosen[0].path, base / "b.mp4")
                self.assertEqual(chosen[1], 0.0)
                window.close()
        finally:
            root.destroy()

    def test_bar_marks_a_saved_file_without_inventing_motion(self):
        import tkinter as tk
        from datetime import datetime

        from mipc_local.review import FootageWindow, gap_intervals

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                local = base / "20261206-120000.mp4"
                local.write_bytes(b"x")
                empty = FootageWindow(root, session=None, folder=base)
                root.update()
                self.assertFalse(empty.bar.find_withtag("file"))
                self.assertTrue(empty.status.get().startswith("No saved footage in "))
                self.assertEqual(empty.sound.get(), "Sound 70%")
                first = base / "20261206-100000.mp4"
                second = base / "20261206-110000.mp4"
                first.write_bytes(b"x" * 1024)
                second.write_bytes(b"y" * 1024)
                start = datetime(2026, 12, 6, 10, 0, 0).timestamp()
                later = datetime(2026, 12, 6, 11, 0, 0).timestamp()
                os.utime(first, (start + 600, start + 600))
                os.utime(second, (later + 600, later + 600))
                window = FootageWindow(root, session=None, folder=base)
                root.update()
                self.assertTrue(window.bar.find_withtag("file"))
                self.assertTrue(window.bar.find_withtag("gap"))
                self.assertFalse(window.bar.find_withtag("motion"))
                self.assertEqual(window._clips[0].path, first)
                self.assertEqual(len(gap_intervals(window._clips)), 1)
                self.assertEqual(
                    window.status.get(), "Grey has no recording."
                )
                self.assertEqual(window.transport.get(), "Start")
                self.assertTrue(window.bar.find_withtag("now"))
                self.assertTrue(window.when.get().startswith("Now "))
                self.assertEqual(window.sound.get(), "Sound 70%")

                class Pointer:
                    x = 20

                window._on_hover(Pointer())
                self.assertTrue(window.when.get().startswith("At "))
                self.assertTrue(window.bar.find_withtag("hover"))
                window._on_leave(Pointer())
                self.assertTrue(window.when.get().startswith("Now "))
        finally:
            root.destroy()

    def test_bar_says_when_the_camera_marked_no_motion(self):
        import tkinter as tk
        from datetime import datetime

        from mipc_local.review import FootageWindow

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                path = base / "20261206-120000.mp4"
                path.write_bytes(b"x" * 1024)
                start = datetime(2026, 12, 6, 12, 0, 0).timestamp()
                os.utime(path, (start + 600, start + 600))
                window = FootageWindow(root, session=None, folder=base)
                root.update()
                self.assertTrue(window.bar.find_withtag("file"))
                self.assertFalse(window.bar.find_withtag("gap"))
                self.assertFalse(window.bar.find_withtag("motion"))
                self.assertEqual(
                    window.status.get(), "Grey has no recording."
                )
                self.assertEqual(window.motion.get(), "Sampled still")
        finally:
            root.destroy()

    def test_start_wait_stays_on_the_status_line(self):
        import tkinter as tk

        from mipc_local.review import Clip, FootageWindow

        calls: list[str] = []

        def notice(title: str, text: str) -> object:
            calls.append(text)
            return object()

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                window = FootageWindow(
                    root,
                    session=None,
                    folder=Path(folder),
                    notice=notice,
                )
                clip = Clip(Path("."), 0.0, 1.0, 1, 2)
                window._wait_play(
                    window._play_gen, clip, "ffmpeg", 30.0
                )
                root.update()
                self.assertEqual(window.status.get(), "Starting...")
                self.assertEqual(calls, [])
                window.close()
                root.update()
        finally:
            root.destroy()

    def test_card_command_and_volume(self):
        from mipc_local.review import card_command, scale_pcm

        url = "rtmp://192.168.1.9/card"
        pipe = "\\\\.\\pipe\\mipc-replay-1-2"
        with self.assertRaises(ValueError):
            card_command("ffmpeg", "http://192.168.1.9/x", None)
        with self.assertRaises(ValueError):
            card_command("ffmpeg", url, r"C:\not-a-pipe")
        with self.assertRaises(LanOnlyError):
            card_command("ffmpeg", "rtmp://8.8.8.8/card", None)
        command = card_command("ffmpeg", url, pipe)
        self.assertIn("-y", command)
        self.assertIn("-flush_packets", command)
        self.assertEqual(command[command.index("-flush_packets") + 1], "1")
        self.assertIn("0:a:0?", command)
        self.assertIn("rawvideo", command)
        self.assertEqual(command[-1], pipe)
        self.assertNotIn("-an", command)
        self.assertNotIn("-ss", command)
        self.assertNotIn("-re", command)
        self.assertNotIn("cuvid", " ".join(command))
        quiet = card_command("ffmpeg", url, None)
        self.assertIn("-an", quiet)
        self.assertNotIn("0:a:0?", quiet)
        from mipc_local.review import stage_box

        self.assertEqual(stage_box(700, 400, 800, 600), (700, 400))
        self.assertEqual(stage_box(1, 1, 800, 600), (780, 420))
        self.assertEqual(scale_pcm(b"\x0a\x00", 100), b"\x0a\x00")
        self.assertEqual(scale_pcm(b"\x0a\x00", 0), b"\x00\x00")
        self.assertEqual(scale_pcm(b"\x0a\x00", 50), b"\x05\x00")

    def test_finalize_makes_a_closed_copy_seekable(self):
        from mipc_local.archive import (
            finalize_closed,
            finalize_command,
            is_fragmented,
            newest_segment,
        )

        def atom(kind: bytes, payload: bytes) -> bytes:
            return (8 + len(payload)).to_bytes(4, "big") + kind + payload

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "20261206-151218.mp4"
            path.write_bytes(
                atom(b"ftyp", b"isom")
                + atom(b"moov", b"")
                + atom(b"moof", b"")
                + b"x" * 1200
            )
            self.assertTrue(is_fragmented(path))
            plain = root / "plain.mp4"
            plain.write_bytes(
                atom(b"ftyp", b"isom")
                + atom(b"mdat", b"moof" + b"x" * 1200)
            )
            self.assertFalse(is_fragmented(plain))
            command = finalize_command("ffmpeg", path, root / "out.mp4")
            self.assertEqual(command[command.index("-c") + 1], "copy")
            self.assertIn("+faststart", command)
            joined = " ".join(command).lower()
            self.assertNotIn("rtmp", joined)
            self.assertNotIn("http", joined)

            def runner(cmd: list[str]) -> int:
                dest = Path(cmd[-1])
                dest.parent.mkdir(exist_ok=True)
                dest.write_bytes(
                    atom(b"ftyp", b"isom")
                    + atom(b"mdat", b"y" * 1200)
                )
                return 0

            self.assertEqual(finalize_closed(root, "ffmpeg", runner=runner), 1)
            self.assertFalse(is_fragmented(path))
            self.assertEqual(finalize_closed(root, "ffmpeg", runner=runner), 0)
            other = root / "20261206-160000.mp4"
            other.write_bytes(
                atom(b"ftyp", b"isom")
                + atom(b"moof", b"")
                + b"z" * 1200
            )
            os.utime(other, (2_000_000_000, 2_000_000_000))
            self.assertEqual(newest_segment(root), other)
            self.assertEqual(
                finalize_closed(root, "ffmpeg", skip=other, runner=runner),
                0,
            )
            self.assertTrue(is_fragmented(other))

    def test_player_command_seeks_a_local_file(self):
        from mipc_local.review import find_player, player_command

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "clip.mp4"
            path.write_bytes(b"x")
            command = player_command("mpv", "mpv", path, root, 4, 70)
            self.assertIn("--start=4.000", command)
            self.assertIn("--volume=70", command)
            self.assertIn(str(path.resolve()), command)
            text = " ".join(command).lower()
            self.assertNotIn("rtmp", text)
            self.assertNotIn("http", text)
            self.assertNotIn("cuvid", text)
            outside = root.parent / "mipc-local-outside.mp4"
            outside.write_bytes(b"x")
            try:
                with self.assertRaises(ValueError):
                    player_command("mpv", "mpv", outside, root, 0, 70)
            finally:
                outside.unlink(missing_ok=True)
        self.assertEqual(
            find_player(which=lambda _name: "mpv", extra=()),
            ("mpv", "mpv"),
        )
        self.assertIsNone(find_player(which=lambda _name: None, extra=()))

    def test_playlist_starts_at_the_newest_copy(self):
        from mipc_local.archive import saved_copies
        from mipc_local.review import playlist_command

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            older = root / "20261206-100000.mp4"
            newer = root / "20261206-110000.mp4"
            older.write_bytes(b"x" * 1024)
            newer.write_bytes(b"y" * 2048)
            (root / "note.txt").write_bytes(b"z" * 2048)
            (root / "clip.mp4").write_bytes(b"z" * 2048)
            (root / "20261206-120000.mp4").write_bytes(b"s")
            self.assertEqual(saved_copies(root), (older, newer))
            command = playlist_command("mpv", "mpv", root, 70)
            self.assertIn("--playlist-start=1", command)
            self.assertIn("--volume=70", command)
            listing = Path(command[-1].split("=", 1)[1])
            text = listing.read_text(encoding="utf-8")
            self.assertIn(str(older.resolve()), text)
            self.assertLess(
                text.index(str(older.resolve())),
                text.index(str(newer.resolve())),
            )
            self.assertNotIn("rtmp", text.lower())
            self.assertNotIn("note", text)
            played = playlist_command("ffplay", "ffplay", root, 80)
            self.assertEqual(played[-1], str(newer.resolve()))
            self.assertNotIn("--playlist", " ".join(played))
            with self.assertRaises(ValueError):
                playlist_command("mpv", "mpv", root, True)
            empty = root / "empty"
            empty.mkdir()
            with self.assertRaises(ValueError):
                playlist_command("mpv", "mpv", empty, 70)

    def test_play_shows_the_copy_in_this_window(self):
        import time
        import tkinter as tk
        from datetime import datetime

        import mipc_local.review as review_mod
        from mipc_local.review import Clip, FootageWindow

        started: list[list[str]] = []

        class Hold:
            def __init__(self, target, args, daemon) -> None:
                started.append(args[4])

            def start(self) -> None:
                return None

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                start = datetime(2026, 12, 6, 15, 12, 18).timestamp()
                path = base / "20261206-151218.mp4"
                handler = b"\x00" * 8 + b"soun"
                hdlr = (8 + len(handler)).to_bytes(4, "big")
                hdlr += b"hdlr" + handler
                moov = (8 + len(hdlr)).to_bytes(4, "big")
                moov += b"moov" + hdlr
                path.write_bytes(moov.ljust(2048, b"\x00"))
                os.utime(path, (start + 30, start + 30))
                window = FootageWindow(root, session=None, folder=base)
                window._ffmpeg_lookup = lambda: "ffmpeg"
                old_thread = review_mod.threading.Thread
                review_mod.threading.Thread = Hold
                try:
                    window._play(
                        Clip(Path("."), start, start + 10, 3, 4), 4
                    )
                    root.update()
                    self.assertEqual(len(started), 1)
                    self.assertIn("-ss", started[0])
                    self.assertIn("4.000", started[0])
                    self.assertIn(str(path.resolve()), started[0])
                    text = " ".join(started[0]).lower()
                    names = [Path(part).name.lower() for part in started[0]]
                    self.assertNotIn("rtmp", text)
                    self.assertNotIn("mpv", names)
                    self.assertNotIn("mpv.exe", names)
                    self.assertIn("rawvideo", started[0])
                    self.assertTrue(
                        any(
                            part.startswith("\\\\.\\pipe\\mipc-replay-")
                            for part in started[0]
                        )
                    )
                    self.assertEqual(
                        window.status.get(),
                        "Opening the copy on this PC...",
                    )
                    self.assertTrue(window._alive)
                    held = window._cursor
                    window._clock()
                    self.assertEqual(window._cursor, held)
                    window._frame_at = time.monotonic()
                    window._play_started = window._frame_at - 1.0
                    window._clock()
                    self.assertGreater(window._cursor, held + 0.5)
                    window._frame_at = time.monotonic() - 5.0
                    frozen = window._cursor
                    window._clock()
                    self.assertEqual(window._cursor, frozen)

                    def boom(*_args, **_kwargs):
                        raise ValueError("bad file")

                    old_command = review_mod.file_command
                    review_mod.file_command = boom
                    try:
                        window._play(
                            Clip(Path("."), start, start + 10, 3, 4),
                            0,
                        )
                    finally:
                        review_mod.file_command = old_command
                    self.assertEqual(
                        window.status.get(), "Playback stopped"
                    )
                    self.assertFalse(window._alive)
                    self.assertEqual(window.transport.get(), "Start")
                    titled = [
                        child
                        for child in root.winfo_children()
                        if child.winfo_class() == "Toplevel"
                    ]
                    self.assertEqual(len(titled), 1)
                    window._ffmpeg_lookup = lambda: None
                    window._play(
                        Clip(Path("."), start, start + 10, 3, 4), 0
                    )
                    self.assertEqual(
                        window.status.get(),
                        "ffmpeg not found: install it or add it to PATH",
                    )
                    window._ffmpeg_lookup = lambda: "ffmpeg"
                    window._play(
                        Clip(Path("."), start + 80, start + 90, 1, 2),
                        0,
                    )
                    self.assertIn(
                        "No copy of that time", window.status.get()
                    )
                    self.assertEqual(len(started), 1)
                finally:
                    review_mod.threading.Thread = old_thread
                window.close()
                root.update()
        finally:
            root.destroy()

    def test_a_skip_keeps_the_new_sound_and_picture(self) -> None:
        class Fake:
            def __init__(self) -> None:
                self.stopped = False

            def stop(self) -> None:
                self.stopped = True

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                window = FootageWindow(
                    root, session=None, folder=Path(folder)
                )
                old = Fake()
                new = Fake()
                window._audio = new
                window._release_own(old, None)
                self.assertTrue(old.stopped)
                self.assertFalse(new.stopped)
                self.assertIs(window._audio, new)
                payload = bytes([255]) * (16 * 16 * 3)
                window._play_gen = 2
                window._cursor = 10.0
                window._frame_at = 0.0
                window._latest = (2, payload, 16, 16)
                window._paint_due = True
                window._paint(1)
                self.assertFalse(window._paint_due)
                self.assertIsNone(window._latest)
                self.assertEqual(window._shown, (payload, 16, 16))
                self.assertGreater(window._frame_at, 0.0)
                stale = bytes([1]) * (16 * 16 * 3)
                stamped = window._frame_at
                window._latest = (1, stale, 16, 16)
                window._paint_due = True
                window._paint(1)
                self.assertFalse(window._paint_due)
                self.assertEqual(window._shown[0], payload)
                self.assertEqual(window._frame_at, stamped)
                window.close()
                root.update()
        finally:
            root.destroy()

    def test_resume_holds_the_mark_until_a_picture(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                window = FootageWindow(
                    root, session=None, folder=Path(folder)
                )
                window._alive = True
                window._run.set()
                window._cursor = 10.0
                window._play_base = 10.0
                window._play_started = time.monotonic()
                window._frame_at = 0.0
                window._pause()
                window._resume()
                self.assertEqual(window._frame_at, 0.0)
                held = window._cursor
                window._clock()
                self.assertEqual(window._cursor, held)
                window._frame_at = time.monotonic() - 5.0
                window._cursor = 20.0
                window._play_base = 20.0
                window._play_started = window._frame_at
                window._run.set()
                window._pause()
                window._resume()
                held = window._cursor
                window._clock()
                self.assertEqual(window._cursor, held)
                window.close()
                root.update()
        finally:
            root.destroy()

    def test_a_stall_does_not_keep_the_lead(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                window = FootageWindow(
                    root, session=None, folder=Path(folder)
                )
                window._frame_at = 1000.0
                window._play_base = 0.0
                window._play_started = 1000.0
                window._cursor = 0.0
                window._advance(1000.74)
                window._advance(1000.80)
                self.assertAlmostEqual(window._cursor, 0.0)
                window._frame_at = 1005.80
                window._advance(1005.80 + 0.74)
                window._advance(1005.80 + 0.80)
                self.assertAlmostEqual(window._cursor, 5.0)
                window.close()
                root.update()
        finally:
            root.destroy()

    def test_a_gap_click_does_not_steal_the_clock(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                window = FootageWindow(
                    root, session=None, folder=Path(folder)
                )
                window._clips = (
                    Clip(Path(folder), 0.0, 10.0, 1, 1),
                    Clip(Path(folder), 20.0, 30.0, 1, 1),
                )
                window._origin = 0.0
                window._span = 30.0
                window._alive = True
                window._cursor = 5.0
                window._play_base = 5.0
                window._frame_at = 0.0
                window._play_gen = 1
                click = tk.Event()
                click.x = 320
                window._on_bar(click)
                self.assertEqual(window._cursor, 5.0)
                self.assertEqual(
                    window.status.get(), "No recording in that gap. Still playing."
                )
                payload = bytes([8]) * (16 * 16 * 3)
                window._latest = (1, payload, 16, 16)
                window._paint_due = True
                window._paint(1)
                self.assertEqual(window._play_base, 5.0)
                self.assertGreater(window._frame_at, 0.0)
                window._alive = False
                window._on_bar(click)
                self.assertAlmostEqual(window._cursor, 15.0)
                window.close()
                root.update()
        finally:
            root.destroy()

    def test_stopping_old_sound_does_not_set_run(self) -> None:
        flag = threading.Event()
        pipe = rf"\\.\pipe\mipc-test-{os.getpid()}-hold"
        audio = CardAudio(pipe, lambda: 0, flag)
        audio.start()
        audio.stop()
        self.assertFalse(flag.is_set())

    def test_a_second_stop_cancels_nothing_on_a_closed_pipe(self) -> None:
        from mipc_local import review

        flag = threading.Event()
        pipe = rf"\\.\pipe\mipc-test-{os.getpid()}-twice"
        audio = CardAudio(pipe, lambda: 0, flag)
        audio.start()
        audio.stop()
        # The loop closed the pipe and forgot it: a second stop, as
        # _release_own makes after _stop_audio, cancels nothing (#188).
        self.assertIsNone(audio._handle)
        kernel = mock.Mock()
        with mock.patch.object(review, "_kernel", return_value=kernel):
            audio.stop()
        kernel.CancelIoEx.assert_not_called()

    def test_old_failure_leaves_the_newer_play(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                window = FootageWindow(
                    root, session=None, folder=Path(folder)
                )
                window._play_gen = 2
                window._alive = True
                window._run.set()
                window.transport.set("Pause")
                window._play_failed("Playback stopped", 1)
                self.assertTrue(window._alive)
                self.assertTrue(window._run.is_set())
                self.assertEqual(window.transport.get(), "Pause")
                window._play_failed("Playback stopped", 2)
                self.assertFalse(window._alive)
                self.assertFalse(window._run.is_set())
                self.assertEqual(window.transport.get(), "Start")
                self.assertEqual(
                    window.status.get(), "Playback stopped"
                )
                window.close()
        finally:
            root.destroy()

    def test_local_play_does_not_hold_the_stream(self) -> None:
        def refuse(
            _command: list[str],
            _stdin: BinaryIO | int | None = None,
        ) -> subprocess.Popen[bytes]:
            raise OSError("closed")

        root = tk.Tk()
        root.withdraw()
        previous = review.open_player
        install(review, "open_player", refuse)
        try:
            with tempfile.TemporaryDirectory() as folder:
                window = FootageWindow(
                    root, session=None, folder=Path(folder)
                )
                window._play_gen = 1
                window._play_loop(
                    1, None, "ffmpeg", "", ["ffmpeg"]
                )
                self.assertFalse(window._opened)
                root.update()
                self.assertFalse(window._opened)
                window.close()
        finally:
            install(review, "open_player", previous)
            root.destroy()

    def test_local_player_close_does_not_hold(self) -> None:
        held: list[str] = []
        stopped: list[object] = []

        def hold() -> None:
            held.append("hold")

        def ignore(player: object) -> None:
            stopped.append(player)

        root = tk.Tk()
        root.withdraw()
        previous = review.stop_player
        install(review, "stop_player", ignore)
        try:
            with tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                local = FootageWindow(
                    root, session=None, folder=base, hold=hold
                )
                marker = object()
                install(local, "_player", marker)
                local._opened = False
                local.close()
                self.assertEqual(stopped, [marker])
                self.assertEqual(held, [])
                card = FootageWindow(
                    root, session=None, folder=base, hold=hold
                )
                install(card, "_player", marker)
                card._opened = True
                card.close()
                self.assertEqual(held, ["hold"])
        finally:
            install(review, "stop_player", previous)
            root.destroy()

    def test_draw_error_does_not_say_stopped(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                window = FootageWindow(
                    root, session=None, folder=Path(folder)
                )
                window._alive = True
                window._run.set()
                window.status.set("Playing")
                window._draw_frame(b"not-a-frame", 2, 2)
                self.assertEqual(window.status.get(), "Playing")
                self.assertTrue(window._alive)
                self.assertTrue(window._run.is_set())
                window.close()
        finally:
            root.destroy()

    def test_main_close_stops_the_footage_window(self) -> None:
        root = tk.Tk()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root, config_file=Path(folder) / "config.json"
                )
                calls: list[str] = []

                class Window:
                    def winfo_exists(self) -> bool:
                        return True

                class Footage:
                    def __init__(self) -> None:
                        self.window = Window()

                    def close(self) -> None:
                        calls.append("close")

                install(view, "_footage", Footage())
                view._close()
                self.assertEqual(calls, ["close"])
        finally:
            with contextlib.suppress(tk.TclError):
                root.destroy()

    def test_phone_page_night_and_password_match_the_window(self) -> None:
        page = app_page(
            {"night": "Auto", "night_help": "Night vision"}, "tok"
        )
        self.assertIn(b'value="Auto"', page)
        self.assertIn(b'value="Off"', page)
        self.assertIn(b'value="On"', page)
        self.assertNotIn(b'value="auto"', page)
        page_login = login_page("Sign in", "tok")
        self.assertNotIn(b"video player", page_login)
        self.assertIn(b'name="login" value="tok"', page_login)

        class Fake:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str]] = []

            def set_password(self, old: str, new: str) -> None:
                self.calls.append((old, new))

        root = tk.Tk()
        try:
            with tempfile.TemporaryDirectory() as folder:
                view = Viewer(
                    root, config_file=Path(folder) / "config.json"
                )
            view.night.set("auto")
            view._web_action("night", {"value": "On"})
            self.assertEqual(view.night.get(), "night")
            view._web_action("night", {"value": "auto"})
            self.assertEqual(view.night.get(), "night")
            view._web_action("night", {"value": "Off"})
            self.assertEqual(view.night.get(), "day")
            fake = Fake()
            view.session = fake
            view._signed_password = "secret"
            view.password.set("")
            view._web_action(
                "password",
                {"new": "next-one", "confirm": "other", "current": "secret"},
            )
            self.assertEqual(fake.calls, [])
            self.assertEqual(
                view.status.get(), "New password does not match"
            )
            view._web_action(
                "password",
                {
                    "new": "next-one",
                    "confirm": "next-one",
                    "current": "secret",
                },
            )
            self.assertEqual(fake.calls, [("secret", "next-one")])
            self.assertEqual(view._signed_password, "next-one")
        finally:
            root.destroy()

    def test_browser_hides_the_password(self):
        import http.client

        from mipc_local.web import client_ok, start_browser

        self.assertFalse(client_ok("8.8.8.8"))
        self.assertTrue(client_ok("127.0.0.1"))

        class Fake:
            def __init__(self) -> None:
                self.secret = "secret-token"
                self.calls = 0

            def web_view(self) -> dict[str, str]:
                return {
                    "status": "Connected",
                    "watch": "1",
                    "picture": "Main 1280x720",
                    "night": "Auto",
                    "flip": "0",
                    "flicker": "50 Hz",
                    "mic": "60",
                    "speaker": "0",
                    "record": "0",
                    "brightness": "50",
                    "contrast": "60",
                    "color": "55",
                    "sharpness": "40",
                    "day": "90",
                    "night_level": "90",
                    "track": "1",
                    "face": "1",
                    "alarm": "0",
                    "copy": "1",
                    "segment": "30 min",
                    "folder": "D:/mipc-footage",
                    "disk": "No SD card",
                }

            def web_login(
                self, host: str, username: str, password: str
            ) -> bool:
                self.calls += 1
                return password == self.secret

            def web_control(self, action: str, form: dict[str, str]) -> str:
                return "Connected"

            def web_jpeg(self) -> bytes:
                return b""

        fake = Fake()
        server, _urls = start_browser(fake, "127.0.0.1", 0)
        try:
            port = int(server.server_address[1])
            conn = http.client.HTTPConnection(
                "127.0.0.1", port, timeout=5
            )
            form_type = "application/x-www-form-urlencoded"
            conn.request(
                "POST",
                "/login",
                "host=192.168.1.9&username=cam&password=nope",
                {"Content-Type": form_type},
            )
            blocked = conn.getresponse()
            blocked.read()
            self.assertEqual(blocked.status, 403)
            self.assertEqual(fake.calls, 0)
            conn.request("GET", "/")
            form_page = conn.getresponse()
            form_body = form_page.read()
            self.assertEqual(form_page.status, 200)
            login_cookie = form_page.getheader("Set-Cookie") or ""
            token = login_value(form_body)
            self.assertIn("mipc_login=", login_cookie)
            denied_body_text = (
                "host=192.168.1.9&username=cam&password=nope&login="
                + token
            )
            conn.request(
                "POST",
                "/login",
                denied_body_text,
                {
                    "Content-Type": form_type,
                    "Cookie": login_cookie.split(";", 1)[0],
                },
            )
            denied = conn.getresponse()
            denied_body = denied.read()
            self.assertEqual(denied.status, 401)
            self.assertNotIn(fake.secret.encode(), denied_body)
            self.assertNotIn(b"nope", denied_body)
            self.assertEqual(fake.calls, 1)
            login_cookie = denied.getheader("Set-Cookie") or ""
            token = login_value(denied_body)
            conn.request(
                "POST",
                "/login",
                "host=192.168.1.9&username=cam&password="
                + fake.secret
                + "&login="
                + token,
                {
                    "Content-Type": form_type,
                    "Cookie": login_cookie.split(";", 1)[0],
                },
            )
            allowed = conn.getresponse()
            page = allowed.read()
            cookie = allowed.getheader("Set-Cookie") or ""
            self.assertEqual(allowed.status, 200)
            self.assertNotIn(fake.secret.encode(), page)
            self.assertIn("HttpOnly", cookie)
            self.assertNotIn(fake.secret, cookie)
            conn.request("GET", "/live")
            live = conn.getresponse()
            live.read()
            self.assertEqual(live.status, 401)
            conn.request(
                "GET",
                "/state",
                headers={"Cookie": cookie.split(";", 1)[0]},
            )
            state = conn.getresponse()
            payload = state.read()
            self.assertEqual(state.status, 200)
            self.assertIn(b"Connected", payload)
            self.assertNotIn(fake.secret.encode(), payload)
            conn.request(
                "POST",
                "/control",
                "action=watch&value=0",
                {"Content-Type": "application/x-www-form-urlencoded"},
            )
            blocked = conn.getresponse()
            blocked.read()
            self.assertEqual(blocked.status, 403)
        finally:
            server.shutdown()
            server.server_close()


class WebSignInTests(unittest.TestCase):
    def test_host_header_must_be_an_address(self) -> None:
        from mipc_local.web import host_ok

        self.assertTrue(host_ok("127.0.0.1:8780"))
        self.assertTrue(host_ok("localhost:8780"))
        self.assertTrue(host_ok("192.168.1.5:8780"))
        self.assertTrue(host_ok("192.168.1.5"))
        self.assertFalse(host_ok("evil.example:8780"))
        self.assertFalse(host_ok("8.8.8.8:8780"))
        self.assertFalse(host_ok("[::1]:8780"))
        self.assertFalse(host_ok(""))
        self.assertFalse(host_ok(None))

    def test_gate_close_all_ends_every_session(self) -> None:
        from mipc_local.web import Gate

        gate = Gate()
        token, csrf = gate.open(100.0)
        other, _ = gate.open(100.0)
        self.assertTrue(gate.allow(token, csrf, 101.0))
        gate.close(other)
        self.assertIsNone(gate.csrf_for(other, 101.0))
        gate.close_all()
        self.assertFalse(gate.allow(token, csrf, 101.0))

    def test_parallel_password_tries_stop_at_five(self) -> None:
        from mipc_local.web import Gate

        gate = Gate()
        # Five begun before any ends: the sixth waits, as a burst would.
        self.assertEqual([gate.begin(100.0) for _ in range(6)], [True] * 5 + [False])
        for _ in range(5):
            gate.finish(100.5, False)
        self.assertFalse(gate.begin(105.0))
        self.assertTrue(gate.begin(110.6))
        gate.finish(110.7, True)
        # A right password clears the count.
        self.assertEqual([gate.begin(111.0) for _ in range(5)], [True] * 5)

    def test_parallel_logins_through_the_page_stop_at_five(self) -> None:
        import threading

        from mipc_local import web

        gate = web.Gate()
        started = threading.Barrier(20, timeout=5)
        tried: list[int] = []

        def slow_login(*_args) -> bool:
            tried.append(1)
            # As the real one, which waits for the window's thread.
            time.sleep(0.05)
            return False

        handler = web.BrowserHandler.__new__(web.BrowserHandler)
        handler.gate = gate
        handler.viewer = object()
        handler._login_cookie = lambda: ("t", "c")
        handler._login_matches = lambda form: True
        handler._send = lambda *args: None

        def one() -> None:
            started.wait()
            handler._login({"password": "guess"}, 100.0)

        with mock.patch.object(web, "_login", side_effect=slow_login):
            threads = [threading.Thread(target=one) for _ in range(20)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertLessEqual(len(tried), 5)

    def test_every_try_gives_its_place_back(self) -> None:
        from mipc_local.web import Gate

        gate = Gate()
        # Right passwords, one after another, never lock the page.
        for _ in range(8):
            self.assertTrue(gate.begin(100.0))
            gate.finish(100.0, True)
        # Four wrong, one right, four wrong: the right one cleared the
        # count, so a fifth try is still allowed.
        for ok in [False] * 4 + [True] + [False] * 4:
            self.assertTrue(gate.begin(101.0))
            gate.finish(101.0, ok)
        self.assertTrue(gate.begin(101.0))

    def test_a_bad_login_token_takes_no_try_and_is_refused_first(self) -> None:
        from mipc_local import web

        gate = web.Gate()
        for _ in range(5):
            gate.begin(100.0)
            gate.finish(100.0, False)
        sent: list[int] = []
        handler = web.BrowserHandler.__new__(web.BrowserHandler)
        handler.gate = gate
        handler.viewer = object()
        handler._login_cookie = lambda: ("t", "c")
        handler._send = lambda code, *args: sent.append(code)
        handler._login_matches = lambda form: False
        handler._login({"password": "guess"}, 100.0)
        self.assertEqual(sent, [403])
        # Locked: a matching token gets the wait.
        handler._login_matches = lambda form: True
        handler._login({"password": "guess"}, 101.0)
        self.assertEqual(sent, [403, 429])
        # And a right sign-in through the page gives its place back.
        gate = web.Gate()
        handler.gate = gate
        with mock.patch.object(web, "_login", return_value=True),                 mock.patch.object(gate, "open", return_value=("s", "x")),                 mock.patch.object(gate, "csrf_for", return_value="x"),                 mock.patch.object(web, "app_page", return_value=b""),                 mock.patch.object(web, "_view", return_value=None):
            for _ in range(6):
                handler._login({"password": "right"}, 200.0)
        self.assertEqual(sent[-6:], [200] * 6)
        # Five wrong ones through the page, one after another: the sixth
        # waits.
        with mock.patch.object(web, "_login", return_value=False),                 mock.patch.object(web, "login_page", return_value=b""):
            for _ in range(6):
                handler._login({"password": "guess"}, 300.0)
        self.assertEqual(sent[-6:], [401] * 5 + [429])

    def test_browser_lan_is_off_until_chosen(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            save_config(path, "192.168.1.20", "admin")
            self.assertNotIn("browser_lan", load_config(path))
            save_config(path, "192.168.1.20", "admin", lan=True)
            self.assertTrue(load_config(path)["browser_lan"])
            save_config(path, "192.168.1.20", "admin")
            self.assertTrue(load_config(path)["browser_lan"])
            save_config(path, "192.168.1.20", "admin", lan=False)
            self.assertNotIn("browser_lan", load_config(path))

    def test_page_refuses_names_and_signs_out(self) -> None:
        import http.client

        from mipc_local.web import start_browser

        class Fake:
            def web_view(self) -> dict[str, str]:
                return {"status": "Connected"}

            def web_login(
                self, host: str, username: str, password: str
            ) -> bool:
                return password == "secret"

            close: Callable[[], None] = staticmethod(lambda: None)

            def web_control(self, action: str, form: dict[str, str]) -> str:
                if action == "password":
                    type(self).close()
                return "Connected"

            def web_jpeg(self) -> bytes:
                return b""

        server, urls = start_browser(Fake(), port=0)
        try:
            self.assertEqual(server.server_address[0], "127.0.0.1")
            port = int(server.server_address[1])
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/", headers={"Host": f"evil.example:{port}"})
            named = conn.getresponse()
            named.read()
            self.assertEqual(named.status, 403)
            conn.request("GET", "/")
            first = conn.getresponse()
            body = first.read()
            login_cookie = (first.getheader("Set-Cookie") or "").split(";")[0]
            form_type = "application/x-www-form-urlencoded"
            conn.request(
                "POST",
                "/login",
                "host=&username=&password=secret&login=" + login_value(body),
                {"Content-Type": form_type, "Cookie": login_cookie},
            )
            signed = conn.getresponse()
            page = signed.read()
            self.assertEqual(signed.status, 200)
            self.assertIn(b'action="/logout"', page)
            self.assertIn(b'name="current"', page)
            cookie = (signed.getheader("Set-Cookie") or "").split(";")[0]
            marker = b'name="csrf" value="'
            start = page.index(marker) + len(marker)
            csrf = page[start:page.index(b'"', start)].decode()
            conn.request("GET", "/state", headers={"Cookie": cookie})
            state = conn.getresponse()
            state.read()
            self.assertEqual(state.status, 200)
            conn.request(
                "POST",
                "/logout",
                "csrf=" + csrf,
                {"Content-Type": form_type, "Cookie": cookie},
            )
            out = conn.getresponse()
            out.read()
            self.assertEqual(out.status, 200)
            conn.request("GET", "/state", headers={"Cookie": cookie})
            after = conn.getresponse()
            after.read()
            self.assertEqual(after.status, 401)
            # A control that ends every session (a new password) gets the
            # sign-in page, not a page of buttons with no CSRF token.
            conn.request("GET", "/")
            again = conn.getresponse()
            body = again.read()
            login_cookie = (again.getheader("Set-Cookie") or "").split(";")[0]
            conn.request(
                "POST",
                "/login",
                "host=&username=&password=secret&login=" + login_value(body),
                {"Content-Type": form_type, "Cookie": login_cookie},
            )
            signed = conn.getresponse()
            page = signed.read()
            cookie = (signed.getheader("Set-Cookie") or "").split(";")[0]
            start = page.index(marker) + len(marker)
            csrf = page[start:page.index(b'"', start)].decode()
            Fake.close = server.RequestHandlerClass.gate.close_all
            conn.request(
                "POST",
                "/control",
                "action=password&csrf=" + csrf,
                {"Content-Type": form_type, "Cookie": cookie},
            )
            ended = conn.getresponse()
            ended_page = ended.read()
            self.assertEqual(ended.status, 200)
            self.assertIn(b'action="/login"', ended_page)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
