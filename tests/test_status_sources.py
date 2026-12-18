"""
Reading the pipeline's state files without ever lying about them.

The governing rule, from the spec: never show a confident wrong number.
An unreadable ledger must read "unknown", never "0 clips" -- because a
zero would tell the operator no clips were made when two are live on YouTube.

Every "cannot read it" case below is a real one: the file missing before
a first run, a partial write, and a hand-edit that broke the syntax.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from status import read_clips  # noqa: E402


LEDGER = {
    "clips": [
        {"campaign": "sample-campaign", "source_id": "17oW3PbnneBc", "name": "vid1",
         "start": 466.1, "length": 28.4,
         "published_at": "2026-08-17T14:19:52", "video_id": "mYeIgWOcl1U"},
        {"campaign": "sample-campaign", "source_id": "17oW3PbnneBc", "name": "vid2",
         "start": 499.72, "length": 15.04,
         "published_at": "2026-08-20T03:58:41", "video_id": "Z1Lgi3QzHNQ"},
    ]
}


class Clips(unittest.TestCase):

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ledger = self.root / "clip_ledger.json"
        self.pending = self.root / "pending_approval"
        self.pending.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, payload) -> None:
        self.ledger.write_text(json.dumps(payload))

    def test_reads_every_clip_with_a_watchable_link(self):
        self.write(LEDGER)
        section = read_clips(self.ledger, self.pending)
        self.assertEqual(section.note, "")
        self.assertEqual(len(section.rows), 2)
        self.assertEqual(section.rows[0].name, "vid1")
        self.assertEqual(section.rows[0].video_id, "mYeIgWOcl1U")
        self.assertEqual(section.rows[0].url,
                         "https://www.youtube.com/watch?v=mYeIgWOcl1U")

    def test_a_clip_still_in_pending_approval_is_marked_awaiting(self):
        self.write(LEDGER)
        (self.pending / "[Nate Herk] clipping vid2.mp4").write_bytes(b"x")
        rows = {row.name: row for row in read_clips(self.ledger,
                                                    self.pending).rows}
        self.assertTrue(rows["vid2"].awaiting)
        self.assertFalse(rows["vid1"].awaiting)

    def test_no_ledger_yet_is_an_empty_list_not_an_unknown(self):
        # A first run has genuinely made no clips. That is a fact, not a
        # gap -- so it reads as zero rows with no warning note.
        section = read_clips(self.ledger, self.pending)
        self.assertEqual(section.rows, [])
        self.assertEqual(section.note, "")

    def test_a_corrupt_ledger_is_UNKNOWN_and_never_zero(self):
        self.ledger.write_text("{not json at all")
        section = read_clips(self.ledger, self.pending)
        self.assertEqual(section.rows, [])
        self.assertIn("could not be read", section.note)
        self.assertIn(str(self.ledger), section.note)

    def test_a_clip_with_no_video_id_gets_no_fabricated_link(self):
        self.write({"clips": [
            {"campaign": "sample-campaign", "source_id": "x", "name": "vid3",
             "start": 1.0, "length": 20.0, "published_at": "", "video_id": ""},
        ]})
        row = read_clips(self.ledger, self.pending).rows[0]
        self.assertEqual(row.url, "")

    def test_an_unexpected_field_does_not_break_the_read(self):
        # src/clip_ledger.py builds Entry(**row), so a new field there
        # would raise. This is a display, so it must survive one.
        self.write({"clips": [
            {"campaign": "sample-campaign", "source_id": "x", "name": "vid1",
             "start": 1.0, "length": 20.0, "video_id": "abc",
             "published_at": "", "some_future_field": 42},
        ]})
        section = read_clips(self.ledger, self.pending)
        self.assertEqual(section.note, "")
        self.assertEqual(section.rows[0].name, "vid1")

    def test_a_missing_pending_folder_does_not_break_the_read(self):
        # This test used to also assert note == "", which is what made the
        # silence a rule. The read surviving is the real requirement; the
        # silence was the defect -- see
        # NotCheckingIsNotTheSameAsNothingWaiting below. Rows still parse
        # and awaiting still defaults to False; what changed is that the
        # page now admits it could not check.
        self.write(LEDGER)
        section = read_clips(self.ledger, self.root / "gone")
        self.assertEqual(section.rows[0].name, "vid1")
        self.assertFalse(section.rows[0].awaiting)


from datetime import datetime, timedelta  # noqa: E402  (add to the top block)

from status import (  # noqa: E402
    Section,
    read_campaigns,
    read_quota,
)

ROSTER = """\
campaigns:
  - slug: sample-campaign
    status: joined
    joined_date: "2026-08-15"
    clip_cap: 6
    youtube_category: education
    budget:
      total: 1500
      spent: 121.41
      checked: "2026-08-20"
    sources:
      - 17oW3PbnneBc
  - slug: someone-else
    status: pending_join
    clip_cap: 3
    youtube_category: entertainment
    sources:
      - abc123
"""

NOW = datetime(2026, 8, 20, 18, 0, 0)


class Campaigns(unittest.TestCase):

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.roster = self.root / "roster.yaml"
        self.work = self.root / "work"
        self.work.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def clips(self, *names) -> Section:
        from status import ClipRow
        return Section([
            ClipRow(campaign="sample-campaign", name=n, start=0.0, length=20.0,
                    video_id="x", url="", published_at="", awaiting=False)
            for n in names], "")

    def test_reads_every_campaign_not_only_the_joined_ones(self):
        # A campaign he has not joined still belongs on the page -- seeing
        # "pending_join" is how he remembers to decide.
        self.roster.write_text(ROSTER)
        section = read_campaigns(self.roster, self.work, self.clips(),
                                 now=NOW)
        self.assertEqual([row.slug for row in section.rows],
                         ["sample-campaign", "someone-else"])
        self.assertEqual(section.rows[1].status, "pending_join")

    def test_counts_clips_used_against_the_cap(self):
        self.roster.write_text(ROSTER)
        section = read_campaigns(self.roster, self.work,
                                 self.clips("vid1", "vid2"), now=NOW)
        self.assertEqual(section.rows[0].used, 2)
        self.assertEqual(section.rows[0].cap, 6)

    def test_budget_always_carries_the_date_it_was_recorded(self):
        # It is typed in by hand from the Content Rewards page. Without the
        # date, a number from three weeks ago reads as today's.
        self.roster.write_text(ROSTER)
        row = read_campaigns(self.roster, self.work, self.clips(),
                             now=NOW).rows[0]
        self.assertIn("121.41", row.budget)
        self.assertIn("1,500", row.budget)
        self.assertIn("2026-08-20", row.budget)

    def test_no_budget_block_says_not_recorded_rather_than_zero(self):
        self.roster.write_text(ROSTER)
        row = read_campaigns(self.roster, self.work, self.clips(),
                             now=NOW).rows[1]
        self.assertIn("not recorded", row.budget)

    def test_an_unreadable_roster_is_unknown_never_no_campaigns(self):
        self.roster.write_text("campaigns: [oh: dear: no\n")
        section = read_campaigns(self.roster, self.work, self.clips(),
                                 now=NOW)
        self.assertEqual(section.rows, [])
        self.assertIn("could not be read", section.note)

    def test_a_missing_roster_is_unknown_too(self):
        section = read_campaigns(self.root / "gone.yaml", self.work,
                                 self.clips(), now=NOW)
        self.assertEqual(section.rows, [])
        self.assertIn("could not be read", section.note)


class Windows(unittest.TestCase):
    """A window is ~20 minutes of download against a quota shared with
    every other clipper on the campaign. Its 14-day clock is the most
    expensive number on the page, so it is counted from LAST USE --
    build_clips touches the file each time it cuts."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.roster = self.root / "roster.yaml"
        self.roster.write_text(ROSTER)
        self.work = self.root / "work"
        self.work.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def empty(self) -> Section:
        return Section([], "")

    def make_window(self, name: str, *, days_old: float) -> Path:
        path = self.work / name
        path.write_bytes(b"0" * 2_000_000)
        stamp = (NOW - timedelta(days=days_old)).timestamp()
        import os
        os.utime(path, (stamp, stamp))
        return path

    def test_a_window_shows_its_size_and_days_left(self):
        self.make_window("sample-campaign-455s+60s.mp4", days_old=3)
        row = read_campaigns(self.roster, self.work, self.empty(),
                             now=NOW).rows[0].windows[0]
        self.assertEqual(row.name, "sample-campaign-455s+60s.mp4")
        self.assertAlmostEqual(row.size_mb, 2.0, places=1)
        self.assertAlmostEqual(row.days_unused, 3.0, places=1)
        self.assertAlmostEqual(row.days_left, 11.0, places=1)

    def test_an_overdue_window_shows_zero_left_never_a_negative(self):
        self.make_window("sample-campaign-455s+60s.mp4", days_old=20)
        row = read_campaigns(self.roster, self.work, self.empty(),
                             now=NOW).rows[0].windows[0]
        self.assertEqual(row.days_left, 0.0)

    def test_a_window_lands_on_its_own_campaign(self):
        self.make_window("someone-else-100s+60s.mp4", days_old=1)
        rows = read_campaigns(self.roster, self.work, self.empty(),
                              now=NOW).rows
        self.assertEqual(rows[0].windows, [])
        self.assertEqual(len(rows[1].windows), 1)

    def test_cut_and_caption_files_are_not_windows(self):
        (self.work / "cut_vid2.mp4").write_bytes(b"x")
        (self.work / "captions_vid2.ass").write_text("x")
        (self.work / "words_vid2.json").write_text("{}")
        rows = read_campaigns(self.roster, self.work, self.empty(),
                              now=NOW).rows
        self.assertEqual(rows[0].windows, [])

    def test_a_missing_work_folder_does_not_break_the_read(self):
        section = read_campaigns(self.roster, self.root / "gone",
                                 self.empty(), now=NOW)
        self.assertEqual(section.note, "")
        self.assertEqual(section.rows[0].windows, [])


class Quota(unittest.TestCase):
    """The watcher's log is the only record of whether Drive is answering.
    build_clips lines are tee'd into the same file, so only the watcher's
    own wording counts -- and only the LAST one."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.log = Path(self._tmp.name) / "quota_watch.log"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_the_last_word_wins(self):
        self.log.write_text(
            "[2026-08-20 03:00:00] still blocked by the download quota\n"
            "[2026-08-20 16:59:41] quota has cleared -- building the clips\n"
        )
        state, detail = read_quota(self.log)
        self.assertEqual(state, "clear")
        self.assertIn("16:59", detail)

    def test_blocked_is_reported_as_blocked(self):
        self.log.write_text(
            "[2026-08-20 16:59:41] quota has cleared -- building the clips\n"
            "[2026-08-20 17:30:00] still blocked by the download quota\n"
        )
        self.assertEqual(read_quota(self.log)[0], "blocked")

    def test_a_check_only_run_counts_as_clear(self):
        self.log.write_text(
            "[2026-08-20 17:30:00] quota is CLEAR -- Drive is serving the "
            "file (checked, built nothing)\n")
        self.assertEqual(read_quota(self.log)[0], "clear")

    def test_no_answer_from_drive_is_unknown_not_blocked(self):
        # This exact confusion cost a day in session 6: a broken probe
        # logged "no answer" for hours while the quota was already clear.
        self.log.write_text(
            "[2026-08-20 17:30:00] no answer from Drive -- will try again\n")
        self.assertEqual(read_quota(self.log)[0], "unknown")

    def test_build_lines_in_the_same_file_are_ignored(self):
        self.log.write_text(
            "[2026-08-20 16:59:41] quota has cleared -- building the clips\n"
            "[2026-08-20 16:59:44] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 16:59:44] STOPPED -- moment 1: target of 18s\n"
        )
        self.assertEqual(read_quota(self.log)[0], "clear")

    def test_a_missing_log_is_unknown(self):
        self.assertEqual(read_quota(Path("/nowhere/quota.log"))[0], "unknown")


class ABadRowDoesNotTakeThePageDown(unittest.TestCase):
    """One unreadable entry must cost one entry, not the whole command.

    float() on the ledger's numbers sat outside the try that guards the
    parse, so a single non-numeric start raised straight through gather()
    and main() -- no page written, non-zero exit. The ledger is written
    with a plain write_text, so a build killed mid-write can leave exactly
    that: valid JSON, one garbled row. A tool built to report a killed
    build must not be killed by the evidence of one.
    """

    def _ledger(self, tmp, clips):
        path = Path(tmp) / "clip_ledger.json"
        path.write_text(json.dumps({"clips": clips}))
        return path

    def test_a_non_numeric_start_does_not_raise(self):
        with TemporaryDirectory() as tmp:
            path = self._ledger(tmp, [
                {"name": "vid1", "start": "nope", "length": 28.4,
                 "video_id": "aaa"},
                {"name": "vid2", "start": 499.7, "length": 15.0,
                 "video_id": "bbb"},
            ])
            section = read_clips(path, Path(tmp) / "pending")
            self.assertEqual([row.name for row in section.rows], ["vid2"])

    def test_it_says_a_row_was_dropped_instead_of_miscounting(self):
        with TemporaryDirectory() as tmp:
            path = self._ledger(tmp, [
                {"name": "vid1", "start": "nope", "length": 28.4,
                 "video_id": "aaa"},
            ])
            section = read_clips(path, Path(tmp) / "pending")
            self.assertNotEqual(section.note, "")
            self.assertIn("1", section.note)


class AMalformedListIsUnknownNotEmpty(unittest.TestCase):
    """Dropping the "-" in YAML must not read as "there are none".

    list() over a mapping yields its keys, every key fails the isinstance
    check, and the loop finishes with no rows and no note -- so a roster
    holding a joined campaign renders "No campaigns in the roster." The
    roster is hand-edited by rule, which is exactly where that slip lives.
    """

    def test_a_mapping_where_clips_should_be_a_list_is_unknown(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "clip_ledger.json"
            path.write_text(json.dumps({"clips": {"vid1": {"name": "vid1"}}}))
            section = read_clips(path, Path(tmp) / "pending")
            self.assertNotEqual(section.note, "")

    def test_a_mapping_where_campaigns_should_be_a_list_is_unknown(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "roster.yaml"
            path.write_text("campaigns:\n  sample-campaign:\n    status: joined\n")
            section = read_campaigns(path, Path(tmp), Section([], ""),
                                     now=datetime(2026, 8, 22, 0, 0, 0))
            self.assertNotEqual(section.note, "")


class UndecodableBytesAreUnknownNotACrash(unittest.TestCase):
    """read_log and read_quota replace bad bytes; these two did not.

    A write truncated inside a multi-byte character raises
    UnicodeDecodeError, which is a ValueError and so slips past both
    except tuples. Same failure as a bad row, same one-line fix, and the
    drift between the four readers is its own hazard.
    """

    def test_a_truncated_ledger_does_not_raise(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "clip_ledger.json"
            path.write_bytes(b'{"clips": [{"name": "caf\xc3')
            section = read_clips(path, Path(tmp) / "pending")
            self.assertNotEqual(section.note, "")

    def test_a_truncated_roster_does_not_raise(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "roster.yaml"
            path.write_bytes(b'campaigns:\n  - slug: caf\xc3')
            # Must not raise. Replacing the broken byte can leave VALID
            # YAML, in which case there is nothing to complain about --
            # the requirement is that gather() survives, not that it
            # notes something.
            section = read_campaigns(path, Path(tmp), Section([], ""),
                                     now=datetime(2026, 8, 22, 0, 0, 0))
            self.assertIsInstance(section, Section)


class NotCheckingIsNotTheSameAsNothingWaiting(unittest.TestCase):
    """An unreadable pending_approval/ must not clear everyone's flag.

    "awaiting you" is the signal the operator's review actually runs on. If the
    directory cannot be read, every clip silently renders as handled --
    telling him a clip needs nothing when it may need him. A missing
    LEDGER genuinely means zero clips on a first run; a missing pending
    directory means no such thing.
    """

    def test_a_missing_pending_directory_is_noted(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "clip_ledger.json"
            path.write_text(json.dumps(LEDGER))
            section = read_clips(path, Path(tmp) / "nowhere")
            self.assertNotEqual(section.note, "")
            self.assertIn("awaiting", section.note.lower())

    def test_a_readable_empty_pending_directory_is_not_noted(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "clip_ledger.json"
            path.write_text(json.dumps(LEDGER))
            pending = Path(tmp) / "pending"
            pending.mkdir()
            section = read_clips(path, pending)
            self.assertEqual(section.note, "")


if __name__ == "__main__":
    unittest.main()
