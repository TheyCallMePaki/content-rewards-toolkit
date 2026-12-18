#!/usr/bin/env python3
"""
Tests for the layout half of src/render.py -- the camera description.

Run:
    ./venv/bin/python -m unittest discover -s tests

WHY THIS EXISTS

scripts/wato_clip_draft.py had the What Are the Odds crop boxes written
into the source. They only work because that podcast's camera never moves
and the two chairs never swap. Point it at any other footage and it
silently frames a wall -- silently, because ffmpeg is perfectly happy to
crop a rectangle of nothing.

So the crop boxes move into config/campaigns/<slug>.yaml, and this file
pins down what a valid layout is and what happens when one is wrong.
Every error must be readable: CONTEXT.md forbids surfacing a raw trace.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from render import RenderError, load_layout  # noqa: E402


def wato_layout() -> dict:
    """The real What Are the Odds camera, as config rather than source."""
    return {
        "source_width": 1920,
        "source_height": 1080,
        "speakers": {
            "red": {
                "face_box": "200:200:250:250",
                "framings": {
                    "med": "crop=608:1080:0:0",
                    "tight": "crop=470:835:70:63",
                },
            },
            "dark": {
                "face_box": "200:200:1520:250",
                "framings": {
                    "med": "crop=608:1080:1286:0",
                    "tight": "crop=470:835:1355:63",
                },
            },
        },
        "stack": ["crop=1080:960:0:60", "crop=1080:960:840:60"],
    }


class LoadingAGoodLayout(unittest.TestCase):

    def test_speakers_are_kept(self):
        layout = load_layout(wato_layout())
        self.assertEqual(sorted(layout.speakers), ["dark", "red"])

    def test_a_speakers_framings_are_reachable_by_name(self):
        layout = load_layout(wato_layout())
        self.assertEqual(layout.speakers["red"].framings["tight"],
                         "crop=470:835:70:63")

    def test_the_stack_is_kept_in_order(self):
        # Top panel first. Reversed, the clip puts the wrong person on top.
        layout = load_layout(wato_layout())
        self.assertEqual(layout.stack[0], "crop=1080:960:0:60")

    def test_a_layout_with_a_stack_can_cut_to_both_chairs(self):
        self.assertTrue(load_layout(wato_layout()).has_stack)

    def test_speaker_detection_needs_two_faces(self):
        layout = load_layout(wato_layout())
        self.assertTrue(layout.can_detect_speakers)


class SingleSpeakerFootage(unittest.TestCase):
    """Gameplay capture: one framing set, nobody to detect. The module has
    to handle this without a stack or face boxes, because that is what
    every non-podcast campaign will look like."""

    def setUp(self):
        self.raw = {
            "source_width": 1920,
            "source_height": 1080,
            "speakers": {
                "cam": {"framings": {"wide": "crop=608:1080:656:0",
                                     "tight": "crop=470:835:725:63"}}
            },
        }

    def test_it_loads_without_a_stack(self):
        self.assertFalse(load_layout(self.raw).has_stack)

    def test_it_does_not_claim_it_can_detect_speakers(self):
        self.assertFalse(load_layout(self.raw).can_detect_speakers)


class RejectingABadLayout(unittest.TestCase):
    """Each of these would otherwise render a plausible-looking clip of the
    wrong thing, which is the expensive kind of wrong -- it costs a render
    and an upload before anyone notices."""

    def test_no_speakers_at_all(self):
        with self.assertRaises(RenderError) as caught:
            load_layout({"source_width": 1920, "source_height": 1080,
                         "speakers": {}})
        self.assertIn("speaker", str(caught.exception).lower())

    def test_a_speaker_with_no_framings(self):
        with self.assertRaises(RenderError) as caught:
            load_layout({"source_width": 1920, "source_height": 1080,
                         "speakers": {"red": {"framings": {}}}})
        self.assertIn("red", str(caught.exception))

    def test_a_crop_that_runs_off_the_right_edge(self):
        raw = wato_layout()
        raw["speakers"]["red"]["framings"]["med"] = "crop=608:1080:1400:0"
        with self.assertRaises(RenderError) as caught:
            load_layout(raw)
        # 1400 + 608 = 2008, past a 1920-wide frame.
        self.assertIn("1920", str(caught.exception))

    def test_a_crop_that_runs_off_the_bottom_edge(self):
        raw = wato_layout()
        raw["speakers"]["red"]["framings"]["med"] = "crop=608:1080:0:200"
        with self.assertRaises(RenderError) as caught:
            load_layout(raw)
        self.assertIn("1080", str(caught.exception))

    def test_a_crop_that_is_not_a_crop_expression(self):
        raw = wato_layout()
        raw["speakers"]["red"]["framings"]["med"] = "scale=1080:1920"
        with self.assertRaises(RenderError) as caught:
            load_layout(raw)
        self.assertIn("crop", str(caught.exception).lower())

    def test_a_stack_of_one_panel(self):
        raw = wato_layout()
        raw["stack"] = ["crop=1080:960:0:60"]
        with self.assertRaises(RenderError) as caught:
            load_layout(raw)
        self.assertIn("two", str(caught.exception).lower())

    def test_missing_source_dimensions(self):
        raw = wato_layout()
        del raw["source_width"]
        with self.assertRaises(RenderError) as caught:
            load_layout(raw)
        self.assertIn("source_width", str(caught.exception))


class TheErrorsAreReadable(unittest.TestCase):
    """CONTEXT.md: never surface a raw error. Every message here has to say
    what to change, not just what is wrong."""

    def test_an_off_frame_crop_names_the_speaker_and_the_framing(self):
        raw = wato_layout()
        raw["speakers"]["dark"]["framings"]["tight"] = "crop=470:835:1600:63"
        with self.assertRaises(RenderError) as caught:
            load_layout(raw)
        message = str(caught.exception)
        self.assertIn("dark", message)
        self.assertIn("tight", message)


if __name__ == "__main__":
    unittest.main()
