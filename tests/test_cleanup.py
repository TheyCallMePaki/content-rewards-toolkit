#!/usr/bin/env python3
"""
Tests for src/cleanup.py -- deleting footage after the retention window.

Run:
    ./venv/bin/python -m unittest discover -s tests

This is the only module in the project that destroys data, so the tests
are written around what must NEVER happen as much as what must happen:

    * nothing inside the iCloud drop folder is ever touched -- those are
      the master copies, and the whole reason a 3-day rule is safe is
      that a master still exists somewhere
    * nothing is deleted without being listed first
    * age is measured from when the file ARRIVED here, not from whatever
      modification time a copy inherited
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import cleanup  # noqa: E402
from cleanup import CleanupError  # noqa: E402

NOW = datetime(2026, 8, 13, 12, 0, 0, tzinfo=timezone.utc)


def age_file(path: Path, days: float) -> None:
    """Make a file look like it landed here `days` ago."""
    when = (NOW - timedelta(days=days)).timestamp()
    os.utime(path, (when, when))


class TempFolders(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cleanup-test-"))
        self.backup = self.tmp / "footage" / "backup"
        self.backup.mkdir(parents=True)
        self.state_path = self.tmp / "state.json"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_footage(self, name: str, days_old: float, size: int = 2048) -> Path:
        path = self.backup / name
        path.write_bytes(b"0" * size)
        age_file(path, days_old)
        return path


class RetentionWindow(TempFolders):
    def test_footage_older_than_three_days_is_deleted(self):
        old = self.make_footage("fortnite-1.mp4", days_old=4)

        report = cleanup.run_cleanup(
            [self.backup], now=NOW, dry_run=False, state_path=self.state_path
        )

        self.assertFalse(old.exists())
        self.assertEqual(len(report.deleted), 1)

    def test_footage_younger_than_three_days_is_kept(self):
        young = self.make_footage("fortnite-2.mp4", days_old=1)

        report = cleanup.run_cleanup(
            [self.backup], now=NOW, dry_run=False, state_path=self.state_path
        )

        self.assertTrue(young.exists())
        self.assertEqual(report.deleted, [])
        self.assertEqual(len(report.kept), 1)

    def test_unused_footage_is_deleted_too(self):
        # "3 days after download whether we use it or nah" -- nothing here
        # checks whether a clip was ever cut from it.
        never_used = self.make_footage("never-touched.mp4", days_old=5)

        cleanup.run_cleanup(
            [self.backup], now=NOW, dry_run=False, state_path=self.state_path
        )

        self.assertFalse(never_used.exists())

    def test_exactly_at_the_boundary_is_kept(self):
        # Off-by-one here costs real footage. Delete strictly OLDER than 3 days.
        edge = self.make_footage("edge.mp4", days_old=3)

        cleanup.run_cleanup(
            [self.backup], now=NOW, dry_run=False, state_path=self.state_path
        )

        self.assertTrue(edge.exists())


class ArrivalTime(TempFolders):
    def test_age_comes_from_when_it_arrived_not_the_inherited_mtime(self):
        # Copying preserves the original's modification time, so a backup
        # made today can carry a date from months ago. Deleting on that
        # would destroy footage the moment it was taken in.
        path = self.make_footage("fortnite-1.mp4", days_old=90)
        self.state_path.write_text(json.dumps({
            "version": 1,
            "sources": {
                "abc123": {
                    "source_name": "fortnite-1.mp4",
                    "backup_path": str(path),
                    "accepted_at": (NOW - timedelta(days=1)).isoformat(),
                }
            },
        }))

        report = cleanup.run_cleanup(
            [self.backup], now=NOW, dry_run=False, state_path=self.state_path
        )

        self.assertTrue(path.exists())
        self.assertEqual(report.deleted, [])

    def test_the_record_is_marked_when_footage_is_deleted(self):
        path = self.make_footage("fortnite-1.mp4", days_old=10)
        self.state_path.write_text(json.dumps({
            "version": 1,
            "sources": {
                "abc123": {
                    "source_name": "fortnite-1.mp4",
                    "backup_path": str(path),
                    "accepted_at": (NOW - timedelta(days=10)).isoformat(),
                }
            },
        }))

        cleanup.run_cleanup(
            [self.backup], now=NOW, dry_run=False, state_path=self.state_path
        )

        saved = json.loads(self.state_path.read_text())
        self.assertIn("footage_deleted_at", saved["sources"]["abc123"])


class Safety(TempFolders):
    def test_it_refuses_to_clean_the_icloud_drop_folder(self):
        # The masters live there. Nothing automatic may ever delete them.
        with self.assertRaises(CleanupError) as ctx:
            cleanup.run_cleanup(
                [cleanup.PROTECTED_DIR / "anything"],
                now=NOW, dry_run=True, state_path=self.state_path,
            )
        self.assertIn("iCloud", str(ctx.exception))

    def test_a_dry_run_deletes_nothing(self):
        old = self.make_footage("fortnite-1.mp4", days_old=9)

        report = cleanup.run_cleanup(
            [self.backup], now=NOW, dry_run=True, state_path=self.state_path
        )

        self.assertTrue(old.exists())
        self.assertEqual(len(report.deleted), 1)   # listed, not performed
        self.assertTrue(report.dry_run)

    def test_gitkeep_and_hidden_files_are_never_deleted(self):
        keep = self.backup / ".gitkeep"
        keep.write_text("")
        age_file(keep, 400)

        cleanup.run_cleanup(
            [self.backup], now=NOW, dry_run=False, state_path=self.state_path
        )

        self.assertTrue(keep.exists())

    def test_a_missing_folder_is_not_an_error(self):
        report = cleanup.run_cleanup(
            [self.tmp / "not-here"], now=NOW, dry_run=False,
            state_path=self.state_path,
        )

        self.assertEqual(report.deleted, [])

    def test_it_reports_how_much_space_was_freed(self):
        self.make_footage("a.mp4", days_old=4, size=1000)
        self.make_footage("b.mp4", days_old=4, size=2000)

        report = cleanup.run_cleanup(
            [self.backup], now=NOW, dry_run=False, state_path=self.state_path
        )

        self.assertEqual(report.freed_bytes, 3000)


class Subfolders(TempFolders):
    def test_campaign_footage_folders_are_cleaned_too(self):
        campaign_footage = self.tmp / "campaigns" / "fortnite-summer" / "footage"
        campaign_footage.mkdir(parents=True)
        supplied = campaign_footage / "supplied-vod.mp4"
        supplied.write_bytes(b"0" * 500)
        age_file(supplied, 6)

        cleanup.run_cleanup(
            [self.tmp / "campaigns"], now=NOW, dry_run=False,
            state_path=self.state_path,
        )

        self.assertFalse(supplied.exists())

    def test_empty_folders_are_left_alone(self):
        campaign_footage = self.tmp / "campaigns" / "fortnite-summer" / "footage"
        campaign_footage.mkdir(parents=True)

        cleanup.run_cleanup(
            [self.tmp / "campaigns"], now=NOW, dry_run=False,
            state_path=self.state_path,
        )

        self.assertTrue(campaign_footage.is_dir())


if __name__ == "__main__":
    unittest.main()
