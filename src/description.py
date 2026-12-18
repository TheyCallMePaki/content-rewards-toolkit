#!/usr/bin/env python3
"""
Assemble the YouTube description for one clip.

Campaign wording is reproduced EXACTLY. Avoiding disqualification outranks
creative preference -- we only write our own words when the brief is
silent, and then only where something is legally required anyway.

THE SHAPE, AND WHY

    <hook>                     <- ours, the only free text
                                  (blank line)
    <disclosure>               <- legal, ships even when unasked for
    <links>                    <- campaign's, verbatim
                                  (blank line)
    <hashtags>                 <- campaign's, verbatim
                                  (blank line)
    <cta>                      <- campaign's, verbatim, ALWAYS LAST

The CTA's position is the part that is easy to get wrong. Nate Herk's brief
says "Every YouTube description must end with: Watch the full video on
@samplecreator." A description that merely *contains* that line does not satisfy
it, and nothing about the finished video would look wrong -- the clip just
quietly stops qualifying.
"""

from __future__ import annotations

from typing import List

from compliance import Compliance, ComplianceError


def build_description(hook: str, rules: Compliance, *, paid: bool) -> str:
    """Build the description, or refuse and say why.

    `paid` means "this clip earns money from the campaign", which is what
    triggers the disclosure requirement -- not whether the brief mentions
    disclosure. Most briefs do not.
    """
    hook = (hook or "").strip()
    if not hook:
        raise ComplianceError(
            "The description has no opening line.\n"
            "It is the only part of the description that is ours to write, "
            "and it is what a viewer reads under the video.\n"
            "Fix: pass the clip's hook."
        )

    if paid and not rules.disclosure_text.strip():
        raise ComplianceError(
            "This is a paid promotion and no disclosure text is set.\n"
            "Disclosure is a legal requirement, not a campaign preference "
            "-- it ships even when the brief does not ask for it, and Nate "
            "Herk's brief does not.\n"
            "Fix: fill compliance.required_disclosure_text in the campaign "
            "config."
        )

    lines: List[str] = [hook]

    if rules.disclosure_text.strip():
        lines.append("")
        lines.append(rules.disclosure_text.strip())

    for link in rules.links:
        lines.append(link)

    # Deduplicate on whole whitespace-separated tokens, never on substrings.
    # "#ai" is a substring of "#aiagents"; a substring test would see the
    # longer one and silently drop the shorter.
    spoken = set(" ".join(lines).split()) | set(rules.cta_text.split())
    extra = [tag for tag in rules.hashtags if tag not in spoken]
    if extra:
        lines.append("")
        lines.append(" ".join(extra))

    if rules.cta_text:
        lines.append("")
        lines.append(rules.cta_text)

    text = "\n".join(lines).strip() + "\n"

    missing = [tag for tag in rules.tags if tag not in text]
    if missing:
        raise ComplianceError(
            "The description is missing a tag the campaign requires: "
            + ", ".join(missing) + "\n"
            "The tag is a payout condition, so a clip that ships without it "
            "earns nothing however well it performs.\n"
            "Fix: mention it in the hook, or put it in the campaign's "
            "required_cta_text where the brief puts it."
        )

    return text


def main() -> int:
    import argparse

    from compliance import load_compliance

    ap = argparse.ArgumentParser(
        description="Print the description a clip would ship with.")
    ap.add_argument("--campaign", required=True, help="config slug")
    ap.add_argument("--hook", required=True,
                    help="the opening line, in our own words")
    ap.add_argument("--unpaid", action="store_true",
                    help="clip earns nothing, so no disclosure is required")
    args = ap.parse_args()

    try:
        rules = load_compliance(args.campaign)
        print(build_description(args.hook, rules, paid=not args.unpaid))
    except ComplianceError as exc:
        print(f"\n{exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
