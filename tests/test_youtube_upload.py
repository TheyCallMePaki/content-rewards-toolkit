#!/usr/bin/env python3
"""
Tests for src/youtube_upload.py -- the guards, not the transfer.

Run:
    ./venv/bin/python -m unittest discover -s tests

Nothing here touches the network. Every check below runs BEFORE
get_credentials() is called, which is deliberate: the point of these
guards is that a bad request never reaches YouTube at all.

Two rules are enforced here, both written in blood:

1. Only 'private' is a legal privacy value. CONTEXT.md: "Nothing in this
   project may ever set privacy to public or unlisted." The approval gate
   is the operator clicking Publish in Studio -- code never publishes.

2. category_id has no default. vid1 went up labelled Gaming because the
   default was "20" and nobody passed one. An upload-only token cannot
   edit a video after the fact, so that mistake is permanent. A caller
   that forgets now gets a TypeError instead of a wrong label.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import youtube_upload  # noqa: E402
from youtube_upload import CATEGORIES, UploadError, upload_video  # noqa: E402


class TempVideo:
    """A real file on disk, so the existence check passes and we reach
    the guard actually under test."""

    def __enter__(self):
        self._dir = tempfile.TemporaryDirectory()
        path = Path(self._dir.name) / "clip.mp4"
        path.write_bytes(b"not really a video, never uploaded")
        return path

    def __exit__(self, *exc):
        self._dir.cleanup()


class PrivacyIsAlwaysPrivate(unittest.TestCase):

    def test_public_is_refused(self):
        with TempVideo() as video:
            with self.assertRaises(UploadError) as caught:
                upload_video(video, title="t", privacy="public",
                             category_id="24")
        self.assertIn("private", str(caught.exception).lower())

    def test_unlisted_is_refused(self):
        with TempVideo() as video:
            with self.assertRaises(UploadError) as caught:
                upload_video(video, title="t", privacy="unlisted",
                             category_id="24")
        self.assertIn("private", str(caught.exception).lower())

    def test_private_is_the_only_legal_value(self):
        self.assertEqual(youtube_upload.VALID_PRIVACY, ("private",))


class CategoryMustBeChosen(unittest.TestCase):

    def test_omitting_the_category_is_an_error_not_a_guess(self):
        with TempVideo() as video:
            with self.assertRaises(TypeError):
                upload_video(video, title="t")

    def test_an_unknown_category_id_is_refused(self):
        with TempVideo() as video:
            with self.assertRaises(UploadError) as caught:
                upload_video(video, title="t", category_id="999")
        self.assertIn("999", str(caught.exception))

    def test_categories_map_covers_what_this_channel_posts(self):
        # Named so the CLI never asks a human to remember that 24 means
        # Entertainment. vid1's mislabel started as a bare number.
        self.assertEqual(CATEGORIES["gaming"], "20")
        self.assertEqual(CATEGORIES["entertainment"], "24")
        self.assertEqual(CATEGORIES["comedy"], "23")


class TitleAndDescriptionLimits(unittest.TestCase):

    def test_empty_title_is_refused_before_youtube_sees_it(self):
        with TempVideo() as video:
            with self.assertRaises(UploadError):
                upload_video(video, title="   ", category_id="24")

    def test_title_over_100_characters_is_refused(self):
        with TempVideo() as video:
            with self.assertRaises(UploadError) as caught:
                upload_video(video, title="x" * 101, category_id="24")
        self.assertIn("100", str(caught.exception))

    def test_missing_file_is_refused(self):
        with self.assertRaises(UploadError) as caught:
            upload_video("/nope/does/not/exist.mp4", title="t",
                         category_id="24")
        self.assertIn("not found", str(caught.exception).lower())


if __name__ == "__main__":
    unittest.main()
