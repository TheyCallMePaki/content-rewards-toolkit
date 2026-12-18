"""
How long a fetched window stays on disk.

the operator's rule, 2026-08-20: "keep the window as long as we create vid for
them, if its over whether the budget or time delete, or we didnt used it
for 14 days also delete."

It replaces "delete immediately after use", which cost a day: vid1's
window still held the moment that became vid2, and the pipeline was one
step from throwing it away while Drive's quota was exhausted and it could
not have been fetched again.

The three ways a window dies:
  1. its campaign is over -- not `joined` any more
  2. nothing has cut from it in 14 days
  3. someone deletes it by hand

The general 3-day footage rule must NOT apply to windows. A window is not
arriving footage; it is a working copy we are actively mining.
"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from cleanup import WINDOW_RETENTION_DAYS, is_window, window_candidates  # noqa: E402

NOW = datetime(2026, 8, 20, 12, 0, 0)


class NamingAWindow(unittest.TestCase):
    """Windows are named by the span they hold, so they are recognisable."""

    def test_a_window_is_recognised(self):
        self.assertTrue(is_window(Path("sample-campaign-455s+60s.mp4")))

    def test_a_cut_is_not_a_window(self):
        self.assertFalse(is_window(Path("cut_vid1.mp4")))

    def test_a_rendered_clip_is_not_a_window(self):
        self.assertFalse(is_window(Path("[Nate Herk] clipping vid1.mp4")))

    def test_the_campaign_slug_comes_back_out(self):
        self.assertEqual(is_window(Path("sample-campaign-455s+60s.mp4")), "sample-campaign")


class WhenAWindowIsDeleted(unittest.TestCase):

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.work = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def window(self, name: str, *, used_days_ago: float) -> Path:
        path = self.work / name
        path.write_bytes(b"x")
        when = (NOW - timedelta(days=used_days_ago)).timestamp()
        import os
        os.utime(path, (when, when))
        return path

    def names(self, **kw):
        args = dict(now=NOW, joined={"sample-campaign"})
        args.update(kw)
        return [c.path.name for c in window_candidates(self.work, **args)]

    def test_a_window_in_active_use_is_kept(self):
        self.window("sample-campaign-455s+60s.mp4", used_days_ago=2)
        self.assertEqual(self.names(), [])

    def test_a_window_untouched_for_14_days_goes(self):
        self.window("sample-campaign-455s+60s.mp4", used_days_ago=15)
        self.assertEqual(self.names(), ["sample-campaign-455s+60s.mp4"])

    def test_the_boundary_is_not_deleted_early(self):
        self.window("sample-campaign-455s+60s.mp4",
                    used_days_ago=WINDOW_RETENTION_DAYS - 0.1)
        self.assertEqual(self.names(), [])

    def test_a_window_whose_campaign_ended_goes_however_fresh(self):
        """Budget spent or campaign closed -- there is nothing left to cut for."""
        self.window("old-campaign-100s+60s.mp4", used_days_ago=0)
        got = self.names()
        self.assertEqual(got, ["old-campaign-100s+60s.mp4"])

    def test_the_reason_says_which_rule_fired(self):
        self.window("sample-campaign-455s+60s.mp4", used_days_ago=20)
        self.window("old-campaign-1s+60s.mp4", used_days_ago=0)
        reasons = {c.path.name: c.reason
                   for c in window_candidates(self.work, now=NOW,
                                              joined={"sample-campaign"})}
        self.assertIn("14 days", reasons["sample-campaign-455s+60s.mp4"])
        self.assertIn("no longer joined", reasons["old-campaign-1s+60s.mp4"])

    def test_non_windows_are_never_touched_by_this_rule(self):
        (self.work / "cut_vid1.mp4").write_bytes(b"x")
        self.assertEqual(self.names(), [])


if __name__ == "__main__":
    unittest.main()
