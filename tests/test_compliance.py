#!/usr/bin/env python3
"""
Tests for src/compliance.py.

Run:
    ./venv/bin/python -m unittest discover -s tests

WHY THIS EXISTS

Compliance values decide whether a clip gets paid. They are hand-typed into
config/campaigns/<slug>.yaml from a brief a human read -- never parsed out
of the brief itself, because a regex that reads "#ad #SponsoredByX"
almost-right means the work is done, the video is live, and the payout is
refused.

So the risk here is not "the brief was misread". It is "the config was read
wrongly by code": a null collapsing to False, a required line arriving
empty, a list arriving as a bare string and being iterated character by
character. That is what these test.
"""

from __future__ import annotations

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import compliance  # noqa: E402


def write_config(tmp: Path, slug: str, body: str) -> Path:
    (tmp / "campaigns").mkdir(parents=True, exist_ok=True)
    path = tmp / "campaigns" / f"{slug}.yaml"
    path.write_text(textwrap.dedent(body))
    return path


class LoadCompliance(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_reads_disclosure_hashtags_and_links(self):
        write_config(self.tmp, "demo", """
            campaign:
              name: Demo Podcast
            compliance:
              ai_edited_content_allowed: true
              required_disclosure_text: "Paid partnership with Demo"
              required_hashtags: ["#demo", "#shorts"]
              required_links: ["https://demo.example"]
            """)
        got = compliance.load_compliance("demo", config_dir=self.tmp)
        self.assertEqual(got.disclosure_text, "Paid partnership with Demo")
        self.assertEqual(got.hashtags, ["#demo", "#shorts"])
        self.assertEqual(got.links, ["https://demo.example"])
        self.assertIs(got.ai_edited_allowed, True)

    def test_null_ai_flag_stays_none_not_false(self):
        # "unknown" must never collapse into "allowed" or "banned" -- it is
        # a question for the operator. The template ships this key as null, so the
        # default path has to preserve the difference.
        write_config(self.tmp, "demo", """
            campaign:
              name: Demo
            compliance:
              ai_edited_content_allowed: null
            """)
        got = compliance.load_compliance("demo", config_dir=self.tmp)
        self.assertIsNone(got.ai_edited_allowed)

    def test_a_missing_compliance_block_is_not_silently_empty(self):
        write_config(self.tmp, "demo", """
            campaign:
              name: Demo
            """)
        with self.assertRaises(compliance.ComplianceError) as caught:
            compliance.load_compliance("demo", config_dir=self.tmp)
        self.assertIn("compliance", str(caught.exception).lower())

    def test_a_string_where_a_list_belongs_is_refused(self):
        # YAML turns  required_hashtags: "#demo"  into a str, and a str is
        # iterable. Left alone it would ship as "#", "d", "e", "m", "o".
        write_config(self.tmp, "demo", """
            campaign:
              name: Demo
            compliance:
              required_hashtags: "#demo"
            """)
        with self.assertRaises(compliance.ComplianceError) as caught:
            compliance.load_compliance("demo", config_dir=self.tmp)
        self.assertIn("required_hashtags", str(caught.exception))

    def test_reads_the_required_tag_and_closing_cta(self):
        # Nate Herk: the description must tag @nateherk and must END with
        # "Watch the full video on @nateherk." Both are payout conditions.
        write_config(self.tmp, "demo", """
            campaign:
              name: Demo
            compliance:
              required_tags: ["@demo"]
              required_cta_text: "Watch the full video on @demo."
            """)
        got = compliance.load_compliance("demo", config_dir=self.tmp)
        self.assertEqual(got.tags, ["@demo"])
        self.assertEqual(got.cta_text, "Watch the full video on @demo.")

    def test_watermark_defaults_to_not_required(self):
        write_config(self.tmp, "demo", """
            campaign:
              name: Demo
            compliance:
              required_hashtags: []
            """)
        got = compliance.load_compliance("demo", config_dir=self.tmp)
        self.assertFalse(got.watermark_required)

    def test_a_required_watermark_with_no_file_is_refused(self):
        # Rendering would otherwise succeed and quietly ship an unbranded
        # clip, which is a rejected submission.
        write_config(self.tmp, "demo", """
            campaign:
              name: Demo
            compliance:
              watermark:
                required: true
                file: ""
            """)
        with self.assertRaises(compliance.ComplianceError) as caught:
            compliance.load_compliance("demo", config_dir=self.tmp)
        self.assertIn("watermark", str(caught.exception).lower())

    def test_the_sample_campaign_config_loads(self):
        got = compliance.load_compliance("sample-campaign")
        self.assertEqual(got.cta_text, "Watch the full video on @samplecreator.")
        self.assertIn("@samplecreator", got.tags)
        self.assertFalse(got.watermark_required)
        self.assertIs(got.ai_edited_allowed, True)


if __name__ == "__main__":
    unittest.main()
