"""
A build plan is the answer to "which moments become clips", written down.

Choosing the moments is Claude's job and a human's judgement -- see
docs/moment-selection.md. This module does not choose anything. It only
refuses plans that would cut the wrong footage, which is the failure mode
that costs a Drive read to discover.

The dangerous field is `at`. It is in seconds into the ORIGINAL recording,
while the fetched window starts part way in, so every moment gets
converted to window-relative. Get that wrong and ffmpeg does not error --
it cuts a clean clip of the wrong thirty seconds.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from build_plan import PlanError, load_plan  # noqa: E402

SOURCES = ["1PublicExample3026211014591be268", "1PublicExample70fafc4855a79b787f"]

GOOD = """
source: 1PublicExample3026211014591be268
window:
  start: 330
  length: 210
moments:
  - at: 480
    why: the prompting framework graphic
    target: 28
  - at: 375
    why: the Gmail sales-email demonstration
    target: 24
"""


class PlanFixture(unittest.TestCase):

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def load(self, body: str, *, sources=None, **kw):
        path = self.root / "plan.yaml"
        path.write_text(body)
        return load_plan(path, sources=SOURCES if sources is None else sources, **kw)


class TestLoading(PlanFixture):

    def test_reads_the_plan(self):
        plan = self.load(GOOD)
        self.assertEqual(plan.source, "1PublicExample3026211014591be268")
        self.assertEqual(plan.window_start, 330.0)
        self.assertEqual(plan.window_length, 210.0)
        self.assertEqual(len(plan.moments), 2)
        self.assertEqual(plan.moments[0].why, "the prompting framework graphic")

    def test_missing_file_names_the_path_and_says_who_writes_it(self):
        with self.assertRaises(PlanError) as caught:
            load_plan(self.root / "nope.yaml", sources=SOURCES)
        self.assertIn("nope.yaml", str(caught.exception))

    def test_no_moments_is_refused(self):
        with self.assertRaises(PlanError):
            self.load("source: %s\nwindow:\n  start: 0\n  length: 60\nmoments: []\n"
                      % SOURCES[0])


class TestTheWindowConversion(PlanFixture):
    """
    `at` is in the original recording's clock; the cut happens in the
    window's. Anything outside the window is a mistake we can catch.
    """

    def test_offset_is_relative_to_the_window(self):
        plan = self.load(GOOD)
        self.assertEqual(plan.moments[0].offset, 150.0)   # 480 - 330
        self.assertEqual(plan.moments[1].offset, 45.0)    # 375 - 330

    def test_a_moment_before_the_window_is_refused(self):
        body = GOOD.replace("at: 480", "at: 120")
        with self.assertRaises(PlanError) as caught:
            self.load(body)
        message = str(caught.exception)
        self.assertIn("120", message)
        self.assertIn("330", message, "say what the window actually covers")

    def test_a_moment_after_the_window_is_refused(self):
        body = GOOD.replace("at: 480", "at: 9999")
        with self.assertRaises(PlanError):
            self.load(body)

    def test_a_moment_too_close_to_the_end_to_hold_its_clip_is_refused(self):
        """
        A 28s target starting 10s before the window ends cannot be cut.
        Better to say so now than to render a clip that stops mid-word.
        """
        body = GOOD.replace("at: 480", "at: 535")     # window ends at 540
        with self.assertRaises(PlanError):
            self.load(body)


class TestGuardsAgainstCuttingTheWrongThing(PlanFixture):

    def test_source_must_belong_to_the_campaign(self):
        body = GOOD.replace(SOURCES[0], "someOtherDriveFileId")
        with self.assertRaises(PlanError) as caught:
            self.load(body)
        message = str(caught.exception)
        self.assertIn("someOtherDriveFileId", message)
        self.assertIn("roster", message)

    def test_target_longer_than_a_short_is_refused(self):
        with self.assertRaises(PlanError):
            self.load(GOOD.replace("target: 28", "target: 75"))

    def test_target_too_short_to_land_is_refused(self):
        with self.assertRaises(PlanError):
            self.load(GOOD.replace("target: 28", "target: 3"))

    def test_every_moment_needs_a_reason(self):
        """
        The `why` is not decoration -- it is the record of the judgement
        call, and docs/moment-selection.md is the standard it answers to.
        """
        body = GOOD.replace("    why: the prompting framework graphic\n", "")
        with self.assertRaises(PlanError) as caught:
            self.load(body)
        self.assertIn("why", str(caught.exception))


class TestClipCap(PlanFixture):

    def test_limit_keeps_the_first_moments_in_order(self):
        plan = self.load(GOOD).limit(1)
        self.assertEqual(len(plan.moments), 1)
        self.assertEqual(plan.moments[0].at, 480.0)

    def test_limit_above_the_count_changes_nothing(self):
        self.assertEqual(len(self.load(GOOD).limit(9).moments), 2)

    def test_limit_of_zero_leaves_nothing_to_build(self):
        self.assertEqual(self.load(GOOD).limit(0).moments, [])



class FramingIsPerMoment(PlanFixture):
    """
    A crop measured on a talking-head shot sliced a full-frame graphic in
    half on the first published clip. Which framing a moment wants depends
    on what is ON SCREEN at that moment, not on the campaign.
    """

    def test_the_default_is_the_measured_crop(self):
        self.assertEqual(self.load(GOOD).moments[0].framing, "crop")

    def test_a_moment_can_ask_for_fit_frame(self):
        body = GOOD.replace("    target: 28", "    target: 28\n    framing: fit")
        self.assertEqual(self.load(body).moments[0].framing, "fit")

    def test_an_unknown_framing_is_refused(self):
        body = GOOD.replace("    target: 28", "    target: 28\n    framing: sideways")
        with self.assertRaises(PlanError) as caught:
            self.load(body)
        message = str(caught.exception)
        self.assertIn("sideways", message)
        self.assertIn("fit", message, "say what the choices are")


class PerMomentStyle(PlanFixture):
    """Each moment names the edit preset it is rendered with.

    The channel is testing two editing styles against each other on four
    clips, so the style has to travel with the moment -- one global knob
    in editing.yaml cannot render two variants from one build. Default is
    empty, meaning "no preset", so the other campaigns render exactly as
    they did before this existed.
    """

    def body(self, style_line: str = "") -> str:
        return (
            "source: 1PublicExample3026211014591be268\n"
            "window:\n  start: 330\n  length: 210\n"
            "moments:\n"
            "  - at: 400\n"
            "    why: a moment\n"
            "    target: 25\n"
            + style_line
        )

    def test_a_moment_with_no_style_names_no_preset(self):
        self.assertEqual(self.load(self.body()).moments[0].style, "")

    def test_a_moment_can_ask_for_calm(self):
        plan = self.load(self.body("    style: calm\n"))
        self.assertEqual(plan.moments[0].style, "calm")

    def test_a_moment_can_ask_for_energy(self):
        plan = self.load(self.body("    style: energy\n"))
        self.assertEqual(plan.moments[0].style, "energy")

    def test_an_unknown_style_is_refused_before_anything_is_fetched(self):
        # A typo must not silently render the standard edit and quietly
        # ruin the comparison the four clips exist to make -- by then a
        # 20-minute Drive read has already been spent.
        with self.assertRaises(PlanError) as caught:
            self.load(self.body("    style: clam\n"))
        self.assertIn("clam", str(caught.exception))


if __name__ == "__main__":
    unittest.main()


class ClipLengthFloor(PlanFixture):
    """
    the operator, 2026-08-20, on vid2 (15.1s): "it was too short and it felt like
    it ended mid way ... from now on vids can be 20 to 59 seconds max."

    vid2 got through because three places disagreed about the floor:
    build_plan said 8s, config/editing.yaml said 8s, and build_clips
    hardcoded min_sec=10.0 and ignored both. A hardcoded value that
    overrides config is the same failure as the captions block nothing
    read -- authoritative-looking and not in force.
    """

    def test_the_floor_is_twenty_seconds(self):
        from build_plan import MIN_TARGET
        self.assertEqual(MIN_TARGET, 20.0)

    def test_a_target_under_twenty_is_refused(self):
        with self.assertRaises(PlanError) as caught:
            self.load(GOOD.replace("target: 28", "target: 15"))
        self.assertIn("20", str(caught.exception))

    def test_twenty_exactly_is_allowed(self):
        plan = self.load(GOOD.replace("target: 28", "target: 20"))
        self.assertEqual(plan.moments[0].target, 20.0)

    def test_fifty_nine_is_still_the_ceiling(self):
        with self.assertRaises(PlanError):
            self.load(GOOD.replace("target: 28", "target: 60"))
