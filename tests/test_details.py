import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from mipc_local.device import DETAIL_CALLS, redact
from mipc_local.session import Session

SERIAL = "TESTSERIAL0042"


class Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def nid(self) -> str:
        return "nid-secret"

    def get_device_sn(self) -> str:
        return SERIAL

    def run_rpc(self, name: str, data: dict) -> dict:
        self.calls.append((name, dict(data)))
        ok = {"ret": {"code": "", "reason": "", "sub": ""}}
        if name == "ccm_schedule_get":
            return {"data": {"ret": {"reason": f"err.{SERIAL}.busy"}}}
        if name == "ccm_dev_info_get":
            return {
                "data": {
                    **ok,
                    "sn": SERIAL,
                    "dev_id": "hw-1",
                    "model": "C3",
                    "p": [{"n": "mac", "v": "aa:bb"}, {"n": "note", "v": SERIAL + "-x"}],
                }
            }
        if name == "ccm_ntp_get":
            return {
                "data": {
                    **ok,
                    "info": {"dhcp": [{"dns": "pool", "ip": "192.168.1.1"}], "timezone": "UTC"},
                }
            }
        if name == "ccm_motion_mask_get":
            return {"data": {**ok, "conf": {"matrix_width": 22, "matrix_height": 18}}}
        return {"data": ok}


class DetailTests(unittest.TestCase):
    def test_redact(self) -> None:
        cleaned = redact(
            {
                "SN": "x",
                "conf": [{"ssid": "home", "Password": "p", "level": 3}],
                "note": f"cam {SERIAL}",
                "nested": {"wifi": {"key": "k", "mode": "sta"}},
            },
            SERIAL,
        )
        self.assertEqual(
            cleaned,
            {
                "conf": [{"level": 3}],
                "note": "cam [serial]",
                "nested": {"wifi": {"mode": "sta"}},
            },
        )

    def test_read_details_sends_reads_only_and_hides_private_fields(self) -> None:
        client = Client()
        session = Session("192.168.1.9", "admin", "secret")
        session._client = client
        details = session.read_details()
        names = [name for name, _data in client.calls]
        self.assertEqual(names, [name for name, _extra in DETAIL_CALLS])
        for name in names:
            self.assertTrue(name.endswith("_get"), name)
        self.assertNotIn("ccm_net_get", names)
        text = json.dumps(details)
        for private in (SERIAL, "hw-1", "nid-secret", "192.168.1.1", "aa:bb"):
            self.assertNotIn(private, text)
        self.assertEqual(details["ccm_motion_mask_get"]["conf"]["matrix_width"], 22)
        self.assertEqual(details["ccm_dev_info_get"]["model"], "C3")
        self.assertIn("[serial]", details["ccm_schedule_get"]["refused"])
        self.assertEqual(dict(client.calls)["ccm_img_get"]["dtoken"], "vs0")


class TransportClient(Client):
    """Raises like requests does: the message carries the request URL."""

    def run_rpc(self, name: str, data: dict) -> dict:
        self.calls.append((name, dict(data)))
        if name == "ccm_motion_mask_get":
            raise OSError(
                "404 Client Error: Not Found for url: http://192.168.1.9/"
                f"ccm/{name}.js?dsess_nid=nid-secret&dsess_sn={SERIAL}"
            )
        return super().run_rpc(name, data)


class MissingCallClient(Client):
    """Answers 404 for the first call, the way requests reports it."""

    def run_rpc(self, name: str, data: dict) -> dict:
        if name == "ccm_cap_get":
            self.calls.append((name, dict(data)))
            error = OSError(
                "404 Client Error: Not Found for url: http://192.168.1.9/"
                f"ccm/{name}.js?dsess_nid=nid-secret&dsess_sn={SERIAL}"
            )
            error.response = mock.Mock(status_code=404)
            raise error
        return super().run_rpc(name, data)


class TransportTests(unittest.TestCase):
    def test_a_missing_call_does_not_stop_the_rest(self) -> None:
        client = MissingCallClient()
        session = Session("192.168.1.9", "admin", "secret")
        session._client = client
        details = session.read_details()
        self.assertEqual(details["ccm_cap_get"], {"http_status": 404})
        self.assertEqual(len(client.calls), len(DETAIL_CALLS))
        self.assertEqual(details["ccm_motion_mask_get"]["conf"]["matrix_width"], 22)
        self.assertNotIn("192.168.1.9", json.dumps(details))

    def test_a_transport_error_keeps_no_url_and_stops(self) -> None:
        client = TransportClient()
        session = Session("192.168.1.9", "admin", "secret")
        session._client = client
        details = session.read_details()
        text = json.dumps(details)
        for private in ("192.168.1.9", "nid-secret", SERIAL, "http"):
            self.assertNotIn(private, text)
        self.assertEqual(details["ccm_motion_mask_get"], {"no_answer": "OSError"})
        names = [name for name, _data in client.calls]
        self.assertEqual(names[-1], "ccm_motion_mask_get")
        self.assertIn("not_read", details["ccm_alert_action_get"])

    def test_no_serial_no_file(self) -> None:
        client = Client()
        client.get_device_sn = lambda: ""
        session = Session("192.168.1.9", "admin", "secret")
        session._client = client
        with self.assertRaises(Exception):
            session.read_details()
        self.assertEqual(client.calls, [])

    def test_partial_private_names(self) -> None:
        cleaned = redact(
            {
                "wifi_mac": "aa",
                "info": {"sys": ["pool.ntp.org"], "timezone": "UTC"},
                "nick": "Our house",
                "osd": {"text": "12 Some Street", "week": 1},
                "p": [{"n": "SSID0", "v": "home"}, {"n": "fw", "v": "1"}],
                "conf": {"matrix_width": 22},
            },
            SERIAL,
        )
        self.assertEqual(
            cleaned,
            {
                "info": {"timezone": "UTC"},
                "osd": {"week": 1},
                "p": [{"n": "fw", "v": "1"}],
                "conf": {"matrix_width": 22},
            },
        )


class Host:
    def __init__(self, session: object) -> None:
        self.session = session

    def _camera_call(self, fn):
        return fn()


class SaveDetailsTests(unittest.TestCase):
    def test_save_details_writes_the_file(self) -> None:
        from mipc_local.settings import SettingsWindow

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        root.withdraw()
        session = Session("192.168.1.9", "admin", "secret")
        session._client = Client()
        try:
            win = SettingsWindow(root, Host(session))
            with tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / "details.json"
                with mock.patch(
                    "mipc_local.settings.filedialog.asksaveasfilename",
                    return_value=str(target),
                ):
                    win.save_details()
                saved = json.loads(target.read_text(encoding="utf-8"))
                self.assertIn("ccm_cap_get", saved)
                self.assertNotIn(SERIAL, target.read_text(encoding="utf-8"))
                with mock.patch(
                    "mipc_local.settings.filedialog.asksaveasfilename",
                    return_value="",
                ):
                    win.save_details()
            # A cancelled dialog says so, after the save before it.
            self.assertEqual("Save cancelled", win.status.get())
            win.host.session = None
            win.save_details()
            self.assertEqual(win.status.get(), "Connect first")
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
