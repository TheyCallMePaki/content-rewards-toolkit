#!/usr/bin/env python3
"""
Tests for src/transcribe.py -- turning speech into words with timings.

Run:
    ./venv/bin/python -m unittest discover -s tests

Only the parsing is tested here, not whisper itself. Parsing is where the
bugs that matter live: an off-by-one-thousand on the timestamps puts every
caption in the wrong place, and whisper emits empty entries that become
blank captions if they are not dropped.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from transcribe import (  # noqa: E402
    TranscribeError,
    Word,
    apply_corrections,
    parse_whisper_json,
)


def whisper_output(*entries):
    """Shape of whisper.cpp's --output-json, trimmed to what we read."""
    return {
        "systeminfo": "irrelevant",
        "transcription": [
            {
                "offsets": {"from": start_ms, "to": end_ms},
                "text": text,
            }
            for text, start_ms, end_ms in entries
        ],
    }


class ParseWhisperJson(unittest.TestCase):
    def test_milliseconds_become_seconds(self):
        words = parse_whisper_json(whisper_output((" much", 0, 200)))

        self.assertEqual(words[0].start, 0.0)
        self.assertEqual(words[0].end, 0.2)

    def test_leading_space_is_stripped(self):
        words = parse_whisper_json(whisper_output((" exclusively", 410, 960)))

        self.assertEqual(words[0].text, "exclusively")

    def test_empty_entries_are_dropped(self):
        # whisper emits these; kept, they render as blank captions.
        words = parse_whisper_json(
            whisper_output(("", 0, 0), (" real", 100, 300), ("   ", 300, 300))
        )

        self.assertEqual([w.text for w in words], ["real"])

    def test_zero_length_words_are_dropped(self):
        # A word that starts and ends on the same millisecond cannot be shown.
        words = parse_whisper_json(
            whisper_output((" ghost", 500, 500), (" real", 500, 800))
        )

        self.assertEqual([w.text for w in words], ["real"])

    def test_words_keep_their_order(self):
        words = parse_whisper_json(
            whisper_output((" she", 0, 200), (" dies", 200, 600))
        )

        self.assertEqual([w.text for w in words], ["she", "dies"])
        self.assertIsInstance(words[0], Word)

    def test_no_speech_at_all_returns_nothing_rather_than_failing(self):
        # Pure gameplay with no commentary is normal, not an error.
        words = parse_whisper_json(whisper_output(("", 0, 0)))

        self.assertEqual(words, [])

    def test_malformed_output_is_an_error_in_plain_language(self):
        with self.assertRaises(TranscribeError) as ctx:
            parse_whisper_json({"nothing": "useful"})
        self.assertIn("transcription", str(ctx.exception))

    def test_speaker_dashes_are_not_words(self):
        # whisper marks a change of speaker with a bare "-". Left in, it
        # renders as a floating dash in the middle of the caption.
        words = parse_whisper_json(
            whisper_output((" -", 500, 530), (" Spoiler", 530, 900))
        )

        self.assertEqual([w.text for w in words], ["Spoiler"])

    def test_punctuation_only_tokens_are_dropped(self):
        words = parse_whisper_json(
            whisper_output((" ...", 0, 100), (" real", 100, 400))
        )

        self.assertEqual([w.text for w in words], ["real"])

    def test_offsets_are_shifted_when_the_clip_starts_later(self):
        # Captions are generated against the cut clip, but the words were
        # transcribed from a segment that began at some offset in the source.
        words = parse_whisper_json(
            whisper_output((" dies", 1000, 1400)), offset_sec=120.0
        )

        self.assertEqual(words[0].start, 121.0)
        self.assertEqual(words[0].end, 121.4)


class Corrections(unittest.TestCase):
    """
    Whisper mishears things. When a campaign requires captions that match
    the words being said, a mishearing is a compliance failure, not a
    cosmetic one -- so there has to be a way to fix the words without
    hand-editing a generated file that gets rebuilt on every render.
    """

    def words(self):
        return [
            Word("it", 6.73, 6.80), Word("has", 6.80, 6.90),
            Word("movies", 6.90, 7.11), Word("come", 7.11, 7.25),
            Word("out,", 7.25, 7.47), Word("yeah.", 7.47, 7.72),
        ]

    def test_a_misheard_phrase_is_replaced(self):
        fixed = apply_corrections(
            self.words(), [("it has movies come out", "it hasn't come out yet")]
        )

        self.assertEqual(
            " ".join(w.text for w in fixed), "it hasn't come out yet yeah."
        )

    def test_the_replacement_covers_the_same_stretch_of_time(self):
        # Captions must still land on the audio they belong to.
        original = self.words()
        fixed = apply_corrections(
            original, [("it has movies come out", "it hasn't come out yet")]
        )

        self.assertEqual(fixed[0].start, original[0].start)
        replaced = [w for w in fixed if w.text != "yeah."]
        self.assertAlmostEqual(replaced[-1].end, 7.47, places=2)

    def test_words_outside_the_phrase_are_untouched(self):
        fixed = apply_corrections(
            self.words(), [("it has movies come out", "it hasn't come out yet")]
        )

        self.assertEqual(fixed[-1].text, "yeah.")
        self.assertEqual(fixed[-1].start, 7.47)

    def test_matching_ignores_case_and_trailing_punctuation(self):
        words = [Word("It", 0.0, 0.2), Word("Has.", 0.2, 0.5)]

        fixed = apply_corrections(words, [("it has", "it had")])

        self.assertEqual([w.text for w in fixed], ["it", "had"])

    def test_a_phrase_that_is_not_there_changes_nothing(self):
        original = self.words()

        fixed = apply_corrections(original, [("something else", "whatever")])

        self.assertEqual([w.text for w in fixed],
                         [w.text for w in original])

    def test_no_corrections_is_a_no_op(self):
        original = self.words()

        self.assertEqual(
            [w.text for w in apply_corrections(original, [])],
            [w.text for w in original],
        )


if __name__ == "__main__":
    unittest.main()
