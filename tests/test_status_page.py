"""
The page itself.

Two rules it must never break:

  * NOTHING EXTERNAL. No <script>, <link>, <img>, @import or url(). This
    Mac freezes Chrome outright on the Content Rewards dashboard, so the
    page stays light by rule rather than by luck -- and a snapshot opened
    from a phone with no network still has to render.
  * IT SAYS WHEN IT WAS MADE. The phone copy is a snapshot published by
    hand. A snapshot that cannot be told from a live view is worse than
    no page at all.
"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from status import (  # noqa: E402
    CampaignRow,
    ClipRow,
    Liveness,
    Section,
    Status,
    WindowRow,
    parse_log,
)
from status_page import render_page, summary_line  # noqa: E402


def a_status(**overrides) -> Status:
    base = dict(
        generated_at=datetime(2026, 8, 20, 18, 30, 0),
        liveness=Liveness("dead",
                          "STOPPED: no process running, last activity 3h ago "
                          "at 'render'.",
                          "rendering vid2 (15.0s, framing fit)"),
        run=parse_log(
            "[2026-08-20 15:30:00] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 15:30:00] fetching ONE window: 60s from 455s\n"
            "[2026-08-20 15:34:00] transcribing the window\n"
            "[2026-08-20 15:36:00]   cut 44.7s +15.0s (moment at 3.3s)\n"
            "[2026-08-20 15:36:00]   rendering vid2 (15.0s, framing fit)\n"),
        clips=Section([
            ClipRow("sample-campaign", "vid1", 466.1, 28.4, "mYeIgWOcl1U",
                    "https://www.youtube.com/watch?v=mYeIgWOcl1U",
                    "2026-08-17T14:19:52", False),
            ClipRow("sample-campaign", "vid2", 499.7, 15.0, "Z1Lgi3QzHNQ",
                    "https://www.youtube.com/watch?v=Z1Lgi3QzHNQ",
                    "2026-08-20T03:58:41", True),
        ], ""),
        campaigns=Section([
            CampaignRow("sample-campaign", "joined", "2026-08-15", 2, 6,
                        "education",
                        "$121.41 of $1,500 spent, $1,378.59 left — as "
                        "recorded 2026-08-20",
                        [WindowRow("sample-campaign-455s+60s.mp4", 230.3, 2.5, 11.5)]),
        ], ""),
        quota_state="clear",
        quota_detail="[2026-08-20 16:59:41] quota has cleared",
    )
    base.update(overrides)
    return Status(**base)


class NothingExternal(unittest.TestCase):

    def test_the_page_loads_nothing_from_anywhere(self):
        html = render_page(a_status())
        for forbidden in ("<script", "<link", "<img", "@import", "url("):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, html)

    def test_youtube_anchors_are_fine_and_present(self):
        # An <a href> is a link the reader may click, not a resource the
        # page fetches. The clips are useless without them.
        html = render_page(a_status())
        self.assertIn('href="https://www.youtube.com/watch?v=mYeIgWOcl1U"',
                      html)

    def test_it_is_a_whole_document(self):
        html = render_page(a_status())
        self.assertTrue(html.lstrip().startswith("<!doctype html>"))
        self.assertIn("</html>", html)


class TheNowBlock(unittest.TestCase):

    def test_the_generated_time_is_on_the_page(self):
        html = render_page(a_status())
        self.assertIn("2026-08-20 18:30", html)

    def test_dead_is_impossible_to_miss(self):
        html = render_page(a_status())
        self.assertIn("STOPPED: no process running", html)
        self.assertIn('class="state dead"', html)

    def test_the_stage_chain_shows_done_current_and_todo(self):
        html = render_page(a_status())
        self.assertIn('class="stage done">fetch', html)
        self.assertIn('class="stage done">transcribe', html)
        self.assertIn('class="stage now">render', html)
        self.assertIn('class="stage todo">upload', html)

    def test_no_run_yet_renders_without_a_chain(self):
        html = render_page(a_status(
            run=None,
            liveness=Liveness("none", "No build has run yet.", "")))
        self.assertIn("No build has run yet", html)
        self.assertNotIn('class="stage', html)


class UnknownIsNeverZero(unittest.TestCase):

    def test_an_unreadable_ledger_says_so_instead_of_showing_none(self):
        html = render_page(a_status(
            clips=Section([], "The clip ledger could not be read.")))
        self.assertIn("could not be read", html)
        self.assertNotIn("No clips yet", html)

    def test_genuinely_no_clips_says_no_clips(self):
        html = render_page(a_status(clips=Section([], "")))
        self.assertIn("No clips yet", html)

    def test_an_unreadable_roster_says_so(self):
        html = render_page(a_status(
            campaigns=Section([], "The roster could not be read.")))
        self.assertIn("could not be read", html)


class Escaping(unittest.TestCase):

    def test_log_text_cannot_inject_markup(self):
        # Log lines carry whatever an exception said, and a filename in
        # this project can contain brackets. Angle brackets must not
        # become tags.
        html = render_page(a_status(
            liveness=Liveness("failed", "Build stopped.",
                              "STOPPED -- <script>alert(1)</script> & co")))
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&amp; co", html)


class TheSummaryLine(unittest.TestCase):

    def test_one_line_a_person_can_read_in_the_terminal(self):
        line = summary_line(a_status())
        self.assertIn("STOPPED", line)
        self.assertIn("2 clip", line)
        self.assertEqual(line.count("\n"), 0)

    def test_it_says_unknown_when_the_ledger_is_unreadable(self):
        line = summary_line(a_status(
            clips=Section([], "The clip ledger could not be read.")))
        self.assertIn("unknown", line)
        self.assertNotIn("0 clip", line)


class TheQuotaSurvivesAFailureNextToIt(unittest.TestCase):
    """Drive quota is not a detail of the roster, so it does not vanish with it.

    The quota card was built after the campaigns section returned early,
    so an unreadable roster took the quota off the page with it -- and a
    page with no quota line does not look broken, it looks like there is
    nothing to say. Losing "blocked" silently is how a build gets started
    into a wall. The two states are read from different files and fail
    independently, so they must render independently.
    """

    def test_it_shows_when_the_roster_cannot_be_read(self):
        page = render_page(a_status(
            campaigns=Section([], "The roster could not be read."),
            quota_state="blocked",
            quota_detail="Drive said no at 04:12."))
        self.assertIn("Drive quota", page)
        self.assertIn("blocked", page)
        self.assertIn("Drive said no at 04:12.", page)

    def test_it_shows_when_the_roster_is_empty(self):
        page = render_page(a_status(
            campaigns=Section([], ""),
            quota_state="blocked",
            quota_detail="Drive said no at 04:12."))
        self.assertIn("Drive quota", page)
        self.assertIn("blocked", page)

    def test_the_roster_note_is_still_shown_beside_it(self):
        page = render_page(a_status(
            campaigns=Section([], "The roster could not be read.")))
        self.assertIn("The roster could not be read.", page)


class ReadsOnANarrowPhone(unittest.TestCase):
    """A video id has no spaces, and a table cell will not break it.

    the operator opens this on a phone. An unbroken 11-character id plus a
    timestamp pushed the clips table ~30px past a 375px viewport, so the
    page scrolled sideways. Nothing is wrong with the data -- it just
    could not be read, which for a page whose only job is being read is
    the same as being wrong.
    """

    def test_table_cells_may_break_a_long_unbroken_token(self):
        page = render_page(a_status())
        self.assertRegex(page, r"td\s*\{[^}]*overflow-wrap:\s*anywhere")


class TheCommandItself(unittest.TestCase):
    """
    It runs against the real repository, because the one thing a status
    tool must never do is fail. Exit 0 on any readable repo -- this is a
    reporting tool and it must not become something that can fail a build.
    """

    def test_it_runs_on_this_repo_and_writes_a_page(self):
        import subprocess
        root = Path(__file__).resolve().parent.parent
        done = subprocess.run(
            [sys.executable, str(root / "src" / "status.py")],
            capture_output=True, text=True, timeout=60, cwd=str(root))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.strip(), "it printed no summary")
        page = root / "status.html"
        self.assertTrue(page.exists())
        self.assertIn("<!doctype html>", page.read_text())


if __name__ == "__main__":
    unittest.main()
