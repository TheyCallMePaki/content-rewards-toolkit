#!/usr/bin/env python3
"""
Campaign intake: take rules pasted into CAMPAIGN INFO/ and file them.

    ./venv/bin/python src/campaign_intake.py

What it does:

    CAMPAIGN INFO/fortnite-summer.txt
        -> campaigns/fortnite-summer/brief.md          (word for word)
        -> config/campaigns/fortnite-summer.yaml       (blank, from template)
    CAMPAIGN INFO/fortnite-summer-watermark.png
        -> campaigns/fortnite-summer/assets/

WHAT IT DELIBERATELY DOES NOT DO
--------------------------------
It does not read the rules. No regex pulls out the CPM, the required
hashtags or the watermark position. Two reasons, and the second one is the
important one:

    1. Campaign briefs are prose written by marketers. A parser would be
       wrong often.
    2. Being wrong here is expensive in a specific way: if the brief says
       the description must contain "#ad #SponsoredByX" and we reproduce
       something almost right, the work is done, the video is live, and
       the payout is refused. An empty field that a human fills in is
       strictly safer than a guessed one.

So the config it creates is the blank template with the campaign named,
status `pending_join`, and every compliance field left empty for a human
to fill in while reading the brief.

Nothing here joins a campaign. Nothing here can.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from intake import DEFAULT_DROP_DIR  # noqa: E402
from marks import slugify_campaign  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CAMPAIGNS_DIR = PROJECT_ROOT / "campaigns"
DEFAULT_CONFIG_DIR = PROJECT_ROOT / "config" / "campaigns"
DEFAULT_TEMPLATE = DEFAULT_CONFIG_DIR / "_template.yaml"

# The instructions file lives in the drop folder, not in CAMPAIGN INFO,
# but guard against it anyway -- it is not a campaign.
IGNORED_NAMES = {"how to use this folder.txt"}


@dataclass
class BriefResult:
    slug: str
    status: str          # new | unchanged | changed | empty | unmatched-file
    detail: str = ""
    brief_path: Optional[Path] = None
    config_path: Optional[Path] = None


def _brief_document(slug: str, source_name: str, when: str, raw: str) -> str:
    """The tracked copy: a short header, then the rules untouched."""
    return (
        f"# {slug}\n"
        f"\n"
        f"| | |\n"
        f"|---|---|\n"
        f"| Source | `CAMPAIGN INFO/{source_name}` |\n"
        f"| Imported | {when} |\n"
        f"| Status | **NOT JOINED** — needs review |\n"
        f"\n"
        f"Everything below the line is the campaign's own wording, copied\n"
        f"exactly. Do not tidy it up: required hashtags, links and\n"
        f"disclosure text have to survive character for character.\n"
        f"\n"
        f"Before joining, fill in `config/campaigns/{slug}.yaml` and work\n"
        f"through the scoring rules in HANDOFF.md — geo and follower gates\n"
        f"first, then the payout cap.\n"
        f"\n"
        f"---\n"
        f"\n"
        f"{raw}"
    )


def _blank_config(template_path: Path, slug: str, source_name: str,
                  when: str) -> str:
    template = Path(template_path).read_text()

    # The only field filled in automatically. Everything else stays empty
    # on purpose -- see the module docstring.
    template = template.replace(
        'name: ""',
        f'name: "{slug}"',
        1,
    )
    header = (
        f"# Created automatically from CAMPAIGN INFO/{source_name} on {when}.\n"
        f"# Every field below is EMPTY on purpose. Read\n"
        f"# campaigns/{slug}/brief.md and fill them in by hand.\n"
        f"#\n"
        f"# `name` currently holds the slug. Replace it with the campaign's\n"
        f"# exact name before any clip is rendered -- it goes straight into\n"
        f"# the output filenames: [CampaignName] clipping vid1\n"
        f"\n"
    )
    return header + template


def import_briefs(
    info_dir: Path,
    *,
    campaigns_dir: Path = DEFAULT_CAMPAIGNS_DIR,
    config_dir: Path = DEFAULT_CONFIG_DIR,
    template_path: Path = DEFAULT_TEMPLATE,
    now: Optional[str] = None,
) -> List[BriefResult]:
    info_dir = Path(info_dir)
    campaigns_dir = Path(campaigns_dir)
    config_dir = Path(config_dir)
    when = now or date.today().isoformat()

    if not info_dir.is_dir():
        return []

    results: List[BriefResult] = []
    slugs: dict = {}

    for path in sorted(info_dir.iterdir()):
        if path.is_dir() or path.name.startswith("."):
            continue
        if path.suffix.lower() != ".txt":
            continue
        if path.name.lower() in IGNORED_NAMES:
            continue

        slug = slugify_campaign(path.name)
        raw = path.read_text()

        if not raw.strip():
            results.append(BriefResult(
                slug=slug,
                status="empty",
                detail=(f"{path.name} is empty. Paste the campaign's rules "
                        f"into it, all of them, word for word."),
            ))
            continue

        slugs[slug] = path
        campaign_dir = campaigns_dir / slug
        (campaign_dir / "assets").mkdir(parents=True, exist_ok=True)
        (campaign_dir / "footage").mkdir(parents=True, exist_ok=True)

        brief_path = campaign_dir / "brief.md"
        config_path = config_dir / f"{slug}.yaml"

        if brief_path.exists() and raw in brief_path.read_text():
            status = "unchanged"
        elif brief_path.exists():
            # The campaign changed its own terms. That is a compliance
            # event: the old wording has to stay readable next to the new
            # one so the difference can be seen.
            changed_path = campaign_dir / f"brief-CHANGED-{when}.md"
            changed_path.write_text(
                _brief_document(slug, path.name, when, raw)
            )
            status = "changed"
            results.append(BriefResult(
                slug=slug,
                status=status,
                detail=(f"the rules changed since they were last imported.\n"
                        f"Old: {brief_path}\n"
                        f"New: {changed_path}\n"
                        f"Compare them before doing any more work for this "
                        f"campaign — required wording may have moved."),
                brief_path=brief_path,
                config_path=config_path,
            ))
            continue
        else:
            brief_path.write_text(_brief_document(slug, path.name, when, raw))
            status = "new"

        # Never overwrite a config a human has filled in.
        if not config_path.exists():
            config_dir.mkdir(parents=True, exist_ok=True)
            config_path.write_text(
                _blank_config(template_path, slug, path.name, when)
            )

        results.append(BriefResult(
            slug=slug,
            status=status,
            brief_path=brief_path,
            config_path=config_path,
        ))

    # Supplied assets: watermarks, logos, brand kits.
    for path in sorted(info_dir.iterdir()):
        if path.is_dir() or path.name.startswith("."):
            continue
        if path.suffix.lower() == ".txt":
            continue

        owner = None
        for slug in slugs:
            if path.stem.lower() == slug or path.stem.lower().startswith(slug + "-"):
                owner = slug
                break

        if owner is None:
            results.append(BriefResult(
                slug="",
                status="unmatched-file",
                detail=(f"{path.name} does not match any campaign. Rename it "
                        f"to start with the campaign name, for example "
                        f"fortnite-summer-watermark.png"),
            ))
            continue

        destination = campaigns_dir / owner / "assets" / path.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists() or destination.read_bytes() != path.read_bytes():
            shutil.copy2(path, destination)

    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="File campaign rules pasted into CAMPAIGN INFO/."
    )
    parser.add_argument(
        "--info-dir",
        default=str(DEFAULT_DROP_DIR / "CAMPAIGN INFO"),
    )
    args = parser.parse_args()

    results = import_briefs(Path(args.info_dir))
    if not results:
        print("No campaign files found. Nothing to do.")
        return 0

    for result in results:
        if result.status == "new":
            print(f"NEW      {result.slug}")
            print(f"         brief:  {result.brief_path}")
            print(f"         config: {result.config_path}  (blank — fill it in)")
        elif result.status == "unchanged":
            print(f"already have  {result.slug}")
        elif result.status == "changed":
            print(f"CHANGED  {result.slug}")
            print(f"         {result.detail}")
        elif result.status == "empty":
            print(f"EMPTY    {result.detail}")
        elif result.status == "unmatched-file":
            print(f"IGNORED  {result.detail}")

    print()
    print("Nothing has been joined. Reading a brief and deciding is still")
    print("a conversation, not a script.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
