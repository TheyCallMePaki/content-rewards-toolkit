#!/usr/bin/env python3
"""
Tests for speaker detection in src/render.py.

Run:
    ./venv/bin/python -m unittest discover -s tests

WHY IT WORKS THIS WAY

The podcast's two mics are mixed to identical stereo channels, so there
is no per-speaker audio to measure. What is left is face motion: the
camera is fixed, so a box over each face changes more when its owner is
talking or reacting.

Measuring the motion needs ffmpeg. Deciding who is speaking from those
numbers does not, so it lives here as a pure function and is tested on
made-up series instead of on video.

THE STICKINESS RULE

The draft hardcoded `red if r > d * 1.15 else dark`, which quietly made
"dark" the default any time the two were close. That does not generalize
past two speakers, and it means a tie always cuts to the same chair.
Instead the current speaker holds the floor until someone beats them by
the margin -- same intent, no favoured name.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from render import motion_to_timeline  # noqa: E402


def timeline(motion, fps=5, window=2, margin=1.15):
    return motion_to_timeline(motion, fps=fps, window=window, margin=margin)


class WhoeverMovesMoreIsTalking(unittest.TestCase):

    def test_the_animated_speaker_is_picked(self):
        out = timeline({"red": [9.0] * 8, "dark": [1.0] * 8})
        self.assertTrue(all(speaker == "red" for _, speaker in out))

    def test_the_other_one_is_picked_when_they_take_over(self):
        out = timeline({"red": [9.0] * 4 + [1.0] * 4,
                        "dark": [1.0] * 4 + [9.0] * 4})
        self.assertEqual(out[0][1], "red")
        self.assertEqual(out[-1][1], "dark")

    def test_samples_are_stamped_in_seconds(self):
        # 5 fps sampling, 2-frame windows -> a reading every 0.4s.
        out = timeline({"red": [9.0] * 8, "dark": [1.0] * 8})
        self.assertEqual(out[0][0], 0.0)
        self.assertAlmostEqual(out[1][0], 0.4, places=6)


class TheFloorIsHeldUntilSomeoneClearlyTakesIt(unittest.TestCase):

    def test_a_near_tie_does_not_cause_a_cut(self):
        # Both faces moving about equally -- both listening, or the camera
        # caught a shared laugh. Cutting here is a cut on noise.
        out = timeline({"red": [5.0] * 4 + [5.2] * 4,
                        "dark": [5.2] * 4 + [5.0] * 4})
        self.assertEqual(len({speaker for _, speaker in out}), 1)

    def test_a_clear_takeover_does_cause_a_cut(self):
        out = timeline({"red": [5.0] * 4 + [1.0] * 4,
                        "dark": [1.0] * 4 + [5.0] * 4})
        self.assertEqual(len({speaker for _, speaker in out}), 2)

    def test_neither_name_is_favoured_when_they_tie_from_the_start(self):
        # The draft's `else dark` made one chair the default. With three
        # speakers there is no sensible default at all.
        first_of = lambda order: timeline(  # noqa: E731
            {name: [5.0] * 6 for name in order})[0][1]
        self.assertEqual(first_of(["red", "dark"]), "red")
        self.assertEqual(first_of(["dark", "red"]), "dark")


class MoreThanTwoSpeakers(unittest.TestCase):
    """A three-chair panel show. The draft could not express this at all."""

    def test_the_loudest_of_three_is_picked(self):
        out = timeline({"a": [1.0] * 6, "b": [9.0] * 6, "c": [1.0] * 6})
        self.assertTrue(all(speaker == "b" for _, speaker in out))

    def test_each_of_three_gets_the_floor_in_turn(self):
        out = timeline({
            "a": [9.0] * 4 + [1.0] * 4 + [1.0] * 4,
            "b": [1.0] * 4 + [9.0] * 4 + [1.0] * 4,
            "c": [1.0] * 4 + [1.0] * 4 + [9.0] * 4,
        })
        self.assertEqual([speaker for _, speaker in out],
                         ["a", "a", "b", "b", "c", "c"])


class RaggedAndEmptyInput(unittest.TestCase):

    def test_series_of_different_lengths_stop_at_the_shorter_one(self):
        # ffmpeg can return one frame more for one crop than another.
        # Reading past the end would compare a number against nothing.
        out = timeline({"red": [9.0] * 8, "dark": [1.0] * 3})
        self.assertTrue(out)
        self.assertLessEqual(out[-1][0], 3 / 5)

    def test_no_motion_at_all_yields_no_timeline(self):
        # A still frame. plan_shots handles an empty timeline; the point
        # here is that this returns one rather than inventing a speaker.
        self.assertEqual(timeline({"red": [], "dark": []}), [])

    def test_a_single_speaker_needs_no_comparison(self):
        out = timeline({"cam": [3.0] * 6})
        self.assertTrue(all(speaker == "cam" for _, speaker in out))


if __name__ == "__main__":
    unittest.main()
