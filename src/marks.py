#!/usr/bin/env python3
"""
Parse the .txt file that sits next to each video in the drop folder.

    campaign: fortnite-summer
    4:32 | sniper headshot from tower, enemy team wipes after
    7:15 | clutch 1v3 in final circle on low health

One line per Short to cut. The timestamp marks where the GOOD PART
happens, not where to start cutting -- the render step works out the
lead-in. The description is kept so a clip can be found later by
searching words instead of rewatching an hour of footage.

Nothing here touches the filesystem, so it is cheap to test and cheap
to run. The rules it enforces come straight from the copy the operator reads:
"HOW TO USE THIS FOLDER.txt" in the iCloud drop folder. If the two ever
disagree, that document wins.

Design rule for every error in this file: it must say WHICH line, show
that line, and say what to change. A parser that just says "invalid
format" makes him hunt.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional


class MarksError(Exception):
    """Raised with a message already written in plain language."""


@dataclass
class Mark:
    """One moment to turn into a Short."""

    seconds: float          # position in the source video
    timestamp: str          # exactly as he wrote it, for messages
    description: str        # ~10 words; may be empty (warned, not fatal)
    line_number: int        # 1-based, for pointing at mistakes


@dataclass
class MarksFile:
    campaign: Optional[str]
    marks: List[Mark]
    warnings: List[str] = field(default_factory=list)


# 4:32 | 1:04:32 | 0:10.5 -- at least one colon is required, deliberately.
_TIMESTAMP_RE = re.compile(
    r"^(?:(?P<h>\d+):)?(?P<m>\d+):(?P<s>\d{1,2}(?:\.\d+)?)$"
)


def slugify_campaign(name: str) -> str:
    """
    'Fortnite Summer.txt' -> 'fortnite-summer'

    He may type the campaign with capitals, spaces, or the .txt still
    attached. All of those have to land on the same campaign folder.
    """
    name = re.sub(r"\.txt$", "", name.strip(), flags=re.IGNORECASE)
    name = re.sub(r"[^a-zA-Z0-9]+", "-", name).strip("-")
    return name.lower()


def parse_timestamp(raw: str) -> float:
    """Turn '4:32' into 272.0 seconds. Raise MarksError on anything unclear."""
    text = raw.strip()

    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        # A bare number is ambiguous: 95 could be 95 seconds or 95 minutes.
        # Guessing wrong cuts the wrong moment, so ask rather than assume.
        whole = int(float(text))
        suggestion = f"{whole // 60}:{whole % 60:02d}"
        raise MarksError(
            f"'{text}' has no colon, so it is unclear whether you mean "
            f"seconds or minutes.\n"
            f"Fix: write it as minutes:seconds -- for {text} seconds, "
            f"write {suggestion}"
        )

    match = _TIMESTAMP_RE.match(text)
    if not match:
        raise MarksError(
            f"'{raw}' is not a timestamp.\n"
            f"Fix: write minutes:seconds, like 4:32 "
            f"(or hours:minutes:seconds, like 1:04:32)"
        )

    seconds = float(match.group("s"))
    minutes = int(match.group("m"))
    hours = int(match.group("h") or 0)

    if seconds >= 60:
        raise MarksError(
            f"'{raw}' has {match.group('s')} in the seconds place, and "
            f"seconds only go up to 59.\n"
            f"Fix: this is almost certainly a typo -- check the video and "
            f"write the real time."
        )
    if match.group("h") is not None and minutes >= 60:
        raise MarksError(
            f"'{raw}' has {minutes} in the minutes place, and minutes only "
            f"go up to 59 when hours are given.\n"
            f"Fix: check the video and write the real time."
        )

    return hours * 3600 + minutes * 60 + seconds


def parse_marks(text: str) -> MarksFile:
    """
    Read a whole marks file. Returns the campaign (if given), the marks in
    the order written, and any non-fatal warnings.

    Fatal (raises): a timestamp that cannot be trusted, a line missing its
    `|`, or a file with no timestamps at all. Each of those would either
    cut the wrong moment or produce nothing, so stopping is correct.

    Non-fatal (warns): a missing description, or the same timestamp listed
    twice. The clip is still cuttable, and refusing the whole batch over it
    would cost more than it saves.
    """
    campaign: Optional[str] = None
    marks: List[Mark] = []
    warnings: List[str] = []
    seen_seconds = {}

    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        if stripped.lower().startswith("campaign:"):
            value = stripped.split(":", 1)[1]
            slug = slugify_campaign(value)
            if slug:
                campaign = slug
            continue

        if "|" not in stripped:
            raise MarksError(
                f"line {number} is missing the | separator:\n"
                f"    {stripped}\n"
                f"Fix: every moment is written as "
                f"TIMESTAMP | short description, like\n"
                f"    4:32 | sniper headshot from tower"
            )

        raw_time, _, description = stripped.partition("|")
        try:
            seconds = parse_timestamp(raw_time)
        except MarksError as exc:
            raise MarksError(f"line {number}: {exc}") from None

        timestamp = raw_time.strip()
        description = description.strip()

        if not description:
            warnings.append(
                f"line {number} ({timestamp}) has no description. The clip "
                f"will still be cut, but you won't be able to find it later "
                f"by searching."
            )

        if seconds in seen_seconds:
            warnings.append(
                f"line {number} repeats {timestamp}, already marked on line "
                f"{seen_seconds[seconds]}. Using the first one only."
            )
            continue
        seen_seconds[seconds] = number

        marks.append(
            Mark(
                seconds=seconds,
                timestamp=timestamp,
                description=description,
                line_number=number,
            )
        )

    if not marks:
        raise MarksError(
            "no timestamps found in this file.\n"
            "Fix: add one line per moment you want cut, like\n"
            "    4:32 | sniper headshot from tower"
        )

    return MarksFile(campaign=campaign, marks=marks, warnings=warnings)
