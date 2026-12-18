#!/usr/bin/env python3
"""
Cleanup: delete footage once it is older than the retention window.

    ./venv/bin/python src/cleanup.py            # show what would go
    ./venv/bin/python src/cleanup.py --yes      # actually delete it

THE RULE (the operator, 2026-08-13)
----------------------------
Footage is deleted **3 days after it arrives here, whether it was used
or not.** Disk stays clean without anyone having to remember.

WHAT IS SAFE TO DELETE, AND WHY
-------------------------------
Only copies. Specifically:

    footage/backup/     the pipeline's own copy of his recordings
    footage/work/       intermediates from rendering
    campaigns/*/footage downloaded campaign-supplied footage

The iCloud drop folder is PROTECTED and this module refuses to run
against it, by path check, not by convention. That folder holds the
master copies of his own recordings. A 3-day auto-delete is only a
reasonable rule while a master survives somewhere else; if this ever
started deleting masters, the rule would be a data-loss bug wearing a
feature's clothes.

Downloaded campaign footage genuinely does disappear for good after 3
days -- that is what he asked for, and the source can be downloaded
again from the campaign if it is ever needed.

MEASURING AGE
-------------
From when the file ARRIVED on this Mac, not from its modification time.
Copying preserves the original's timestamp, so a backup made today can
carry a date from months ago; deleting on that would destroy footage the
moment it was taken in. The intake record in data/state.json holds the
real arrival time, and the filesystem's inode-change time is the
fallback for anything not in that record.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from intake import DEFAULT_DROP_DIR, DEFAULT_STATE_PATH  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent

RETENTION_DAYS = 3

# A fetched window lives by a different rule to arriving footage. the operator,
# 2026-08-20: "keep the window as long as we create vid for them, if its
# over whether the budget or time delete, or we didnt used it for 14 days
# also delete."
#
# The old behaviour -- delete immediately after use -- cost a day. vid1's
# window still held the moment that became vid2, and the pipeline was one
# step from discarding it while Drive's quota was spent and it could not
# have been re-fetched.
#
# A window is not arriving footage. It is a working copy being actively
# mined, so the 3-day rule must not reach it.
WINDOW_RETENTION_DAYS = 14

# <slug>-<start>s+<length>s.mp4 -- the span is in the name so a window can
# never be confused with a different one. See scripts/build_clips.py.
WINDOW_NAME = re.compile(r"^(?P<slug>.+)-\d+s\+\d+s\.mp4$")


def is_window(path):
    """The campaign slug if this is a fetched window, else False."""
    match = WINDOW_NAME.match(Path(path).name)
    return match.group("slug") if match else False


@dataclass
class WindowCandidate:
    path: Path
    reason: str
    age_days: float


def window_candidates(work_dir, *, now, joined,
                      retention_days: int = WINDOW_RETENTION_DAYS):
    """Which windows have run out of reasons to exist.

    `joined` is the set of campaign slugs still being clipped -- from
    config/roster.yaml, where only `joined` counts. A window for a
    campaign that is over goes whatever its age: the budget is spent or
    the campaign closed, so there is nothing left to cut for.

    Freshness is the file's mtime, which build_clips touches every time it
    cuts from the window. So "unused" means genuinely unused, not merely
    old -- a window mined every day survives indefinitely, which is the
    point of the rule.
    """
    out = []
    for path in sorted(Path(work_dir).iterdir()):
        slug = is_window(path)
        if not slug:
            continue
        age = (now.timestamp() - path.stat().st_mtime) / 86400.0
        if slug not in joined:
            out.append(WindowCandidate(
                path=path, age_days=age,
                reason=f"{slug} is no longer joined -- the campaign is over"))
        elif age >= retention_days:
            out.append(WindowCandidate(
                path=path, age_days=age,
                reason=f"not cut from in {age:.0f} days "
                       f"(limit {retention_days} days)"))
    return out

# Never, under any circumstances, cleaned.
PROTECTED_DIR = DEFAULT_DROP_DIR

DEFAULT_TARGETS = [
    PROJECT_ROOT / "footage" / "backup",
    PROJECT_ROOT / "footage" / "work",
    PROJECT_ROOT / "campaigns",
]

# Only media is ever deleted. Everything else in these folders -- briefs,
# the brief-CHANGED records that prove what a campaign's terms used to
# say, notes, .gitkeep -- is small and worth keeping forever.
DELETABLE_EXTENSIONS = {
    ".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm",   # video
    ".wav", ".mp3", ".m4a", ".aac",                    # extracted audio
}

# Supplied brand assets live here. A watermark is needed for every clip
# of that campaign, not just the ones cut this week.
NEVER_DELETE_DIRS = {"assets"}


class CleanupError(Exception):
    """Raised with a message already written in plain language."""


@dataclass
class Candidate:
    path: Path
    size_bytes: int
    age_days: float


@dataclass
class CleanupReport:
    deleted: List[Candidate] = field(default_factory=list)
    kept: List[Candidate] = field(default_factory=list)
    freed_bytes: int = 0
    dry_run: bool = True


def _human_size(number: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if number < 1024:
            return f"{number:.0f}{unit}"
        number /= 1024
    return f"{number:.1f}TB"


def _assert_not_protected(target: Path) -> None:
    resolved = Path(target).expanduser()
    protected = Path(PROTECTED_DIR).expanduser()
    try:
        resolved.resolve().relative_to(protected.resolve())
    except (ValueError, OSError):
        return
    raise CleanupError(
        f"Refusing to delete anything inside your iCloud folder:\n"
        f"    {protected}\n"
        f"That folder holds your master copies. The pipeline only ever "
        f"deletes its own copies of footage."
    )


def _arrival_times_from_state(state_path: Path) -> Dict[str, str]:
    """backup_path -> accepted_at, taken from the intake record."""
    path = Path(state_path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError):
        # Cleanup must not be the thing that fails on a bad state file --
        # intake already stops loudly for that. Fall back to timestamps.
        return {}
    return {
        entry["backup_path"]: entry["accepted_at"]
        for entry in data.get("sources", {}).values()
        if entry.get("backup_path") and entry.get("accepted_at")
    }


def _age_days(path: Path, now: datetime, arrivals: Dict[str, str]) -> float:
    recorded = arrivals.get(str(path))
    if recorded:
        try:
            arrived = datetime.fromisoformat(recorded)
            if arrived.tzinfo is None:
                arrived = arrived.replace(tzinfo=timezone.utc)
            return (now - arrived).total_seconds() / 86400
        except ValueError:
            pass

    # Fallback: the file's own timestamp. intake.accept() deliberately
    # stamps each backup with the moment it was copied in rather than
    # letting it inherit the original's date, precisely so this number
    # means "how long has this been here" and not "how long ago was this
    # recorded".
    return (now.timestamp() - path.stat().st_mtime) / 86400


def run_cleanup(
    targets: Optional[Iterable[Path]] = None,
    *,
    retention_days: int = RETENTION_DAYS,
    now: Optional[datetime] = None,
    dry_run: bool = True,
    state_path: Path = DEFAULT_STATE_PATH,
) -> CleanupReport:
    now = now or datetime.now(timezone.utc)
    targets = list(targets) if targets is not None else list(DEFAULT_TARGETS)
    arrivals = _arrival_times_from_state(state_path)
    report = CleanupReport(dry_run=dry_run)
    deleted_paths: List[str] = []

    for target in targets:
        _assert_not_protected(target)

    for target in targets:
        target = Path(target)
        if not target.is_dir():
            continue

        for path in sorted(target.rglob("*")):
            if path.is_dir():
                continue
            if path.name.startswith("."):
                continue
            if path.suffix.lower() not in DELETABLE_EXTENSIONS:
                continue
            if NEVER_DELETE_DIRS.intersection(
                part.lower() for part in path.parts
            ):
                continue
            # A fetched window is exempt from the 3-day rule. It is not
            # arriving footage, it is a working copy being actively mined,
            # and it lives by WINDOW_RETENTION_DAYS instead -- see
            # window_candidates(). Deleting a window at 3 days would put
            # back exactly the bug this rule exists to fix.
            if is_window(path):
                continue
            _assert_not_protected(path)

            age = _age_days(path, now, arrivals)
            candidate = Candidate(
                path=path,
                size_bytes=path.stat().st_size,
                age_days=age,
            )

            if age <= retention_days:
                report.kept.append(candidate)
                continue

            report.deleted.append(candidate)
            report.freed_bytes += candidate.size_bytes
            if not dry_run:
                path.unlink()
                deleted_paths.append(str(path))

    if deleted_paths:
        _mark_deleted_in_state(state_path, deleted_paths, now)

    return report


def _mark_deleted_in_state(state_path: Path, paths: List[str],
                           now: datetime) -> None:
    """Leave a record, so the log can still say what existed and when."""
    path = Path(state_path)
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return

    gone = set(paths)
    changed = False
    for entry in data.get("sources", {}).values():
        if entry.get("backup_path") in gone:
            entry["footage_deleted_at"] = now.isoformat()
            changed = True

    if changed:
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(data, indent=2, sort_keys=True))
        temporary.replace(path)


def _report_windows(*, dry_run: bool) -> None:
    """Apply the window rule and say plainly what happened.

    A window is expensive -- roughly twenty minutes of download on this
    connection, against a per-file Drive quota shared with every other
    clipper on the campaign. So deleting one is worth narrating, and the
    reason is always printed.
    """
    work = PROJECT_ROOT / "footage" / "work"
    if not work.is_dir():
        return

    try:
        sys.path.insert(0, str(PROJECT_ROOT / "src"))
        from roster import load_roster
        joined = {c.slug for c in load_roster() if c.joined}
    except Exception as exc:                       # noqa: BLE001
        # No roster, or an unreadable one, means we cannot tell which
        # campaigns are over. Keep every window rather than guess: a wrong
        # delete costs a Drive read that may not be available.
        print(f"windows: keeping all of them -- cannot read the roster "
              f"({exc.__class__.__name__}). Nothing guessed.")
        return

    candidates = window_candidates(work, now=datetime.now(), joined=joined)
    if not candidates:
        return

    for candidate in candidates:
        size_mb = candidate.path.stat().st_size / 1e6
        if dry_run:
            print(f"window WOULD DELETE  {candidate.path.name} "
                  f"({size_mb:.0f} MB) -- {candidate.reason}")
        else:
            candidate.path.unlink()
            print(f"window deleted  {candidate.path.name} "
                  f"({size_mb:.0f} MB) -- {candidate.reason}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            f"Delete footage older than {RETENTION_DAYS} days. Shows what it "
            f"would delete unless --yes is given."
        )
    )
    parser.add_argument(
        "--yes", action="store_true",
        help="actually delete. Without this, nothing is removed.",
    )
    parser.add_argument(
        "--days", type=int, default=RETENTION_DAYS,
        help=f"retention window in days (default {RETENTION_DAYS})",
    )
    args = parser.parse_args()

    # Windows first: they answer to their own rule, and the report below
    # deliberately never sees them.
    _report_windows(dry_run=not args.yes)

    try:
        report = run_cleanup(
            retention_days=args.days, dry_run=not args.yes
        )
    except CleanupError as exc:
        print(f"\nSTOPPED\n{'-' * 60}\n{exc}\n", file=sys.stderr)
        return 1

    if not report.deleted:
        kept = len(report.kept)
        print(f"Nothing is older than {args.days} days. "
              f"{kept} file{'s' if kept != 1 else ''} still within the window.")
        return 0

    heading = "WOULD DELETE" if report.dry_run else "DELETED"
    print(f"{heading} ({len(report.deleted)} files, "
          f"{_human_size(report.freed_bytes)})")
    print("-" * 60)
    for candidate in report.deleted:
        print(f"  {candidate.path.name}"
              f"   {_human_size(candidate.size_bytes)}"
              f"   {candidate.age_days:.0f} days old")

    print()
    print(f"Your iCloud folder was not touched. Master copies are still")
    print(f"in {PROTECTED_DIR}")

    if report.dry_run:
        print()
        print("Nothing was deleted. Run again with --yes to delete.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
