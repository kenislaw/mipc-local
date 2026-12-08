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
    parse_points,
    patrol_set,
    position_set,
)
from mipc_local.session import Session


class Client:
    """A camera that keeps points the way the owner's camera reports them."""

    def __init__(self, stored=(), keep=True) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.stored = set(stored)
        self.keep = keep

    def nid(self) -> str:
        return "n1"

    def get_device_sn(self) -> str:
        return "s1"

    def run_rpc(self, name: str, data: dict) -> dict:
        self.calls.append((name, dict(data)))
        body = {"ret": {"code": "", "reason": "", "sub": ""}}
        if name == "ccm_curise_get":
            body["curise_info"] = {
                "enable": 1,
                "points": [
                    {"enable": 1, "index": n, "x": 10 * n, "y": -n}
                    for n in sorted(self.stored)
                ],
            }
        if name == "ccm_curise_set" and self.keep:
            if data["dtype"] == "store":
                self.stored.add(data["dindex"])
            if data["dtype"] == "delete":
                self.stored.discard(data["dindex"])
        return {"data": body}


class FakeSession:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def nudge(self, x: int, y: int) -> None:
        self.calls.append(("nudge", x, y))

    def position(self, action: str, slot: int) -> dict[int, tuple[int, int]]:
        self.calls.append(("position", action, slot))
        return {1: (0, 0), slot: (35, -7)}

    def patrol(self, enabled: bool) -> None:
        self.calls.append(("patrol", enabled))
        if enabled and getattr(self, "refuse", False):
            raise HardwareError("Patrol needs two or more stored positions")

    def read_patrol(self) -> bool:
        return True


class PositionProtocolTests(unittest.TestCase):
    def test_position_set(self) -> None:
        # The camera and the vendor app number points from 1 (#126).
        sent = position_set("n1", "s1", "move", 1)
        self.assertEqual(sent["dtype"], "move")
        self.assertEqual(sent["dindex"], 1)
        self.assertEqual(sent["dsess_sn"], "s1")
        self.assertEqual(position_set("n1", "s1", "store", 4)["dindex"], 4)
        for action, slot in (("move", 0), ("move", 5), ("go", 1), ("move", True)):
            with self.assertRaises(HardwareError):
                position_set("n1", "s1", action, slot)

    def test_patrol(self) -> None:
        on = patrol_set("n1", "s1", True, 2)
        self.assertEqual((on["dtype"], on["dindex"]), ("enable", 2))
        off = patrol_set("n1", "s1", False)
        self.assertEqual((off["dtype"], off["dindex"]), ("disable", 1))
        self.assertTrue(parse_patrol({"curise_info": {"enable": 1}}))
        self.assertFalse(parse_patrol({"curise_info": {"enable": 0}}))
        with self.assertRaises(HardwareError):
            parse_patrol({})

    def test_parse_points(self) -> None:
        # The first point is the owner's camera's answer after Store 1
        # and Store 2; the other rows are made-up bad answers.
        read = {"curise_info": {"enable": 0, "points": [
            {"enable": 1, "index": 1, "x": 0, "y": 0},
            {"enable": 1, "index": False},
            {"enable": 0, "index": 3, "x": 0, "y": 0},
            {"enable": 1, "index": True},
            {"enable": 1},
            "x",
        ]}}
        self.assertEqual(parse_points(read), {1: (0, 0)})
        self.assertEqual(
            parse_points({"curise_info": {"points": [
                {"enable": 1, "index": 2, "x": 35, "y": -7},
                {"enable": 1, "index": 3, "x": "35", "y": None},
                {"enable": 1, "index": 4, "x": True, "y": "far"},
            ]}}),
            {2: (35, -7), 3: (35, 0), 4: (0, 0)},
        )
        # One number reader for the module: levels still read text (#129).
        from mipc_local.hardware import level
        self.assertEqual(level("80"), 80)
        self.assertEqual(parse_points({}), {})
        self.assertEqual(parse_points({"curise_info": {"enable": 1}}), {})

    def session(self, client: Client) -> Session:
        session = Session("192.168.1.9", "admin", "secret")
        session._client = client
        return session

    def sets(self, client: Client) -> list[tuple[str, int]]:
        return [
            (data["dtype"], data["dindex"])
            for name, data in client.calls
            if name == "ccm_curise_set"
        ]

    def test_store_clears_a_stored_point_and_reads_it_back(self) -> None:
        client = Client(stored={2})
        session = self.session(client)
        self.assertTrue(session.read_patrol())
        self.assertEqual(session.position("store", 1), {1: (10, -1), 2: (20, -2)})
        self.assertEqual(set(session.position("store", 2)), {1, 2})
        self.assertEqual(self.sets(client), [("store", 1), ("delete", 2), ("store", 2)])

    def test_store_the_camera_did_not_keep(self) -> None:
        session = self.session(Client(keep=False))
        with self.assertRaises(HardwareError) as caught:
            session.position("store", 3)
        self.assertIn("did not keep position 3", str(caught.exception))

    def test_go_needs_a_stored_point(self) -> None:
        client = Client(stored={2})
        session = self.session(client)
        with self.assertRaises(HardwareError) as caught:
            session.position("move", 1)
        self.assertIn("Position 1 is not stored", str(caught.exception))
        session.position("move", 2)
        self.assertEqual(self.sets(client), [("move", 2)])
        # A bad slot sends nothing at all, not even the read.
        before = len(client.calls)
        with self.assertRaises(HardwareError):
            session.position("move", 9)
        self.assertEqual(len(client.calls), before)

    def test_patrol_with_points_5_to_8_and_a_refused_read(self) -> None:
        client = Client(stored={5, 6})
        session = self.session(client)
        session.patrol(True)
        session.patrol(False)
        self.assertEqual(self.sets(client), [("enable", 5), ("disable", 5)])
        with self.assertRaises(HardwareError):
            patrol_set("n1", "s1", True, 9)

        def refuse_reads(name: str, data: dict) -> dict:
            if name == "ccm_curise_get":
                return {"data": {"ret": {"code": "err", "reason": "err.not.support", "sub": ""}}}
            return Client.run_rpc(client, name, data)

        client.run_rpc = refuse_reads
        session.patrol(False)
        self.assertEqual(self.sets(client)[-1], ("disable", 1))
        with self.assertRaises(HardwareError):
            session.patrol(True)

    def test_a_refused_store_after_clearing_says_so(self) -> None:
        client = Client(stored={2})
        real = client.run_rpc

        def refuse_store(name: str, data: dict) -> dict:
            if name == "ccm_curise_set" and data["dtype"] == "store":
                client.calls.append((name, dict(data)))
                return {"data": {"ret": {"code": "err", "reason": "err.busy", "sub": ""}}}
            return real(name, data)

        client.run_rpc = refuse_store
        with self.assertRaises(HardwareError) as caught:
            self.session(client).position("store", 2)
        self.assertIn("Position 2 was cleared", str(caught.exception))

    def test_patrol_starts_from_a_stored_point(self) -> None:
        client = Client(stored={2})
        session = self.session(client)
        with self.assertRaises(HardwareError) as caught:
            session.patrol(True)
        self.assertIn("two or more", str(caught.exception))
        client.stored.add(4)
        session.patrol(True)
        session.patrol(False)
        client.stored.clear()
        session.patrol(False)
        self.assertEqual(
            self.sets(client), [("enable", 2), ("disable", 2), ("disable", 1)]
        )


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
        self.assertEqual(
            self.viewer.status.get(), "Moving to position 2 at x 35, y -7"
        )
        self.viewer.store_position(3)
        self.assertEqual(
            self.session.calls,
            [("position", "move", 2), ("position", "store", 3)],
        )
        self.assertEqual(
            self.viewer.status.get(),
            "Position 3 stored at x 35, y -7. Stored: 1, 3",
        )

    def test_store_offers_each_slot_in_a_menu(self) -> None:
        with mock.patch("tkinter.Menu.tk_popup") as popup:
            self.viewer._store_menu()
        popup.assert_called_once()
        menu = self.viewer._store_choices
        labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)]
        self.assertEqual(
            labels, [f"Store this view as position {n}" for n in range(1, 5)]
        )
        menu.invoke(1)
        self.assertEqual(self.session.calls, [("position", "store", 2)])
        self.viewer.session = None
        self.viewer._store_menu()
        self.assertEqual(self.viewer.status.get(), "Connect first")

    def test_refused_patrol_unticks_the_box(self) -> None:
        self.session.refuse = True
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        self.assertFalse(self.viewer.patrol.get())
        self.assertIn("two or more", self.viewer.status.get())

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
