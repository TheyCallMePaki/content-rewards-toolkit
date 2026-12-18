#!/usr/bin/env python3
"""
What the pipeline is doing, read from the files it already writes.

WHY THIS EXISTS

On 2026-08-16/17 one clip took about a day to ship, and for most of that
the operator had no way to learn anything except to ask -- and the answers were
sometimes wrong. Twice a build had already been killed while the log
still said "rendering", because a log line is evidence of the past.

Every fact he needed was on disk the whole time. Nothing surfaced it.

WHAT IT IS NOT

  * Not live. A hosted page cannot read files on this Mac, so the phone
    link is a snapshot and every page says when it was generated.
  * Not a controller. It shows state; it never starts, stops or changes
    anything. Nothing here fetches, renders, uploads or deletes.
  * Not a second source of truth. Every number is read from a file the
    pipeline already wrote.

THE RULE THROUGHOUT: never show a confident wrong number. A source that
cannot be read makes its section say "unknown". An unreadable ledger must
never render as "0 clips", which reads as "none were made".

    ./venv/bin/python src/status.py
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional, Tuple

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent

BUILD_LOG = PROJECT_ROOT / "logs" / "build_clips.log"

# Every line say() writes looks like "[YYYY-MM-DD HH:MM:SS] message".
# Anything else is a continuation line -- a traceback, or the second line
# of a multi-line STOPPED message -- and must not break the parse.
STAMPED = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)$")
STAMP_FORMAT = "%Y-%m-%d %H:%M:%S"

RUN_HEADER = re.compile(r"^=== build_clips (?P<slug>\S+) starting ===$")

# In order. The page shows the whole chain with earlier stages ticked, so
# the order here IS the workflow the operator asked to see.
STAGES: Tuple[str, ...] = ("fetch", "transcribe", "cut", "render",
                           "upload", "done")

# Substring -> stage. First match wins, so more specific entries come
# first. These are copied from the real log, not from the spec: the spec
# lists "Rendering shot", which src/render.py prints to STDOUT and which
# never reaches this file. scripts/build_clips.py writes the "rendering"
# line below, and tests/test_status_log.py holds it to that.
# Anchored to the START of the line, not searched anywhere in it.
# "skipped -- There are no words to cut on." contains "cut " and was
# read as the cut stage, so a build that PASSED OVER a moment
# reported as having cut one. Log text is prose; a stage marker is
# the first thing on its line.
MARKERS: Tuple[Tuple[str, str], ...] = (
    ("fetching ONE window", "fetch"),
    ("reusing the window", "fetch"),
    ("transcribing the window", "transcribe"),
    ("rendering ", "render"),      # before "cut": both can appear per clip
    ("cut ", "cut"),
    ("uploading ", "upload"),
    ("=== done ===", "done"),
)

# How a build says it gave up. "skipped --" is deliberately absent: that
# means this moment was passed over and the build carried on, which is an
# ordinary outcome, not a failure.
FAILURES: Tuple[str, ...] = ("STOPPED", "CRASHED", "RENDER FAILED",
                             "UPLOAD FAILED", "DESCRIPTION REFUSED")


@dataclass(frozen=True)
class Stage:
    name: str
    at: Optional[datetime]
    detail: str


@dataclass(frozen=True)
class Run:
    campaign: str
    started: Optional[datetime]
    stages: List[Stage] = field(default_factory=list)
    failure: str = ""
    finished: bool = False
    last_at: Optional[datetime] = None
    uploads: List[str] = field(default_factory=list)

    @property
    def stage_names(self) -> List[str]:
        return [stage.name for stage in self.stages]

    @property
    def current(self) -> str:
        """The furthest stage reached, or "starting" before the first one."""
        return self.stages[-1].name if self.stages else "starting"


def _stamp(text: str) -> Optional[datetime]:
    try:
        return datetime.strptime(text, STAMP_FORMAT)
    except ValueError:
        return None


def parse_log(text: str) -> Optional[Run]:
    """The LAST run in the log, or None if no run has ever started.

    Only the last one. This file is append-only across every build this
    project has made, so an old "=== done ===" is not today's state.
    """
    lines = text.splitlines()

    start_index = -1
    campaign = ""
    started: Optional[datetime] = None
    for index, line in enumerate(lines):
        match = STAMPED.match(line)
        if not match:
            continue
        header = RUN_HEADER.match(match.group(2).strip())
        if header:
            start_index = index
            campaign = header.group("slug")
            started = _stamp(match.group(1))

    if start_index < 0:
        return None

    stages: List[Stage] = []
    failure = ""
    finished = False
    last_at = started
    uploads: List[str] = []

    for line in lines[start_index + 1:]:
        match = STAMPED.match(line)
        if not match:
            # A continuation line: part of the message above it. It cannot
            # advance a stage, and it must not stop the parse.
            if failure:
                failure = (failure + " " + line.strip()).strip()
            continue

        at = _stamp(match.group(1))
        message = match.group(2)
        stripped = message.strip()
        if at:
            last_at = at

        if any(stripped.startswith(f) for f in FAILURES):
            failure = stripped
            continue

        # "up: <url>" is the RESULT of the upload, not a stage of its own --
        # the stage is already `upload`. It is captured separately because
        # the "=== done ===" line immediately after it collapses into the
        # same `done` stage and would overwrite it, and this line is the
        # ONLY place the log names which video went up.
        if stripped.startswith("up: "):
            uploads.append(stripped[len("up: "):].strip())
            continue

        for needle, stage_name in MARKERS:
            if stripped.startswith(needle):
                if stage_name == "done":
                    finished = True
                # Re-entering a stage (clip 2 of 3 rendering) updates the
                # time rather than appending a second entry, so the chain
                # stays one line per stage.
                if stages and stages[-1].name == stage_name:
                    stages[-1] = Stage(stage_name, at, stripped)
                else:
                    stages.append(Stage(stage_name, at, stripped))
                break

    return Run(campaign=campaign, started=started, stages=stages,
               failure=failure, finished=finished, last_at=last_at,
               uploads=uploads)


def read_log(path: Optional[Path] = None) -> Optional[Run]:
    """parse_log over a file, returning None rather than raising."""
    path = Path(path) if path else BUILD_LOG
    try:
        return parse_log(path.read_text(errors="replace"))
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Liveness -- the part that earns the page its keep
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Liveness:
    state: str        # none | running | finished | failed | dead | unknown
    headline: str     # the one line the operator reads first
    detail: str       # the supporting sentence, may be ""


def ago(delta_seconds: float) -> str:
    """A duration in the words a person would use."""
    seconds = max(0.0, float(delta_seconds))
    if seconds < 60:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes}m"
    return f"{int(hours // 24)} days"


def is_build_command(command: str) -> bool:
    """Is this one ps line a python interpreter running our build script?

    Deliberately stricter than searching the command line for the string
    "build_clips.py". An open editor, a grep for the file and a git log on
    it all contain that string, and every one of them would be reported as
    a live build -- which would mean the page shows "running" for a build
    that has already died. That is the exact failure this module was built
    to catch, so the probe must not be the thing that hides it.

    Two conditions, both required: the program being run is python, and one
    of its arguments is our script. Checking only that "python" appears
    somewhere ahead of the name is not enough -- an editor opening a python
    file and the build script together satisfies that and is still not a
    build.
    """
    parts = command.split()
    if not parts:
        return False
    if not Path(parts[0]).name.startswith("python"):
        return False
    return any(arg.endswith("build_clips.py") for arg in parts[1:])


def probe_build_process() -> Optional[bool]:
    """Is a build_clips.py process alive right now?

    None means the probe itself failed. That is NOT the same as "no", and
    the page must not turn it into one -- claiming a build is dead when we
    simply could not look is exactly the confident wrong answer this whole
    module exists to avoid.
    """
    try:
        # -ww so a long command line is not truncated before its arguments;
        # a truncated line loses the script name and reads as "not a build".
        done = subprocess.run(["ps", "-axww", "-o", "command="],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return any(is_build_command(line) for line in done.stdout.splitlines())


def liveness(run: Optional[Run], *, now: datetime,
             alive: Optional[bool]) -> Liveness:
    """Three useful answers, plus the two honest ones.

    A running process outranks whatever the log says, because the log is
    evidence of the past and a process is evidence of the present. That
    ordering is the whole point: the `dead` state below is the one the operator
    was stuck in twice with no way to see it.
    """
    if run is None:
        return Liveness("none", "No build has run yet.",
                        "Nothing has been fetched, rendered or uploaded.")

    since = ""
    if run.last_at is not None:
        since = ago((now - run.last_at).total_seconds())

    where = run.current
    detail = run.stages[-1].detail if run.stages else ""

    if alive is None:
        return Liveness(
            "unknown",
            f"Could not check whether a build is running — last log line "
            f"{since} ago at '{where}'.",
            detail)

    if alive:
        return Liveness("running", f"{where} — {since} since the last line.",
                        detail)

    # finished is checked BEFORE failure. Run.failure holds the last
    # failure line SEEN, not "the run ended badly": build_clips catches
    # RENDER FAILED and UPLOAD FAILED per clip and carries on to the next
    # moment, so a run can log one and still reach "=== done ===". Checking
    # failure first reported that as failed, which printed the
    # self-contradictory "Build stopped at 'done'" and threw away the
    # uploaded video id -- the one thing the finished state exists to say.
    if run.finished:
        finished_at = run.last_at.strftime("%H:%M") if run.last_at else "?"
        # Name the video. "Done" alone does not tell him what landed, and
        # the upload URL is the only identifier the log carries.
        what = ", ".join(run.uploads) if run.uploads else detail
        if run.failure:
            # Recovered, not swallowed: the run finished, and the failure
            # it walked past is still on the page.
            return Liveness(
                "finished",
                f"Done {finished_at} — nothing running, but a step failed "
                f"on the way.",
                f"{what} | {run.failure}" if what else run.failure)
        return Liveness("finished", f"Done {finished_at} — nothing running.",
                        what)

    if run.failure:
        return Liveness("failed", f"Build stopped at '{where}', {since} ago.",
                        run.failure)

    return Liveness(
        "dead",
        f"STOPPED: no process running, last activity {since} ago "
        f"at '{where}'.",
        detail or "The log stops mid-stage with nothing alive to continue it.")


# ---------------------------------------------------------------------------
# The state files -- every one of these degrades to "unknown" rather than
# raising. A status page that crashes because a log rotated is worse than
# one that admits what it does not know.
# ---------------------------------------------------------------------------

LEDGER_PATH = PROJECT_ROOT / "data" / "clip_ledger.json"
PENDING_DIR = PROJECT_ROOT / "pending_approval"


@dataclass(frozen=True)
class Section:
    """Rows, plus why they are missing if they are."""
    rows: List[Any] = field(default_factory=list)
    note: str = ""


@dataclass(frozen=True)
class ClipRow:
    campaign: str
    name: str
    start: float
    length: float
    video_id: str
    url: str
    published_at: str
    awaiting: bool


def read_clips(ledger_path: Optional[Path] = None,
               pending_dir: Optional[Path] = None) -> Section:
    """Every clip on record, and whether its file still awaits a decision.

    A missing ledger is zero clips -- on a first run that is true. An
    UNREADABLE ledger is unknown, and must never render as zero: two clips
    are live on YouTube, and "0 clips" would say they were never made.
    """
    ledger_path = Path(ledger_path) if ledger_path else LEDGER_PATH
    pending_dir = Path(pending_dir) if pending_dir else PENDING_DIR

    if not ledger_path.exists():
        return Section([], "")

    def unreadable(reason: Any) -> Section:
        return Section([], f"The clip ledger at {ledger_path} could not be "
                           f"read ({reason}), so the clip list is unknown — "
                           f"not empty. Check the file before deleting it.")

    # errors="replace" matches read_log and read_quota. A write truncated
    # inside a multi-byte character raises UnicodeDecodeError, which is a
    # ValueError and would slip past the except tuple below.
    try:
        raw = json.loads(ledger_path.read_text(errors="replace"))
        clips = raw["clips"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return unreadable(exc)

    # list() over a MAPPING quietly yields its keys, every one of which
    # then fails the isinstance check below -- so a ledger whose "clips" is
    # a dict would finish the loop with no rows and no note, and render as
    # "no clips yet" while two are live on YouTube. Same shape as the
    # quota card that used to vanish: an empty list is a claim, and a
    # claim needs a source.
    if not isinstance(clips, list):
        return unreadable(f"'clips' is {type(clips).__name__}, not a list")

    # "Could not look" is not "nothing is waiting". awaiting is the flag
    # the operator's review actually runs on, so a directory that failed to read
    # has to say so rather than silently clear it for every clip.
    note = ""
    try:
        waiting = {path.name for path in pending_dir.iterdir()}
    except OSError as exc:
        waiting = set()
        note = (f"{pending_dir} could not be read ({exc}), so nothing is "
                f"marked as awaiting you — that is unknown, not none.")

    rows: List[ClipRow] = []
    dropped = 0
    for entry in clips:
        if not isinstance(entry, dict):
            dropped += 1
            continue
        try:
            name = str(entry.get("name", ""))
            video_id = str(entry.get("video_id", ""))
            # The output filename convention is fixed:
            # "[Campaign] clipping vidN". Match on the tail so a campaign
            # renamed in the roster does not silently drop the flag.
            awaiting = any(item.endswith(f" clipping {name}.mp4")
                           for item in waiting) if name else False
            rows.append(ClipRow(
                campaign=str(entry.get("campaign", "")),
                name=name,
                start=float(entry.get("start", 0.0) or 0.0),
                length=float(entry.get("length", 0.0) or 0.0),
                video_id=video_id,
                url=(f"https://www.youtube.com/watch?v={video_id}"
                     if video_id else ""),
                published_at=str(entry.get("published_at", "")),
                awaiting=awaiting,
            ))
        except (TypeError, ValueError):
            # One garbled row costs one row, not the whole command. The
            # ledger is written with a plain write_text, so a build killed
            # mid-write leaves valid JSON holding one broken entry -- and
            # a tool built to report a killed build must not be killed by
            # the evidence of one.
            dropped += 1

    if dropped:
        plural = "y" if dropped == 1 else "ies"
        verb = "is" if dropped == 1 else "are"
        note = (f"{dropped} ledger entr{plural} could not be read and "
                f"{verb} missing from this list, so the count below is a "
                f"floor, not a total." + (f" {note}" if note else ""))
    return Section(rows, note)


# is_window imported, not copied. Two copies of the window-name rule would
# drift, and a drifted copy puts the wrong days-left on a file that costs
# twenty minutes of download and a share of a quota every other clipper on
# the campaign is also drawing on. Same reasoning as roster.py importing
# CATEGORIES rather than restating it.
from cleanup import WINDOW_RETENTION_DAYS, is_window   # noqa: E402

ROSTER_PATH = PROJECT_ROOT / "config" / "roster.yaml"
WORK_DIR = PROJECT_ROOT / "footage" / "work"
QUOTA_LOG = PROJECT_ROOT / "logs" / "quota_watch.log"

# Only the watcher's own wording. scripts/when_quota_clears.sh tees the
# build's output into this same file, so matching anything looser would
# read a build message as a quota verdict.
QUOTA_MARKERS: Tuple[Tuple[str, str], ...] = (
    ("quota has cleared", "clear"),
    ("quota is CLEAR", "clear"),
    ("still blocked by the download quota", "blocked"),
    ("no answer from Drive", "unknown"),
    ("Drive answered with some other HTML page", "unknown"),
)


@dataclass(frozen=True)
class WindowRow:
    name: str
    size_mb: float
    days_unused: float
    days_left: float


@dataclass(frozen=True)
class CampaignRow:
    slug: str
    status: str
    joined_date: str
    used: int
    cap: int
    category: str
    budget: str
    windows: List[WindowRow] = field(default_factory=list)


def _budget_line(block: Any) -> str:
    """Budget as a sentence that cannot be mistaken for a live figure.

    These numbers are typed in by hand off the Content Rewards page; there
    is no file in this repo that holds them and no API this Mac can reach
    for them. So the date they were recorded is not decoration -- without
    it a three-week-old figure reads as today's.
    """
    if not isinstance(block, dict):
        return "budget not recorded"
    try:
        total = float(block["total"])
        spent = float(block["spent"])
    except (KeyError, TypeError, ValueError):
        return "budget not recorded"
    checked = str(block.get("checked", "") or "an unknown date")
    return (f"${spent:,.2f} of ${total:,.0f} spent, ${total - spent:,.2f} "
            f"left — as recorded {checked}")


def _windows_for(work_dir: Path, slug: str, *, now: datetime) -> List[WindowRow]:
    rows: List[WindowRow] = []
    try:
        paths = sorted(Path(work_dir).iterdir())
    except OSError:
        return rows
    for path in paths:
        try:
            if is_window(path) != slug:
                continue
            stat = path.stat()
        except OSError:
            continue
        unused = max(0.0, (now.timestamp() - stat.st_mtime) / 86400.0)
        rows.append(WindowRow(
            name=path.name,
            size_mb=stat.st_size / 1e6,
            days_unused=unused,
            days_left=max(0.0, WINDOW_RETENTION_DAYS - unused),
        ))
    return rows


def read_campaigns(roster_path: Optional[Path] = None,
                   work_dir: Optional[Path] = None,
                   clips: Optional[Section] = None,
                   *, now: Optional[datetime] = None) -> Section:
    """Every campaign in the roster, joined or not, with its clips and windows.

    Read straight from the YAML rather than through roster.load_roster().
    That loader is deliberately strict -- it refuses the whole file over
    one bad entry, because a bad entry found mid-build has already spent a
    Drive read. A status page has the opposite job: show what is there. So
    the strict loader stays untouched and this one tolerates.
    """
    roster_path = Path(roster_path) if roster_path else ROSTER_PATH
    work_dir = Path(work_dir) if work_dir else WORK_DIR
    now = now or datetime.now()
    clips = clips if clips is not None else Section([], "")

    def unreadable(reason: Any) -> Section:
        return Section([], f"The roster at {roster_path} could not be read "
                           f"({reason}), so which campaigns are joined is "
                           f"unknown — not none.")

    # errors="replace" for the same reason as the ledger above.
    try:
        data = yaml.safe_load(roster_path.read_text(errors="replace")) or {}
        entries = data["campaigns"]
    except (OSError, ValueError, yaml.YAMLError, KeyError, TypeError) as exc:
        return unreadable(exc)

    # A hand-edit that drops the "-" turns this list into a mapping, and
    # list() over a mapping yields bare key strings that the isinstance
    # check below skips one by one -- leaving no rows, no note, and a page
    # that says "No campaigns in the roster." over a roster with a joined
    # campaign in it. This file is hand-maintained by rule, so that slip
    # is not hypothetical.
    if not isinstance(entries, list):
        return unreadable(
            f"'campaigns' is {type(entries).__name__}, not a list")

    rows: List[CampaignRow] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        slug = str(entry.get("slug", "")).strip()
        if not slug:
            continue
        used = sum(1 for clip in clips.rows if clip.campaign == slug)
        cap = entry.get("clip_cap")
        rows.append(CampaignRow(
            slug=slug,
            status=str(entry.get("status", "unknown")),
            joined_date=str(entry.get("joined_date", "") or ""),
            used=used,
            cap=cap if isinstance(cap, int) and not isinstance(cap, bool) else 0,
            category=str(entry.get("youtube_category", "") or ""),
            budget=_budget_line(entry.get("budget")),
            windows=_windows_for(work_dir, slug, now=now),
        ))
    return Section(rows, "")


def read_quota(path: Optional[Path] = None) -> Tuple[str, str]:
    """Drive's last known answer: clear, blocked, or unknown.

    "No answer from Drive" is UNKNOWN, not blocked. Session 6 spent a day
    on exactly that confusion -- a broken probe logged "no answer" for
    hours while the quota had already cleared and the file was serving.
    """
    path = Path(path) if path else QUOTA_LOG
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return "unknown", "No quota watch log yet."

    for line in reversed(lines):
        for needle, state in QUOTA_MARKERS:
            if needle in line:
                return state, line.strip()
    return "unknown", "The quota watch log says nothing either way."


# ---------------------------------------------------------------------------
# Everything the page needs, in one object
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Status:
    generated_at: datetime
    liveness: Liveness
    run: Optional[Run]
    clips: Section
    campaigns: Section
    quota_state: str
    quota_detail: str


def gather(*, now: Optional[datetime] = None) -> Status:
    """Read every source. Nothing in here may raise."""
    now = now or datetime.now()
    run = read_log()
    clips = read_clips()
    quota_state, quota_detail = read_quota()
    return Status(
        generated_at=now,
        liveness=liveness(run, now=now, alive=probe_build_process()),
        run=run,
        clips=clips,
        campaigns=read_campaigns(clips=clips, now=now),
        quota_state=quota_state,
        quota_detail=quota_detail,
    )


STATUS_HTML = PROJECT_ROOT / "status.html"


def main() -> int:
    """Write status.html and print one line. Always exits 0.

    A reporting tool that can fail is a reporting tool that stops being
    run. The only way out of here with a non-zero code would be an
    unwritable project root, and even that just prints and returns 0.
    """
    import argparse

    ap = argparse.ArgumentParser(
        description="Where the pipeline has got to. Reads only; changes "
                    "nothing.")
    ap.add_argument("--out", default=str(STATUS_HTML),
                    help=f"where to write the page (default {STATUS_HTML})")
    ap.add_argument("--quiet", action="store_true",
                    help="write the page, print nothing")
    args = ap.parse_args()

    from status_page import render_page, summary_line

    status = gather()
    try:
        Path(args.out).write_text(render_page(status))
        written = args.out
    except OSError as exc:
        written = ""
        print(f"(could not write {args.out}: {exc})")

    if not args.quiet:
        print(summary_line(status))
        if written:
            print(f"page: {written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
