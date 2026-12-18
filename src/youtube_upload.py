#!/usr/bin/env python3
"""
YouTube upload.

Uses a RESUMABLE upload: the file goes up in chunks, and if the connection
drops partway, the transfer picks up where it stopped instead of starting over
or leaving a half-published video. That satisfies the reliability rule
"handle a network drop mid-upload without corrupting or partially publishing".

Nothing here decides WHETHER to upload. That decision belongs to the approval
step. This module only does the transfer once a human has said yes.

CLI (for testing only -- the pipeline calls upload_video directly):

    python src/youtube_upload.py <file> --title "..." --privacy private
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import random
import socket
import ssl
import sys
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path

# See youtube_auth.py for why these three are silenced. Deliberately narrow.
warnings.filterwarnings("ignore", message=r".*Python version 3\.9.*")
warnings.filterwarnings("ignore", message=r".*non-supported Python version.*")
warnings.filterwarnings("ignore", message=r".*OpenSSL 1\.1\.1\+.*")

import httplib2
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

sys.path.insert(0, str(Path(__file__).resolve().parent))
from youtube_auth import AuthError, get_credentials  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Network hiccups worth retrying rather than surfacing to a human.
RETRIABLE_EXCEPTIONS = (
    httplib2.HttpLib2Error, IOError, OSError, socket.error, socket.timeout,
    ssl.SSLError, http.client.NotConnected, http.client.IncompleteRead,
    http.client.ImproperConnectionState, http.client.CannotSendRequest,
    http.client.CannotSendHeader, http.client.ResponseNotReady,
    http.client.BadStatusLine,
)
# Google's own "try again" codes. 4xx are NOT here -- those mean we did
# something wrong, and retrying just repeats the mistake.
RETRIABLE_STATUS_CODES = (500, 502, 503, 504)

MAX_RETRIES = 5
# 1 MiB chunks. Small chunks mean less to redo after a drop, which matters
# more than throughput on an unreliable connection.
CHUNK_SIZE = 1024 * 1024

# Only one legal value, on purpose. CONTEXT.md: "Nothing in this project may
# ever set privacy to public or unlisted." Clips go up private and the operator
# clicking Publish in Studio IS the approval -- so there is no code path that
# needs any other value, and leaving one available is how accidents happen.
VALID_PRIVACY = ("private",)

# YouTube category ids, named so nobody has to remember numbers.
# vid1 was published as Gaming because upload_video defaulted to "20" and the
# caller passed nothing. An upload-only token cannot fix a category after the
# fact, so there is deliberately no default now -- pick one or get a TypeError.
CATEGORIES = {
    "film": "1",
    "autos": "2",
    "music": "10",
    "animals": "15",
    "sports": "17",
    "travel": "19",
    "gaming": "20",
    "people": "22",
    "comedy": "23",
    "entertainment": "24",
    "news": "25",
    "howto": "26",
    "education": "27",
    "science": "28",
}


class UploadError(Exception):
    """Raised with a message already written in plain language."""


def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def upload_video(
    file_path: str | Path,
    title: str,
    description: str = "",
    tags: list | None = None,
    privacy: str = "private",
    *,
    category_id: str,
    made_for_kids: bool = False,
    on_progress=None,
) -> dict:
    """
    Upload one video. Returns {'id', 'url', 'title', 'privacy', 'uploaded_at'}.

    privacy is 'private' and cannot be anything else -- publishing is a human
    choice made in Studio, never something this code does.

    category_id is keyword-only and has NO default: a wrong category cannot be
    corrected with an upload-only token, so guessing one is worse than
    refusing. Use the CATEGORIES map above.
    """
    path = Path(file_path).resolve()
    if not path.exists():
        raise UploadError(f"File not found: {path}")
    if privacy not in VALID_PRIVACY:
        raise UploadError(
            f"privacy must be 'private', got '{privacy}'.\n"
            "This project never publishes. Upload it private, then publish it\n"
            "by hand in YouTube Studio if you want it live."
        )
    if category_id not in set(CATEGORIES.values()):
        names = ", ".join(f"{n}={i}" for n, i in sorted(CATEGORIES.items()))
        raise UploadError(
            f"Unknown category id '{category_id}'.\nPick one of: {names}"
        )
    if not title.strip():
        raise UploadError("Title cannot be empty -- YouTube rejects it.")
    if len(title) > 100:
        raise UploadError(
            f"Title is {len(title)} characters. YouTube's limit is 100.\n"
            f"Fix: shorten it.\n  {title}"
        )
    if len(description) > 5000:
        raise UploadError(
            f"Description is {len(description)} characters. Limit is 5000."
        )

    size = path.stat().st_size
    try:
        creds = get_credentials()
    except AuthError as exc:
        raise UploadError(str(exc)) from exc

    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags or [],
            "categoryId": category_id,
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": made_for_kids,
        },
    }

    media = MediaFileUpload(
        str(path), chunksize=CHUNK_SIZE, resumable=True, mimetype="video/*"
    )
    request = youtube.videos().insert(
        part="snippet,status", body=body, media_body=media
    )

    response = None
    error_note = None
    retry = 0

    while response is None:
        try:
            status, response = request.next_chunk()
            if status and on_progress:
                on_progress(status.progress(), size)
            retry = 0          # a good chunk resets the retry budget
        except HttpError as exc:
            if exc.resp.status in RETRIABLE_STATUS_CODES:
                error_note = f"YouTube returned {exc.resp.status} (temporary)"
            else:
                raise UploadError(_explain_http_error(exc)) from exc
        except RETRIABLE_EXCEPTIONS as exc:
            error_note = f"Network problem: {type(exc).__name__}"

        if error_note:
            retry += 1
            if retry > MAX_RETRIES:
                raise UploadError(
                    f"Upload failed after {MAX_RETRIES} retries.\n"
                    f"Last problem: {error_note}\n"
                    "Nothing was published -- YouTube discards an incomplete\n"
                    "resumable upload, so there is no half-uploaded video.\n"
                    "Fix: check your internet connection and run it again."
                )
            # Exponential backoff with jitter, so repeated failures do not
            # hammer the server in lockstep.
            wait = random.uniform(0, 2 ** retry)
            print(f"  {error_note} -- retry {retry}/{MAX_RETRIES} in {wait:.1f}s",
                  file=sys.stderr)
            time.sleep(wait)
            error_note = None

    return {
        "id": response["id"],
        "url": f"https://www.youtube.com/watch?v={response['id']}",
        "studio_url": f"https://studio.youtube.com/video/{response['id']}/edit",
        "title": title,
        "privacy": privacy,
        "size_bytes": size,
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    }


def _explain_http_error(exc: HttpError) -> str:
    """Turn a Google API error into something readable, per the no-raw-traces rule."""
    status = exc.resp.status
    try:
        detail = json.loads(exc.content.decode())["error"]
        reason = detail.get("errors", [{}])[0].get("reason", "")
        message = detail.get("message", "")
    except Exception:
        reason, message = "", exc.content.decode(errors="replace")[:300]

    known = {
        "quotaExceeded":
            "Daily YouTube API quota is used up.\n"
            "The free tier allows roughly 6 uploads per day.\n"
            "Fix: wait until the quota resets (midnight Pacific Time).",
        "uploadLimitExceeded":
            "This channel has hit its daily upload limit.\n"
            "Fix: wait 24 hours.",
        "forbidden":
            "YouTube refused the upload.\n"
            "Most likely the channel is not verified for uploads, or the\n"
            "authorized account has no YouTube channel at all.\n"
            "Fix: open youtube.com on that account and confirm a channel exists.",
        "youtubeSignupRequired":
            "That Google account has no YouTube channel.\n"
            "Fix: go to youtube.com on that account and create one, then retry.",
        "invalidVideoMetadata":
            "YouTube rejected the title/description/tags.\n"
            "Common causes: title over 100 chars, angle brackets, or banned words.",
        "mediaBodyRequired": "No video file was attached to the request.",
    }
    if reason in known:
        return f"{known[reason]}\n\n(Technical: HTTP {status} {reason})"

    if status == 401:
        return ("YouTube rejected the permission.\n"
                "Fix: ./venv/bin/python src/youtube_auth.py login\n\n"
                f"(Technical: HTTP 401 {reason})")
    if status == 403:
        return (f"Permission denied by YouTube: {message}\n\n"
                f"(Technical: HTTP 403 {reason})")
    return f"YouTube returned an error: {message}\n\n(Technical: HTTP {status} {reason})"


def _progress_bar(fraction: float, total: int) -> None:
    done = int(fraction * 30)
    sys.stdout.write(
        f"\r  [{'=' * done}{' ' * (30 - done)}] {fraction * 100:5.1f}%  "
        f"of {_human_size(total)}"
    )
    sys.stdout.flush()


def main() -> int:
    ap = argparse.ArgumentParser(description="Upload a video to YouTube.")
    ap.add_argument("file")
    ap.add_argument("--title", required=True)
    ap.add_argument("--description", default="")
    ap.add_argument("--tags", default="", help="comma separated")
    ap.add_argument("--privacy", default="private", choices=VALID_PRIVACY,
                    help="private is the only option, by design")
    ap.add_argument("--category", required=True, choices=sorted(CATEGORIES),
                    help="no default -- a wrong category cannot be fixed later")
    args = ap.parse_args()

    tags = [t.strip() for t in args.tags.split(",") if t.strip()]

    print(f"Uploading: {Path(args.file).name}")
    print(f"  title:    {args.title}")
    print(f"  privacy:  {args.privacy}")
    print(f"  category: {args.category}")
    print()

    try:
        result = upload_video(
            args.file, args.title, args.description, tags,
            privacy=args.privacy, category_id=CATEGORIES[args.category],
            on_progress=_progress_bar,
        )
    except UploadError as exc:
        print(f"\n\nUPLOAD FAILED\n{'-' * 46}\n{exc}\n", file=sys.stderr)
        return 1

    print("\n\nUPLOAD COMPLETE")
    print("-" * 46)
    print(f"  video id: {result['id']}")
    print(f"  privacy:  {result['privacy']}")
    print(f"  watch:    {result['url']}")
    print(f"  studio:   {result['studio_url']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
