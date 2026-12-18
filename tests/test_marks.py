#!/usr/bin/env python3
"""
Tests for src/marks.py -- parsing the .txt file that sits next to each video.

Run:
    ./venv/bin/python -m unittest discover -s tests

The format being tested is the one documented for the operator in
"HOW TO USE THIS FOLDER.txt" inside the iCloud drop folder:

    campaign: fortnite-summer
    4:32 | sniper headshot from tower, enemy team wipes after

If this parser and that document ever disagree, the document wins --
he reads it, the parser does not.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from marks import Mark, MarksError, parse_marks, parse_timestamp  # noqa: E402


class ParseTimestamp(unittest.TestCase):
    def test_minutes_and_seconds(self):
        self.assertEqual(parse_timestamp("4:32"), 272.0)

    def test_hours_minutes_seconds(self):
        self.assertEqual(parse_timestamp("1:04:32"), 3872.0)

    def test_fractional_seconds(self):
        self.assertEqual(parse_timestamp("0:10.5"), 10.5)

    def test_rejects_seconds_over_59(self):
        # 4:75 is always a typo. Silently reading it as 5:15 would cut
        # the wrong moment and waste a render.
        with self.assertRaises(MarksError) as ctx:
            parse_timestamp("4:75")
        self.assertIn("75", str(ctx.exception))

    def test_rejects_bare_number(self):
        # "95" could mean 95 seconds or 95 minutes. Guessing wrong cuts
        # the wrong part of the video, so ask instead of assuming.
        with self.assertRaises(MarksError) as ctx:
            parse_timestamp("95")
        self.assertIn("1:35", str(ctx.exception))

    def test_rejects_words(self):
        with self.assertRaises(MarksError):
            parse_timestamp("about four minutes")


class ParseMarksFile(unittest.TestCase):
    def test_reads_campaign_and_two_marks(self):
        result = parse_marks(
            "campaign: fortnite-summer\n"
            "4:32 | sniper headshot from tower, enemy team wipes after\n"
            "7:15 | clutch 1v3 in final circle on low health\n"
        )
        self.assertEqual(result.campaign, "fortnite-summer")
        self.assertEqual(len(result.marks), 2)
        self.assertEqual(result.marks[0].seconds, 272.0)
        self.assertEqual(
            result.marks[0].description,
            "sniper headshot from tower, enemy team wipes after",
        )
        self.assertEqual(result.marks[1].seconds, 435.0)

    def test_campaign_is_none_when_not_given(self):
        result = parse_marks("4:32 | sniper headshot from tower\n")
        self.assertIsNone(result.campaign)
        self.assertEqual(len(result.marks), 1)

    def test_ignores_blank_lines_and_comments(self):
        result = parse_marks(
            "\n"
            "# my notes, ignore this\n"
            "4:32 | sniper headshot\n"
            "\n"
            "   \n"
            "# 9:99 | this line is commented out\n"
            "7:15 | clutch 1v3\n"
        )
        self.assertEqual(len(result.marks), 2)

    def test_keeps_the_order_written(self):
        # His order is his priority order. Do not sort it.
        result = parse_marks("7:15 | later moment\n4:32 | earlier moment\n")
        self.assertEqual([m.seconds for m in result.marks], [435.0, 272.0])

    def test_tolerates_missing_spaces_around_the_pipe(self):
        result = parse_marks("4:32|sniper headshot\n")
        self.assertEqual(result.marks[0].description, "sniper headshot")

    def test_error_names_the_line_number_and_the_line(self):
        with self.assertRaises(MarksError) as ctx:
            parse_marks("4:32 | good line\n9:99 | bad timestamp\n")
        message = str(ctx.exception)
        self.assertIn("line 2", message)
        self.assertIn("9:99", message)

    def test_missing_pipe_is_an_error_that_explains_the_format(self):
        with self.assertRaises(MarksError) as ctx:
            parse_marks("4:32 sniper headshot from tower\n")
        message = str(ctx.exception)
        self.assertIn("|", message)
        self.assertIn("line 1", message)

    def test_empty_file_is_an_error(self):
        with self.assertRaises(MarksError) as ctx:
            parse_marks("campaign: fortnite-summer\n")
        self.assertIn("no timestamps", str(ctx.exception).lower())

    def test_missing_description_warns_but_keeps_the_mark(self):
        # The clip is still cuttable; only searchability suffers.
        # Refusing the whole file over this would be worse.
        result = parse_marks("4:32 |\n7:15 | clutch 1v3\n")
        self.assertEqual(len(result.marks), 2)
        self.assertEqual(result.marks[0].description, "")
        self.assertTrue(any("4:32" in w for w in result.warnings))

    def test_duplicate_timestamp_is_kept_once_with_a_warning(self):
        result = parse_marks(
            "4:32 | sniper headshot\n"
            "4:32 | same moment written twice\n"
            "7:15 | clutch 1v3\n"
        )
        self.assertEqual(len(result.marks), 2)
        self.assertEqual(result.marks[0].description, "sniper headshot")
        self.assertTrue(any("4:32" in w for w in result.warnings))

    def test_campaign_slug_is_normalised(self):
        # He may type the name with capitals, spaces, or a stray .txt --
        # all three have to resolve to the same campaign folder.
        result = parse_marks("campaign: Fortnite Summer.txt\n4:32 | x\n")
        self.assertEqual(result.campaign, "fortnite-summer")

    def test_mark_records_the_line_number_for_later_messages(self):
        result = parse_marks("# note\n4:32 | sniper headshot\n")
        self.assertIsInstance(result.marks[0], Mark)
        self.assertEqual(result.marks[0].line_number, 2)


if __name__ == "__main__":
    unittest.main()
