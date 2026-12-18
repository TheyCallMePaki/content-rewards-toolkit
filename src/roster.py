#!/usr/bin/env python3
"""
The roster: which campaigns we are allowed to build clips for.

WHY THIS EXISTS

the operator asked for more than one campaign running at once, so income does not
rest on a single deal. The dangerous part of that is not the building --
it is knowing which campaigns we are actually IN.

CONTEXT.md states the rule: *the campaign roster is the operator's word, not an
inference*. A campaign config file existing means someone scored it. A
`scoring.decision: join` means we recommended it. Neither means he clicked
Join. Only `status: joined` in `config/roster.yaml`, put there after he
said so, makes a campaign buildable -- and posting clips to a campaign we
never joined is work done for nothing at best.

The other job here is the clip cap. Campaigns limit how many clips one
account may post; going over is a way to get removed from the campaign.
The cap is counted against the ledger, so it survives restarts.

Read the roster:
    ./venv/bin/python src/roster.py
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

import yaml

# Imported rather than copied so the two lists cannot drift. If this ever
# becomes a problem -- youtube_upload pulls in the Google client libraries
# -- move CATEGORIES to its own module, do not duplicate it.
from youtube_upload import CATEGORIES

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ROSTER_PATH = PROJECT_ROOT / "config" / "roster.yaml"
CAMPAIGNS_DIR = PROJECT_ROOT / "config" / "campaigns"

# `joined` is the only one that builds. The rest exist so a campaign can
# sit in the file with its reason recorded, instead of being deleted and
# re-researched later.
STATUSES = ("joined", "pending_join", "left", "blacklisted")


class RosterError(Exception):
    """The roster cannot be trusted, so nothing should be built from it."""


@dataclass(frozen=True)
class Campaign:
    slug: str
    status: str
    clip_cap: int
    sources: List[str]
    youtube_category: str
    joined_date: str = ""
    note: str = ""

    @property
    def joined(self) -> bool:
        return self.status == "joined"


def load_roster(path: Optional[Path] = None,
                *, campaigns_dir: Optional[Path] = None) -> List[Campaign]:
    """
    Read the roster, refusing anything we could not actually act on.

    Every check here is deliberately at LOAD time. A campaign that fails
    half way through a build has already spent a Google Drive read, and
    that quota is the scarcest resource on this project -- one bad entry
    would cost a day.
    """
    path = Path(path) if path else ROSTER_PATH
    campaigns_dir = Path(campaigns_dir) if campaigns_dir else CAMPAIGNS_DIR

    if not path.exists():
        raise RosterError(
            f"No roster at {path}.\n"
            "This file is the list of campaigns the operator has SAID he joined. "
            "It is not generated -- create it and add a campaign only after "
            "he confirms he clicked Join."
        )

    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as exc:
        raise RosterError(f"{path} is not valid YAML:\n{exc}") from exc

    rows = data.get("campaigns") or []
    if not isinstance(rows, list):
        raise RosterError(f"{path}: `campaigns:` must be a list.")

    out: List[Campaign] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise RosterError(f"{path}: entry {index + 1} is not a mapping.")

        slug = str(row.get("slug", "")).strip()
        if not slug:
            raise RosterError(f"{path}: entry {index + 1} has no `slug`.")

        status = str(row.get("status", "")).strip()
        if status not in STATUSES:
            raise RosterError(
                f"{path}: {slug} has status {status!r}, which means nothing "
                f"here. Use one of: {', '.join(STATUSES)}.\n"
                "If you are unsure whether he joined it, it is not joined."
            )

        cap = row.get("clip_cap")
        if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
            raise RosterError(
                f"{path}: {slug} needs a `clip_cap` of at least 1 "
                f"(got {cap!r}). The cap is how many clips we may post to "
                "this campaign in total -- check the brief for its limit."
            )

        sources = [str(s).strip() for s in (row.get("sources") or []) if str(s).strip()]
        if not sources:
            raise RosterError(
                f"{path}: {slug} has no `sources`. Without at least one "
                "Google Drive file id there is nothing to cut clips from."
            )

        # No default, at any level. vid1 is permanently Gaming because
        # upload_video defaulted to "20" and nobody passed one, and an
        # upload-only token cannot edit a video after the fact. Checked
        # here so a wrong category costs a validation error rather than a
        # Drive read, a render, and an unfixable upload.
        category = str(row.get("youtube_category", "")).strip()
        if category not in CATEGORIES:
            known = ", ".join(sorted(CATEGORIES))
            raise RosterError(
                f"{path}: {slug} needs a `youtube_category` "
                f"(got {category or 'nothing'!r}).\n"
                f"Pick one of: {known}.\n"
                "There is deliberately no default -- a wrong category "
                "cannot be corrected with the upload-only token we hold."
            )

        config = campaigns_dir / f"{slug}.yaml"
        if not config.exists():
            raise RosterError(
                f"{path}: {slug} has no campaign config at "
                f"config/campaigns/{slug}.yaml.\n"
                "That file holds the camera crop boxes and the compliance "
                "rules, so a clip cannot be rendered or described without it."
            )

        out.append(Campaign(
            slug=slug,
            status=status,
            clip_cap=cap,
            sources=sources,
            youtube_category=category,
            joined_date=str(row.get("joined_date", "") or ""),
            note=str(row.get("note", "") or ""),
        ))

    return out


def buildable(campaigns: Sequence[Campaign],
              *, count: Callable[[str], int]) -> List[Tuple[Campaign, int]]:
    """
    The campaigns we may build for right now, and how many clips each has left.

    `count` takes a slug and returns how many clips the ledger already
    holds for it -- passed in rather than imported so this stays a pure
    function and the tests do not need a ledger file.
    """
    ready: List[Tuple[Campaign, int]] = []
    for campaign in campaigns:
        if not campaign.joined:
            continue
        remaining = campaign.clip_cap - count(campaign.slug)
        if remaining > 0:
            ready.append((campaign, remaining))
    return ready


def find(campaigns: Sequence[Campaign], slug: str) -> Campaign:
    """
    One joined campaign by slug, or an error that says what to do about it.

    A campaign that is listed but not joined gets its own message. Saying
    "unknown campaign" there would send someone to edit the wrong file,
    when the real answer is that the operator has not joined it yet.
    """
    for campaign in campaigns:
        if campaign.slug == slug:
            if campaign.joined:
                return campaign
            raise RosterError(
                f"{slug} is in the roster but its status is "
                f"{campaign.status!r}, not 'joined'.\n"
                "Nothing may build clips for a campaign the operator has not said "
                "he joined. If he has now joined it, set status: joined."
            )

    known = [c.slug for c in campaigns if c.joined]
    available = ", ".join(known) if known else "(none are joined)"
    raise RosterError(
        f"{slug} is not in the roster. Joined campaigns: {available}."
    )


def main() -> int:
    try:
        campaigns = load_roster()
    except RosterError as exc:
        print(exc)
        return 1

    if not campaigns:
        print("The roster is empty -- no campaigns joined yet.")
        return 0

    from clip_ledger import ClipLedger
    ledger = ClipLedger()

    print(f"{'campaign':<22} {'status':<14} {'clips':>7}  sources")
    for campaign in campaigns:
        used = ledger.count(campaign=campaign.slug)
        print(f"{campaign.slug:<22} {campaign.status:<14} "
              f"{used:>3}/{campaign.clip_cap:<3}  {len(campaign.sources)}")

    ready = buildable(campaigns, count=lambda s: ledger.count(campaign=s))
    print()
    if ready:
        for campaign, remaining in ready:
            print(f"buildable now: {campaign.slug} ({remaining} clip(s) left)")
    else:
        print("Nothing is buildable: no joined campaign has clips remaining.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
