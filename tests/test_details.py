import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from mipc_local.device import DETAIL_CALLS, redact
from mipc_local.session import Session

SERIAL = "1jfiegbqabcde"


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
                "text": f"cam {SERIAL}",
                "nested": {"wifi": {"key": "k", "mode": "sta"}},
            },
            SERIAL,
        )
        self.assertEqual(
            cleaned,
            {
                "conf": [{"level": 3}],
                "text": "cam [serial]",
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
            self.assertIn("Details saved", win.status.get())
            win.host.session = None
            win.save_details()
            self.assertEqual(win.status.get(), "Connect first")
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
