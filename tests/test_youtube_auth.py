#!/usr/bin/env python3
"""
Tests for src/youtube_auth.py -- specifically, which files a token owns.

Run:
    ./venv/bin/python -m unittest discover -s tests

Nothing here touches Google. These are pure path rules.

WHY THIS EXISTS
---------------
Testing-mode refresh tokens die after 7 days, and the only record of when
permission was granted is a small "meta" file written beside the token.
status() reads it to warn from day 5.

That meta file used to be a FIXED name (data/token_meta.json) sitting next
to whatever token was in use. With one channel that is fine. The moment a
second channel exists -- PK Dimension and Off The Mic -- both tokens point
at the same meta file, so authorizing one silently rewrites the other's
grant date. The result is the worst kind of wrong: status() cheerfully
reports a fresh token for a channel whose permission actually expired, and
the failure only shows up mid-upload.

So the meta file must be derived from the token's own filename.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from youtube_auth import meta_path_for  # noqa: E402


class MetaFileBelongsToOneToken(unittest.TestCase):

    def test_meta_is_named_after_its_token(self):
        self.assertEqual(
            meta_path_for(Path("/p/data/youtube_token.json")),
            Path("/p/data/youtube_token.meta.json"),
        )

    def test_two_channels_do_not_share_a_meta_file(self):
        # The actual bug. If these two are ever equal, authorizing one
        # channel destroys the other's expiry tracking.
        pk = meta_path_for(Path("/p/data/youtube_token.json"))
        otm = meta_path_for(Path("/p/data/youtube_token_offthemic.json"))
        self.assertNotEqual(pk, otm)

    def test_meta_sits_beside_its_token(self):
        token = Path("/somewhere/else/tok.json")
        self.assertEqual(meta_path_for(token).parent, token.parent)


if __name__ == "__main__":
    unittest.main()
