#!/usr/bin/env python3
"""
YouTube authorization.

Handles the one-time browser login and keeps the resulting pass ("token")
usable afterwards, so the upload step never has to think about it.

Two commands:

    python src/youtube_auth.py login     # open browser, grant permission
    python src/youtube_auth.py status    # check the pass is alive + how old

WHY THIS FILE EXISTS SEPARATELY:
Authorization is its own job. Keeping it out of the upload code means the
upload code can just call get_credentials() and trust it, and means you can
re-authorize any time without touching anything else.

THE 7-DAY PROBLEM:
The Google project is in "Testing" status. Google expires the refresh token
(the long-lived pass) 7 days after you grant it. Nothing warns you -- uploads
just start failing. So this file tracks the grant date itself and warns from
day 5, and refuses to pretend a dead token is fine.
"""

# Lets us write modern type hints (e.g. `float | None`) on Python 3.9,
# which would otherwise be a syntax error.
from __future__ import annotations

import json
import os
import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path

# Silence two KNOWN, VERIFIED-HARMLESS warnings so real problems stay visible.
# Deliberately narrow -- we are not hiding warnings in general.
#   1. google-auth: "Python 3.9 is end of life". True, but 3.9 is what this Mac
#      ships and upgrading costs a slow download for no present benefit.
#   2. urllib3: "LibreSSL instead of OpenSSL". Tested 2026-08-12 -- HTTPS to
#      oauth2.googleapis.com and www.googleapis.com both succeed. If uploads
#      ever fail with an SSL error, THIS is the first suspect: remove these
#      filters and install Homebrew Python 3.12.
warnings.filterwarnings("ignore", message=r".*Python version 3\.9.*")
warnings.filterwarnings("ignore", message=r".*non-supported Python version.*")
warnings.filterwarnings("ignore", message=r".*OpenSSL 1\.1\.1\+.*")

from dotenv import load_dotenv
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

# Google expires Testing-mode refresh tokens after 7 days.
REFRESH_TOKEN_LIFETIME_DAYS = 7
WARN_FROM_DAY = 5

TOKEN_PATH = PROJECT_ROOT / os.getenv(
    "YOUTUBE_TOKEN_PATH", "./data/youtube_token.json"
).lstrip("./")


def meta_path_for(token_path: Path) -> Path:
    """
    Where the grant date for THIS token is recorded.

    Derived from the token's own filename, never a fixed name. Two channels
    (PK Dimension, Off The Mic) mean two token files in the same folder; a
    shared meta file would let authorizing one rewrite the other's grant
    date, and status() would then report a fresh token for a channel whose
    permission had actually expired.
    """
    return token_path.with_suffix(".meta.json")


META_PATH = meta_path_for(TOKEN_PATH)


class AuthError(Exception):
    """Raised with a message already written in plain language."""


def _client_config() -> dict:
    """
    Build Google's expected config from .env.

    We deliberately do NOT use a downloaded client_secret.json file. Keeping
    the values in .env means there is exactly one place secrets live, and it
    is the one place .gitignore protects.
    """
    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()

    if not client_id or client_id.startswith("PUT_YOUR"):
        raise AuthError(
            "YOUTUBE_CLIENT_ID is missing from .env (or still the placeholder).\n"
            "Fix: open .env and paste the Client ID from Google Cloud Console\n"
            "     -> APIs & Services -> Credentials -> content-rewards-uploader"
        )
    if not client_secret or client_secret.startswith("PUT_YOUR"):
        raise AuthError(
            "YOUTUBE_CLIENT_SECRET is missing from .env (or still the placeholder).\n"
            "Fix: same screen as above -- copy the Client Secret."
        )

    return {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
            "redirect_uris": ["http://localhost"],
        }
    }


def _scopes() -> list:
    """
    Least privilege: upload only.

    youtube.upload can add videos. It canNOT read your email, delete videos,
    read analytics, or change channel settings. If this token ever leaked,
    that is the entire blast radius.
    """
    scope = os.getenv(
        "YOUTUBE_SCOPE", "https://www.googleapis.com/auth/youtube.upload"
    ).strip()

    forbidden = {
        "https://www.googleapis.com/auth/youtube",
        "https://www.googleapis.com/auth/youtube.force-ssl",
        "https://www.googleapis.com/auth/youtubepartner",
    }
    if scope in forbidden:
        raise AuthError(
            f"Refusing to request the scope '{scope}'.\n"
            "That grants full control of the channel (read, edit, delete).\n"
            "This project only ever needs .../auth/youtube.upload\n"
            "Fix: set YOUTUBE_SCOPE back to the upload scope in .env"
        )
    return [scope]


def _write_secure(path: Path, payload: dict) -> None:
    """Write a secrets file readable only by this user (chmod 600)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2))
    path.chmod(0o600)


def _record_grant_time() -> None:
    _write_secure(META_PATH, {"granted_at": datetime.now(timezone.utc).isoformat()})


def token_age_days() -> float | None:
    """Days since you last granted permission in the browser. None if unknown."""
    if not META_PATH.exists():
        return None
    try:
        granted = datetime.fromisoformat(json.loads(META_PATH.read_text())["granted_at"])
    except (ValueError, KeyError, json.JSONDecodeError):
        return None
    return (datetime.now(timezone.utc) - granted).total_seconds() / 86400


def login() -> Credentials:
    """
    Run the browser login. Overwrites any existing token.

    access_type=offline + prompt=consent are what make Google hand back a
    refresh token. Without them you get a pass that dies in an hour.
    """
    flow = InstalledAppFlow.from_client_config(_client_config(), scopes=_scopes())

    print("\nOpening your browser to grant permission...")
    print("If it does not open, copy the URL printed below into your browser.\n")

    creds = flow.run_local_server(
        port=0,                 # pick any free port
        access_type="offline",  # -> issue a refresh token
        prompt="consent",       # -> force it even on repeat logins
        open_browser=True,
        # {url} is required -- without the placeholder the link is never shown,
        # leaving you stuck if the browser fails to open on its own.
        authorization_prompt_message=(
            "\nIf your browser did not open, paste this URL into it:\n\n{url}\n"
        ),
        success_message=(
            "Permission granted. You can close this tab and return to the terminal."
        ),
    )

    _write_secure(TOKEN_PATH, json.loads(creds.to_json()))
    _record_grant_time()
    return creds


def get_credentials(interactive: bool = False) -> Credentials:
    """
    The function the rest of the pipeline calls.

    Loads the saved pass, silently renews it if it is merely stale, and raises
    a plain-language AuthError if a human is genuinely needed.
    """
    if not TOKEN_PATH.exists():
        if interactive:
            return login()
        raise AuthError(
            "Not authorized with YouTube yet.\n"
            "Fix: run  ./venv/bin/python src/youtube_auth.py login"
        )

    creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), _scopes())

    if creds.valid:
        return creds

    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            age = token_age_days()
            aged_out = age is not None and age >= REFRESH_TOKEN_LIFETIME_DAYS
            raise AuthError(
                "YouTube permission has expired.\n"
                + (
                    f"Cause: the Google project is in 'Testing' mode, which expires\n"
                    f"       permission after {REFRESH_TOKEN_LIFETIME_DAYS} days. "
                    f"Yours is {age:.1f} days old.\n"
                    if aged_out
                    else "Cause: Google rejected the saved permission.\n"
                    "       (Common reasons: you revoked access, changed your\n"
                    "        Google password, or the scope changed.)\n"
                )
                + "Fix: run  ./venv/bin/python src/youtube_auth.py login\n"
                "     Takes about 20 seconds -- one click in the browser.\n"
                f"\nTechnical detail (for reference only): {exc}"
            ) from exc

        _write_secure(TOKEN_PATH, json.loads(creds.to_json()))
        return creds

    if interactive:
        return login()
    raise AuthError(
        "Saved YouTube permission is unusable and cannot be renewed automatically.\n"
        "Fix: run  ./venv/bin/python src/youtube_auth.py login"
    )


def status() -> int:
    """Print a human-readable health check. Returns a shell exit code."""
    print("YouTube authorization status")
    print("-" * 46)

    if not TOKEN_PATH.exists():
        print("  Authorized:  NO")
        print("\n  Next step:  ./venv/bin/python src/youtube_auth.py login")
        return 1

    try:
        creds = get_credentials(interactive=False)
    except AuthError as exc:
        print("  Authorized:  NO -- expired or broken\n")
        print(exc)
        return 1

    age = token_age_days()
    print(f"  Authorized:  YES")
    print(f"  Scope:       {', '.join(creds.scopes or _scopes())}")
    print(f"  Token file:  {TOKEN_PATH.relative_to(PROJECT_ROOT)}  (chmod 600, gitignored)")

    if age is None:
        print("  Age:         unknown (no grant record)")
        return 0

    remaining = REFRESH_TOKEN_LIFETIME_DAYS - age
    print(f"  Granted:     {age:.1f} days ago")

    if remaining <= 0:
        print(f"\n  !! EXPIRED. Re-authorize now:")
        print(f"     ./venv/bin/python src/youtube_auth.py login")
        return 1
    if age >= WARN_FROM_DAY:
        print(f"\n  !! WARNING: expires in {remaining:.1f} days (Testing-mode limit).")
        print(f"     Re-authorize soon:  ./venv/bin/python src/youtube_auth.py login")
        return 0

    print(f"  Expires in:  {remaining:.1f} days")
    return 0


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"

    try:
        if cmd == "login":
            creds = login()
            print("\nAuthorized successfully.")
            print(f"  Scope:      {', '.join(creds.scopes or [])}")
            print(f"  Saved to:   {TOKEN_PATH.relative_to(PROJECT_ROOT)}  (chmod 600, gitignored)")
            print(f"  Valid for:  {REFRESH_TOKEN_LIFETIME_DAYS} days (Testing mode)")
            print("\nNothing was uploaded. This only granted permission.")
            return 0
        if cmd == "status":
            return status()
        print(f"Unknown command '{cmd}'. Use: login | status")
        return 2
    except AuthError as exc:
        print(f"\n{exc}\n", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
