import unittest

from mipc_local.lead import LEAD_MAX_S, Lead

from test_vision import view

# In view(), 5 world px are one thumbnail px: a view 30 px right shows
# the picture 6 thumbnail px left.
BASE = (300, 120)


class LeadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = view(*BASE)
        self.lead = Lead()

    def ahead_x(self, now: float) -> float:
        x, y = self.lead.ahead(now)
        self.assertAlmostEqual(y, 0.0, delta=0.01)
        return x

    def test_a_press_leads_at_once_and_ends_when_the_picture_shows_it(self) -> None:
        self.lead.press(10.0, 0.1, (-6.0, 0.0), self.base)
        # The motor's timed line: half way after half the time.
        self.assertAlmostEqual(self.ahead_x(10.05), -3.0, delta=0.01)
        self.assertAlmostEqual(self.ahead_x(10.2), -6.0, delta=0.01)
        # The camera's picture still shows the old view: the lead holds.
        for now in (10.3, 10.6, 11.0):
            self.lead.look(self.base, now)
            self.assertAlmostEqual(self.ahead_x(now), -6.0, delta=0.01)
        # It shows the turn: the lead is taken back, all of it.
        self.lead.look(view(330, 120), 11.2)
        self.assertFalse(self.lead.active())
        self.assertEqual(self.lead.ahead(11.2), (0.0, 0.0))

    def test_a_turn_shown_in_part_is_taken_back_that_far(self) -> None:
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        self.lead.look(view(315, 120), 1.0)
        self.assertTrue(self.lead.active())
        self.assertAlmostEqual(self.ahead_x(1.0), -3.0, delta=0.4)
        # A later picture never takes back less than an earlier one did.
        self.lead.look(self.base, 1.1)
        self.assertAlmostEqual(self.ahead_x(1.1), -3.0, delta=0.4)

    def test_a_turn_the_picture_never_shows_stops_leading(self) -> None:
        # A press into a stop the count did not know of.
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        for now in (0.5, 1.5, 2.5):
            self.lead.look(self.base, now)
            self.assertTrue(self.lead.active())
        self.assertAlmostEqual(self.ahead_x(0.1 + LEAD_MAX_S - 0.01), -6.0, delta=0.01)
        self.assertEqual(self.lead.ahead(0.1 + LEAD_MAX_S + 0.01), (0.0, 0.0))
        self.assertFalse(self.lead.active())

    def test_a_picture_turned_the_other_way_is_not_the_turn(self) -> None:
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        self.lead.look(view(270, 120), 1.0)
        self.assertAlmostEqual(self.ahead_x(1.0), -6.0, delta=0.01)

    def test_presses_queue_along_one_path(self) -> None:
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        # The second press is turned once the first is done.
        self.lead.press(0.1, 0.1, (0.0, -4.0), None)
        x, y = self.lead.ahead(0.15)
        self.assertAlmostEqual(x, -6.0, delta=0.01)
        self.assertAlmostEqual(y, -2.0, delta=0.01)
        # The picture shows the first: the rest of the path is still led.
        self.lead.look(view(330, 120), 1.0)
        x, y = self.lead.ahead(1.0)
        self.assertAlmostEqual(x, 0.0, delta=0.4)
        self.assertAlmostEqual(y, -4.0, delta=0.4)
        self.lead.look(view(330, 140), 1.2)
        self.assertFalse(self.lead.active())

    def test_a_press_with_no_picture_or_no_turn_is_not_led(self) -> None:
        self.lead.press(0.0, 0.1, (-6.0, 0.0), None)
        self.assertFalse(self.lead.active())
        self.lead.press(0.0, 0.1, (0.0, 0.0), self.base)
        self.assertFalse(self.lead.active())

    def test_a_long_turn_is_matched_from_a_newer_picture(self) -> None:
        # 60 thumbnail px: the end does not overlap the start enough to
        # compare, so the lead moves its anchor along on the way.
        self.lead.press(0.0, 1.0, (-60.0, 0.0), self.base)
        for k in range(1, 11):
            self.lead.look(view(300 + 30 * k, 120), 1.0 + 0.1 * k)
            if k < 10:
                self.assertAlmostEqual(
                    self.ahead_x(1.0 + 0.1 * k), -60.0 + 6.0 * k, delta=1.0
                )
        self.assertFalse(self.lead.active())


if __name__ == "__main__":
    unittest.main()
