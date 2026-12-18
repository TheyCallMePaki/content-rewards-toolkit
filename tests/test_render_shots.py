#!/usr/bin/env python3
"""
Tests for the shot planner in src/render.py.

Run:
    ./venv/bin/python -m unittest discover -s tests

WHY THIS EXISTS

This is the part of the render that decides what the viewer actually
sees, and every way it can be wrong is a way that costs a full render to
discover. The draft learned three of them the hard way:

  * a run shorter than the minimum reads as a glitch, not a cut
  * the FIRST run has no earlier shot to merge into, so a clip could open
    on a 0.8s flash -- fixed by handing it forward instead
  * a long single-speaker stretch is the same face for twenty seconds,
    which is where these clips go flat -- hence the periodic wide shot

Planning is kept pure -- a speaker timeline in, a shot list out -- so all
of that is checkable in milliseconds instead of at 35 seconds a render.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from render import Shot, load_layout, plan_shots  # noqa: E402

MIN_SHOT, MAX_SHOT = 2.0, 4.0


def two_speaker_layout():
    return load_layout({
        "source_width": 1920, "source_height": 1080,
        "speakers": {
            "red": {"face_box": "200:200:250:250",
                    "framings": {"med": "crop=608:1080:0:0",
                                 "tight": "crop=470:835:70:63"}},
            "dark": {"face_box": "200:200:1520:250",
                     "framings": {"med": "crop=608:1080:1286:0",
                                  "tight": "crop=470:835:1355:63"}},
        },
        "stack": ["crop=1080:960:0:60", "crop=1080:960:840:60"],
    })


def one_speaker_layout():
    return load_layout({
        "source_width": 1920, "source_height": 1080,
        "speakers": {"cam": {"framings": {"wide": "crop=608:1080:656:0",
                                          "tight": "crop=470:835:725:63"}}},
    })


def timeline(*pairs):
    """(seconds, speaker) samples, exactly as speaker_timeline() emits."""
    return list(pairs)


def steady(speaker: str, length: float, step: float = 0.4):
    """One speaker holding the floor for the whole clip."""
    ticks = int(length / step)
    return [(i * step, speaker) for i in range(ticks)]


def plan(tl, length, kill_at, layout=None):
    return plan_shots(tl, length=length, kill_at=kill_at,
                      layout=layout or two_speaker_layout(),
                      min_shot=MIN_SHOT, max_shot=MAX_SHOT)


class TheShotListCoversTheClip(unittest.TestCase):

    def test_it_starts_at_zero(self):
        shots = plan(steady("red", 12.0), 12.0, 6.0)
        self.assertEqual(shots[0].start, 0.0)

    def test_it_ends_exactly_at_the_clip_length(self):
        # Not "about" -- a short final shot means a frozen or black tail,
        # and editing.yaml forbids padding.
        shots = plan(steady("red", 12.0), 12.0, 6.0)
        self.assertEqual(shots[-1].end, 12.0)

    def test_there_are_no_gaps_between_shots(self):
        shots = plan(steady("red", 12.0), 12.0, 6.0)
        for earlier, later in zip(shots, shots[1:]):
            self.assertAlmostEqual(earlier.end, later.start, places=2)

    def test_an_empty_timeline_still_produces_a_watchable_clip(self):
        # Face detection can return nothing -- a still frame, a fade. That
        # must not mean an empty shot list and a zero-length render.
        shots = plan(timeline(), 10.0, 5.0)
        self.assertTrue(shots)
        self.assertEqual(shots[0].start, 0.0)
        self.assertEqual(shots[-1].end, 10.0)


class ShotsAreNeverTooLongOrTooShort(unittest.TestCase):

    def test_no_shot_outstays_the_maximum(self):
        shots = plan(steady("red", 20.0), 20.0, 10.0)
        for shot in shots:
            self.assertLessEqual(shot.end - shot.start, MAX_SHOT + 0.01,
                                 f"{shot} is longer than {MAX_SHOT}s")

    def test_a_speaker_swapping_every_half_second_does_not_produce_flashes(self):
        # Two people talking over each other. Cutting on every swap would
        # give a strobe; the flickers have to be absorbed.
        rapid = [(i * 0.4, "red" if i % 2 else "dark") for i in range(30)]
        shots = plan(rapid, 12.0, 6.0)
        for shot in shots:
            self.assertGreaterEqual(shot.end - shot.start, MIN_SHOT - 0.01,
                                    f"{shot} is shorter than {MIN_SHOT}s")

    def test_a_brief_opening_speaker_does_not_open_the_clip_on_a_flash(self):
        # The bug the draft hit: the first run has nothing before it to be
        # merged into, so it survived as a 0.8s opening shot.
        tl = timeline((0.0, "red"), (0.8, "dark")) + \
            [(t / 10, "dark") for t in range(8, 120)]
        shots = plan(tl, 12.0, 6.0)
        self.assertGreaterEqual(shots[0].end - shots[0].start, MIN_SHOT - 0.01)


class TheMarkedMomentGetsTheTightestFraming(unittest.TestCase):

    def test_the_shot_holding_the_punchline_is_the_tightest_one(self):
        shots = plan(steady("red", 15.0), 15.0, 8.0)
        holding = [s for s in shots if s.start <= 8.0 < s.end]
        self.assertEqual(len(holding), 1)
        # 'tight' crops 470 wide; 'med' crops 608. Tightest wins.
        self.assertEqual(holding[0].framing, "tight")

    def test_the_punchline_is_never_a_wide_two_shot(self):
        # Cutting away from the face on the punchline throws the joke away.
        shots = plan(steady("red", 15.0), 15.0, 8.0)
        holding = [s for s in shots if s.start <= 8.0 < s.end][0]
        self.assertFalse(holding.is_stack)

    def test_the_punchline_shot_punches_in(self):
        shots = plan(steady("red", 15.0), 15.0, 8.0)
        holding = [s for s in shots if s.start <= 8.0 < s.end][0]
        self.assertIn("zoom", holding.zoom)


class TheFrameKeepsMoving(unittest.TestCase):

    def test_a_long_monologue_does_not_hold_one_framing_throughout(self):
        # Twenty seconds of the same face at the same size is where these
        # clips go flat.
        shots = plan(steady("red", 20.0), 20.0, 19.0)
        looks = {(s.speaker, s.framing) for s in shots}
        self.assertGreater(len(looks), 1)

    def test_a_long_monologue_cuts_away_to_both_chairs_at_least_once(self):
        shots = plan(steady("red", 20.0), 20.0, 19.0)
        self.assertTrue(any(s.is_stack for s in shots))

    def test_every_shot_has_a_zoom_move(self):
        # editing.yaml has no static shots; a still crop reads as a
        # screenshot with audio.
        shots = plan(steady("red", 20.0), 20.0, 10.0)
        for shot in shots:
            self.assertTrue(shot.zoom, f"{shot} has no move")


class FootageWithNobodyToDetect(unittest.TestCase):
    """Gameplay capture. One framing set, no face boxes, no stack -- this
    is what every campaign after What Are the Odds is likely to be."""

    def test_it_never_emits_a_two_shot_it_cannot_render(self):
        shots = plan(steady("cam", 20.0), 20.0, 10.0,
                     layout=one_speaker_layout())
        self.assertFalse(any(s.is_stack for s in shots))

    def test_it_still_varies_the_framing(self):
        shots = plan(steady("cam", 20.0), 20.0, 10.0,
                     layout=one_speaker_layout())
        self.assertGreater(len({s.framing for s in shots}), 1)

    def test_every_framing_it_names_actually_exists_in_the_layout(self):
        layout = one_speaker_layout()
        shots = plan(steady("cam", 20.0), 20.0, 10.0, layout=layout)
        for shot in shots:
            self.assertIn(shot.framing, layout.speakers[shot.speaker].framings)


class EverySoundShotListIsRenderable(unittest.TestCase):
    """A shot naming a speaker or framing that isn't in the layout builds a
    filtergraph that ffmpeg rejects -- after the cut and the transcribe."""

    def test_two_speaker_plans_only_name_real_speakers(self):
        layout = two_speaker_layout()
        shots = plan(steady("red", 20.0), 20.0, 10.0, layout=layout)
        for shot in shots:
            if not shot.is_stack:
                self.assertIn(shot.speaker, layout.speakers)
                self.assertIn(shot.framing,
                              layout.speakers[shot.speaker].framings)

    def test_a_shot_is_comparable_so_plans_can_be_asserted_on(self):
        self.assertEqual(Shot(0.0, 2.0, "red", "tight", "z"),
                         Shot(0.0, 2.0, "red", "tight", "z"))


if __name__ == "__main__":
    unittest.main()
