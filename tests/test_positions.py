import contextlib
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from unittest import mock

from mipc_local.app import Viewer
from mipc_local.hardware import (
    HardwareError,
    parse_points,
    parse_presets,
    position_set,
    preset_set,
)
from mipc_local.session import Session


class Client:
    """A camera that keeps points the way the owner's camera reports them."""

    def __init__(self, stored=(), keep=True, presets=None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.stored = set(stored)
        self.keep = keep
        # None: the camera refuses the preset call, as old firmware may.
        self.presets = None if presets is None else set(presets)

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
        if name == "ccm_preset_pos_ctrl":
            if self.presets is None:
                body["ret"]["reason"] = "err.not.support"
                return {"data": body}
            command, slot = data["dcmd"], data["dinfos_info_id"]
            if command == "add" and self.keep:
                self.presets.add(slot)
            if command == "del":
                self.presets.discard(slot)
            body["infos"] = {
                "info": [{"id": n, "nick": f"P{n}"} for n in sorted(self.presets)]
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

    def stored_positions(self) -> frozenset[int]:
        return frozenset(getattr(self, "stored", {1, 3}))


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

    def test_preset_set(self) -> None:
        sent = preset_set("n1", "s1", "goto", 2)
        self.assertEqual(sent["dcmd"], "goto")
        self.assertEqual(sent["dinfos_info_id"], 2)
        self.assertEqual(sent["dinfos_info_nick"], "Position 2")
        self.assertEqual(sent["dinfos_info__x_countz_"], 1)
        for command, slot in (("go", 1), ("add", 0), ("add", 5), ("add", True)):
            with self.assertRaises(HardwareError):
                preset_set("n1", "s1", command, slot)
        self.assertIsNone(parse_presets({}))
        self.assertEqual(parse_presets({"infos": {}}), frozenset())
        self.assertEqual(
            parse_presets({"infos": {"info": [
                {"id": 2, "nick": "door"}, {"id": 0}, {"id": True}, "x",
            ]}}),
            {2},
        )

    def presets(self, client: Client) -> list[tuple[str, int]]:
        return [
            (data["dcmd"], data["dinfos_info_id"])
            for name, data in client.calls
            if name == "ccm_preset_pos_ctrl" and data["dcmd"] != "get"
        ]

    def test_presets_when_the_camera_has_them(self) -> None:
        client = Client(presets={2})
        session = self.session(client)
        self.assertEqual(session.position("store", 1), {1, 2})
        self.assertEqual(session.position("store", 2), {1, 2})
        self.assertEqual(session.position("move", 2), {1, 2})
        with self.assertRaises(HardwareError) as caught:
            session.position("move", 3)
        self.assertIn("Position 3 is not stored", str(caught.exception))
        self.assertEqual(
            self.presets(client),
            [("add", 1), ("del", 2), ("add", 2), ("goto", 2)],
        )
        # The older points are not touched.
        self.assertEqual(self.sets(client), [])
        self.assertEqual(session.stored_positions(), {1, 2})

    def test_a_preset_the_camera_did_not_keep(self) -> None:
        session = self.session(Client(presets=set(), keep=False))
        with self.assertRaises(HardwareError) as caught:
            session.position("store", 4)
        self.assertIn("did not keep position 4", str(caught.exception))

    def test_refused_presets_fall_back_once_per_session(self) -> None:
        client = Client(stored={1, 6})
        session = self.session(client)
        session.position("store", 2)
        session.position("move", 2)
        self.assertEqual(session.stored_positions(), {1, 2})
        gets = [d for n, d in client.calls if n == "ccm_preset_pos_ctrl"]
        self.assertEqual(len(gets), 1)
        self.assertEqual(self.sets(client), [("store", 2), ("move", 2)])

    def test_no_answer_to_presets_is_not_remembered(self) -> None:
        client = Client(presets={1})
        real = client.run_rpc
        calls = {"n": 0}

        def flaky(name: str, data: dict) -> dict:
            if name == "ccm_preset_pos_ctrl" and calls["n"] == 0:
                calls["n"] += 1
                raise TimeoutError("timed out")
            return real(name, data)

        client.run_rpc = flaky
        session = self.session(client)
        with self.assertRaises(TimeoutError):
            session.position("move", 1)
        session.position("move", 1)
        self.assertEqual(self.presets(client), [("goto", 1)])

    def test_presets_stay_after_one_refused_read(self) -> None:
        client = Client(presets={1})
        session = self.session(client)
        session.position("move", 1)
        real = client.run_rpc

        def refuse_get(name: str, data: dict) -> dict:
            if name == "ccm_preset_pos_ctrl" and data["dcmd"] == "get":
                return {"data": {"ret": {"reason": "err.busy"}}}
            return real(name, data)

        client.run_rpc = refuse_get
        with self.assertRaises(HardwareError):
            session.position("move", 1)
        client.run_rpc = real
        session.position("move", 1)
        self.assertEqual(self.presets(client), [("goto", 1), ("goto", 1)])
        self.assertEqual(self.sets(client), [])

    def test_an_answer_without_a_list_is_not_presets(self) -> None:
        client = Client(stored={1})
        real = client.run_rpc

        def bare(name: str, data: dict) -> dict:
            if name == "ccm_preset_pos_ctrl":
                return {"data": {"ret": {"reason": ""}}}
            return real(name, data)

        client.run_rpc = bare
        session = self.session(client)
        session.position("move", 1)
        self.assertEqual(self.sets(client), [("move", 1)])

    def test_connect_asks_for_presets_again(self) -> None:
        client = Client(stored={1})
        session = Session("192.168.1.9", "admin", "secret", client_factory=lambda _h: client)
        client.login = lambda *_a: None
        session.connect()
        session.position("move", 1)
        client.presets = {1}
        session.connect()
        session.position("move", 1)
        self.assertEqual(self.presets(client), [("goto", 1)])

    def test_unknown_preset_call_answered_404_falls_back(self) -> None:
        class NotFound(Exception):
            response = mock.Mock(status_code=404)

        client = Client(stored={1})
        real = client.run_rpc

        def missing(name: str, data: dict) -> dict:
            if name == "ccm_preset_pos_ctrl":
                raise NotFound()
            return real(name, data)

        client.run_rpc = missing
        self.session(client).position("move", 1)
        self.assertEqual(self.sets(client), [("move", 1)])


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
        # A test may close the window itself.
        with contextlib.suppress(tk.TclError):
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

    def test_a_store_result_outlives_the_watch_line(self) -> None:
        # Watch paints about 15 times a second; a Store result must stay.
        self.viewer.store_position(2)
        said = self.viewer.status.get()
        self.assertTrue(said.startswith("Position 2 stored"))
        frame = (bytes(64 * 36 * 3), 64, 36, 14.0, 14.0)
        self.viewer._latest = frame
        self.viewer._paint_latest(self.viewer._watch_gen)
        self.assertEqual(self.viewer.status.get(), said)
        # After NOTICE_S the Watch line comes back, and then updates freely.
        self.viewer._said_at -= 9
        self.viewer._latest = frame
        self.viewer._paint_latest(self.viewer._watch_gen)
        self.assertTrue(self.viewer.status.get().startswith("Watching"))
        self.viewer._latest = (bytes(64 * 36 * 3), 64, 36, 9.0, 9.0)
        self.viewer._paint_latest(self.viewer._watch_gen)
        self.assertIn("9.0 fps", self.viewer.status.get())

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

    def test_patrol_needs_two_positions(self) -> None:
        self.session.stored = {2}
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        self.assertFalse(self.viewer.patrol.get())
        self.assertIn("two or more", self.viewer.status.get())
        self.assertEqual(self.session.calls, [])
        self.assertIsNone(self.viewer._patrol_job)

    def test_patrol_visits_each_stored_position_in_turn(self) -> None:
        self.session.stored = {1, 3}
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        self.assertIsNotNone(self.viewer._patrol_job)
        self.viewer._patrol_step(self.viewer._patrol_gen)
        self.viewer._patrol_step(self.viewer._patrol_gen)
        self.assertEqual(
            self.session.calls,
            [("position", "move", n) for n in (1, 3, 1)],
        )
        self.assertTrue(self.viewer.status.get().startswith("Patrol: Moving to position 1"))
        self.viewer.patrol.set(False)
        self.viewer._apply_patrol()
        self.assertIsNone(self.viewer._patrol_job)
        self.assertEqual(self.viewer.status.get(), "Patrol off")

    def test_patrol_waits_and_a_retick_keeps_one_chain(self) -> None:
        from mipc_local.app import PATROL_DWELL_MS

        self.assertGreaterEqual(PATROL_DWELL_MS, 5000)
        self.session.stored = {1, 2}
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        old = self.viewer._patrol_gen
        self.viewer._apply_patrol()
        # The first chain's step is stale and sends nothing.
        self.viewer._patrol_step(old)
        self.assertEqual(
            self.session.calls, [("position", "move", 1), ("position", "move", 1)]
        )
        with mock.patch.object(self.viewer, "_stop_patrol") as stop:
            self.viewer._close()
        stop.assert_called_once()

    def test_patrol_stops_for_a_new_session(self) -> None:
        self.session.stored = {1, 2}
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        self.viewer.session = FakeSession()
        self.viewer._patrol_step(self.viewer._patrol_gen)
        self.assertFalse(self.viewer.patrol.get())
        self.assertEqual(self.session.calls, [("position", "move", 1)])

    def test_connect_starts_without_patrol(self) -> None:
        self.session.stored = {1, 2}
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        self.viewer._load_positions()
        self.assertFalse(self.viewer.patrol.get())
        self.assertIsNone(self.viewer._patrol_job)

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
