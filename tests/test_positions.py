import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from unittest import mock

from mipc_local.app import Viewer
from mipc_local.hardware import (
    HardwareError,
    parse_patrol,
    patrol_set,
    position_set,
)
from mipc_local.session import Session


class Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def nid(self) -> str:
        return "n1"

    def get_device_sn(self) -> str:
        return "s1"

    def run_rpc(self, name: str, data: dict) -> dict:
        self.calls.append((name, dict(data)))
        body = {"ret": {"code": "", "reason": "", "sub": ""}}
        if name == "ccm_curise_get":
            body["curise_info"] = {"enable": 1, "points": []}
        return {"data": body}


class FakeSession:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def nudge(self, x: int, y: int) -> None:
        self.calls.append(("nudge", x, y))

    def position(self, action: str, slot: int) -> None:
        self.calls.append(("position", action, slot))

    def patrol(self, enabled: bool) -> None:
        self.calls.append(("patrol", enabled))

    def read_patrol(self) -> bool:
        return True


class PositionProtocolTests(unittest.TestCase):
    def test_position_set(self) -> None:
        sent = position_set("n1", "s1", "move", 1)
        self.assertEqual(sent["dtype"], "move")
        self.assertEqual(sent["dindex"], 0)
        self.assertEqual(sent["dsess_sn"], "s1")
        self.assertEqual(position_set("n1", "s1", "store", 4)["dindex"], 3)
        for action, slot in (("move", 0), ("move", 5), ("go", 1), ("move", True)):
            with self.assertRaises(HardwareError):
                position_set("n1", "s1", action, slot)

    def test_patrol(self) -> None:
        self.assertEqual(patrol_set("n1", "s1", True)["dtype"], "enable")
        self.assertEqual(patrol_set("n1", "s1", False)["dtype"], "disable")
        self.assertTrue(parse_patrol({"curise_info": {"enable": 1}}))
        self.assertFalse(parse_patrol({"curise_info": {"enable": 0}}))
        with self.assertRaises(HardwareError):
            parse_patrol({})

    def test_session_calls(self) -> None:
        client = Client()
        session = Session("192.168.1.9", "admin", "secret")
        session._client = client
        self.assertTrue(session.read_patrol())
        session.position("store", 2)
        session.patrol(False)
        self.assertEqual(
            [name for name, _data in client.calls],
            ["ccm_curise_get", "ccm_curise_set", "ccm_curise_set"],
        )
        self.assertEqual(client.calls[1][1]["dindex"], 1)


class ViewerPositionTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.viewer = Viewer(
            self.root, config_file=Path(self.folder.name) / "config.json"
        )
        self.session = FakeSession()
        self.viewer.session = self.session

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def test_go_and_store(self) -> None:
        self.viewer.go_position(2)
        self.assertEqual(self.viewer.status.get(), "Moving to position 2")
        with mock.patch("mipc_local.app.simpledialog.askinteger", return_value=None):
            self.viewer.store_position()
        with mock.patch("mipc_local.app.simpledialog.askinteger", return_value=3):
            self.viewer.store_position()
        self.assertEqual(
            self.session.calls,
            [("position", "move", 2), ("position", "store", 3)],
        )

    def test_patrol_read_does_not_send(self) -> None:
        self.viewer._load_positions()
        self.assertTrue(self.viewer.patrol.get())
        self.assertEqual(self.session.calls, [])

        def refused() -> bool:
            raise RuntimeError("err.not.support")

        self.session.read_patrol = refused
        self.viewer._load_positions()
        self.assertFalse(self.viewer.patrol.get())
        self.session.read_patrol = lambda: True
        self.viewer.patrol.set(False)
        self.viewer._apply_patrol()
        self.assertEqual(self.session.calls, [("patrol", False)])

    def test_arrow_keys(self) -> None:
        entry = ttk.Entry(self.root)
        typed = mock.Mock(widget=entry)
        self.assertIsNone(self.viewer._arrow(typed, (0, 20)))
        self.assertEqual(self.session.calls, [])
        stage = mock.Mock(widget=self.viewer.stage)
        self.assertEqual(self.viewer._arrow(stage, (-20, 0)), "break")
        self.assertEqual(self.session.calls, [("nudge", -20, 0)])
        self.viewer._nudging = True
        self.viewer._arrow(stage, (20, 0))
        self.assertEqual(len(self.session.calls), 1)
        self.viewer._nudging = False
        self.assertIn("<Key-Left>", self.root.bind())

    def test_picture_keeps_its_height(self) -> None:
        self.root.deiconify()
        self.root.update()
        self.assertGreaterEqual(self.viewer.stage.winfo_height(), 115)
        self.root.withdraw()

    def test_web_position(self) -> None:
        self.viewer._web_action("position", {"value": "4"})
        self.viewer._web_action("position", {"value": "9"})
        self.viewer._web_action("position", {"value": "x"})
        self.viewer._web_action("position", {"value": "\u00b2"})
        self.assertEqual(self.session.calls, [("position", "move", 4)])


if __name__ == "__main__":
    unittest.main()
