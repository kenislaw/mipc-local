import math
import unittest

from mipc_local.lead import (
    ANSWER_MOST_S,
    DONE_HOLD_S,
    GLIDE_RATE,
    GLIDE_S,
    HOLD_MOST_S,
    LEAD_MAX_S,
    PAST_MOST,
    PICTURE_LAG_S,
    SEEN_HOLD_S,
    Lead,
)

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
        # It shows the turn. The first picture that does differs from the
        # still ones before: it may be blurred part way, so it is not shown
        # and the lead holds (#237).
        turned = view(330, 120)
        self.assertFalse(self.lead.look(turned, 11.2))
        self.assertAlmostEqual(self.ahead_x(11.2), -6.0, delta=0.01)
        # The next is still: shown, and the lead is taken back, all of it,
        # ending once the picture stays there.
        self.assertTrue(self.lead.look(turned, 11.27))
        self.assertTrue(self.lead.leading())
        self.assertAlmostEqual(self.ahead_x(11.27), 0.0, delta=0.4)
        self.lead.look(turned, 11.27 + HOLD)
        self.assertFalse(self.lead.leading())
        self.assertAlmostEqual(self.ahead_x(11.27 + HOLD), 0.0, delta=0.4)
        self.assertEqual(self.lead.ahead(11.27 + HOLD + GLIDE_S), (0.0, 0.0))
        self.assertFalse(self.lead.active())

    def test_pictures_still_turning_are_not_shown(self) -> None:
        # Pictures that differ from the one before more than still ones do
        # are the camera's picture turning: not shown, and they move
        # nothing. The first still one is shown, placed by the lead (#237).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        for now in (0.5, 0.6, 0.7):
            self.assertTrue(self.lead.look(self.base, now))
        for now, x in ((1.0, 310), (1.07, 320), (1.13, 330)):
            self.assertFalse(self.lead.look(view(x, 120), now))
            self.assertAlmostEqual(self.ahead_x(now), -6.0, delta=0.01)
            self.assertEqual(self.lead.seen, 0.0)
        self.assertTrue(self.lead.look(view(330, 120), 1.2))
        self.assertAlmostEqual(self.ahead_x(1.2), 0.0, delta=0.4)

    def _noisy(self, picture, sigma: float = 3.0):
        from PIL import Image, ImageChops

        noise = Image.effect_noise(picture.size, sigma)
        return ImageChops.add(picture, noise, 1.0, -128)

    def test_noise_and_a_part_of_the_picture_moving_are_not_held(self) -> None:
        # Still pictures with sensor noise, and something moving through a
        # corner of the view, are not the camera turning: shown, and the
        # lead holds where it is. A turn of the whole picture is held
        # (#238 review).
        from PIL import Image

        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        now = 0.8
        for _ in range(6):
            now += 0.067
            self.assertTrue(self.lead.look(self._noisy(self.base), now))
        corner = self.base.copy()
        corner.paste(Image.new("L", (30, 16), 255), (0, 0))
        for frame in (corner, self.base, corner):
            now += 0.067
            self.assertTrue(self.lead.look(self._noisy(frame), now))
        self.assertAlmostEqual(self.ahead_x(now), -6.0, delta=0.01)
        now += 0.067
        self.assertFalse(self.lead.look(self._noisy(view(305, 120)), now))

    def test_a_turn_over_a_partly_plain_view_is_held_and_a_band_moving_is_not(self) -> None:
        # Of the 3 by 3 grid, a turn must change 5 parts: one over a view
        # with 4 plain parts still is held. Something moving across a
        # whole row, 3 parts, is not (#240).
        def plain(picture):
            out = picture.copy()
            out.paste(128, (0, 0, 32, 54))
            out.paste(128, (32, 36, 64, 54))
            return out

        base = plain(self.base)
        self.lead.press(0.0, 0.1, (-6.0, 0.0), base)
        now = 0.8
        for _ in range(4):
            now += 0.067
            self.lead.look(base, now)
        band = base.copy()
        band.paste(255, (0, 0, 96, 18))
        for frame in (band, base):
            now += 0.067
            self.assertTrue(self.lead.look(frame, now))
        now += 0.067
        self.assertFalse(self.lead.look(plain(view(310, 120)), now))

    def test_nothing_is_held_once_the_picture_is_past_due(self) -> None:
        # Later than PICTURE_LAG_S and a hold after the move ends, a
        # picture that changes is the room, never held (#240).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        now = 0.8
        while now < 0.1 + PICTURE_LAG_S + HOLD_MOST_S + 0.05:
            now += 0.067
            self.lead.look(self.base, now)
        self.assertTrue(self.lead.leading())
        self.assertTrue(self.lead.look(view(310, 120), now + 0.067))

    def test_a_picture_later_than_any_logged_is_still_followed(self) -> None:
        # The picture shows a third of the turn, then the rest 1.75 s
        # after the motor ended, later than any first= logged (1.4 s):
        # the press is not let go before it (#240).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        now = 0.8
        for _ in range(3):
            now += 0.067
            self.lead.look(self.base, now)
        third = view(310, 120)
        while now < 0.1 + 1.75:
            now += 0.067
            self.lead.look(third, now)
        self.assertTrue(self.lead.leading())
        end = view(330, 120)
        for _ in range(2):
            now += 0.067
            self.lead.look(end, now)
        self.assertAlmostEqual(self.ahead_x(now), 0.0, delta=0.4)

    def test_nothing_is_held_before_the_picture_can_show_the_turn(self) -> None:
        # Before PICTURE_SOONEST_S the picture cannot show the press: a
        # picture that changes is the room, not the turn (#238 review).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        for now in (0.03, 0.07, 0.11):
            self.lead.look(self.base, now)
        self.assertTrue(self.lead.look(view(310, 120), 0.14))

    def test_a_turn_at_the_camera_s_quickest_is_held(self) -> None:
        # The camera's turn reaches the PC 0.15 s after the send at the
        # soonest, and the PC draws it about 30-70 ms later: a turning
        # picture at 0.17 s is held too (#270).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        for now in (0.05, 0.1):
            self.lead.look(self.base, now)
        self.assertFalse(self.lead.look(view(310, 120), 0.17))

    def test_a_turn_that_shows_soon_after_the_press_is_held(self) -> None:
        # The camera's turn reaches the PC 0.15 to 0.27 s after the send,
        # and the decoder gives each frame out as it comes (#258): its
        # blurred pictures are held then too, not from 0.8 s only.
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        for now in (0.07, 0.13, 0.2):
            self.lead.look(self.base, now)
        self.assertFalse(self.lead.look(view(310, 120), 0.27))

    def test_a_second_turn_is_held_after_a_long_one(self) -> None:
        # A turn longer than the hold is shown as it comes; once the
        # picture is still again, the next turn is held again.
        self.lead.press(0.0, 3.0, (-60.0, 0.0), self.base)
        for now in (0.9, 0.95, 1.0):
            self.lead.look(self.base, now)
        now = 1.0
        for k in range(1, 12):
            now = 1.0 + 0.067 * k
            self.lead.look(view(300 + 10 * k, 120), now)
        still = view(410, 120)
        for _ in range(3):
            now += 0.067
            self.lead.look(still, now)
        now += 0.067
        self.assertFalse(self.lead.look(view(420, 120), now))

    def test_after_a_hold_a_match_needs_no_margin(self) -> None:
        # The first still picture after a hold surely moved: the best
        # match counts even if only a little better, past the end or off
        # the start (#238 review: unplaced, it was shown 333 px off).
        from unittest import mock

        import mipc_local.lead as lead_module

        # The start costs 10.4, the path's end 10, further on `beyond`:
        # each only a little better than the one before it.
        def costs(beyond: float):
            return lambda _a, _b, dx, dy: (
                10.4 if dx == 0 else 10.0 if dx == -6 else beyond if dx < -6 else 12.0
            )

        for beyond, seen_past in ((9.5, True), (10.5, False)):
            with self.subTest(beyond=beyond):
                self.lead = Lead()
                self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
                for now in (0.9, 0.95, 1.0):
                    self.lead.look(self.base, now)
                self.assertFalse(self.lead.look(view(330, 120), 1.07))
                with mock.patch.object(lead_module, "_cost", costs(beyond)), mock.patch.object(
                    lead_module, "subpixel", lambda _a, _b, dx, dy: (dx, dy)
                ), mock.patch.object(lead_module, "_cells", lambda _a, _b: [0.0] * 9):
                    self.assertTrue(self.lead.look(view(330, 120), 1.14))
                self.assertEqual(self.lead.past > 0, seen_past)
                self.assertGreater(self.lead.seen, 0.0)

    def test_a_short_press_is_let_go_when_its_own_picture_is_due(self) -> None:
        # The first press turned a third of its guess; a second is queued
        # far behind it. Once the first one's picture is due and still,
        # that press is let go; the second keeps its lead (#235).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        self.lead.press(1.5, 0.1, (-6.0, 0.0), None, now=0.05)
        frame = view(310, 120)
        now = 0.9
        while now < 0.1 + PICTURE_LAG_S - 0.1:
            now += 0.067
            self.lead.look(frame, now)
        self.assertEqual(len(self.lead.moves), 2)
        while now < 0.1 + PICTURE_LAG_S + 0.1:
            now += 0.067
            self.lead.look(frame, now)
        self.assertEqual(len(self.lead.moves), 1)
        self.assertTrue(self.lead.leading())

    def test_a_new_path_from_a_press_has_not_shown_its_turn(self) -> None:
        # A press while the picture is past the end, the motor done: the
        # path starts again from that picture, and nothing of the new
        # press has shown yet, so it is not due by the old one (#238 review).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        for now in (0.9, 0.95, 1.0):
            self.lead.look(self.base, now)
        far = view(340, 120)
        self.lead.look(far, 1.07)
        self.lead.look(far, 1.14)
        self.assertTrue(self.lead.shown)
        self.lead.press(1.2, 0.1, (-6.0, 0.0), far)
        self.assertFalse(self.lead.shown)
        now = 1.2
        while now < 1.3 + PICTURE_LAG_S + SEEN_HOLD_S + 0.2:
            now += 0.067
            self.lead.look(far, now)
        self.assertTrue(self.lead.leading())

    def test_a_press_while_a_picture_is_held_starts_from_the_shown_one(self) -> None:
        # The picture landed past the guess, then starts turning on: that
        # picture is held. A press now starts from the picture last shown,
        # whose place along the path is known, not the held one (#237).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        for now in (0.5, 0.6, 0.7):
            self.lead.look(self.base, now)
        landed = view(340, 120)
        self.assertFalse(self.lead.look(landed, 1.0))
        self.assertTrue(self.lead.look(landed, 1.07))
        self.assertGreater(self.lead.past, 0.0)
        turning = view(350, 120)
        self.assertFalse(self.lead.look(turning, 1.14))
        self.lead.press(1.15, 0.1, (-6.0, 0.0), turning, now=1.15)
        for now in (1.21, 1.28):
            self.lead.look(turning, now)
        # A second later the picture shows the press: 6 px on from where
        # the picture had landed, as guessed, so the lead is all taken back.
        end = view(370, 120)
        self.assertFalse(self.lead.look(end, 2.2))
        self.assertTrue(self.lead.look(end, 2.27))
        self.assertAlmostEqual(self.ahead_x(2.27), 0.0, delta=0.4)

    def test_while_steady_no_picture_is_held_back(self) -> None:
        # A button held down: the turn's pictures are shown as they come,
        # from the first (#278). The lead ending forgets it.
        self.lead.press(0.0, 2.0, (-40.0, 0.0), self.base)
        self.lead.steady = True
        for now in (0.5, 0.6, 0.7):
            self.lead.look(self.base, now)
        for k in range(1, 16):
            now = 1.0 + 0.067 * k
            self.assertTrue(self.lead.look(view(300 + 10 * k, 120), now), k)
        self.lead.clear()
        self.assertFalse(self.lead.steady)

    def test_a_held_diagonal_whose_tilt_turns_short_does_not_run_ahead(self) -> None:
        # Held up-right, a piece of 6 thumbnail px each way every 0.15 s: the
        # camera turned the pan but half the tilt, and none with the tilt at
        # its end. The picture lies off the path; looked for along the path
        # only, it was not found and the lead ran on (#284). It leads until
        # the picture first shows the turn; then the camera's frames are
        # shown as they come, and the shown view never goes back.
        for share in (0.5, 0.0):
            with self.subTest(tilt=share):
                lead = Lead()
                pressed, now, frame = 0, 0.0, view(300, 200)
                shown_before, most_back, most_ahead = 0.0, 0.0, 0.0
                last, most_step_back = None, 0.0
                while now < 2.5:
                    if pressed < 9 and now >= 0.15 * pressed:
                        lead.steady = True
                        lead.press(0.15 * pressed, 0.15, (-6.0, 6.0), frame, now)
                        pressed += 1
                    # The camera's picture: 40 px a second of pan from
                    # 0.25 s after the first press, ``share`` of it in tilt.
                    pan = min(6.0 * pressed, max(0.0, 40.0 * (now - 0.25)))
                    tilt = round(5 * pan * share) / 5
                    frame = view(300 + round(5 * pan), 200 - round(5 * tilt))
                    if lead.leading():
                        lead.look(frame, now)
                    ahead = lead.ahead(now)
                    most_ahead = max(most_ahead, -ahead[0], ahead[1])
                    shown = pan - ahead[0]
                    most_back = max(most_back, shown_before - shown)
                    shown_before = max(shown_before, shown)
                    # The tilt the lead added and the camera did not turn
                    # slides out; it does not jump out in one frame (#284
                    # review).
                    if last is not None:
                        most_step_back = max(most_step_back, last[0] - shown, last[1] - (tilt + ahead[1]))
                    last = (shown, tilt + ahead[1])
                    now += 0.067
                self.assertLess(most_ahead, 12.0)
                self.assertLess(most_back, 2.0)
                self.assertLess(most_step_back, 2.0)
                self.assertFalse(lead.active())

    def test_another_way_after_a_held_diagonal_is_led(self) -> None:
        # A held diagonal whose picture showed the turn is no longer led. A
        # press another way before that lead ends gets its own lead at once,
        # not that one's none (#284).
        start = view(300, 200)
        self.lead.steady = True
        self.lead.press(0.0, 0.15, (-6.0, 6.0), start)
        for now in (0.2, 0.27):
            self.lead.look(start, now)
        # The pan turned; the tilt, at its end, did not.
        turned = view(330, 200)
        for now in (0.4, 0.47, 0.54):
            self.lead.look(turned, now)
        # The tilt it led is glided out from where it was shown.
        self.assertAlmostEqual(self.lead.ahead(0.41)[1], 6.0, delta=0.5)
        self.assertEqual(self.lead.ahead(0.85), (0.0, 0.0))
        self.lead.press(0.85, 0.1, (-6.0, 0.0), turned, 0.85)
        self.assertAlmostEqual(self.ahead_x(0.9), -3.0, delta=0.01)
        self.assertTrue(self.lead.steady)

    def _held_diagonal_shown(self) -> Lead:
        """Held up-right, its picture has shown the turn: no lead left."""
        lead = Lead()
        start = view(300, 200)
        lead.steady = True
        lead.press(0.0, 0.15, (-6.0, 6.0), start)
        for now in (0.2, 0.27):
            lead.look(start, now)
        lead.look(view(315, 185), 0.34)
        self.assertEqual(lead._lead_now(0.34), (0.0, 0.0))
        return lead

    def test_a_click_after_a_held_diagonal_is_led(self) -> None:
        # A click (Viewer.step says so) the same way, or another diagonal
        # way, while that lead still runs: led as a click is, from a lead of
        # its own (#284 review).
        for shift in ((-6.0, 6.0), (6.0, 6.0)):
            with self.subTest(shift=shift):
                lead = self._held_diagonal_shown()
                here = view(315, 185)
                # After the hold's own glide is over.
                lead.click(1.0)
                lead.press(1.0, 0.1, shift, here, 1.0)
                fresh = Lead()
                fresh.press(1.0, 0.1, shift, here, 1.0)
                self.assertEqual(lead.ahead(1.05), fresh.ahead(1.05))
                # Its picture half way: the other half stays led.
                half = view(315 - round(2.5 * shift[0]), 185 - round(2.5 * shift[1]))
                for now in (1.5, 1.5 + GLIDE_S + 0.05):
                    lead.look(half, now)
                    fresh.look(half, now)
                    for a, b in zip(lead.ahead(now), fresh.ahead(now)):
                        self.assertAlmostEqual(a, b, delta=0.01)

    def test_a_click_leaves_any_other_lead_as_it_was(self) -> None:
        # A held pan's tail: a click goes out into it as before, held mark
        # and all (#284 review).
        self.lead.steady = True
        self.lead.press(0.0, 0.2, (-12.0, 0.0), self.base)
        self.lead.click(0.1)
        self.assertTrue(self.lead.leading())
        self.assertTrue(self.lead.steady)
        self.assertAlmostEqual(self.ahead_x(0.1), -6.0, delta=0.01)

    def test_a_held_diagonal_s_first_show_after_held_frames_stays_put(self) -> None:
        # A hold's first press is a step: its turning frames are held back
        # (#237) until the first held piece marks the lead steady. At the
        # first show the shown view stays where it was: the move is from
        # the picture shown last, not from the last one held back (#284
        # review).
        lead = Lead()
        start = view(300, 200)
        lead.press(0.0, 0.3, (-12.0, 12.0), start, 0.0)
        for now in (0.1, 0.17):
            lead.look(start, now)
        for k, now in enumerate((0.23, 0.3, 0.37)):
            frame = view(300 + 10 * (k + 1), 200 - 10 * (k + 1))
            self.assertFalse(lead.look(frame, now))
        lead.steady = True
        lead.press(0.3, 0.15, (-6.0, 6.0), None, 0.4)
        before = -lead.ahead(0.44)[0]
        self.assertTrue(lead.look(view(340, 160), 0.44))
        self.assertEqual(lead._lead_now(0.44), (0.0, 0.0))
        # Shown: the picture's pan (8 px) plus what the lead and glide add.
        self.assertAlmostEqual(8.0 - lead.ahead(0.44)[0], before, delta=0.5)

    def test_a_held_piece_after_the_picture_passed_the_end_stays_held(self) -> None:
        # Held right: the picture shows past the end, the motor is done, and
        # the next piece goes out. The path it showed is cut, all of it, and
        # the piece leads on, still held (#284 review).
        self.lead.steady = True
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        self.lead.look(view(336, 120), 1.0)
        self.assertGreater(self.lead.past, 0.0)
        self.lead.steady = True
        self.lead.press(1.1, 0.1, (-6.0, 0.0), view(336, 120), 1.1)
        self.assertTrue(self.lead.leading())
        self.assertTrue(self.lead.steady)

    def _held_unmatched(
        self, shift: tuple[float, float], pieces: int = 10
    ) -> tuple[float, Lead]:
        """A button held 1.5 s, a piece every 0.15 s, in a view where no
        frame matches (a dark one): the frames turn, every shift costs the
        same. With one piece, a click whose turn lasts 1.5 s. The most the
        lead added, in thumbnail px."""
        from unittest import mock

        lead = Lead()
        start = view(300, 200)
        lead.press(0.0, 0.15 * 10 / pieces, (shift[0] * 10 / pieces, shift[1] * 10 / pieces), start, 0.0)
        most, now, pressed, k = 0.0, 0.0, 1, 0
        with mock.patch("mipc_local.lead._cost", return_value=20.0):
            while now < 1.5:
                if now >= 0.15 * pressed and pressed < pieces:
                    lead.steady = True
                    lead.press(0.15 * pressed, 0.15, shift, None, now)
                    pressed += 1
                # Still frames first, then the turn shows from 0.25 s.
                if now >= 0.25:
                    k += 1
                frame = view(300 + 7 * k, 200 - round(7 * k * abs(shift[1]) / 6))
                lead.look(frame, now)
                most = max(most, math.hypot(*lead.ahead(now)))
                now = round(now + 0.067, 3)
        return most, lead

    def test_a_held_straight_turn_in_a_dark_view_does_not_run_on(self) -> None:
        # The frames turn but match nowhere: the lead grew on the motor's
        # timing alone, to the cap (#286). Each turning frame shows at least
        # what the motor turned 0.3 s before it: the lead is that much, and
        # what the motor turns until the next frame.
        most, _ = self._held_unmatched((-6.0, 0.0))
        self.assertLessEqual(most, 6.0 / 0.15 * (0.3 + 0.067) + 0.01)

    def test_a_long_click_in_a_dark_view_does_not_run_on(self) -> None:
        # A click turning 1.5 s: its frames are held back HOLD_MOST_S, then
        # shown as they come, and from then on as for a held button (#286).
        most, lead = self._held_unmatched((-6.0, 0.0), pieces=1)
        self.assertFalse(lead.steady)
        self.assertLessEqual(lead.ahead(1.4)[0] * -1, 6.0 / 0.15 * (0.3 + 0.067) + 0.01)

    def test_a_lead_placed_only_by_the_timing_says_no_place(self) -> None:
        # In a dark view the timing places the picture, not a match: where
        # it lay is not known, for the room (#290 review).
        _, lead = self._held_unmatched((-6.0, 0.0))
        self.assertTrue(lead.shown)
        lead.ahead(60.0)
        self.assertFalse(lead.leading())
        self.assertIsNone(lead.ended_shift)

    def test_a_held_diagonal_in_a_dark_view_stops_leading_as_it_turns(self) -> None:
        # Its first turning frame ends its lead, matched or not (#286).
        most, lead = self._held_unmatched((-6.0, 6.0))
        self.assertEqual(lead._lead_now(1.4), (0.0, 0.0))
        self.assertLessEqual(most, math.hypot(6.0, 6.0) / 0.15 * 0.3 + 0.01)

    def _answered_late(
        self, late_piece: int, late: float, held: bool = True, dark: bool = False
    ) -> tuple[float, float, float]:
        """A pan at 40 px a second of picture, as a 1.5 s click or held with
        a piece every 0.15 s. Piece ``late_piece`` is answered ``late`` s
        after its send; the camera holds it unturned until then, and nothing
        else goes out meanwhile (#274). ``dark``: no frame matches. The worst
        one-frame move back of the shown view, the most the lead added, and
        the most the shown view came back from its furthest, in px."""
        from contextlib import nullcontext
        from unittest import mock

        lead = Lead()
        pieces = 10 if held else 1
        each = 1.5 / pieces
        sends = []
        at = 0.0
        for k in range(pieces):
            sends.append(at)
            at += each if k != late_piece else late + each
        # The picture's pan: each piece turns over its own time, from its
        # answer when it was late, and shows 0.25 s later.
        def pan(now: float) -> float:
            done = 0.0
            for k, sent in enumerate(sends):
                begin = sent + (late if k == late_piece else 0.0) + 0.25
                done += 60.0 / pieces * min(1.0, max(0.0, (now - begin) / each))
            return done

        now, before, worst, most, pressed = 0.0, None, 0.0, 0.0, 0
        furthest, back = -math.inf, 0.0
        shown = 0.0
        # The answer comes back while the lead already shows the press.
        answer_at: float | None = None
        with mock.patch("mipc_local.lead._cost", return_value=20.0) if dark else nullcontext():
            while now < max(4.0, late + 3.0):
                while pressed < pieces and now >= sends[pressed]:
                    if pressed:
                        lead.steady = held
                    # The others come back at once (#292).
                    waits = pressed == late_piece
                    lead.press(
                        sends[pressed], each, (-60.0 / pieces, 0.0), view(300, 200), sends[pressed], waiting=waits
                    )
                    if waits:
                        answer_at = sends[pressed] + late
                    pressed += 1
                if answer_at is not None and now >= answer_at:
                    lead.answered(answer_at)
                    answer_at = None
                seen = pan(now)
                frame = view(300 + round(5 * seen), 200)
                if not lead.leading() or lead.look(frame, now):
                    shown = round(5 * seen) / 5
                ahead = -lead.ahead(now)[0]
                most = max(most, ahead)
                if before is not None and now > 0.2:
                    worst = max(worst, before - (shown + ahead))
                    back = max(back, furthest - (shown + ahead))
                before = shown + ahead
                furthest = max(furthest, before)
                now = round(now + 0.067, 3)
        return worst, most, back

    def test_a_press_answered_late_is_led_from_its_answer(self) -> None:
        # The camera holds a move unturned until it answers (#274). A click,
        # a hold's first piece or one in the middle, answered 0.6 to 2 s
        # late: the view never goes back by the timing (#287 review).
        for held, piece in ((False, 0), (True, 0), (True, 4)):
            for late in (0.6, 2.0):
                with self.subTest(held=held, piece=piece, late=late):
                    worst, _, _ = self._answered_late(piece, late, held)
                    self.assertLess(worst, 1.5)

    def test_a_press_answered_after_the_leads_timing_is_not_given_up(self) -> None:
        # Answered 2.9 and 4.5 s late, as on the owner's camera: past
        # PICTURE_LAG_S and LEAD_MAX_S. The lead waits for the answer: the
        # view does not slide back, then forward once the camera turns (#292).
        for held, piece in ((False, 0), (True, 0), (True, 4)):
            for late in (2.9, 4.5):
                with self.subTest(held=held, piece=piece, late=late):
                    # Not even slowly: a glide back is under 1.5 px a frame.
                    _, _, back = self._answered_late(piece, late, held)
                    self.assertLess(back, 1.5)

    def test_a_press_still_waiting_for_its_answer_keeps_its_lead(self) -> None:
        # Past its timing while the send is out; once back, it is timed from
        # the answer and ends as any press does (#292).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base, 0.0, waiting=True)
        self.assertAlmostEqual(self.lead.ahead(5.0)[0], -6.0, delta=0.01)
        self.lead.answered(5.0)
        self.assertIsNone(self.lead._waiting)
        self.assertEqual(self.lead.moves[-1].start, 5.0)
        self.assertAlmostEqual(self.lead.ahead(5.05)[0], -6.0, delta=0.01)
        self.lead.ahead(5.0 + 0.1 + LEAD_MAX_S + 0.01)
        self.assertFalse(self.lead.leading())

    def test_a_press_never_answered_glides_out(self) -> None:
        # The send fails at the PC's 8 s timeout: the lead has glided out by
        # then, not jumped back (#293 review).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base, 0.0, waiting=True)
        end = 0.1 + ANSWER_MOST_S
        self.assertAlmostEqual(self.lead.ahead(end)[0], -6.0, delta=0.01)
        self.assertAlmostEqual(self.lead.ahead(end + 0.02)[0], -6.0, delta=0.1)
        self.assertFalse(self.lead.leading())
        self.assertEqual(self.lead.ahead(8.0), (0.0, 0.0))

    def test_an_answer_on_time_leaves_the_timing(self) -> None:
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base, 0.0, waiting=True)
        self.lead.answered(0.15, late=False)
        self.assertIsNone(self.lead._waiting)
        self.assertEqual(self.lead.moves[-1].start, 0.0)
        self.lead.ahead(0.1 + LEAD_MAX_S + 0.01)
        self.assertFalse(self.lead.leading())

    def test_a_piece_awaiting_its_answer_is_not_taken_as_turned(self) -> None:
        # A turning frame (a lamp, say) while a held piece's send is out, in
        # a dark view: the floor takes the piece before it as turned, not
        # that one, so the view does not go back by it (#289, #292).
        from unittest import mock

        lead = Lead()
        lead.steady = True
        lead.press(0.0, 0.1, (-6.0, 0.0), view(300, 200), 0.0)
        lead.press(0.1, 0.1, (-6.0, 0.0), None, 0.1, waiting=True)
        with mock.patch("mipc_local.lead._cost", return_value=20.0):
            lead.look(view(300, 200), 0.5)
            lead.look(view(300, 200), 0.55)
            lead.look(view(340, 200), 0.6)
        # The first is shown and cut from the path; the waiting one is led.
        self.assertEqual([m is lead._waiting for m in lead.moves], [True])
        self.assertAlmostEqual(lead.ahead(0.6)[0], -6.0, delta=0.01)

    def test_what_a_late_answer_kept_shown_moves_with_the_path(self) -> None:
        # Two held pieces, the second answered late: the lead keeps showing
        # both. Once the picture shows the first, the path is cut, and a
        # third piece after it is led by its own timing, not counted as
        # shown already (#287 review).
        self.lead.steady = True
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base, 0.0)
        self.lead.press(0.1, 0.1, (-6.0, 0.0), None, 0.1, waiting=True)
        self.lead.answered(0.6)
        self.assertAlmostEqual(self.lead._lead_now(0.6)[0], -12.0, delta=0.01)
        self.lead.look(view(330, 120), 0.65)
        self.assertEqual(len(self.lead.moves), 1)
        self.lead.press(0.7, 0.1, (-6.0, 0.0), None, 0.7)
        self.assertAlmostEqual(self.lead._lead_now(0.7)[0], -6.0, delta=0.01)

    def test_a_late_first_answer_in_a_dark_view_does_not_run_on(self) -> None:
        # Its pieces after it go out on time: the lead stays within what the
        # motor turns in 0.3 s and a frame (#287 review).
        for late in (0.5, 1.0, 2.0):
            with self.subTest(late=late):
                _, most, _ = self._answered_late(0, late, dark=True)
                self.assertLessEqual(most, 6.0 / 0.15 * (0.3 + 0.067) + 0.01)

    def test_a_held_diagonal_shown_to_its_end_forgets_it(self) -> None:
        # The picture shows past the end before the motor's timing: every
        # move is cut, and the lead ends with no lead left behind for the
        # next press (#284 review).
        lead = Lead()
        start = view(300, 200)
        lead.steady = True
        lead.press(0.0, 0.15, (-6.0, 6.0), start, 0.0)
        lead.press(0.15, 0.15, (-6.0, 6.0), start, 0.1)
        for now in (0.16, 0.2):
            lead.look(start, now)
        lead.look(view(315, 185), 0.24)
        end = view(365, 135)
        lead.look(end, 0.28)
        self.assertFalse(lead.leading())
        # The held mark goes with it: a click however much later is a click.
        self.assertFalse(lead.steady)
        lead.press(60.0, 0.1, (-6.0, 0.0), end, 60.0)
        self.assertAlmostEqual(lead.ahead(60.05)[0], -3.0, delta=0.01)

    def test_a_go_s_last_turn_is_not_a_held_diagonal_s_turn(self) -> None:
        # A Go's last piece still shows, pan only, when a held up-right
        # starts: the camera is free from 0.3 s, and the hold's own turn
        # shows from 0.75 s. Until its turn can show, the picture is where
        # it starts from; it keeps its lead until then (#284 review).
        lead = Lead()
        start = view(300, 200)
        lead.press(0.3, 0.15, (-6.0, 6.0), start, 0.0)
        pressed, now = 0, 0.0
        while now < 1.2:
            if now >= 0.4 + 0.15 * pressed and pressed < 3:
                lead.steady = True
                lead.press(0.45 + 0.15 * pressed, 0.15, (-6.0, 6.0), None, now)
                pressed += 1
            go = min(15, round(75 * now))
            turn = max(0, min(120, round(200 * (now - 0.75))))
            lead.look(view(300 + go + turn, 200 - turn), now)
            if 0.5 <= now < 0.75:
                self.assertNotEqual(lead._lead_now(now), (0.0, 0.0), now)
            now = round(now + 0.067, 3)

    def test_a_diagonal_press_not_held_is_led_as_before(self) -> None:
        # Only a held diagonal stops leading (#284): a click's picture shown
        # half way leaves half its lead, which stays.
        self.lead.press(0.0, 0.1, (-6.0, 6.0), view(300, 200))
        self.lead.look(view(315, 185), 1.0)
        for now in (1.0, 1.0 + GLIDE_S + 0.05):
            x, y = self.lead.ahead(now)
            self.assertAlmostEqual(x, -3.0, delta=0.4)
            self.assertAlmostEqual(y, 3.0, delta=0.4)

    def test_a_turn_longer_than_the_hold_is_shown_as_it_comes(self) -> None:
        # A long turn is held HOLD_MOST_S at most, then every picture is
        # shown, not one each HOLD_MOST_S (#237).
        self.lead.press(0.0, 2.0, (-40.0, 0.0), self.base)
        for now in (0.5, 0.6, 0.7):
            self.lead.look(self.base, now)
        shown = []
        for k in range(1, 16):
            now = 1.0 + 0.067 * k
            shown.append((now, self.lead.look(view(300 + 10 * k, 120), now)))
        first = next(now for now, ok in shown if ok)
        self.assertGreaterEqual(first - shown[0][0], HOLD_MOST_S - 0.01)
        self.assertLess(first - shown[0][0], HOLD_MOST_S + 0.07)
        self.assertTrue(all(ok for now, ok in shown if now >= first))

    def test_a_lead_does_not_end_while_its_picture_still_turns(self) -> None:
        # The camera turned on past the search's reach: the picture matches
        # nothing further, but it still turns, so the lead does not end
        # and glide on top of that turn (#236).
        self.lead.press(0.0, 0.5, (-30.0, 0.0), self.base)
        for now in (0.6, 0.65, 0.7):
            self.lead.look(self.base, now)
        now = 1.0
        for k in range(1, 21):
            now = 1.0 + 0.067 * k
            self.lead.look(view(300 + 25 * k, 120), now)
        self.assertAlmostEqual(self.lead.past, PAST_MOST, delta=0.5)
        # Long enough for both ends: a picture at the end, or one stopped.
        self.assertGreater(now - self.lead.seen_at, SEEN_HOLD_S)
        self.assertTrue(self.lead.leading())
        end = view(300 + 25 * 20, 120)
        for k in range(1, 5):
            self.lead.look(end, now + 0.067 * k)
        self.assertFalse(self.lead.leading())

    def test_queued_presses_that_turned_short_end_once_their_picture_is_due(self) -> None:
        # Four queued presses that each turned 0.8 times the guess: once
        # the last one's picture is due and the picture stays, the lead
        # ends, not LEAD_MAX_S later (#235).
        for i in range(4):
            self.lead.press(0.1 * i, 0.1, (-6.0, 0.0), self.base if i == 0 else None)
        now = 0.5
        for k in range(1, 5):
            frame = view(300 + 24 * k, 120)
            for _ in range(3):
                now += 0.067
                self.lead.look(frame, now)
        while self.lead.leading() and now < 0.1 + LEAD_MAX_S:
            now += 0.067
            self.lead.look(frame, now)
        self.assertFalse(self.lead.leading())
        self.assertLess(now, 0.1 + LEAD_MAX_S)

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

    def test_the_shown_picture_is_placed_across_newer_anchors(self) -> None:
        # A long turn is matched from newer anchors on the way; where the
        # shown picture lies from the first one is kept, for the room beside
        # it (#288).
        self.lead.press(0.0, 1.0, (-60.0, 0.0), self.base)
        for k in range(1, 8):
            self.lead.look(view(300 + 30 * k, 120), 1.0 + 0.1 * k)
            self.assertAlmostEqual(self.lead.shown_shift()[0], -6.0 * k, delta=1.0)
        self.assertLess(self.lead._total(), 60.0 - 6.0)

    def test_a_lead_that_ends_says_where_its_picture_lay(self) -> None:
        # For the room: where the picture showed the turn, or nothing when it
        # never did (#290 review).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), self.base)
        started = self.lead.started
        turned = view(330, 120)
        self.lead.look(turned, 1.0)
        self.lead.look(turned, 1.0 + HOLD)
        self.assertFalse(self.lead.leading())
        self.assertAlmostEqual(self.lead.ended_shift[0], -6.0, delta=0.4)
        unseen = Lead()
        unseen.press(0.0, 0.1, (-6.0, 0.0), self.base)
        unseen.ahead(0.1 + LEAD_MAX_S + 0.01)
        self.assertFalse(unseen.leading())
        self.assertIsNone(unseen.ended_shift)
        self.lead.press(2.0, 0.1, (-6.0, 0.0), turned)
        self.assertEqual(self.lead.started, started + 1)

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

    def test_a_press_another_way_while_the_motor_turns_does_not_jump(self) -> None:
        # The picture is past the end and the motor still turns. A press
        # sideways, or back, glides what is past the end out; the shown
        # picture does not jump by it. Back is also not the same way: it is
        # not counted as seen along its path (#236).
        for shift in ((0.0, -4.0), (6.0, 0.0)):
            with self.subTest(shift=shift):
                self.lead = Lead()
                self.lead.press(0.0, 2.0, (-6.0, 0.0), self.base)
                self.lead.look(view(345, 120), 1.0)
                self.assertGreater(self.lead.past, 0.0)
                before = self.lead.ahead(1.0)
                self.lead.press(2.0, 0.1, shift, None, now=1.0)
                after = self.lead.ahead(1.0)
                self.assertAlmostEqual(after[0], before[0], delta=0.1)
                self.assertAlmostEqual(after[1], before[1], delta=0.1)
                self.assertEqual(self.lead.past, 0.0)
                shown = [self.lead.ahead(1.0 + i / 30) for i in range(20)]
                steps = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(shown, shown[1:])]
                self.assertLess(max(steps), 0.6)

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

    def test_a_press_after_a_lead_that_ran_out_while_holding_is_led(self) -> None:
        # The stream stalls while a turning picture is held, and the lead
        # runs out: the next press must still lead, from its own picture
        # (#243; without the hold's reset it took no picture at all).
        self.lead.press(0.0, 0.1, (-6.0, 0.0), view(300, 120))
        for now in (0.5, 0.6, 0.9, 1.0):
            self.lead.look(view(300, 120), now)
        self.assertFalse(self.lead.look(view(318, 120), 1.07))
        for now in (2.0, 2.7, 3.0):
            self.lead.ahead(now)
        self.assertFalse(self.lead.leading())
        self.lead.press(4.0, 0.1, (-6.0, 0.0), view(330, 120))
        self.assertTrue(self.lead.leading())
        self.assertIsNotNone(self.lead.anchor)
        self.assertLess(self.lead.ahead(4.05)[0], -1.0)


class TurnTimerTests(unittest.TestCase):
    """A move's time stop to stop, from the frames (#280)."""

    def feed(self, timer, frames):
        for now, picture in frames:
            timer.feed(picture, now)

    def still(self, t0, t1, x=300, gap=1 / 15):
        n = round((t1 - t0) / gap)
        return [(t0 + k * gap, view(x, 120)) for k in range(n)]

    def turn(self, t0, t1, x0=300, per_frame=8, gap=1 / 15):
        n = round((t1 - t0) / gap)
        return [(t0 + k * gap, view(x0 + per_frame * (k + 1), 120)) for k in range(n)]

    def test_first_to_last_turning_frame_plus_one(self) -> None:
        from mipc_local.lead import TurnTimer

        timer = TurnTimer()
        frames = self.still(0.0, 0.3) + self.turn(0.3, 2.3)
        end = frames[-1][1]
        frames += [(2.3 + k / 15, end) for k in range(8)]
        self.feed(timer, frames)
        self.assertAlmostEqual(timer.seconds(), 2.0, delta=0.02)

    def test_the_picture_settling_after_the_stop_is_not_the_turn(self) -> None:
        # After the stop the picture sharpens: it changes a little more
        # than a still one. That once counted 0.4 to 0.7 s too long.
        from mipc_local.lead import TurnTimer

        timer = TurnTimer()
        frames = self.still(0.0, 0.3) + self.turn(0.3, 2.3)
        end = frames[-1][0]
        x = 300 + 8 * 30
        # A shift of one world pixel each frame: more than still, far less
        # than turning.
        frames += [(end + k / 15, view(x + (k % 2), 120)) for k in range(1, 8)]
        self.feed(timer, frames)
        self.assertAlmostEqual(timer.seconds(), 2.0, delta=0.02)

    def test_a_turn_seen_only_in_part_has_no_time(self) -> None:
        # A plain view shows a turn only now and then: no time from it.
        from mipc_local.lead import TurnTimer

        timer = TurnTimer()
        frames = self.still(0.0, 0.3)
        # Only every third frame differs from the one before.
        for k in range(30):
            frames.append((0.3 + k / 15, view(300 + 24 * (k // 3), 120)))
        self.feed(timer, frames)
        self.assertIsNone(timer.seconds())

    def test_frames_that_reach_the_pc_in_pairs_time_the_same(self) -> None:
        from mipc_local.lead import TurnTimer

        timer = TurnTimer()
        frames = self.still(0.0, 0.3) + self.turn(0.3, 2.3)
        end = frames[-1][1]
        frames += [(2.3 + k / 15, end) for k in range(8)]
        # Every other frame arrives with the next, 3 ms before it.
        paired = [(now + (1 / 15 - 0.003 if k % 2 == 0 else 0.0), picture) for k, (now, picture) in enumerate(frames)]
        self.feed(timer, paired)
        self.assertAlmostEqual(timer.seconds(), 2.0, delta=2 / 15)

    def test_a_timer_started_inside_the_turn_has_no_time(self) -> None:
        # No still frame before the turn: it cannot tell turning from
        # still, so it gives no time, not a short one (#281 review).
        from mipc_local.lead import TurnTimer

        timer = TurnTimer()
        frames = self.turn(0.0, 2.0)
        end = frames[-1][1]
        frames += [(2.0 + k / 15, end) for k in range(8)]
        self.feed(timer, frames)
        self.assertIsNone(timer.seconds())

    def test_a_change_in_the_room_after_the_stop_is_not_the_turn(self) -> None:
        # After STILL_AFTER still frames the turn is over: someone walking
        # through before the settle does not lengthen it (#281 review).
        from mipc_local.lead import TurnTimer

        timer = TurnTimer()
        timer.sent_all(0.0)
        frames = self.still(0.0, 0.3) + self.turn(0.3, 2.3)
        end = frames[-1][1]
        frames += [(2.3 + k / 15, end) for k in range(6)]
        frames += self.turn(2.7, 3.0, x0=300 + 8 * 30)
        self.feed(timer, frames)
        self.assertAlmostEqual(timer.seconds(), 2.0, delta=0.02)

    def test_a_pause_while_pieces_go_out_is_part_of_the_move(self) -> None:
        # One piece answered late: the camera stands a moment mid-move.
        # That is the move's own time, not its end, or the speed reads
        # high (#281 re-review).
        from mipc_local.lead import TurnTimer

        timer = TurnTimer()
        frames = self.still(0.0, 0.3) + self.turn(0.3, 1.3)
        mid = frames[-1][1]
        frames += [(1.3 + k / 15, mid) for k in range(6)]
        for now, picture in frames:
            timer.feed(picture, now)
        # The last piece goes out; the rest of the turn, then still.
        timer.sent_all(1.7)
        rest = self.turn(1.7, 2.7, x0=300 + 8 * 15)
        end = rest[-1][1]
        rest += [(2.7 + k / 15, end) for k in range(8)]
        self.feed(timer, rest)
        self.assertAlmostEqual(timer.seconds(), 2.4, delta=0.02)

    def test_still_frames_before_the_turn_do_not_end_it(self) -> None:
        # The picture shows the turn 0.2 to 0.4 s after the send: the still
        # frames before it are not the turn's end (#281 re-review).
        from mipc_local.lead import TurnTimer

        timer = TurnTimer()
        timer.sent_all(0.0)
        # Six still frames after the send's picture is due, then the turn.
        frames = self.still(0.0, 0.7) + self.turn(0.7, 2.7)
        end = frames[-1][1]
        frames += [(2.7 + k / 15, end) for k in range(8)]
        self.feed(timer, frames)
        self.assertAlmostEqual(timer.seconds(), 2.0, delta=0.02)

    def test_no_turn_no_time(self) -> None:
        from mipc_local.lead import TurnTimer

        timer = TurnTimer()
        self.feed(timer, self.still(0.0, 2.0))
        self.assertIsNone(timer.seconds())


if __name__ == "__main__":
    unittest.main()
