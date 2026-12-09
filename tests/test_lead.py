import unittest

from mipc_local.lead import DONE_HOLD_S, GLIDE_RATE, GLIDE_S, LEAD_MAX_S, PAST_MOST, SEEN_HOLD_S, Lead

from test_vision import view

# In view(), 5 world px are one thumbnail px: a view 30 px right shows
# the picture 6 thumbnail px left.
BASE = (300, 120)
# Just past the hold a picture at the end must stay for.
HOLD = DONE_HOLD_S + 0.01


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
        # It shows the turn: the lead is taken back, all of it, once the
        # picture stays there (a first frame may be blurred part way).
        self.lead.look(view(330, 120), 11.2)
        self.assertTrue(self.lead.leading())
        self.assertAlmostEqual(self.ahead_x(11.2), 0.0, delta=0.4)
        self.lead.look(view(330, 120), 11.2 + HOLD)
        self.assertFalse(self.lead.leading())
        self.assertAlmostEqual(self.ahead_x(11.2 + HOLD), 0.0, delta=0.4)
        self.assertEqual(self.lead.ahead(11.2 + HOLD + GLIDE_S), (0.0, 0.0))
        self.assertFalse(self.lead.active())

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
        # It stops leading, and the shown picture glides back, not jumps.
        end = 0.1 + LEAD_MAX_S + 0.01
        self.assertAlmostEqual(self.ahead_x(end), -6.0, delta=0.01)
        self.assertFalse(self.lead.leading())
        self.assertTrue(-6.0 < self.ahead_x(end + GLIDE_S / 2) < 0.0)
        # 6 px take longer than GLIDE_S at GLIDE_RATE.
        self.assertEqual(self.lead.ahead(end + 6.0 / GLIDE_RATE), (0.0, 0.0))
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
        self.lead.look(view(330, 140), 1.2 + HOLD)
        self.assertFalse(self.lead.leading())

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
        self.lead.look(view(600, 120), 2.0 + HOLD)
        self.assertFalse(self.lead.leading())

    def test_leaving_the_start_takes_a_clear_match(self) -> None:
        from unittest import mock

        import mipc_local.lead as lead_module

        # Costs along the path: 10 where it is, and `ahead` further on.
        def costs(ahead: float):
            return lambda _a, _b, dx, dy: 10.0 if (dx, dy) == (0, 0) else ahead

        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        with mock.patch.object(lead_module, "subpixel", lambda _a, _b, dx, dy: (dx, dy)):
            # 5 % better is noise on a still picture: the lead holds.
            with mock.patch.object(lead_module, "_cost", costs(9.5)):
                self.lead.look(self.base, 0.5)
            self.assertEqual(self.lead.seen, 0.0)
            # 20 % better is the turn showing.
            with mock.patch.object(lead_module, "_cost", costs(8.0)):
                self.lead.look(self.base, 0.6)
            self.assertGreater(self.lead.seen, 0.0)

    def test_a_turn_shown_short_ends_the_lead_once_the_picture_stops(self) -> None:
        # A press turns 0.8 to 1.3 times its steps: once the picture stops
        # short, it is where the camera is (#212 review).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        short = view(320, 120)
        self.lead.look(short, 1.0)
        self.assertTrue(self.lead.active())
        self.assertAlmostEqual(self.ahead_x(1.0), -2.0, delta=0.4)
        self.lead.look(short, 1.3)
        self.assertTrue(self.lead.active())
        self.lead.look(short, 1.0 + SEEN_HOLD_S)
        self.assertFalse(self.lead.leading())
        # What it led too far is glided out from there.
        self.assertAlmostEqual(self.ahead_x(1.0 + SEEN_HOLD_S), -2.0, delta=0.4)
        self.assertEqual(self.lead.ahead(1.0 + SEEN_HOLD_S + GLIDE_S), (0.0, 0.0))

    def test_a_turn_shown_less_than_half_way_keeps_its_lead(self) -> None:
        # A long turn's first frames may match nothing for a moment: a
        # picture that stopped a third of the way is not taken as the end
        # (#212 final review).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        third = view(310, 120)
        self.lead.look(third, 1.0)
        self.lead.look(third, 1.0 + SEEN_HOLD_S + 0.1)
        self.assertTrue(self.lead.active())

    def test_a_turn_past_its_guess_lands_where_the_shown_picture_went(self) -> None:
        # The camera turned 8 thumbnail px for a guess of 6: the shown
        # picture stays where it went, then glides the 2 px on (#230).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        far = view(340, 120)
        self.lead.look(far, 1.0)
        self.assertAlmostEqual(self.ahead_x(1.0), 2.0, delta=0.4)
        self.lead.look(far, 1.0 + HOLD)
        self.assertFalse(self.lead.leading())
        shown = [self.ahead_x(1.0 + HOLD + GLIDE_S * i / 10) for i in range(11)]
        self.assertAlmostEqual(shown[0], 2.0, delta=0.4)
        self.assertEqual(shown[-1], 0.0)
        # One way only, from standing and back to standing: no jolt as the
        # lead ends or as the glide does.
        steps = [a - b for a, b in zip(shown, shown[1:])]
        self.assertTrue(all(step >= 0 for step in steps))
        self.assertLess(steps[0], 0.1)
        self.assertLess(steps[-1], 0.1)
        self.assertFalse(self.lead.active())

    def test_queued_presses_shown_at_once_past_their_end_glide(self) -> None:
        # Two queued presses, and the first frame that shows the turn shows
        # both, 1.2 times as far: the lead holds and glides as for one
        # press, not dropped by a rebase (#233 review).
        self.lead.press(0.0, 0.05, (-3.0, 0.0), self.base)
        self.lead.press(0.05, 0.05, (-3.0, 0.0), None)
        far = view(336, 120)
        self.lead.look(far, 1.0)
        self.assertTrue(self.lead.leading())
        self.assertAlmostEqual(self.ahead_x(1.0), 1.2, delta=0.4)
        self.lead.look(far, 1.0 + HOLD)
        self.assertFalse(self.lead.leading())
        self.assertAlmostEqual(self.ahead_x(1.0 + HOLD), 1.2, delta=0.4)
        self.assertTrue(self.lead.turning(1.0 + HOLD + GLIDE_S / 2))
        self.assertEqual(self.lead.ahead(1.0 + HOLD + GLIDE_S), (0.0, 0.0))

    def test_past_the_end_is_a_part_of_all_that_was_pressed(self) -> None:
        # Two 6 px presses that turned 15.6 in all: once the first is shown
        # and matched from a newer picture, 6 px are left on the path, but
        # the picture is still looked for 40 % of the 12 pressed past it.
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        self.lead.press(0.1, 0.1, (-6.0, 0.0), None)
        self.lead.look(view(330, 120), 1.0)
        self.assertAlmostEqual(self.ahead_x(1.0), -6.0, delta=0.4)
        self.lead.look(view(378, 120), 1.1)
        self.assertAlmostEqual(self.ahead_x(1.1), 3.6, delta=0.4)

    def test_past_the_end_takes_a_clear_match(self) -> None:
        from unittest import mock

        import mipc_local.lead as lead_module

        # Costs: `end` at the path's end (-6, 0), `beyond` further on.
        def costs(end: float, beyond: float):
            def cost(_a, _b, dx, dy):
                return end if dx == -6 else beyond if dx < -6 else 20.0

            return cost

        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        with mock.patch.object(lead_module, "subpixel", lambda _a, _b, dx, dy: (dx, dy)):
            with mock.patch.object(lead_module, "_cost", costs(10.0, 11.0)):
                self.lead.look(self.base, 1.0)
            self.assertEqual((self.lead.seen, self.lead.past), (6.0, 0.0))
            # 5 % better past the end is noise on a plain view (#233 review).
            with mock.patch.object(lead_module, "_cost", costs(10.0, 9.5)):
                self.lead.look(self.base, 1.05)
            self.assertEqual(self.lead.past, 0.0)
            # 20 % better is the camera turning on past its guess.
            with mock.patch.object(lead_module, "_cost", costs(10.0, 8.0)):
                self.lead.look(self.base, 1.1)
            self.assertGreater(self.lead.past, 0.0)

    def test_a_long_glide_is_no_faster_than_its_rate(self) -> None:
        # A long held arrow can end 10 px or more from its guess: that is
        # taken out over longer than GLIDE_S, not in one lurch (#233 review).
        self.lead.press(0.0, 0.1, (-12.0, 0.0), self.base)
        end = 0.1 + LEAD_MAX_S + 0.01
        frames = [self.ahead_x(end + i / 30) for i in range(40)]
        self.assertTrue(self.lead.turning(end + GLIDE_S + 0.05))
        steps = [abs(b - a) for a, b in zip(frames, frames[1:])]
        # The ease's fastest is 1.5 times its average.
        self.assertLessEqual(max(steps), 1.5 * GLIDE_RATE / 30 + 0.01)
        self.assertEqual(frames[-1], 0.0)

    def test_a_press_while_the_picture_is_past_the_end_starts_from_it(self) -> None:
        # The camera turned 8 for a guess of 6, and the next press comes
        # before the lead ends: what it turned past is glided out, not
        # dropped, and not carried along the new press (#233 review).
        for shift, expect in (((-6.0, 0.0), (-4.0, 0.0)), ((0.0, -4.0), (2.0, -4.0))):
            with self.subTest(shift=shift):
                self.lead = Lead()
                self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
                far = view(340, 120)
                self.lead.look(far, 1.0)
                self.assertAlmostEqual(self.lead.ahead(1.0)[0], 2.0, delta=0.4)
                self.lead.press(1.05, 0.01, shift, far)
                x, y = self.lead.ahead(1.05)
                self.assertAlmostEqual(x, 2.0, delta=0.4)
                self.assertAlmostEqual(y, 0.0, delta=0.1)
                # Once the new press has turned, by its motor: its own
                # shift on top of the glide that is left.
                x, y = self.lead.ahead(1.07)
                self.assertAlmostEqual(x, expect[0], delta=0.4)
                self.assertAlmostEqual(y, expect[1], delta=0.4)

    def test_a_press_queued_behind_a_busy_camera_glides_from_now(self) -> None:
        # Presses sent now that turn later, while the camera's picture
        # still runs on past the guess: what changes is glided from now,
        # not from when the press will turn (#233 review).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        self.lead.look(view(340, 120), 1.0)
        self.lead.press(1.4, 0.25, (-6.0, 0.0), None, now=1.0)
        self.lead.look(view(375, 120), 1.1)
        before = self.ahead_x(1.15)
        self.lead.press(1.65, 0.25, (-6.0, 0.0), None, now=1.15)
        self.assertAlmostEqual(self.ahead_x(1.15), before, delta=0.3)

    def test_a_press_the_same_way_counts_the_overshoot_as_seen(self) -> None:
        # A held arrow, the motor still turning: the picture past the end
        # lies on the next press's path, so it is seen there. Nothing is
        # glided, and no queued press is cut (#233 review).
        self.lead.press(0.0, 2.0, (-6.0, 0.0), self.base)
        self.lead.look(view(345, 120), 1.0)
        self.assertGreater(self.lead.past, 0.0)
        before = self.ahead_x(1.0)
        self.lead.press(2.0, 0.1, (-6.0, 0.0), None, now=1.0)
        self.assertAlmostEqual(self.ahead_x(1.0), before, delta=0.1)
        self.assertEqual(self.lead.glide_from, (0.0, 0.0))
        self.assertEqual(len(self.lead.moves), 2)
        self.assertEqual(self.lead.past, 0.0)

    def test_past_the_end_holds_back_no_more_than_its_most(self) -> None:
        # The camera turned 40 for a guess of 30: the shown picture is held
        # back PAST_MOST at most, and past that moves on with the camera's.
        self.lead.press(0.0, 0.5, (-30.0, 0.0), self.base)
        self.lead.look(view(500, 120), 1.0)
        self.assertAlmostEqual(self.lead.past, PAST_MOST, delta=0.5)
        self.assertAlmostEqual(self.ahead_x(1.0), PAST_MOST, delta=0.5)

    def test_a_rebase_does_not_move_the_shown_picture(self) -> None:
        # Two queued presses; the picture stops two thirds into the first.
        # Going on to the second leaves the shown picture where it was
        # and glides the 2 px it fell short (#233 review).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        self.lead.press(0.1, 0.1, (-6.0, 0.0), None)
        short = view(320, 120)
        self.lead.look(short, 1.0)
        before = self.ahead_x(1.0 + SEEN_HOLD_S)
        self.lead.look(short, 1.0 + SEEN_HOLD_S)
        self.assertEqual(len(self.lead.moves), 1)
        self.assertAlmostEqual(self.ahead_x(1.0 + SEEN_HOLD_S), before, delta=0.1)

    def test_past_is_only_from_a_pixel_past_the_end(self) -> None:
        from unittest import mock

        import mipc_local.lead as lead_module

        # The end's own pixel matches best; its sub-pixel step lands 0.4
        # past it. That is the end, not a turn past it (#233 review).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        cost = lambda _a, _b, dx, dy: 5.0 if dx == -6 else 20.0  # noqa: E731
        fine = lambda _a, _b, dx, dy: (dx - 0.4, dy)  # noqa: E731
        with mock.patch.object(lead_module, "_cost", cost), mock.patch.object(lead_module, "subpixel", fine):
            self.lead.look(self.base, 1.0)
        self.assertEqual((self.lead.seen, self.lead.past), (6.0, 0.0))

    def test_clear_drops_a_glide_at_once(self) -> None:
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        self.lead.ahead(0.1 + LEAD_MAX_S + 0.01)
        self.assertTrue(self.lead.active())
        self.lead.clear()
        self.assertFalse(self.lead.active())
        self.assertEqual(self.lead.ahead(0.1 + LEAD_MAX_S + 0.02), (0.0, 0.0))


if __name__ == "__main__":
    unittest.main()
