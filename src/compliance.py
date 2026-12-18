#!/usr/bin/env python3
"""
Read one campaign's compliance rules out of its config.

These are the values that decide whether a clip gets PAID: the disclosure
line, the tag, the closing CTA, the watermark. They are hand-typed into
config/campaigns/<slug>.yaml by a human who read the brief. Nothing here
ever reads campaigns/<slug>/brief.md -- see CONTEXT.md, "Campaign briefs
are never machine-parsed".

The job of this module is therefore narrow and paranoid: take the config as
written and refuse anything ambiguous, rather than guessing a default that
looks fine and costs a payout.

Three refusals worth knowing about:

  * a missing `compliance:` block is an error, not an empty ruleset
  * a bare string where a list belongs is an error, because a string is
    iterable and "#demo" would otherwise ship as "#", "d", "e", "m", "o"
  * `ai_edited_content_allowed: null` stays None -- "unknown" is a question
    for the operator, and must never collapse into "allowed"
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from render import CONFIG_DIR, _read_yaml


class ComplianceError(Exception):
    """Raised with a message already written in plain language."""


@dataclass(frozen=True)
class Compliance:
    """One campaign's payout conditions, exactly as a human transcribed them."""

    disclosure_text: str = ""
    hashtags: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    links: List[str] = field(default_factory=list)

    # The line the description must END with, reproduced exactly.
    cta_text: str = ""

    # None means "the brief is silent" -- ask, do not assume.
    ai_edited_allowed: Optional[bool] = None

    watermark_required: bool = False
    watermark_file: str = ""
    watermark_position: str = ""
    watermark_scale_percent: Optional[float] = None


def _as_list(value, *, key: str) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raise ComplianceError(
            f"`compliance.{key}` is a single string ({value!r}), but it has "
            "to be a list.\n"
            "This matters more than it looks: a string is iterable, so left "
            f"alone {value!r} would be used one character at a time.\n"
            f'Fix: write it as a list --  {key}: ["{value}"]'
        )
    if not isinstance(value, (list, tuple)):
        raise ComplianceError(
            f"`compliance.{key}` should be a list, got {type(value).__name__}."
        )
    return [str(item).strip() for item in value if str(item).strip()]


def load_compliance(slug: str, config_dir=None) -> Compliance:
    """Read config/campaigns/<slug>.yaml and return its compliance rules."""
    config_dir = Path(config_dir or CONFIG_DIR)
    path = config_dir / "campaigns" / f"{slug}.yaml"
    if not path.exists():
        raise ComplianceError(
            f"No config for campaign '{slug}'.\n"
            f"Expected: {path}\n"
            "Fix: paste the campaign rules into the drop folder and run\n"
            "  ./venv/bin/python src/campaign_intake.py"
        )

    raw = _read_yaml(path)
    block = raw.get("compliance")
    if block is None:
        raise ComplianceError(
            f"{path.name} has no `compliance:` block.\n"
            "An empty ruleset is not the same as 'no rules' -- it is a clip "
            "that ships with no disclosure and no required tag, which is a "
            "rejected submission and, for a paid clip, a legal problem.\n"
            "Fix: copy the `compliance:` block from "
            "config/campaigns/_template.yaml and fill it from the brief."
        )

    watermark = block.get("watermark") or {}
    watermark_required = bool(watermark.get("required", False))
    watermark_file = str(watermark.get("file") or "").strip()
    if watermark_required and not watermark_file:
        raise ComplianceError(
            f"{path.name} requires a watermark but names no file.\n"
            "Without this the render would succeed and quietly ship an "
            "unbranded clip -- which the campaign rejects.\n"
            "Fix: set compliance.watermark.file to the supplied asset."
        )

    scale = watermark.get("scale_percent")

    return Compliance(
        disclosure_text=str(block.get("required_disclosure_text") or "").strip(),
        hashtags=_as_list(block.get("required_hashtags"),
                          key="required_hashtags"),
        tags=_as_list(block.get("required_tags"), key="required_tags"),
        links=_as_list(block.get("required_links"), key="required_links"),
        cta_text=str(block.get("required_cta_text") or "").strip(),
        ai_edited_allowed=block.get("ai_edited_content_allowed"),
        watermark_required=watermark_required,
        watermark_file=watermark_file,
        watermark_position=str(watermark.get("position") or "").strip(),
        watermark_scale_percent=(None if scale is None else float(scale)),
    )


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(
        description="Show a campaign's compliance rules as loaded.")
    ap.add_argument("slug", help="campaign config slug, e.g. sample-campaign")
    args = ap.parse_args()

    try:
        rules = load_compliance(args.slug)
    except ComplianceError as exc:
        print(f"\n{exc}\n")
        return 1

    print(f"Compliance for {args.slug}")
    print("-" * 46)
    for name, value in rules.__dict__.items():
        print(f"  {name:26} {value!r}")
    if rules.ai_edited_allowed is None:
        print("\n  NOTE: the brief is silent on AI-edited content. That is a "
              "question for the operator, not an assumption to make.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
