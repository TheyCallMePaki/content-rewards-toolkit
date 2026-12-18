#!/usr/bin/env python3
"""
Tests for the filtergraph builder in src/render.py.

Run:
    ./venv/bin/python -m unittest discover -s tests

WHY THIS EXISTS

The filtergraph is one long string handed to ffmpeg, and ffmpeg's opinion
of a malformed one is a wall of parser output -- exactly the raw error
CONTEXT.md says never to surface. Worse, some mistakes are not errors at
all: a wrong crop renders a clean video of the wrong rectangle.

There is a specific trap here. In a filtergraph, `[` and `]` delimit
stream labels, `:` separates arguments and `,` separates filters. This
project's own paths contain all of them:

    /workspace/clips/...    <- space
    [What Are the Odds] clipping vid1.ass         <- brackets

The draft never hit this because it kept its subtitle files in a
scratchpad under a plain name. Anything writing into the project folder
would have hit it immediately.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from render import (Shot, build_filtergraph, build_fit_frame_graph,  # noqa: E402
                    build_shot_filter,
                    load_layout)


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


def graph(shots, ass="/tmp/c.ass", layout=None):
    return build_filtergraph(shots, layout=layout or two_speaker_layout(),
                             ass_path=ass, width=1080, height=1920, fps=30)


SHOTS = [
    Shot(0.0, 3.0, "red", "tight", "min(zoom+0.0011,1.12)"),
    Shot(3.0, 6.0, "dark", "med", "max(zoom-0.0005,1.0)"),
    Shot(6.0, 9.0, None, None, "min(zoom+0.00045,1.07)"),
]


class TheGraphMatchesTheShotList(unittest.TestCase):

    def test_every_shot_becomes_one_labelled_chain(self):
        out = graph(SHOTS)
        for index in range(len(SHOTS)):
            self.assertIn(f"[v{index}]", out)

    def test_the_concat_counts_every_shot(self):
        self.assertIn("concat=n=3:v=1:a=0", graph(SHOTS))

    def test_a_one_shot_clip_still_concatenates(self):
        # n=1 is valid and keeps the graph shape identical, which matters
        # because a short clip must not take a different code path.
        self.assertIn("concat=n=1:v=1:a=0", graph(SHOTS[:1]))

    def test_shots_are_trimmed_at_their_own_boundaries(self):
        out = graph(SHOTS)
        self.assertIn("trim=start=3.0:end=6.0", out)

    def test_a_shot_uses_the_crop_its_layout_gives_it(self):
        out = graph(SHOTS)
        self.assertIn("crop=470:835:70:63", out)      # red / tight
        self.assertIn("crop=608:1080:1286:0", out)    # dark / med

    def test_a_shot_carries_its_own_zoom_move(self):
        self.assertIn("min(zoom+0.0011,1.12)", graph(SHOTS))

    def test_output_is_scaled_to_the_configured_frame(self):
        self.assertIn("s=1080x1920", graph(SHOTS))


class TheTwoPanelStack(unittest.TestCase):

    def test_it_uses_both_panels_from_the_layout(self):
        out = graph(SHOTS)
        self.assertIn("crop=1080:960:0:60", out)
        self.assertIn("crop=1080:960:840:60", out)

    def test_it_stacks_them_vertically(self):
        self.assertIn("vstack=inputs=2", graph(SHOTS))

    def test_a_stack_shot_in_a_layout_without_one_is_refused(self):
        # Better a clear error here than an ffmpeg parser dump later.
        layout = load_layout({
            "source_width": 1920, "source_height": 1080,
            "speakers": {"cam": {"framings": {"w": "crop=608:1080:0:0"}}},
        })
        from render import RenderError
        with self.assertRaises(RenderError):
            graph([Shot(0.0, 3.0, None, None, "z")], layout=layout)


class PathsWithCharactersFfmpegTreatsAsSyntax(unittest.TestCase):
    """Each of these is a real path this project produces."""

    def test_a_path_containing_a_space_survives(self):
        out = graph(SHOTS, ass="/workspace/sample clips/c.ass")
        self.assertIn("sample clips", out)

    def test_brackets_in_a_filename_are_not_read_as_stream_labels(self):
        out = graph(SHOTS, ass="/x/[What Are the Odds] clipping vid1.ass")
        # The brackets must not survive bare -- ffmpeg would try to resolve
        # "[What Are the Odds]" as a stream and fail.
        self.assertNotIn("[What Are the Odds]", out)
        self.assertIn("What Are the Odds", out)

    def test_a_colon_in_a_path_is_escaped(self):
        out = graph(SHOTS, ass="/x/odd:name.ass")
        self.assertIn(r"odd\:name", out)

    def test_the_subtitles_filter_is_still_present_and_last(self):
        out = graph(SHOTS, ass="/x/[a] b.ass")
        self.assertIn("subtitles=", out)
        self.assertTrue(out.rstrip().endswith("[v]"),
                        "the burned-in caption stage must produce [v]")

    def test_the_font_directory_is_passed_so_libass_can_find_the_font(self):
        # The static ffmpeg has no font database -- a font NAME silently
        # fails without this. See CONTEXT.md.
        self.assertIn("fontsdir=", graph(SHOTS))


if __name__ == "__main__":
    unittest.main()


class FrameRateIsForcedInTheGraph(unittest.TestCase):
    """
    2026-08-15: a 28.3s cut rendered as a 56.6s video that played at half
    speed. The Nate Herk sources are 59.94 fps, and `-r 30` as an OUTPUT
    option did not resample -- all 1698 frames survived and were simply
    relabelled 30 fps, doubling the duration.

    It never showed up before because every earlier source was 30 fps.
    The rate has to be forced inside the filtergraph, where the frames
    actually are.
    """

    def graph(self, shots=None):
        return graph(shots or SHOTS)

    def test_the_graph_sets_an_explicit_fps(self):
        self.assertIn("fps=30", self.graph())

    def test_the_rate_is_forced_after_the_shots_are_joined(self):
        """
        Per-shot only would leave a mixed-rate concat, which is how this
        broke: zoompan shots were already 30 while static ones stayed 60.
        """
        graph = self.graph()
        self.assertLess(graph.index("concat="), graph.rindex("fps=30"))

    def test_it_still_ends_at_the_v_label(self):
        self.assertTrue(self.graph().rstrip().endswith("[v]"))


class OneShotAtATime(unittest.TestCase):
    """
    2026-08-16: the single-pass graph held one zoompan per shot alive at
    once. ffmpeg reached 1.16 GB on a seven-shot clip, on a machine with
    ~2.9 GB free and swap already 12.4 of 13.3 GB used, and was killed --
    non-zero exit with completely EMPTY stderr, twice, which reads like
    nothing at all went wrong.

    Rendering shots one at a time bounds memory to a single shot no
    matter how many there are, or how little RAM is free.
    """

    def test_a_shot_filter_has_no_input_label(self):
        # It is -vf on its own ffmpeg run, not part of a filter_complex.
        chain = build_shot_filter(SHOTS[0], layout=two_speaker_layout(),
                                  width=1080, height=1920, fps=30)
        self.assertNotIn("[0:v]", chain)
        self.assertNotIn("[v0]", chain)

    def test_it_carries_the_crop_and_the_zoom(self):
        # ken_burns is off by default now, so ask for it -- this test is
        # about the chain being complete, not about the default.
        chain = build_shot_filter(SHOTS[0], layout=two_speaker_layout(),
                                  width=1080, height=1920, fps=30,
                                  ken_burns=True)
        self.assertIn("crop=", chain)
        self.assertIn("zoompan=", chain)
        self.assertIn("fps=30", chain)

    def test_it_trims_to_this_shot_only(self):
        chain = build_shot_filter(SHOTS[1], layout=two_speaker_layout(),
                                  width=1080, height=1920, fps=30)
        self.assertIn(f"start={SHOTS[1].start}", chain)
        self.assertIn(f"end={SHOTS[1].end}", chain)

    def test_a_stack_shot_still_works_alone(self):
        stack = Shot(0.0, 3.0, None, None, "1.0")
        object.__setattr__(stack, "speaker", None) if False else None
        chain = build_shot_filter(SHOTS[2], layout=two_speaker_layout(),
                                  width=1080, height=1920, fps=30)
        self.assertTrue(chain)

    def test_exactly_one_zoompan_per_shot(self):
        """The whole point: never several alive at once."""
        chain = build_shot_filter(SHOTS[0], layout=two_speaker_layout(),
                                  width=1080, height=1920, fps=30,
                                  ken_burns=True)
        self.assertEqual(chain.count("zoompan="), 1)


class KenBurnsCanBeTurnedOff(unittest.TestCase):
    """
    2026-08-17: zoompan made a FOUR SECOND shot take over an hour. Two
    ffmpeg processes were caught sitting on shot 0 at full CPU, 60 and 27
    minutes in, with no output file. The same clip rendered in 3m29s with
    zoompan removed and in 5m33s with a blurred fit-frame background.

    So the slow zoom is off by default. It is the single most expensive
    thing in the chain and it is decoration -- a clip that renders is
    worth more than one that pans.
    """

    def test_no_zoompan_when_the_zoom_is_disabled(self):
        chain = build_shot_filter(SHOTS[0], layout=two_speaker_layout(),
                                  width=1080, height=1920, fps=30,
                                  ken_burns=False)
        self.assertNotIn("zoompan", chain)

    def test_the_crop_and_rate_survive_without_the_zoom(self):
        chain = build_shot_filter(SHOTS[0], layout=two_speaker_layout(),
                                  width=1080, height=1920, fps=30,
                                  ken_burns=False)
        self.assertIn("crop=", chain)
        self.assertIn("scale=1080:1920", chain)
        self.assertIn("fps=30", chain)

    def test_zoompan_is_still_available_when_asked_for(self):
        chain = build_shot_filter(SHOTS[0], layout=two_speaker_layout(),
                                  width=1080, height=1920, fps=30,
                                  ken_burns=True)
        self.assertIn("zoompan", chain)


class FitFrameForGraphicsAndScreenRecordings(unittest.TestCase):
    """
    The measured crop is right for the shot it was measured on -- Nate
    talking to camera -- and wrong for everything else. On the first
    published clip it sliced a full-frame graphic in half: "AI OUTPUT" was
    cut off, and that graphic was the entire reason the moment was chosen.

    So framing is a PER-MOMENT decision. Talking head wants the crop;
    graphics and screen recordings want the whole 16:9 frame fitted over a
    blurred fill of itself.

    This is the chain that produced the shipped clip, by hand.
    """

    def graph(self, **kw):
        args = dict(ass_path="/tmp/c.ass", width=1080, height=1920, fps=30)
        args.update(kw)
        return build_fit_frame_graph(**args)

    def test_the_whole_source_frame_survives(self):
        # scale to WIDTH with height derived: nothing is cropped away.
        self.assertIn("scale=1080:-2", self.graph())

    def test_there_is_a_blurred_fill_behind_it(self):
        graph = self.graph()
        self.assertIn("gblur", graph)
        self.assertIn("split=2", graph)

    def test_the_fill_covers_the_frame(self):
        # force_original_aspect_ratio=increase then crop: no black bars.
        graph = self.graph()
        self.assertIn("force_original_aspect_ratio=increase", graph)
        self.assertIn("crop=1080:1920", graph)

    def test_the_video_is_centred(self):
        self.assertIn("overlay=(W-w)/2:(H-h)/2", self.graph())

    def test_the_rate_is_forced_and_captions_are_burned(self):
        graph = self.graph()
        self.assertIn("fps=30", graph)
        self.assertIn("subtitles=", graph)
        self.assertTrue(graph.rstrip().endswith("[v]"))

    def test_no_zoompan_anywhere(self):
        """The filter that took an hour on a four-second shot."""
        self.assertNotIn("zoompan", self.graph())

    def test_the_blur_is_adjustable(self):
        self.assertIn("sigma=40", self.graph(blur_sigma=40))
