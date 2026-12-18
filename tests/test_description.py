#!/usr/bin/env python3
"""
Tests for src/description.py.

Run:
    ./venv/bin/python -m unittest discover -s tests

WHY THIS EXISTS

The description is where a compliant clip becomes a non-compliant one. Two
of Nate Herk's payout conditions live here and nowhere else:

    "Tag Nate's official YouTube account in every description: @nateherk"
    "Every YouTube description must end with:
     Watch the full video on @nateherk."

"Must end with" is a position, not a presence. A description that contains
the line but follows it with hashtags does not satisfy it, and nothing
about the resulting video would look wrong.

Disclosure is the other half. It is a legal requirement on paid promotion
regardless of whether the brief asks for it -- Nate Herk's does not -- so a
paid clip with no disclosure text is refused rather than shipped.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import description  # noqa: E402
from compliance import Compliance, ComplianceError  # noqa: E402


class BuildDescription(unittest.TestCase):

    def test_reproduces_disclosure_hashtags_and_links_exactly(self):
        rules = Compliance(
            disclosure_text="Paid partnership with Demo",
            hashtags=["#demo", "#shorts"],
            links=["https://demo.example"],
        )
        got = description.build_description(
            "the take that broke the room", rules, paid=True)
        self.assertTrue(got.startswith("the take that broke the room"))
        self.assertIn("Paid partnership with Demo", got)
        self.assertIn("#demo", got)
        self.assertIn("#shorts", got)
        self.assertIn("https://demo.example", got)

    def test_paid_clip_without_disclosure_is_refused(self):
        rules = Compliance(disclosure_text="", hashtags=["#demo"])
        with self.assertRaises(ComplianceError) as caught:
            description.build_description("hook", rules, paid=True)
        self.assertIn("disclosure", str(caught.exception).lower())

    def test_unpaid_clip_needs_no_disclosure(self):
        rules = Compliance(hashtags=["#shorts"])
        got = description.build_description("hook", rules, paid=False)
        self.assertIn("#shorts", got)

    def test_a_hashtag_already_in_the_disclosure_is_not_repeated(self):
        rules = Compliance(disclosure_text="#ad", hashtags=["#ad", "#demo"])
        got = description.build_description("hook", rules, paid=True)
        self.assertEqual(got.split().count("#ad"), 1)

    def test_deduplication_matches_whole_tags_not_substrings(self):
        # "#ai" is a substring of "#aiagents". A substring check would see
        # the second and silently drop the first.
        rules = Compliance(disclosure_text="#ad",
                           hashtags=["#aiagents", "#ai"])
        got = description.build_description("hook", rules, paid=True)
        self.assertIn("#aiagents", got.split())
        self.assertIn("#ai", got.split())


class TheClosingLine(unittest.TestCase):
    """The campaign's exact words, in the exact position it demands."""

    def test_the_cta_is_the_very_last_line(self):
        rules = Compliance(
            disclosure_text="#ad",
            hashtags=["#shorts", "#ai"],
            links=["https://demo.example"],
            cta_text="Watch the full video on @demo.",
        )
        got = description.build_description("hook", rules, paid=True)
        self.assertEqual(got.strip().splitlines()[-1],
                         "Watch the full video on @demo.")

    def test_the_cta_is_reproduced_character_for_character(self):
        # Including the full stop. "Avoiding disqualification outranks
        # creative preference" -- CONTEXT.md.
        rules = Compliance(disclosure_text="#ad",
                           cta_text="Watch the full video on @demo.")
        got = description.build_description("hook", rules, paid=True)
        self.assertIn("Watch the full video on @demo.", got)

    def test_the_cta_appears_only_once(self):
        rules = Compliance(disclosure_text="#ad",
                           cta_text="Watch the full video on @demo.",
                           tags=["@demo"])
        got = description.build_description("hook", rules, paid=True)
        self.assertEqual(got.count("Watch the full video on @demo."), 1)

    def test_a_required_tag_missing_from_the_result_is_refused(self):
        # The tag is a payout condition. If neither the hook, the CTA nor
        # the hashtags mention it, the clip must not go out believing it is
        # compliant.
        rules = Compliance(disclosure_text="#ad", tags=["@demo"])
        with self.assertRaises(ComplianceError) as caught:
            description.build_description("hook", rules, paid=True)
        self.assertIn("@demo", str(caught.exception))

    def test_a_tag_carried_by_the_cta_line_satisfies_the_requirement(self):
        # Nate Herk's required tag is @nateherk and his required closing
        # line already contains it. That must count -- otherwise the
        # description ends up saying it twice for no reason.
        rules = Compliance(disclosure_text="#ad",
                           tags=["@demo"],
                           cta_text="Watch the full video on @demo.")
        got = description.build_description("hook", rules, paid=True)
        self.assertEqual(got.count("@demo"), 1)


class SampleCampaign(unittest.TestCase):

    def test_a_sample_description_is_compliant_end_to_end(self):
        from compliance import load_compliance
        rules = load_compliance("sample-campaign")
        got = description.build_description(
            "most people use AI tools one at a time. the leverage is "
            "connecting them.", rules, paid=True)
        self.assertEqual(got.strip().splitlines()[-1],
                         "Watch the full video on @samplecreator.")
        self.assertIn("@samplecreator", got)
        self.assertIn("#ad", got)


if __name__ == "__main__":
    unittest.main()
