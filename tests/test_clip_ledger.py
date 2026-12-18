#!/usr/bin/env python3
"""
Tests for src/clip_ledger.py.

Run:
    ./venv/bin/python -m unittest discover -s tests

WHY THIS EXISTS

the operator, 2026-08-15: "there cant be same clips two times it has to be
different." It is also a campaign rule -- Nate Herk's brief bans "posting
the same edit across multiple accounts" and "re-uploading another clipper's
work" -- and YouTube treats duplicate uploads as reused content.

The failure mode is quiet. Nothing errors when the same 25 seconds gets cut
again a week later; it renders perfectly, uploads fine, and the damage only
shows up as a strike or a withheld payout. So the ledger has to refuse
overlaps rather than trust anyone to remember.

Overlap, not equality. A clip starting one second later is the same clip.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from clip_ledger import ClipLedger, DuplicateClip  # noqa: E402


class TheLedger(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "clips.json"
        self.addCleanup(self._tmp.cleanup)
        self.ledger = ClipLedger(self.path)

    def record(self, start, length, name="vid1", source="src-a"):
        self.ledger.record(campaign="demo", source_id=source, name=name,
                           start=start, length=length)

    # ---- the core promise ----------------------------------------------

    def test_an_identical_span_is_refused(self):
        self.record(100.0, 25.0)
        with self.assertRaises(DuplicateClip):
            self.ledger.check(campaign="demo", source_id="src-a",
                              start=100.0, length=25.0)

    def test_an_overlapping_span_is_refused(self):
        # Shifted by a second is not a different clip.
        self.record(100.0, 25.0)
        with self.assertRaises(DuplicateClip):
            self.ledger.check(campaign="demo", source_id="src-a",
                              start=101.0, length=25.0)

    def test_a_span_swallowing_an_old_one_is_refused(self):
        self.record(100.0, 25.0)
        with self.assertRaises(DuplicateClip):
            self.ledger.check(campaign="demo", source_id="src-a",
                              start=90.0, length=60.0)

    def test_a_clear_span_is_allowed(self):
        self.record(100.0, 25.0)
        self.ledger.check(campaign="demo", source_id="src-a",
                          start=130.0, length=20.0)

    def test_touching_but_not_overlapping_is_allowed(self):
        # 100-125 then 125-145 share only the boundary instant.
        self.record(100.0, 25.0)
        self.ledger.check(campaign="demo", source_id="src-a",
                          start=125.0, length=20.0)

    def test_the_same_span_in_a_different_source_is_allowed(self):
        # Two recordings both have a 100s mark; they are different footage.
        self.record(100.0, 25.0, source="src-a")
        self.ledger.check(campaign="demo", source_id="src-b",
                          start=100.0, length=25.0)

    # ---- durability -----------------------------------------------------

    def test_it_survives_being_reloaded(self):
        self.record(100.0, 25.0)
        again = ClipLedger(self.path)
        with self.assertRaises(DuplicateClip):
            again.check(campaign="demo", source_id="src-a",
                        start=100.0, length=25.0)

    def test_a_missing_file_is_an_empty_ledger_not_an_error(self):
        fresh = ClipLedger(Path(self._tmp.name) / "nothing-here.json")
        fresh.check(campaign="demo", source_id="src-a", start=0.0, length=10.0)

    def test_an_unreadable_ledger_stops_the_run(self):
        # Same reasoning as data/state.json: treating a corrupt ledger as
        # "nothing published yet" would re-cut and re-upload everything.
        self.path.write_text("{ this is not json")
        with self.assertRaises(Exception) as caught:
            ClipLedger(self.path).check(campaign="demo", source_id="a",
                                        start=0.0, length=5.0)
        self.assertNotIsInstance(caught.exception, DuplicateClip)

    # ---- what it can tell the picker ------------------------------------

    def test_it_lists_used_spans_for_one_source(self):
        self.record(100.0, 25.0, name="vid1")
        self.record(200.0, 20.0, name="vid2")
        self.record(300.0, 20.0, name="vid3", source="src-b")
        spans = self.ledger.used_spans(campaign="demo", source_id="src-a")
        self.assertEqual([(s.start, s.length) for s in spans],
                         [(100.0, 25.0), (200.0, 20.0)])

    def test_it_counts_what_a_campaign_has_shipped(self):
        self.record(100.0, 25.0, name="vid1")
        self.record(200.0, 20.0, name="vid2")
        self.assertEqual(self.ledger.count(campaign="demo"), 2)
        self.assertEqual(self.ledger.count(campaign="other"), 0)

    def test_the_next_name_does_not_reuse_a_number(self):
        # Output files are exactly "[Campaign] clipping vidN". Reusing N
        # would overwrite a published clip's file on disk.
        self.record(100.0, 25.0, name="vid1")
        self.record(200.0, 20.0, name="vid2")
        self.assertEqual(self.ledger.next_name(campaign="demo"), "vid3")

    def test_the_first_clip_of_a_campaign_is_vid1(self):
        self.assertEqual(self.ledger.next_name(campaign="demo"), "vid1")


if __name__ == "__main__":
    unittest.main()
