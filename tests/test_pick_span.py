#!/usr/bin/env python3
"""
Tests for src/pick_span.py.

Run:
    ./venv/bin/python -m unittest discover -s tests

WHAT THIS IS, AND WHAT IT IS NOT

This is NOT kill-moment detection. Nothing here scores footage for what is
funny, viral or surprising -- that stays permanently out of scope, and the
moment itself is still chosen by a human reading the structure map.

What this does is much smaller: given a moment somebody already chose, find
the nearest sentence boundaries around it so the clip does not start
mid-word or stop mid-thought. HANDOFF has always described the manual
version of exactly this ("cut on sentence boundaries and end on the
payoff"); this is that rule written down so an unattended run can follow
it.

Getting it wrong is not subtle. A clip that opens halfway through a word is
an instant scroll, and Nate Herk's brief bans edits that change his meaning
-- which is what stopping a sentence early does.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from pick_span import Span, pick_span  # noqa: E402
from transcribe import Word  # noqa: E402


def words(text: str, start: float = 0.0, per: float = 0.4):
    """Turn a sentence into evenly-timed Words, one per token."""
    out, t = [], start
    for token in text.split():
        out.append(Word(token, t, t + per))
        t += per
    return out


# Three sentences, 0.4s per word.
#   s1: words 0-5    (0.0 - 2.4)
#   s2: words 6-14   (2.4 - 6.0)
#   s3: words 15-23  (6.0 - 9.6)
SCRIPT = words(
    "most people use AI wrong. "                                  # 5 words
    "they open a chat window and they ask it a question. "        # 10 words
    "the leverage is connecting the tools into one workflow."     # 9 words
)


class PickingASpan(unittest.TestCase):

    def test_it_returns_a_span(self):
        got = pick_span(SCRIPT, around=3.0, target_sec=6.0)
        self.assertIsInstance(got, Span)

    def test_the_span_starts_on_a_sentence_start(self):
        got = pick_span(SCRIPT, around=3.0, target_sec=6.0)
        starts = {w.start for w in SCRIPT}
        self.assertIn(got.start, starts)

    def test_the_span_does_not_begin_mid_sentence(self):
        # The word at the span's start must be the first word of a sentence
        # -- i.e. the previous word ended with terminal punctuation.
        got = pick_span(SCRIPT, around=3.0, target_sec=6.0)
        index = next(i for i, w in enumerate(SCRIPT) if w.start == got.start)
        if index > 0:
            self.assertTrue(SCRIPT[index - 1].text.rstrip().endswith(
                (".", "!", "?")))

    def test_the_span_ends_on_a_finished_sentence(self):
        got = pick_span(SCRIPT, around=3.0, target_sec=6.0)
        end = got.start + got.length
        last = [w for w in SCRIPT if w.end <= end + 1e-6][-1]
        self.assertTrue(last.text.rstrip().endswith((".", "!", "?")))

    def test_the_chosen_moment_is_inside_the_span(self):
        got = pick_span(SCRIPT, around=7.0, target_sec=5.0)
        self.assertLessEqual(got.start, 7.0)
        self.assertGreaterEqual(got.start + got.length, 7.0)

    def test_the_kill_is_relative_to_the_clip_not_the_recording(self):
        # The single most common thing to get wrong, per docs/layout-boxes.md.
        got = pick_span(SCRIPT, around=7.0, target_sec=5.0)
        self.assertAlmostEqual(got.kill, 7.0 - got.start, places=6)
        self.assertGreaterEqual(got.kill, 0.0)
        self.assertLessEqual(got.kill, got.length)

    def test_it_respects_the_hard_minimum_length(self):
        # Nate Herk's brief: "Video must be at least 10 seconds long."
        got = pick_span(SCRIPT, around=1.0, target_sec=3.0, min_sec=8.0)
        self.assertGreaterEqual(got.length, 8.0)

    def test_it_refuses_rather_than_return_a_clip_that_is_too_short(self):
        # If the transcript simply cannot make the minimum, that is a stop,
        # not a clip quietly shipped under length and rejected on submission.
        short = words("one two three.")
        with self.assertRaises(ValueError) as caught:
            pick_span(short, around=0.5, target_sec=20.0, min_sec=10.0)
        self.assertIn("10", str(caught.exception))

    def test_it_stays_under_the_hard_maximum(self):
        got = pick_span(SCRIPT, around=3.0, target_sec=6.0,
                        min_sec=2.0, max_sec=7.0)
        self.assertLessEqual(got.length, 7.0)

    def test_a_minimum_above_the_maximum_is_refused_as_a_mistake(self):
        # Otherwise it reports "no run of sentences fits", which sends the
        # reader looking at the footage for a problem in the config.
        with self.assertRaises(ValueError) as caught:
            pick_span(SCRIPT, around=3.0, target_sec=6.0,
                      min_sec=20.0, max_sec=7.0)
        self.assertIn("min_sec", str(caught.exception))

    def test_no_words_is_refused_clearly(self):
        with self.assertRaises(ValueError):
            pick_span([], around=1.0, target_sec=10.0)

    def test_two_spans_from_the_same_transcript_do_not_overlap(self):
        # Batch clips must not be the same footage twice -- the campaign
        # bans reposting the same edit, and YouTube penalises duplicates.
        first = pick_span(SCRIPT, around=1.0, target_sec=2.4, min_sec=2.0)
        second = pick_span(SCRIPT, around=7.0, target_sec=3.6, min_sec=2.0,
                           avoid=[first])
        self.assertGreaterEqual(second.start, first.start + first.length)


if __name__ == "__main__":
    unittest.main()
