#!/usr/bin/env python3
"""
The record of every clip already cut, so none is ever cut twice.

the operator, 2026-08-15: "there cant be same clips two times it has to be
different." It is also a campaign rule and a YouTube reused-content risk.

WHY A LEDGER AND NOT A CONVENTION

Nothing errors when the same 25 seconds is cut again next week. It renders
perfectly, uploads fine, and the cost only appears later as a withheld
payout or a reused-content strike. A rule nobody can forget has to be code.

OVERLAP, NOT EQUALITY

A clip starting a second later is the same clip. Two spans collide if they
share any footage at all, so `check` compares ranges rather than looking
for an exact match.

AN UNREADABLE LEDGER STOPS THE RUN

Same reasoning as `data/state.json`: treating a corrupt file as "nothing
published yet" would re-cut and re-upload the whole back catalogue.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PATH = PROJECT_ROOT / "data" / "clip_ledger.json"


class LedgerError(Exception):
    """Raised with a message already written in plain language."""


class DuplicateClip(Exception):
    """The requested span has already been published."""


@dataclass(frozen=True)
class Entry:
    campaign: str
    source_id: str
    name: str
    start: float
    length: float
    published_at: str = ""
    video_id: str = ""

    @property
    def end(self) -> float:
        return self.start + self.length


class ClipLedger:

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path or DEFAULT_PATH)
        self._entries: Optional[List[Entry]] = None

    # ---- storage --------------------------------------------------------

    def _load(self) -> List[Entry]:
        if self._entries is not None:
            return self._entries
        if not self.path.exists():
            self._entries = []
            return self._entries
        try:
            raw = json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError) as exc:
            raise LedgerError(
                f"{self.path} could not be read: {exc}\n"
                "Refusing to continue. If this were treated as 'nothing "
                "published yet', every clip already live would be cut and "
                "uploaded again.\n"
                "Fix: restore it from git, or check what is wrong with the "
                "file before deleting it."
            ) from exc
        self._entries = [Entry(**row) for row in raw.get("clips", [])]
        return self._entries

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"clips": [entry.__dict__ for entry in self._load()]}
        self.path.write_text(json.dumps(payload, indent=1) + "\n")

    # ---- the promise ----------------------------------------------------

    def check(self, *, campaign: str, source_id: str, start: float,
              length: float) -> None:
        """Raise DuplicateClip if this span reuses published footage."""
        end = start + length
        for entry in self._load():
            if entry.campaign != campaign or entry.source_id != source_id:
                continue
            # Touching at a boundary is fine; sharing any interior is not.
            if start < entry.end - 1e-6 and end > entry.start + 1e-6:
                raise DuplicateClip(
                    f"{start:.1f}s-{end:.1f}s overlaps '{entry.name}', "
                    f"already published from {entry.start:.1f}s-"
                    f"{entry.end:.1f}s of the same source.\n"
                    "Shipping it again risks the campaign's ban on reposting "
                    "the same edit, and YouTube's reused-content policy.\n"
                    "Fix: choose a different moment."
                )

    def record(self, *, campaign: str, source_id: str, name: str,
               start: float, length: float, published_at: str = "",
               video_id: str = "") -> Entry:
        """Check, then write. Returns the entry stored."""
        self.check(campaign=campaign, source_id=source_id, start=start,
                   length=length)
        entry = Entry(campaign=campaign, source_id=source_id, name=name,
                      start=start, length=length, published_at=published_at,
                      video_id=video_id)
        self._load().append(entry)
        self._save()
        return entry

    # ---- what the picker and the namer need ------------------------------

    def used_spans(self, *, campaign: str, source_id: str) -> List[Entry]:
        """Everything already taken from one source, in time order."""
        return sorted(
            (e for e in self._load()
             if e.campaign == campaign and e.source_id == source_id),
            key=lambda e: e.start,
        )

    def count(self, *, campaign: str) -> int:
        return sum(1 for e in self._load() if e.campaign == campaign)

    def next_name(self, *, campaign: str) -> str:
        """`vid1`, `vid2`, ... never reusing a number.

        Output files are exactly "[Campaign] clipping vidN", so reusing N
        would overwrite a clip already on disk.
        """
        highest = 0
        for entry in self._load():
            if entry.campaign != campaign:
                continue
            digits = entry.name.lstrip("vid")
            if digits.isdigit():
                highest = max(highest, int(digits))
        return f"vid{highest + 1}"


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Show what has been clipped.")
    ap.add_argument("--campaign", help="limit to one campaign")
    args = ap.parse_args()

    ledger = ClipLedger()
    entries = ledger._load()
    if args.campaign:
        entries = [e for e in entries if e.campaign == args.campaign]

    if not entries:
        print("Nothing clipped yet.")
        return 0

    print(f"{len(entries)} clip(s) on record\n")
    for entry in entries:
        print(f"  [{entry.campaign}] {entry.name:6} "
              f"{entry.start:7.1f}s +{entry.length:5.1f}s  "
              f"{entry.source_id[:12]}  {entry.video_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
