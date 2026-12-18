#!/usr/bin/env python3
"""
Tests for src/campaign_intake.py -- taking in pasted campaign rules.

Run:
    ./venv/bin/python -m unittest discover -s tests

The rule this module exists to protect: the brief is copied WORD FOR WORD.
If a campaign requires the description to contain "#ad #SponsoredByX", those
exact characters have to survive to the upload. Nothing here summarises,
reformats or interprets the rules -- reading them and filling in the config
is a job for a human plus Claude in a session, not a regex.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import campaign_intake  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = PROJECT_ROOT / "config" / "campaigns" / "_template.yaml"

RAW_BRIEF = """Fortnite Summer Clipping Campaign

Payout: $1.20 CPM, capped at $500 total across all clippers.
Description MUST contain exactly: #ad #FortniteSummer
Minimum 40% US audience or payouts are void.
Do not alter the supplied watermark. Centre bottom, 15% width.
"""


class TempProject(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="campaign-test-"))
        self.info = self.tmp / "CAMPAIGN INFO"
        self.info.mkdir(parents=True)
        self.campaigns = self.tmp / "campaigns"
        self.config = self.tmp / "config" / "campaigns"
        self.campaigns.mkdir()
        self.config.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_import(self, now: str = "2026-08-13"):
        return campaign_intake.import_briefs(
            self.info,
            campaigns_dir=self.campaigns,
            config_dir=self.config,
            template_path=TEMPLATE,
            now=now,
        )

    def write_brief(self, filename: str, text: str = RAW_BRIEF) -> Path:
        path = self.info / filename
        path.write_text(text)
        return path


class NewBrief(TempProject):
    def test_the_rules_are_copied_word_for_word(self):
        self.write_brief("fortnite-summer.txt")

        results = self.run_import()

        brief = (self.campaigns / "fortnite-summer" / "brief.md").read_text()
        self.assertIn(RAW_BRIEF, brief)
        self.assertEqual(results[0].status, "new")

    def test_the_exact_required_hashtags_survive(self):
        self.write_brief("fortnite-summer.txt")

        self.run_import()

        brief = (self.campaigns / "fortnite-summer" / "brief.md").read_text()
        self.assertIn("#ad #FortniteSummer", brief)

    def test_a_config_file_is_created_from_the_template(self):
        self.write_brief("fortnite-summer.txt")

        self.run_import()

        config = (self.config / "fortnite-summer.yaml").read_text()
        self.assertIn("fortnite-summer", config)

    def test_the_campaign_is_never_marked_joined(self):
        # Joining is always an explicit human decision. A file created by
        # a script must never imply otherwise.
        self.write_brief("fortnite-summer.txt")

        self.run_import()

        config = (self.config / "fortnite-summer.yaml").read_text()
        self.assertIn("pending_join", config)
        self.assertNotIn("status: joined", config)

    def test_the_filename_becomes_the_slug(self):
        self.write_brief("Fortnite Summer.txt")

        results = self.run_import()

        self.assertEqual(results[0].slug, "fortnite-summer")
        self.assertTrue((self.campaigns / "fortnite-summer").is_dir())

    def test_an_empty_brief_is_reported_and_creates_nothing(self):
        self.write_brief("blank.txt", "   \n\n")

        results = self.run_import()

        self.assertEqual(results[0].status, "empty")
        self.assertFalse((self.campaigns / "blank").exists())


class ReImport(TempProject):
    def test_importing_the_same_brief_again_changes_nothing(self):
        self.write_brief("fortnite-summer.txt")
        self.run_import()
        before = (self.campaigns / "fortnite-summer" / "brief.md").read_text()

        results = self.run_import()

        self.assertEqual(results[0].status, "unchanged")
        self.assertEqual(
            (self.campaigns / "fortnite-summer" / "brief.md").read_text(),
            before,
        )

    def test_hand_edited_config_is_never_overwritten(self):
        # Once a human has filled in payout terms and compliance fields,
        # a re-import must not wipe them.
        self.write_brief("fortnite-summer.txt")
        self.run_import()
        config_path = self.config / "fortnite-summer.yaml"
        config_path.write_text("campaign:\n  name: hand edited by a human\n")

        self.run_import()

        self.assertIn("hand edited by a human", config_path.read_text())

    def test_changed_rules_are_flagged_not_silently_replaced(self):
        # A campaign quietly changing its terms is a compliance event. The
        # old wording has to stay readable so the two can be compared.
        self.write_brief("fortnite-summer.txt")
        self.run_import()
        self.write_brief(
            "fortnite-summer.txt",
            RAW_BRIEF.replace("#ad #FortniteSummer", "#ad #FortniteSummer2"),
        )

        results = self.run_import(now="2026-09-01")

        self.assertEqual(results[0].status, "changed")
        original = (self.campaigns / "fortnite-summer" / "brief.md").read_text()
        self.assertIn("#ad #FortniteSummer\n", original)
        changed = (
            self.campaigns / "fortnite-summer" / "brief-CHANGED-2026-09-01.md"
        ).read_text()
        self.assertIn("#ad #FortniteSummer2", changed)


class SuppliedAssets(TempProject):
    def test_a_watermark_named_after_the_campaign_is_filed_with_it(self):
        self.write_brief("fortnite-summer.txt")
        (self.info / "fortnite-summer-watermark.png").write_bytes(b"PNGDATA")

        self.run_import()

        filed = (self.campaigns / "fortnite-summer" / "assets"
                 / "fortnite-summer-watermark.png")
        self.assertTrue(filed.exists())
        self.assertEqual(filed.read_bytes(), b"PNGDATA")

    def test_the_original_asset_is_left_in_place(self):
        self.write_brief("fortnite-summer.txt")
        original = self.info / "fortnite-summer-watermark.png"
        original.write_bytes(b"PNGDATA")

        self.run_import()

        self.assertTrue(original.exists())

    def test_an_asset_matching_no_campaign_is_reported(self):
        self.write_brief("fortnite-summer.txt")
        (self.info / "some-other-brand-logo.png").write_bytes(b"PNGDATA")

        results = self.run_import()

        orphans = [r for r in results if r.status == "unmatched-file"]
        self.assertEqual(len(orphans), 1)
        self.assertIn("some-other-brand-logo.png", orphans[0].detail)


if __name__ == "__main__":
    unittest.main()
