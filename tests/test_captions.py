#!/usr/bin/env python3
"""
Tests for src/captions.py -- words in, animated .ass subtitles out.

Run:
    ./venv/bin/python -m unittest discover -s tests

This is a pure function: no video, no ffmpeg, no filesystem. That is the
whole reason the caption logic lives apart from the render -- the rules
about what appears when are the part that can be wrong in ways nobody
notices until a clip is already published.

The approved design (the operator, 2026-08-13):
    style A "karaoke"   -- default for the whole clip
    style C "chunk_pop" -- takes over around the marked moment
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from captions import build_ass  # noqa: E402
from transcribe import Word  # noqa: E402


def caption_spans(ass: str):
    """(start, end) in seconds for every Dialogue line, in order."""
    out = []
    for line in ass.splitlines():
        m = re.match(r"Dialogue: \d+,(\d+:\d+:[\d.]+),(\d+:\d+:[\d.]+),", line)
        if m:
            def sec(stamp):
                h, mn, s = stamp.split(":")
                return int(h) * 3600 + int(mn) * 60 + float(s)
            out.append((sec(m.group(1)), sec(m.group(2))))
    return out


def caption_texts(ass: str):
    """The visible words of each Dialogue line, tags stripped."""
    out = []
    for line in ass.splitlines():
        if not line.startswith("Dialogue:"):
            continue
        body = line.split(",,", 1)[-1]
        out.append(re.sub(r"\{[^}]*\}", "", body).strip())
    return out


def words_from(pairs):
    return [Word(text=t, start=s, end=e) for t, s, e in pairs]


def dialogue_lines(ass: str):
    return [ln for ln in ass.splitlines() if ln.startswith("Dialogue:")]


def style_of(line: str) -> str:
    return line.split(",")[3]


def text_of(line: str) -> str:
    return line.split(",", 9)[9]


def start_of(line: str) -> str:
    return line.split(",")[1]


def style_fields(ass: str, name: str) -> dict:
    """Read a Style line into {field name: value}, using its Format header."""
    lines = ass.splitlines()
    header = next(
        ln for ln in lines
        if ln.startswith("Format:") and "Fontname" in ln
    )
    keys = [k.strip() for k in header[len("Format:"):].split(",")]
    style_line = next(ln for ln in lines if ln.startswith(f"Style: {name},"))
    values = style_line[len("Style: "):].split(",")
    return dict(zip(keys, values))


SPEECH = [
    ("So", 0.0, 0.2), ("a", 0.2, 0.3), ("lot", 0.3, 0.6),
    ("of", 0.6, 0.7), ("people", 0.7, 1.1), ("think", 1.1, 1.4),
    ("either", 1.4, 1.8), ("she", 1.8, 2.0), ("dies", 2.0, 2.4),
]


class Structure(unittest.TestCase):
    def test_it_produces_a_playable_ass_file(self):
        ass = build_ass(words_from(SPEECH))

        self.assertIn("[Script Info]", ass)
        self.assertIn("[V4+ Styles]", ass)
        self.assertIn("[Events]", ass)
        self.assertTrue(dialogue_lines(ass))

    def test_the_canvas_matches_the_output_resolution(self):
        ass = build_ass(words_from(SPEECH))

        self.assertIn("PlayResX: 1080", ass)
        self.assertIn("PlayResY: 1920", ass)

    def test_no_speech_produces_a_valid_file_with_no_captions(self):
        # Gameplay with no commentary must still render, just silently.
        ass = build_ass([])

        self.assertIn("[Events]", ass)
        self.assertEqual(dialogue_lines(ass), [])


class Chunking(unittest.TestCase):
    def test_words_are_grouped_not_shown_one_sentence_at_a_time(self):
        ass = build_ass(words_from(SPEECH))

        self.assertGreater(len(dialogue_lines(ass)), 1)

    def test_a_chunk_never_exceeds_the_word_limit(self):
        ass = build_ass(words_from(SPEECH), config={"max_words_per_chunk": 3})

        for line in dialogue_lines(ass):
            plain = re.sub(r"\{[^}]*\}", "", text_of(line))
            self.assertLessEqual(len(plain.split()), 3)

    def test_a_long_silence_starts_a_new_chunk(self):
        # Without this, a caption spans the pause and sits on screen
        # during silence, out of sync with the speech.
        words = words_from([
            ("first", 0.0, 0.3), ("half", 0.3, 0.6),
            ("second", 5.0, 5.3), ("half", 5.3, 5.6),
        ])

        ass = build_ass(words, config={"max_words_per_chunk": 10})

        self.assertEqual(len(dialogue_lines(ass)), 2)

    def test_captions_never_overlap_in_time(self):
        # Two captions on screen at once is rule 16 in the Shorts skill,
        # and it looks broken.
        ass = build_ass(words_from(SPEECH), config={"max_words_per_chunk": 2})
        starts_and_ends = [
            (start_of(line), line.split(",")[2]) for line in dialogue_lines(ass)
        ]

        for (_, earlier_end), (later_start, _) in zip(
            starts_and_ends, starts_and_ends[1:]
        ):
            self.assertLessEqual(earlier_end, later_start)


class StyleSwitching(unittest.TestCase):
    def test_chunk_pop_is_the_default_style(self):
        # Measured off @mussy.02 (docs/caption-reference.md): his entire
        # clip is chunk-replacement. There is no karaoke word-fill in it.
        ass = build_ass(words_from(SPEECH))

        self.assertTrue(
            all(style_of(line) == "ChunkPop" for line in dialogue_lines(ass))
        )

    def test_karaoke_can_be_chosen_as_the_base_style(self):
        # Kept switchable rather than deleted: the karaoke fill is still
        # approved, and which one wins is a look decision, not a code one.
        ass = build_ass(words_from(SPEECH), config={"base_style": "Karaoke"})

        self.assertTrue(
            all(style_of(line) == "Karaoke" for line in dialogue_lines(ass))
        )

    def test_an_unknown_base_style_is_refused_rather_than_guessed(self):
        # A typo in editing.yaml must not silently fall back to a look
        # nobody chose -- that renders a whole batch in the wrong style.
        with self.assertRaises(ValueError):
            build_ass(words_from(SPEECH), config={"base_style": "Kareoke"})

    def test_the_marked_moment_switches_to_the_bigger_style(self):
        ass = build_ass(
            words_from(SPEECH),
            kill_moment_sec=2.0,
            config={"max_words_per_chunk": 2},
        )
        styles = {style_of(line) for line in dialogue_lines(ass)}

        self.assertIn("Kill", styles)

    def test_speech_far_from_the_marked_moment_keeps_the_base_style(self):
        words = words_from([
            ("early", 0.0, 0.4), ("words", 0.4, 0.8),
            ("boom", 20.0, 20.4), ("headshot", 20.4, 21.0),
        ])

        ass = build_ass(words, kill_moment_sec=20.2,
                        config={"max_words_per_chunk": 2})
        lines = dialogue_lines(ass)

        self.assertEqual(style_of(lines[0]), "ChunkPop")
        self.assertEqual(style_of(lines[-1]), "Kill")

    def test_the_marked_moment_is_bigger_than_the_base_captions(self):
        # The only thing separating the moment from the rest is size now
        # that both use the same animation. If these ever match, the
        # marked moment stops reading as the marked moment.
        ass = build_ass(words_from(SPEECH), kill_moment_sec=2.0)

        base = int(style_fields(ass, "ChunkPop")["Fontsize"])
        kill = int(style_fields(ass, "Kill")["Fontsize"])

        self.assertGreater(kill, base)

    def test_the_window_around_the_moment_is_configurable(self):
        words = words_from([("boom", 10.0, 10.4)])

        wide = build_ass(words, kill_moment_sec=15.0,
                         config={"kill_window_before_sec": 6.0})
        narrow = build_ass(words, kill_moment_sec=15.0,
                           config={"kill_window_before_sec": 0.5})

        self.assertEqual(style_of(dialogue_lines(wide)[0]), "Kill")
        self.assertEqual(style_of(dialogue_lines(narrow)[0]), "ChunkPop")

    def test_the_karaoke_style_uses_karaoke_timing_tags(self):
        ass = build_ass(words_from(SPEECH), config={"base_style": "Karaoke"})

        self.assertIn(r"\k", text_of(dialogue_lines(ass)[0]))

    def test_the_highlight_follows_the_voice_rather_than_leading_it(self):
        # ASS fills from SecondaryColour to PrimaryColour as \k advances.
        # So the SPOKEN colour is Primary. Getting these the wrong way round
        # puts the highlight on words that have not been said yet.
        ass = build_ass(words_from(SPEECH))
        style = style_fields(ass, "Karaoke")

        self.assertEqual(style["PrimaryColour"], "&H0000E5FF")    # spoken
        self.assertEqual(style["SecondaryColour"], "&H00FFFFFF")  # upcoming


class Emphasis(unittest.TestCase):
    """
    @mussy.02 colours the WHOLE chunk, not one word inside it, and does it
    to roughly one caption in three. Colouring every chunk would make the
    amber mean nothing; colouring one word inside a 2-word chunk is the
    word-level habit these measurements contradict.
    """

    AMBER = "&H0000ADFF"

    def emphasised(self, ass):
        return [ln for ln in dialogue_lines(ass) if r"\c" + self.AMBER in text_of(ln)]

    def long_speech(self, count):
        return words_from([
            (f"word{i}", i * 1.0, i * 1.0 + 0.4) for i in range(count)
        ])

    def test_emphasis_colours_the_whole_chunk_not_one_word(self):
        ass = build_ass(
            words_from([("insane", 0.0, 0.4), ("shot", 0.4, 0.9)]),
            kill_moment_sec=0.5,
            config={"highlight_color": self.AMBER},
        )
        text = text_of(dialogue_lines(ass)[0])

        # One colour override opening the chunk, and no second one that
        # would mean the colour changes partway through it.
        self.assertEqual(text.count(r"\c" + self.AMBER), 1)
        self.assertRegex(text, r"\\c&H0000ADFF\}insane shot")

    def test_only_about_one_chunk_in_three_is_emphasised(self):
        ass = build_ass(
            self.long_speech(30),
            # min_chunk_sec off: this is about the emphasis RATE, and the
            # readability floor would merge these synthetic one-word
            # chunks and change the count for reasons unrelated to it.
            config={"max_words_per_chunk": 1, "min_chunk_sec": 0,
                    "highlight_color": self.AMBER},
        )
        lines = dialogue_lines(ass)

        self.assertEqual(len(lines), 30)
        self.assertEqual(len(self.emphasised(ass)), 10)

    def test_the_emphasis_rate_is_configurable(self):
        ass = build_ass(
            self.long_speech(30),
            config={"max_words_per_chunk": 1, "emphasis_every_n": 5,
                    "min_chunk_sec": 0,     # rate under test, not timing
                    "highlight_color": self.AMBER},
        )

        self.assertEqual(len(self.emphasised(ass)), 6)

    def test_the_marked_moment_is_always_emphasised(self):
        # Whatever the rate says, the line the clip exists for gets colour.
        ass = build_ass(
            self.long_speech(30),
            kill_moment_sec=0.2,
            config={"max_words_per_chunk": 1, "highlight_color": self.AMBER},
        )
        first = text_of(dialogue_lines(ass)[0])

        self.assertIn(r"\c" + self.AMBER, first)

    def test_word_level_emphasis_is_still_available(self):
        # The old behaviour, kept behind a flag rather than deleted.
        ass = build_ass(
            words_from([("the", 0.0, 0.2), ("headshot", 0.2, 0.9)]),
            kill_moment_sec=0.5,
            config={"emphasis_scope": "word", "highlight_color": self.AMBER},
        )
        text = text_of(dialogue_lines(ass)[0])

        self.assertRegex(text, r"the \{\\c&H0000ADFF\}headshot")

    def test_an_unknown_emphasis_scope_is_refused_rather_than_guessed(self):
        with self.assertRaises(ValueError):
            build_ass(words_from(SPEECH), config={"emphasis_scope": "phrase"})


class Safety(unittest.TestCase):
    def test_braces_in_speech_cannot_break_the_subtitle_format(self):
        # A literal { in caption text is an ASS override block. Unescaped,
        # the rest of the caption silently vanishes.
        ass = build_ass(words_from([("{weird}", 0.0, 0.5)]))

        self.assertNotIn("{weird}", text_of(dialogue_lines(ass)[0]))
        self.assertIn("weird", text_of(dialogue_lines(ass)[0]))

    def test_newlines_in_speech_do_not_split_the_dialogue_line(self):
        ass = build_ass(words_from([("two\nlines", 0.0, 0.5)]))

        self.assertEqual(len(dialogue_lines(ass)), 1)

    def test_text_stays_inside_the_safe_zone(self):
        # Top 15% and bottom 20-25% are YouTube UI; the right edge holds
        # the action buttons. Margins come from config/editing.yaml.
        ass = build_ass(words_from(SPEECH))
        style = style_fields(ass, "Karaoke")

        self.assertGreaterEqual(int(style["MarginL"]), 100)
        self.assertGreaterEqual(int(style["MarginR"]), 200)   # button column
        # 5 = centred vertically, the band clear of both UI strips.
        self.assertEqual(style["Alignment"], "5")

    def test_long_captions_wrap_instead_of_running_off_the_frame(self):
        # WrapStyle 2 means "never wrap". Anything wider than the frame is
        # then simply cut off at both edges -- which is exactly what
        # happened to "I wish I cared" in the first real render.
        ass = build_ass(words_from(SPEECH))

        self.assertIn("WrapStyle: 0", ass)

    def test_a_chunk_is_short_enough_to_fit_the_usable_width(self):
        # At ~92px Arial Bold in a 740px-wide safe box, roughly 16
        # characters fit per line. Two lines is the most that should ever
        # be needed; three is a wall of text.
        ass = build_ass(words_from(SPEECH))

        for line in dialogue_lines(ass):
            plain = re.sub(r"\{[^}]*\}", "", text_of(line))
            self.assertLessEqual(len(plain), 32)

    def test_the_font_is_the_one_the_render_can_actually_find(self):
        # The static ffmpeg has no font database, so the family named here
        # must exist in the fonts directory passed to libass.
        ass = build_ass(words_from(SPEECH), config={"font": "Impact"})

        self.assertIn("Impact", ass)


if __name__ == "__main__":
    unittest.main()


class ChunksMustBeOnScreenLongEnoughToRead(unittest.TestCase):
    """
    the operator, 2026-08-20, on the first published clip: "there was a slight
    sec that subtitle jumped in early seconds."

    Measured on that clip: the first caption was on screen for 0.23s and
    the next for 0.41s, each with a pop animation. Speech onset was fine
    -- audio started at 0.10s and whisper's first word was at 0.09s -- so
    nothing was out of sync. The chunks were simply too short to read, and
    a quarter-second caption with a scale animation reads as a flicker.

    Whisper crams the opening words of a clip: it timed "This" at 0.07s
    and "a" at 0.04s. So this is worst exactly where he saw it, at the
    start.
    """

    def words(self, spans):
        return [Word(text=t, start=a, end=b) for t, a, b in spans]

    def test_a_too_short_chunk_is_merged_forward(self):
        # Three quick words, then a normal one.
        words = self.words([("This", 0.09, 0.16), ("was", 0.16, 0.28),
                            ("a", 0.28, 0.32), ("huge", 0.32, 1.20)])
        ass = build_ass(words, config={"min_chunk_sec": 0.5,
                                       "max_words_per_chunk": 3})
        for start, end in caption_spans(ass):
            self.assertGreaterEqual(round(end - start, 2), 0.5,
                                    "no caption may flash by")

    def test_a_long_enough_chunk_is_left_alone(self):
        words = self.words([("something", 0.0, 0.9), ("longer", 0.9, 1.8)])
        ass = build_ass(words, config={"min_chunk_sec": 0.5,
                                       "max_words_per_chunk": 1})
        spans = caption_spans(ass)
        self.assertEqual(len(spans), 2, "these were already readable")

    def test_no_word_is_lost_when_chunks_merge(self):
        words = self.words([("a", 0.0, 0.05), ("b", 0.05, 0.1),
                            ("c", 0.1, 0.15), ("d", 0.15, 0.2),
                            ("e", 0.2, 1.5)])
        ass = build_ass(words, config={"min_chunk_sec": 0.5})
        text = " ".join(caption_texts(ass))
        for letter in "abcde":
            self.assertIn(letter, text)

    def test_the_last_chunk_is_extended_rather_than_dropped(self):
        """
        A short final chunk has nothing to merge forward into, so it must
        be held on screen instead -- losing the last words would be worse.
        """
        words = self.words([("long", 0.0, 1.4), ("end", 1.4, 1.5)])
        ass = build_ass(words, config={"min_chunk_sec": 0.5,
                                       "max_words_per_chunk": 1})
        spans = caption_spans(ass)
        self.assertGreaterEqual(round(spans[-1][1] - spans[-1][0], 2), 0.5)
        self.assertIn("end", " ".join(caption_texts(ass)))
