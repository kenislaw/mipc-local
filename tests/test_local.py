"""Checks that do not need a camera."""

import io
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from mipc_local.config import load_config, save_config
from mipc_local.guard import LanOnlyError, assert_lan_host
from mipc_local.session import REQUEST_TIMEOUT, Session, SnapshotError


def tiny_jpeg():
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), "red").save(buf, "JPEG")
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

    def get_rtmp_stream(self):
        return "rtmp://8.8.8.8/live"

    def control_ptz(self, tilt_x, tilt_y, speed_x=48, speed_y=16):
        self.moved = (tilt_x, tilt_y)


class SessionTests(unittest.TestCase):
    def test_connect_sets_timeout_and_hides_password(self):
        session = Session("192.168.1.9", "admin", "secret", client_factory=TimeoutClient)
        self.assertEqual(session.connect(), "abc")
        self.assertEqual(session._client.seen["timeout"], REQUEST_TIMEOUT)
        self.assertFalse(session._client.seen["allow_redirects"])
        self.assertFalse(session._client.trust_env)
        self.assertNotIn("secret", repr(session))

    def test_snapshot_and_public_stream(self):
        session = Session("10.1.1.1", "admin", "secret", client_factory=ImageClient)
        session.connect()
        data = session.snapshot()
        self.assertTrue(data.startswith(b"\xff\xd8"))
        with self.assertRaises(LanOnlyError):
            session.stream_url()
        session._client.get_rtmp_stream = lambda: "rtmp://192.168.1.9/live"
        self.assertEqual(session.stream_url(), "rtmp://192.168.1.9/live")
        session.nudge(1, -1)
        self.assertEqual(session._client.moved, (1, -1))

    def test_refuses_empty_login_and_early_snapshot(self):
        with self.assertRaises(LanOnlyError):
            Session("192.168.0.2", "", "x")
        session = Session("192.168.0.2", "admin", "secret", client_factory=ImageClient)
        with self.assertRaises(SnapshotError):
            session.snapshot()


class ConfigTests(unittest.TestCase):
    def test_round_trip_has_no_password(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            save_config(path, "192.168.1.20", "admin")
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(set(raw), {"host", "username"})
            self.assertEqual(load_config(path), {"host": "192.168.1.20", "username": "admin"})
            path.write_text('{"host":"10.0.0.1","password":"no"}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(path)


class WindowTests(unittest.TestCase):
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
                view.host.set("192.168.1.20")
                view.username.set("admin")
                view.password.set("secret")
                view.connect()
                self.assertEqual(view.status.get(), "Connected")
                saved = json.loads((Path(folder) / "config.json").read_text(encoding="utf-8"))
                self.assertNotIn("password", saved)
                view.snapshot()
                self.assertTrue(view._jpeg.startswith(b"\xff\xd8"))
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
