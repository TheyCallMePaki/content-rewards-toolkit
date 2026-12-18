"""
The roster is the list of campaigns the operator has told us he joined.

The rules under test are not bookkeeping -- each one exists because
breaking it costs money or breaks a promise:

  * A campaign is buildable ONLY when he has said he joined it. Nothing
    may infer "joined" from a config file existing, from a scoring
    decision, or from the Content Rewards site.
  * Every campaign caps how many clips we post. Going over is how an
    account gets removed from a campaign.
  * A campaign we cannot actually render -- no sources, no campaign config
    -- must fail loudly at load, not half way through a build.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from roster import (  # noqa: E402
    Campaign,
    RosterError,
    buildable,
    find,
    load_roster,
)


class RosterFixture(unittest.TestCase):
    """A roster on disk, plus the campaign configs it points at."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.campaigns = self.root / "campaigns"
        self.campaigns.mkdir()
        self.addCleanup(self._tmp.cleanup)

    def write(self, body: str, *, configs=("sample-campaign",)) -> Path:
        for slug in configs:
            (self.campaigns / f"{slug}.yaml").write_text("campaign:\n  name: x\n")
        path = self.root / "roster.yaml"
        path.write_text(body)
        return path

    def load(self, body: str, **kw):
        return load_roster(self.write(body, **kw), campaigns_dir=self.campaigns)


ONE_JOINED = """
campaigns:
  - slug: sample-campaign
    status: joined
    joined_date: "2026-08-15"
    clip_cap: 6
    youtube_category: education
    sources:
      - 1PublicExample3026211014591be268
"""


class TestLoading(RosterFixture):

    def test_reads_a_campaign(self):
        entries = self.load(ONE_JOINED)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].slug, "sample-campaign")
        self.assertEqual(entries[0].clip_cap, 6)
        self.assertEqual(entries[0].sources,
                         ["1PublicExample3026211014591be268"])

    def test_missing_file_names_the_path(self):
        missing = self.root / "nope.yaml"
        with self.assertRaises(RosterError) as caught:
            load_roster(missing, campaigns_dir=self.campaigns)
        self.assertIn("nope.yaml", str(caught.exception))

    def test_empty_roster_is_allowed(self):
        """Nothing joined yet is a legitimate state, not an error."""
        self.assertEqual(self.load("campaigns: []\n"), [])

    def test_campaign_without_a_config_is_refused_at_load(self):
        """
        Better to fail here than three minutes into a render, having
        already spent the Drive read that the quota limits.
        """
        with self.assertRaises(RosterError) as caught:
            self.load(ONE_JOINED, configs=())
        message = str(caught.exception)
        self.assertIn("sample-campaign", message)
        self.assertIn("config/campaigns", message)

    def test_campaign_without_sources_is_refused(self):
        body = """
campaigns:
  - slug: sample-campaign
    status: joined
    clip_cap: 6
    sources: []
"""
        with self.assertRaises(RosterError) as caught:
            self.load(body)
        self.assertIn("sources", str(caught.exception))

    def test_category_is_required(self):
        """
        vid1 is permanently Gaming because `category_id` defaulted to "20"
        and nobody passed one -- an upload-only token cannot fix it after
        the fact. So there is no default here either, at any level.
        """
        body = ONE_JOINED.replace("    youtube_category: education\n", "")
        with self.assertRaises(RosterError) as caught:
            self.load(body)
        self.assertIn("youtube_category", str(caught.exception))

    def test_unknown_category_is_refused_at_load_not_at_upload(self):
        body = ONE_JOINED.replace("youtube_category: education",
                                  "youtube_category: podcasts")
        with self.assertRaises(RosterError) as caught:
            self.load(body)
        message = str(caught.exception)
        self.assertIn("podcasts", message)
        self.assertIn("education", message, "list the ones that work")

    def test_category_survives_onto_the_campaign(self):
        self.assertEqual(self.load(ONE_JOINED)[0].youtube_category, "education")

    def test_unknown_status_is_refused_rather_than_assumed_joined(self):
        body = ONE_JOINED.replace("status: joined", "status: probably?")
        with self.assertRaises(RosterError) as caught:
            self.load(body)
        self.assertIn("probably?", str(caught.exception))


class TestJoinedIsTheOnlyGate(RosterFixture):
    """
    CONTEXT.md: "The campaign roster is the operator's word, not an inference."
    """

    def test_pending_join_is_loaded_but_never_buildable(self):
        body = ONE_JOINED.replace("status: joined", "status: pending_join")
        entries = self.load(body)
        self.assertEqual(len(entries), 1, "it stays visible in the roster")
        self.assertEqual(buildable(entries, count=lambda slug: 0), [])

    def test_left_is_not_buildable(self):
        body = ONE_JOINED.replace("status: joined", "status: left")
        self.assertEqual(buildable(self.load(body), count=lambda slug: 0), [])

    def test_joined_is_buildable(self):
        entries = self.load(ONE_JOINED)
        ready = buildable(entries, count=lambda slug: 0)
        self.assertEqual([c.slug for c, _ in ready], ["sample-campaign"])


class TestClipCap(RosterFixture):

    def test_remaining_is_cap_minus_what_the_ledger_has(self):
        entries = self.load(ONE_JOINED)          # cap 6
        ready = buildable(entries, count=lambda slug: 4)
        self.assertEqual(ready[0][1], 2)

    def test_a_full_campaign_drops_out(self):
        entries = self.load(ONE_JOINED)
        self.assertEqual(buildable(entries, count=lambda slug: 6), [])

    def test_over_cap_drops_out_rather_than_going_negative(self):
        entries = self.load(ONE_JOINED)
        self.assertEqual(buildable(entries, count=lambda slug: 99), [])

    def test_cap_must_be_positive(self):
        with self.assertRaises(RosterError):
            self.load(ONE_JOINED.replace("clip_cap: 6", "clip_cap: 0"))


class TestFind(RosterFixture):

    def test_finds_a_joined_campaign(self):
        entries = self.load(ONE_JOINED)
        self.assertIsInstance(find(entries, "sample-campaign"), Campaign)

    def test_unknown_slug_lists_what_is_available(self):
        entries = self.load(ONE_JOINED)
        with self.assertRaises(RosterError) as caught:
            find(entries, "sample-business")
        message = str(caught.exception)
        self.assertIn("sample-business", message)
        self.assertIn("sample-campaign", message, "say what you CAN build")

    def test_not_joined_says_so_instead_of_unknown(self):
        """
        "not in the roster" would send someone editing the wrong file.
        The campaign IS listed; it just is not joined.
        """
        body = ONE_JOINED.replace("status: joined", "status: pending_join")
        entries = self.load(body)
        with self.assertRaises(RosterError) as caught:
            find(entries, "sample-campaign")
        self.assertIn("pending_join", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
