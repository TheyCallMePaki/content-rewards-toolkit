#!/usr/bin/env python3
"""
Tests for src/intake.py -- reading the iCloud drop folder safely.

Run:
    ./venv/bin/python -m unittest discover -s tests

These use real files in a real temporary folder rather than mocks. The
whole point of this module is correct behaviour against a filesystem
that lies to you (iCloud placeholders, half-synced files, truncated
video), and a mocked filesystem cannot lie in the same ways.

One real 1-second video is built with ffmpeg once for the whole class,
because on this Mac every encode costs seconds.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import intake  # noqa: E402
from intake import IntakeError  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FFMPEG = Path(shutil.which("ffmpeg") or PROJECT_ROOT / "bin" / "ffmpeg")
FFPROBE = intake.FFPROBE


def make_video(path: Path, seconds: int = 1) -> None:
    """A real, tiny, valid mp4 with both a video and an audio stream."""
    subprocess.run(
        [
            str(FFMPEG), "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=160x120:rate=10",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
            "-shortest", str(path),
        ],
        check=True,
        capture_output=True,
    )


class TempFolder(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="intake-test-"))
        self.drop = self.tmp / "DROP CLIPS HERE"
        (self.drop / "CAMPAIGN INFO").mkdir(parents=True)
        (self.drop / "HOW TO USE THIS FOLDER.txt").write_text("instructions\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_marks(self, name: str, body: str) -> Path:
        path = self.drop / f"{name}.txt"
        path.write_text(body)
        return path


class Placeholders(TempFolder):
    """
    iCloud does not keep every file on disk. An evicted file is replaced by
    a hidden stub named `.<original>.icloud`. Treating one as footage would
    hand ffmpeg a few hundred bytes of XML.
    """

    def test_stub_is_recognised_as_not_downloaded(self):
        (self.drop / ".fortnite-1.mp4.icloud").write_bytes(b"stub")
        self.write_marks("fortnite-1", "4:32 | sniper headshot\n")

        report = intake.scan_footage(self.drop)

        self.assertEqual(report.ready, [])
        self.assertEqual(len(report.waiting), 1)
        self.assertIn("fortnite-1.mp4", report.waiting[0].name)
        self.assertIn("not downloaded", report.waiting[0].reason.lower())

    def test_real_file_wins_over_a_leftover_stub(self):
        # After a download completes the stub should be gone, but if both
        # exist the real file is the truth.
        make_video(self.drop / "fortnite-1.mp4")
        (self.drop / ".fortnite-1.mp4.icloud").write_bytes(b"stub")
        self.write_marks("fortnite-1", "0:00.2 | sniper headshot\n")

        report = intake.scan_footage(self.drop, stability_interval=0.01)

        self.assertEqual(len(report.ready), 1)


class Pairing(TempFolder):
    def test_video_and_marks_with_the_same_name_make_one_job(self):
        make_video(self.drop / "fortnite-1.mp4")
        self.write_marks(
            "fortnite-1",
            "campaign: fortnite-summer\n0:00.2 | sniper headshot from tower\n",
        )

        report = intake.scan_footage(self.drop, stability_interval=0.01)

        self.assertEqual(len(report.ready), 1)
        job = report.ready[0]
        self.assertEqual(job.video.name, "fortnite-1.mp4")
        self.assertEqual(job.campaign, "fortnite-summer")
        self.assertEqual(len(job.marks), 1)

    def test_video_without_marks_is_reported_not_silently_skipped(self):
        make_video(self.drop / "fortnite-1.mp4")

        report = intake.scan_footage(self.drop, stability_interval=0.01)

        self.assertEqual(report.ready, [])
        self.assertEqual(len(report.problems), 1)
        self.assertIn("fortnite-1.txt", report.problems[0].reason)

    def test_marks_without_a_video_is_reported(self):
        self.write_marks("fortnite-1", "4:32 | sniper headshot\n")

        report = intake.scan_footage(self.drop, stability_interval=0.01)

        self.assertEqual(len(report.problems), 1)
        self.assertIn("no video", report.problems[0].reason.lower())

    def test_the_instructions_file_is_not_treated_as_marks(self):
        # It lives in the drop folder permanently and has no video.
        # Reporting it as a problem every single run would train him to
        # ignore the report.
        report = intake.scan_footage(self.drop, stability_interval=0.01)

        self.assertEqual(report.problems, [])

    def test_campaign_info_folder_is_not_scanned_for_footage(self):
        make_video(self.drop / "CAMPAIGN INFO" / "brand-sizzle.mp4")

        report = intake.scan_footage(self.drop, stability_interval=0.01)

        self.assertEqual(report.ready, [])
        self.assertEqual(report.problems, [])

    def test_a_broken_marks_file_reports_instead_of_crashing(self):
        make_video(self.drop / "fortnite-1.mp4")
        self.write_marks("fortnite-1", "9:99 | bad timestamp\n")

        report = intake.scan_footage(self.drop, stability_interval=0.01)

        self.assertEqual(report.ready, [])
        self.assertEqual(len(report.problems), 1)
        self.assertIn("line 1", report.problems[0].reason)


class Stability(TempFolder):
    """A file still syncing must not be touched."""

    def test_a_file_still_growing_is_not_ready(self):
        path = self.drop / "growing.mp4"
        path.write_bytes(b"0" * 1000)

        def grow(_seconds):
            with path.open("ab") as handle:
                handle.write(b"0" * 1000)

        self.assertFalse(intake.is_stable(path, interval=0.01, sleeper=grow))

    def test_a_file_that_stopped_changing_is_ready(self):
        path = self.drop / "settled.mp4"
        path.write_bytes(b"0" * 1000)

        self.assertTrue(intake.is_stable(path, interval=0.01))

    def test_a_still_syncing_video_is_reported_as_waiting_not_broken(self):
        path = self.drop / "fortnite-1.mp4"
        path.write_bytes(b"0" * 1000)
        self.write_marks("fortnite-1", "4:32 | sniper headshot\n")

        def grow(_seconds):
            with path.open("ab") as handle:
                handle.write(b"0" * 1000)

        report = intake.scan_footage(self.drop, stability_interval=0.01, sleeper=grow)

        self.assertEqual(report.ready, [])
        self.assertEqual(len(report.waiting), 1)
        self.assertIn("still", report.waiting[0].reason.lower())


class Validation(TempFolder):
    def test_a_real_video_reports_its_duration_and_streams(self):
        path = self.drop / "clip.mp4"
        make_video(path, seconds=1)

        info = intake.probe_video(path)

        self.assertAlmostEqual(info.duration_sec, 1.0, delta=0.4)
        self.assertTrue(info.has_video)
        self.assertTrue(info.has_audio)

    def test_a_file_that_is_not_video_is_rejected_in_plain_language(self):
        path = self.drop / "notavideo.mp4"
        path.write_bytes(b"this is not a video" * 100)

        with self.assertRaises(IntakeError) as ctx:
            intake.probe_video(path)
        self.assertIn("notavideo.mp4", str(ctx.exception))

    def test_a_mark_past_the_end_of_the_video_is_a_problem(self):
        # A 1-second clip cannot contain a moment at 4:32. Without this
        # check ffmpeg happily renders nothing at all.
        make_video(self.drop / "fortnite-1.mp4", seconds=1)
        self.write_marks("fortnite-1", "4:32 | sniper headshot\n")

        report = intake.scan_footage(self.drop, stability_interval=0.01)

        self.assertEqual(report.ready, [])
        self.assertEqual(len(report.problems), 1)
        self.assertIn("4:32", report.problems[0].reason)
        self.assertIn("1", report.problems[0].reason)  # the real length


class Fingerprints(TempFolder):
    def test_the_same_file_fingerprints_the_same_twice(self):
        path = self.drop / "a.mp4"
        make_video(path)

        self.assertEqual(intake.fingerprint(path), intake.fingerprint(path))

    def test_different_content_fingerprints_differently(self):
        a = self.drop / "a.mp4"
        b = self.drop / "b.mp4"
        make_video(a, seconds=1)
        make_video(b, seconds=2)

        self.assertNotEqual(intake.fingerprint(a), intake.fingerprint(b))

    def test_renaming_a_file_does_not_change_its_fingerprint(self):
        # Idempotency has to survive him tidying up filenames, otherwise
        # the same footage gets rendered and uploaded twice.
        path = self.drop / "a.mp4"
        make_video(path)
        first = intake.fingerprint(path)
        renamed = self.drop / "a-renamed.mp4"
        path.rename(renamed)

        self.assertEqual(intake.fingerprint(renamed), first)


class StateFile(TempFolder):
    def test_recording_a_source_makes_it_seen_next_time(self):
        state_path = self.tmp / "state.json"
        state = intake.State.load(state_path)
        self.assertFalse(state.seen("abc123"))

        state.record("abc123", {"video": "fortnite-1.mp4", "marks": 2})
        state.save()

        self.assertTrue(intake.State.load(state_path).seen("abc123"))

    def test_a_missing_state_file_starts_empty(self):
        state = intake.State.load(self.tmp / "does-not-exist.json")
        self.assertFalse(state.seen("anything"))

    def test_a_corrupt_state_file_stops_the_run(self):
        # Treating an unreadable state file as "nothing processed yet"
        # would re-render and re-upload everything. Stop and say so.
        state_path = self.tmp / "state.json"
        state_path.write_text("{ this is not json")

        with self.assertRaises(IntakeError) as ctx:
            intake.State.load(state_path)
        self.assertIn("state.json", str(ctx.exception))

    def test_already_processed_footage_is_skipped_on_the_next_scan(self):
        make_video(self.drop / "fortnite-1.mp4")
        self.write_marks("fortnite-1", "0:00.2 | sniper headshot\n")
        state_path = self.tmp / "state.json"

        first = intake.scan_footage(
            self.drop, stability_interval=0.01, state_path=state_path
        )
        self.assertEqual(len(first.ready), 1)

        intake.accept(first.ready[0], state_path=state_path,
                      backup_dir=self.tmp / "backup")

        second = intake.scan_footage(
            self.drop, stability_interval=0.01, state_path=state_path
        )
        self.assertEqual(second.ready, [])
        self.assertEqual(len(second.already_done), 1)


class Backup(TempFolder):
    def test_accepting_copies_the_video_out_and_leaves_the_original(self):
        # "Optimize Mac Storage" can evict a file from iCloud after we have
        # looked at it, so work happens on our own copy. And nothing in the
        # drop folder is ever modified or deleted.
        source = self.drop / "fortnite-1.mp4"
        make_video(source)
        self.write_marks("fortnite-1", "0:00.2 | sniper headshot\n")
        backup_dir = self.tmp / "backup"
        state_path = self.tmp / "state.json"

        report = intake.scan_footage(
            self.drop, stability_interval=0.01, state_path=state_path
        )
        accepted = intake.accept(
            report.ready[0], state_path=state_path, backup_dir=backup_dir
        )

        self.assertTrue(accepted.backup_path.exists())
        self.assertEqual(
            accepted.backup_path.stat().st_size, source.stat().st_size
        )
        self.assertTrue(source.exists())
        self.assertTrue((self.drop / "fortnite-1.txt").exists())

    def test_the_marks_file_is_backed_up_alongside_the_video(self):
        make_video(self.drop / "fortnite-1.mp4")
        self.write_marks("fortnite-1", "0:00.2 | sniper headshot\n")
        backup_dir = self.tmp / "backup"
        state_path = self.tmp / "state.json"

        report = intake.scan_footage(
            self.drop, stability_interval=0.01, state_path=state_path
        )
        accepted = intake.accept(
            report.ready[0], state_path=state_path, backup_dir=backup_dir
        )

        self.assertTrue(
            accepted.backup_path.with_suffix(".txt").exists()
        )

    def test_state_records_enough_to_audit_later(self):
        make_video(self.drop / "fortnite-1.mp4")
        self.write_marks("fortnite-1", "0:00.2 | sniper headshot\n")
        state_path = self.tmp / "state.json"

        report = intake.scan_footage(
            self.drop, stability_interval=0.01, state_path=state_path
        )
        intake.accept(report.ready[0], state_path=state_path,
                      backup_dir=self.tmp / "backup")

        saved = json.loads(state_path.read_text())
        entry = list(saved["sources"].values())[0]
        self.assertEqual(entry["source_name"], "fortnite-1.mp4")
        self.assertEqual(entry["mark_count"], 1)
        self.assertIn("accepted_at", entry)


if __name__ == "__main__":
    unittest.main()
