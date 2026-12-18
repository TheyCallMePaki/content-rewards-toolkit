#!/usr/bin/env python3
"""
Intake: read the iCloud drop folder safely and decide what is ready to cut.

    ./venv/bin/python src/intake.py

This is the front door of the pipeline. It does four jobs and nothing else:

    1. Pair each video with its marks file (same name, .mp4 and .txt)
    2. Refuse to touch anything that is not fully on this Mac and finished
       syncing
    3. Never process the same footage twice
    4. Copy the footage out of iCloud before any work happens

It renders nothing and uploads nothing. Deciding *what* to do is a separate
step, on purpose: this one can be run any time to see the state of the
folder without changing anything except the backup copy and the record of
what has been accepted.

WHY THE PARANOIA
----------------
iCloud is not an ordinary folder. It lies in three ways that all produce
garbage output if believed:

    * A file visible in Finder may not exist on disk. iCloud replaces
      evicted files with a hidden stub named `.<original>.icloud`. Handing
      that to ffmpeg means handing it a few hundred bytes of XML.
    * A file may be half-downloaded right now. Its size grows while you
      read it.
    * "Optimize Mac Storage" can evict a file again *after* it has been
      checked, which is why everything is copied to footage/backup/ before
      any real work starts.

Nothing in the drop folder is ever modified or deleted. It is his folder.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from marks import Mark, MarksError, parse_marks  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_DROP_DIR = (
    Path.home()
    / "Library/Mobile Documents/com~apple~CloudDocs"
    / "ContentRewards/DROP CLIPS HERE"
)
DEFAULT_STATE_PATH = PROJECT_ROOT / "data" / "state.json"
DEFAULT_BACKUP_DIR = PROJECT_ROOT / "footage" / "backup"
FFPROBE = Path(shutil.which("ffprobe") or PROJECT_ROOT / "bin" / "ffprobe")

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"}

# Lives in the drop folder permanently and has no video beside it.
# Reporting it as a problem on every run would teach him to ignore the
# report, which is worse than not printing one.
IGNORED_TXT_NAMES = {"how to use this folder.txt"}
IGNORED_DIR_NAMES = {"campaign info"}

# How long a file must sit unchanged before it counts as finished syncing.
STABILITY_INTERVAL_SEC = 5.0

# A moment marked this close to the end leaves nothing to cut after it.
MIN_TAIL_SEC = 1.0


class IntakeError(Exception):
    """Raised with a message already written in plain language."""


@dataclass
class VideoInfo:
    duration_sec: float
    has_video: bool
    has_audio: bool
    width: int
    height: int
    size_bytes: int


@dataclass
class Job:
    """One source video plus everything needed to cut it. Nothing done yet."""

    video: Path
    marks_path: Path
    campaign: Optional[str]
    marks: List[Mark]
    info: VideoInfo
    fingerprint: str
    warnings: List[str] = field(default_factory=list)


@dataclass
class Accepted:
    job: Job
    backup_path: Path
    fingerprint: str


@dataclass
class Note:
    """Something the human needs to read: a problem, or a not-yet."""

    name: str
    reason: str


@dataclass
class Report:
    ready: List[Job] = field(default_factory=list)
    waiting: List[Note] = field(default_factory=list)
    problems: List[Note] = field(default_factory=list)
    already_done: List[Note] = field(default_factory=list)


# --------------------------------------------------------------- iCloud


def is_placeholder_stub(path: Path) -> bool:
    """True for the hidden `.name.mp4.icloud` file iCloud leaves behind."""
    return path.name.startswith(".") and path.name.endswith(".icloud")


def stub_target_name(stub: Path) -> str:
    """`.fortnite-1.mp4.icloud` -> `fortnite-1.mp4`"""
    return stub.name[1:-len(".icloud")]


def is_stable(
    path: Path,
    interval: float = STABILITY_INTERVAL_SEC,
    sleeper: Callable[[float], None] = time.sleep,
    checks: int = 2,
) -> bool:
    """
    True once the file has stopped changing.

    Size *and* modification time are compared, because a sync can rewrite
    a block without changing the total size. `sleeper` is injectable so
    the tests do not have to actually wait five seconds.
    """
    def snapshot() -> tuple:
        stat = path.stat()
        return (stat.st_size, stat.st_mtime_ns)

    last = snapshot()
    for _ in range(max(1, checks - 1)):
        sleeper(interval)
        current = snapshot()
        if current != last:
            return False
        last = current
    return True


# ---------------------------------------------------------- fingerprints

# Head and tail only. A full hash of a multi-gigabyte recording would take
# minutes on this CPU, and every run would pay it again. Size plus the
# first and last 8 MB is enough to tell two of his recordings apart, and
# it deliberately excludes the filename so that renaming a file does not
# make the pipeline treat it as new footage.
FINGERPRINT_CHUNK = 8 * 1024 * 1024


def fingerprint(path: Path) -> str:
    size = path.stat().st_size
    digest = hashlib.sha256()
    digest.update(str(size).encode())

    with path.open("rb") as handle:
        digest.update(handle.read(FINGERPRINT_CHUNK))
        if size > FINGERPRINT_CHUNK * 2:
            handle.seek(-FINGERPRINT_CHUNK, os.SEEK_END)
            digest.update(handle.read(FINGERPRINT_CHUNK))

    return digest.hexdigest()


# ---------------------------------------------------------------- probe


def probe_video(path: Path, ffprobe: Path = FFPROBE) -> VideoInfo:
    """
    Ask ffprobe what this file really is.

    A truncated download can still look plausible by size, so the only
    trustworthy check is whether a decoder can read the header.
    """
    if not Path(ffprobe).exists():
        raise IntakeError(
            f"ffprobe is missing at {ffprobe}\n"
            "Install FFmpeg and add ffprobe to PATH."
        )

    result = subprocess.run(
        [
            str(ffprobe), "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(path),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise IntakeError(
            f"{path.name} is not a video file that can be read.\n"
            f"Most likely it is still downloading from iCloud, or the copy "
            f"is damaged.\n"
            f"Fix: open it in QuickTime. If it will not play there, "
            f"re-export it and drop it in again."
        )

    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]

    duration = float(data.get("format", {}).get("duration") or 0.0)
    if duration <= 0 or not video_streams:
        raise IntakeError(
            f"{path.name} has no readable video in it.\n"
            f"Fix: check the file plays in QuickTime, then drop it in again."
        )

    return VideoInfo(
        duration_sec=duration,
        has_video=True,
        has_audio=bool(audio_streams),
        width=int(video_streams[0].get("width") or 0),
        height=int(video_streams[0].get("height") or 0),
        size_bytes=path.stat().st_size,
    )


# ---------------------------------------------------------------- state


class State:
    """
    The record of which source footage has already been taken in.

    Keyed by fingerprint, not filename, so renaming or re-copying a file
    does not cause the same gameplay to be cut and uploaded twice.
    """

    VERSION = 1

    def __init__(self, path: Path, data: Dict):
        self.path = Path(path)
        self.data = data

    @classmethod
    def load(cls, path: Path) -> "State":
        path = Path(path)
        if not path.exists():
            return cls(path, {"version": cls.VERSION, "sources": {}})

        try:
            data = json.loads(path.read_text())
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            # Treating an unreadable record as "nothing processed yet" would
            # re-render and re-upload everything already published. Stop.
            raise IntakeError(
                f"The record of processed footage is unreadable:\n"
                f"    {path}\n"
                f"Nothing has been changed. Until this is fixed the pipeline "
                f"cannot tell what it has already done, and running anyway "
                f"could upload duplicates.\n"
                f"Fix: restore that file from git, or if you are certain "
                f"nothing has been processed yet, delete it.\n\n"
                f"(Technical: {exc})"
            ) from None

        data.setdefault("sources", {})
        return cls(path, data)

    def seen(self, source_fingerprint: str) -> bool:
        return source_fingerprint in self.data["sources"]

    def entry(self, source_fingerprint: str) -> Optional[Dict]:
        return self.data["sources"].get(source_fingerprint)

    def record(self, source_fingerprint: str, info: Dict) -> None:
        self.data["sources"][source_fingerprint] = info

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temporary file and swap it in, so an interruption
        # mid-write cannot leave a half-written record behind.
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(self.data, indent=2, sort_keys=True))
        temporary.replace(self.path)


# ----------------------------------------------------------------- scan


def scan_footage(
    drop_dir: Path = DEFAULT_DROP_DIR,
    *,
    stability_interval: float = STABILITY_INTERVAL_SEC,
    sleeper: Callable[[float], None] = time.sleep,
    state_path: Path = DEFAULT_STATE_PATH,
    ffprobe: Path = FFPROBE,
) -> Report:
    """
    Look at the drop folder and sort everything in it into four buckets:
    ready, waiting, problems, already done. Changes nothing.
    """
    drop_dir = Path(drop_dir)
    if not drop_dir.is_dir():
        raise IntakeError(
            f"The drop folder does not exist:\n    {drop_dir}\n"
            f"Fix: check iCloud Drive is turned on, or create the folder."
        )

    state = State.load(state_path)
    report = Report()

    videos: Dict[str, Path] = {}
    marks_files: Dict[str, Path] = {}
    stub_names: List[str] = []

    for entry in sorted(drop_dir.iterdir()):
        if entry.is_dir():
            continue
        if is_placeholder_stub(entry):
            stub_names.append(stub_target_name(entry))
            continue
        if entry.name.startswith("."):
            continue

        suffix = entry.suffix.lower()
        if suffix in VIDEO_EXTENSIONS:
            videos[entry.stem] = entry
        elif suffix == ".txt":
            if entry.name.lower() in IGNORED_TXT_NAMES:
                continue
            marks_files[entry.stem] = entry

    # Files iCloud has not brought down to this Mac yet.
    for name in stub_names:
        stem = Path(name).stem
        suffix = Path(name).suffix.lower()
        if suffix in VIDEO_EXTENSIONS and stem not in videos:
            report.waiting.append(Note(
                name=name,
                reason=("not downloaded from iCloud yet. Open the folder in "
                        "Finder and double-click it, or wait for iCloud to "
                        "finish."),
            ))
        elif suffix == ".txt" and stem not in marks_files:
            report.waiting.append(Note(
                name=name,
                reason="not downloaded from iCloud yet.",
            ))

    # A .txt with no video beside it.
    for stem, path in marks_files.items():
        if stem in videos:
            continue
        if any(Path(n).stem == stem for n in stub_names):
            continue        # already reported as waiting
        report.problems.append(Note(
            name=path.name,
            reason=(f"no video found for it. It needs a video with the same "
                    f"name, for example {stem}.mp4"),
        ))

    for stem, video in videos.items():
        marks_path = marks_files.get(stem)
        if marks_path is None:
            report.problems.append(Note(
                name=video.name,
                reason=(f"no timestamps file. Add {stem}.txt next to it, "
                        f"with one line per moment: 4:32 | what happens"),
            ))
            continue

        if not is_stable(video, interval=stability_interval, sleeper=sleeper):
            report.waiting.append(Note(
                name=video.name,
                reason="still being written or still syncing. Left alone.",
            ))
            continue

        try:
            source_fingerprint = fingerprint(video)
        except OSError as exc:
            report.problems.append(Note(
                name=video.name,
                reason=f"could not be read from disk. (Technical: {exc})",
            ))
            continue

        if state.seen(source_fingerprint):
            report.already_done.append(Note(
                name=video.name,
                reason="already taken in on an earlier run. Skipped.",
            ))
            continue

        try:
            parsed = parse_marks(marks_path.read_text())
        except MarksError as exc:
            report.problems.append(Note(name=marks_path.name, reason=str(exc)))
            continue

        try:
            info = probe_video(video, ffprobe=ffprobe)
        except IntakeError as exc:
            report.problems.append(Note(name=video.name, reason=str(exc)))
            continue

        # Past the end is fatal: there is nothing there to cut, and the
        # usual cause is marking the wrong video.
        past_end = [m for m in parsed.marks if m.seconds >= info.duration_sec]
        if past_end:
            listed = ", ".join(m.timestamp for m in past_end)
            report.problems.append(Note(
                name=marks_path.name,
                reason=(f"these timestamps are past the end of the video: "
                        f"{listed}. {video.name} is only "
                        f"{info.duration_sec:.1f} seconds long.\n"
                        f"Fix: check you marked the right video."),
            ))
            continue

        # Close to the end only warns. The moment is real, there is just
        # little room after it, which the render step has to work around.
        tight = [
            m for m in parsed.marks
            if info.duration_sec - m.seconds < MIN_TAIL_SEC
        ]
        warnings = list(parsed.warnings)
        for mark in tight:
            warnings.append(
                f"{mark.timestamp} is only "
                f"{info.duration_sec - mark.seconds:.1f}s before the end of "
                f"the video, so there is very little to show after it."
            )

        report.ready.append(Job(
            video=video,
            marks_path=marks_path,
            campaign=parsed.campaign,
            marks=parsed.marks,
            info=info,
            fingerprint=source_fingerprint,
            warnings=warnings,
        ))

    return report


def accept(
    job: Job,
    *,
    state_path: Path = DEFAULT_STATE_PATH,
    backup_dir: Path = DEFAULT_BACKUP_DIR,
) -> Accepted:
    """
    Take a job in: copy the footage out of iCloud and record it as processed.

    Copying first is not optional. "Optimize Mac Storage" can evict the
    original at any moment, including between this scan and the render, and
    build step 6 requires a backup before processing regardless.
    """
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)

    backup_path = backup_dir / job.video.name
    if backup_path.exists():
        # Same name, different footage. Keep both rather than overwrite.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup_path = backup_dir / f"{job.video.stem}-{stamp}{job.video.suffix}"

    shutil.copy2(job.video, backup_path)
    shutil.copy2(job.marks_path, backup_path.with_suffix(".txt"))

    # copy2 preserves the original's modification time, which for a
    # recording made weeks ago would make the fresh backup look ancient --
    # and src/cleanup.py deletes footage by age. Stamp both copies with
    # the moment they arrived here instead.
    now = time.time()
    os.utime(backup_path, (now, now))
    os.utime(backup_path.with_suffix(".txt"), (now, now))

    state = State.load(state_path)
    state.record(job.fingerprint, {
        "source_name": job.video.name,
        "source_path": str(job.video),
        "backup_path": str(backup_path),
        "campaign": job.campaign,
        "mark_count": len(job.marks),
        "duration_sec": round(job.info.duration_sec, 2),
        "size_bytes": job.info.size_bytes,
        "accepted_at": datetime.now(timezone.utc).isoformat(),
    })
    state.save()

    return Accepted(job=job, backup_path=backup_path,
                    fingerprint=job.fingerprint)


# ------------------------------------------------------------------ CLI


def _print_report(report: Report) -> None:
    if report.ready:
        print(f"READY TO CUT ({len(report.ready)})")
        print("-" * 60)
        for job in report.ready:
            campaign = job.campaign or "no campaign named"
            print(f"  {job.video.name}")
            print(f"    campaign:  {campaign}")
            print(f"    length:    {job.info.duration_sec:.0f}s"
                  f"   {job.info.width}x{job.info.height}"
                  f"   audio: {'yes' if job.info.has_audio else 'NO'}")
            print(f"    moments:   {len(job.marks)}")
            for mark in job.marks:
                description = mark.description or "(no description)"
                print(f"      {mark.timestamp:>8}  {description}")
            for warning in job.warnings:
                print(f"    note: {warning}")
        print()

    if report.waiting:
        print(f"NOT READY YET ({len(report.waiting)})")
        print("-" * 60)
        for note in report.waiting:
            print(f"  {note.name}\n    {note.reason}")
        print()

    if report.problems:
        print(f"NEEDS YOUR ATTENTION ({len(report.problems)})")
        print("-" * 60)
        for note in report.problems:
            reason = note.reason.replace("\n", "\n    ")
            print(f"  {note.name}\n    {reason}")
        print()

    if report.already_done:
        print(f"ALREADY DONE ({len(report.already_done)})")
        print("-" * 60)
        for note in report.already_done:
            print(f"  {note.name}")
        print()

    if not any([report.ready, report.waiting, report.problems,
                report.already_done]):
        print("The drop folder is empty. Nothing to do.")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Look at the iCloud drop folder and report what is there."
    )
    parser.add_argument("--drop-dir", default=str(DEFAULT_DROP_DIR))
    parser.add_argument(
        "--accept", action="store_true",
        help="also copy ready footage to footage/backup and record it as "
             "taken in (renders nothing, uploads nothing)",
    )
    args = parser.parse_args()

    try:
        report = scan_footage(Path(args.drop_dir))
    except IntakeError as exc:
        print(f"\nSTOPPED\n{'-' * 60}\n{exc}\n", file=sys.stderr)
        return 1

    _print_report(report)

    if args.accept and report.ready:
        print("Copying footage out of iCloud...")
        for job in report.ready:
            accepted = accept(job)
            print(f"  {job.video.name} -> {accepted.backup_path}")
        print("\nDone. Nothing has been rendered or uploaded.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
