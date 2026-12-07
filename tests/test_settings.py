import tkinter as tk
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from mipc_local.device import (
    Overlay,
    clock_offset,
    clock_set,
    name_set,
    offset_text,
    overlay_set,
    parse_clock,
    parse_device,
    parse_overlay,
)
from mipc_local.hardware import HardwareError
from mipc_local.session import Session

OSD = {
    "text": "Hall",
    "text_enable": 1,
    "logo_disable": 1,
    "date": {
        "format": "YYYY-MM-DD",
        "enable_12h": 0,
        "date_enable": 1,
        "time_enable": 1,
    },
    "week": 0,
}
DEVICE = {
    "mfc": "MIPC",
    "model": "C3",
    "img_ver": "v5.2",
    "sensor": "ov9732",
    "os": "gm8136",
    "wifi": "8188",
    "sn": "serial-value-123",
    "dev_id": "hardware-id-456",
    "nick": "Hall",
}
CLOCK = {
    "utc_date": {
        "date": {"year": 2026, "mon": 12, "day": 7},
        "time": {"hour": 17, "min": 30, "sec": 5},
    }
}
OK = {"ret": {"code": "", "reason": "", "sub": ""}}


class Client:
    def __init__(self, refuse: tuple[str, ...] = ()) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.refuse = refuse

    def nid(self) -> str:
        return "n1"

    def get_device_sn(self) -> str:
        return "s1"

    def run_rpc(self, name: str, data: dict) -> dict:
        self.calls.append((name, dict(data)))
        if name in self.refuse:
            return {"data": {"ret": {"reason": "err.not.support"}}}
        bodies = {
            "ccm_dev_info_get": DEVICE,
            "ccm_date_get": CLOCK,
            "ccm_osd_get": {"osd": OSD},
        }
        return {"data": {**OK, **bodies.get(name, {})}}


def session_with(client: Client) -> Session:
    session = Session("192.168.1.9", "admin", "secret")
    session._client = client
    return session


class DeviceTests(unittest.TestCase):
    def test_clock_set_sends_utc_and_keeps_the_zone(self) -> None:
        local = timezone(timedelta(hours=-5))
        sent = clock_set("n1", "s1", datetime(2026, 12, 7, 23, 30, 9, tzinfo=local))
        self.assertEqual(sent["dtype"], "Manual")
        self.assertEqual(sent["dsess_nid"], "n1")
        self.assertEqual(sent["dutc_date_date_day"], 8)
        self.assertEqual(sent["dutc_date_time_hour"], 4)
        self.assertEqual(sent["dutc_date_time_sec"], 9)
        self.assertNotIn("dtimezone", sent)
        self.assertNotIn("ddaylight_savings", sent)
        with self.assertRaises(HardwareError):
            clock_set("n1", "s1", datetime(2026, 12, 7))

    def test_parse_clock(self) -> None:
        self.assertEqual(
            parse_clock(CLOCK),
            datetime(2026, 12, 7, 17, 30, 5, tzinfo=timezone.utc),
        )
        for bad in ({}, {"utc_date": {"date": {}, "time": {}}}, None):
            with self.assertRaises(HardwareError):
                parse_clock(bad)

    def test_offset_text(self) -> None:
        pc = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(clock_offset(pc + timedelta(seconds=90), pc), 90)
        self.assertEqual(offset_text(1), "Camera clock matches this PC")
        self.assertEqual(offset_text(90), "Camera clock is 90 s ahead of this PC")
        self.assertEqual(offset_text(-600), "Camera clock is 10 min behind this PC")
        self.assertEqual(offset_text(9000), "Camera clock is 2.5 h ahead of this PC")

    def test_device_facts_leave_out_the_serial(self) -> None:
        facts = parse_device(DEVICE)
        shown = repr(facts.facts)
        self.assertIn("gm8136", shown)
        self.assertNotIn("serial-value-123", shown)
        self.assertNotIn("hardware-id-456", shown)
        self.assertEqual(facts.nick, "Hall")
        with self.assertRaises(HardwareError):
            parse_device({"sn": "x"})

    def test_overlay_round_trip_keeps_unshown_fields(self) -> None:
        overlay = parse_overlay({"osd": OSD})
        self.assertTrue(overlay.date and overlay.time and overlay.text_on)
        self.assertFalse(overlay.hour12 or overlay.weekday)
        changed = Overlay(
            date=False,
            time=True,
            hour12=True,
            weekday=True,
            text_on=False,
            text=" Kitchen ",
            raw=overlay.raw,
        )
        sent = overlay_set("n1", "s1", changed)
        self.assertEqual(sent["dosd_date_format"], "YYYY-MM-DD")
        self.assertEqual(sent["dosd_logo_disable"], 1)
        self.assertEqual(sent["dosd_date_date_enable"], 0)
        self.assertEqual(sent["dosd_date_enable_12h"], 1)
        self.assertEqual(sent["dosd_week"], 1)
        self.assertEqual(sent["dosd_text"], "Kitchen")
        self.assertEqual(sent["dosd_text_enable"], 0)
        self.assertEqual(OSD["date"]["date_enable"], 1)
        for text in ("x" * 33, "a\nb"):
            with self.assertRaises(HardwareError):
                overlay_set("n1", "s1", Overlay(**{**changed.__dict__, "text": text}))
        with self.assertRaises(HardwareError):
            parse_overlay({"osd": None})

    def test_name_set(self) -> None:
        self.assertEqual(name_set("n1", "s1", " Hall ")["dnick"], "Hall")
        for bad in ("", "  ", "x" * 33, "a\tb"):
            with self.assertRaises(HardwareError):
                name_set("n1", "s1", bad)

    def test_session_calls(self) -> None:
        client = Client()
        session = session_with(client)
        self.assertEqual(session.read_device().nick, "Hall")
        self.assertEqual(session.read_clock().hour, 17)
        overlay = session.read_overlay()
        session.set_overlay(overlay)
        session.set_name("Hall")
        session.set_clock(datetime(2026, 1, 1, tzinfo=timezone.utc))
        session.restart()
        names = [name for name, _data in client.calls]
        self.assertEqual(
            names,
            [
                "ccm_dev_info_get",
                "ccm_date_get",
                "ccm_osd_get",
                "ccm_osd_set",
                "ccm_nick_set",
                "ccm_date_set",
                "ccm_reboot",
            ],
        )
        self.assertEqual(client.calls[-1][1]["dsess_sn"], "s1")
        refused = session_with(Client(refuse=("ccm_osd_get",)))
        with self.assertRaisesRegex(HardwareError, "err.not.support"):
            refused.read_overlay()


class Host:
    def __init__(self, session: object) -> None:
        self.session = session

    def _camera_call(self, fn):
        return fn()


class SettingsWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()

    def tearDown(self) -> None:
        self.root.destroy()

    def window(self, client: Client):
        from mipc_local.settings import SettingsWindow

        now = datetime(2026, 12, 7, 17, 0, 5, tzinfo=timezone.utc)
        win = SettingsWindow(self.root, Host(session_with(client)), now=lambda: now)
        win.refresh()
        return win

    def test_a_refused_part_leaves_the_others(self) -> None:
        win = self.window(Client(refuse=("ccm_osd_get",)))
        self.assertIn("Firmware: v5.2", win.facts.get())
        self.assertNotIn("serial-value-123", win.facts.get())
        self.assertIn("30 min ahead of this PC", win.clock.get())
        self.assertEqual(win.name.get(), "Hall")
        self.assertIn("err.not.support", win.overlay_note.get())
        win.save_overlay()
        self.assertEqual(win.status.get(), "Read the picture text first")

    def test_save_overlay_and_clock(self) -> None:
        client = Client()
        win = self.window(client)
        win.weekday.set(True)
        win.text.set("Door")
        win.save_overlay()
        self.assertEqual(win.status.get(), "Picture text saved")
        sent = dict(client.calls)["ccm_osd_set"]
        self.assertEqual(sent["dosd_week"], 1)
        self.assertEqual(sent["dosd_text"], "Door")
        win.set_clock()
        self.assertEqual(win.status.get(), "Clock set")
        self.assertEqual(dict(client.calls)["ccm_date_set"]["dutc_date_time_hour"], 17)

    def test_restart_asks_first(self) -> None:
        client = Client()
        win = self.window(client)
        with mock.patch("mipc_local.settings.messagebox.askokcancel", return_value=False):
            win.restart()
        self.assertNotIn("ccm_reboot", [name for name, _d in client.calls])
        with mock.patch("mipc_local.settings.messagebox.askokcancel", return_value=True):
            win.restart()
        self.assertIn("ccm_reboot", [name for name, _d in client.calls])
        self.assertIn("Restart sent", win.status.get())

    def test_a_refused_restart_is_not_reported_as_sent(self) -> None:
        win = self.window(Client(refuse=("ccm_reboot",)))
        with mock.patch("mipc_local.settings.messagebox.askokcancel", return_value=True):
            win.restart()
        self.assertEqual(win.status.get(), "err.not.support")

    def test_closing_during_a_read(self) -> None:
        from mipc_local.settings import SettingsWindow

        host = Host(session_with(Client()))
        win = SettingsWindow(self.root, host)
        calls = []

        def close_then_call(fn):
            calls.append(fn)
            win.window.destroy()
            return fn()

        host._camera_call = close_then_call
        win.refresh()
        self.assertEqual(len(calls), 1)
        host._camera_call = lambda fn: fn()
        win._overlay_state(True)

    def test_clock_time_is_read_inside_the_call(self) -> None:
        from mipc_local.settings import SettingsWindow

        client = Client()
        host = Host(session_with(client))
        clock = [datetime(2026, 12, 7, 17, 0, 0, tzinfo=timezone.utc)]
        win = SettingsWindow(self.root, host, now=lambda: clock[0])

        def held(fn):
            # Watch held the camera for 8 s before this call ran.
            clock[0] = datetime(2026, 12, 7, 17, 0, 8, tzinfo=timezone.utc)
            return fn()

        host._camera_call = held
        win.set_clock()
        self.assertEqual(dict(client.calls)["ccm_date_set"]["dutc_date_time_sec"], 8)

    def test_viewer_opens_one_window(self) -> None:
        import tempfile
        from pathlib import Path

        from mipc_local.app import Viewer

        with tempfile.TemporaryDirectory() as folder:
            viewer = Viewer(self.root, config_file=Path(folder) / "config.json")
            viewer._open_settings()
            self.assertEqual(viewer.status.get(), "Connect first")
            viewer.session = session_with(Client())
            reads = []
            real_call = viewer._camera_call

            def reopen_during_read(fn):
                reads.append(fn)
                if len(reads) == 1:
                    viewer._open_settings()
                return real_call(fn)

            viewer._camera_call = reopen_during_read
            viewer._open_settings()
            first = viewer._settings
            viewer._open_settings()
            self.assertIs(viewer._settings, first)
            tops = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]
            self.assertEqual(len(tops), 1)
            self.assertIn("Model: C3", first.facts.get())

    def test_no_session(self) -> None:
        from mipc_local.settings import SettingsWindow

        win = SettingsWindow(self.root, Host(None))
        win.refresh()
        self.assertEqual(win.facts.get(), "Connect first")
        win.restart()
        self.assertEqual(win.status.get(), "Connect first")


if __name__ == "__main__":
    unittest.main()
