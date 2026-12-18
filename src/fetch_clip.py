"""Cut a clip out of remote campaign footage without downloading the footage.

Campaign source videos are big. Nate Herk's are ~4.7 GB each, five of them,
and this Mac has ~151 GB free and a slow connection. Downloading the set to
take three 20-second clips out of it is the wrong trade.

Google Drive serves these with HTTP range support (`accept-ranges: bytes`),
and ffmpeg seeks over HTTP when `-ss` comes BEFORE `-i`. So it fetches only
the byte range around the requested moment.

Measured 2026-08-14 against a real 4,741 MB campaign source:

    metadata probe (ffprobe)     10 s      no video bytes pulled
    20 s clip from 10:00 in      2m39s     78 MB transferred
    the same clip, downloaded    --        4,741 MB transferred

That is a 98.4% saving, and peak disk is one clip instead of the library.

WHY `-ss` GOES BEFORE `-i`: after `-i`, ffmpeg decodes from the start of the
file and throws frames away until it reaches the timestamp -- which means
pulling every byte up to that point. Before `-i`, it seeks. On a remote file
that is the whole difference between 78 MB and gigabytes.

Not automated on purpose: WHICH moment to cut is still marked by hand. Nothing
here scans footage looking for good bits -- that stays permanently out of
scope.
"""

from __future__ import annotations

import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FFMPEG = Path(shutil.which("ffmpeg") or PROJECT_ROOT / "bin" / "ffmpeg")
FFPROBE = Path(shutil.which("ffprobe") or PROJECT_ROOT / "bin" / "ffprobe")


class SourceUnavailable(Exception):
    """The remote footage could not be read."""


def drive_url(file_id: str) -> str:
    """Direct-download URL for a Google Drive file id.

    `drive.google.com/uc?export=download` does NOT work for files this size --
    it answers with a "Virus scan warning" HTML page instead of the video.
    The usercontent host with `confirm=t` is the form that returns the bytes
    and honours Range requests. Verified against a 4.7 GB source.
    """
    if not file_id or "/" in file_id:
        raise ValueError(
            f"Expected a bare Drive file id, got {file_id!r}. "
            "From a share link, the id is the segment after /d/ or after id=."
        )
    return (
        "https://drive.usercontent.google.com/download"
        f"?id={file_id}&export=download&confirm=t"
    )


def build_cut_command(source: str, *, start: float, length: float,
                      out: Path, ffmpeg: Optional[Path] = None) -> List[str]:
    """The ffmpeg call that pulls one clip. Pure -- runs nothing."""
    if start < 0:
        raise ValueError(f"start must not be negative, got {start}")
    if length <= 0:
        raise ValueError(f"length must be positive, got {length}")

    remote = str(source).startswith(("http://", "https://"))

    # A window is minutes of open connection on this line -- measured at
    # ~600 KB/s on 2026-08-15, when a 210s window died four times with
    # "Operation timed out", each attempt restarting from byte zero.
    # Resuming mid-stream is the fix. Retrying the whole read is not: it
    # re-pays for everything already downloaded, and on a moov-at-end .mov
    # it re-reads the index too.
    # -rw_timeout is what makes the rest of these work. Reconnect fires on
    # an ERROR, and a stalled socket is not an error -- ffmpeg was measured
    # sitting at 0% CPU for six minutes with the output not growing, while
    # curl held 652 KB/s over the same line. Without a read timeout there
    # is nothing to reconnect FROM. Microseconds.
    reconnect = [
        "-rw_timeout", "30000000",
        "-reconnect", "1",
        "-reconnect_streamed", "1",
        "-reconnect_on_network_error", "1",
        "-reconnect_delay_max", "30",
    ] if remote else []

    return [
        str(ffmpeg or FFMPEG),
        "-v", "error",
        # http options, so they must sit before -i like every input option.
        *reconnect,
        # BEFORE -i. See the module docstring -- this is the whole trick.
        "-ss", f"{start}",
        "-i", str(source),
        "-t", f"{length}",
        # Campaign sources can carry several video and data tracks; Nate
        # Herk's carry two 1080p video streams. Take the first of each and
        # ignore the rest, or the output has tracks YouTube will not accept.
        "-map", "0:v:0",
        "-map", "0:a:0",
        # Stream copy: no re-encode here. render.py re-encodes once, properly.
        # Transcoding twice would cost quality and CPU for nothing.
        "-c", "copy",
        "-y", str(out),
    ]


def probe_duration(source: str, *, ffprobe: Optional[Path] = None) -> float:
    """Duration in seconds, without pulling the video."""
    result = subprocess.run(
        [str(ffprobe or FFPROBE), "-v", "error",
         "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(source)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise SourceUnavailable(
            f"Could not read the footage.\n{result.stderr.strip()[:400]}"
        )
    try:
        return float(result.stdout.strip())
    except ValueError:
        raise SourceUnavailable(
            f"Footage gave no readable duration: {result.stdout.strip()[:200]!r}"
        )


def _peek_at_source(url: str, timeout: float = 20.0) -> str:
    """First few hundred bytes of a plain GET, as text. Never raises.

    Used only to tell a real footage problem apart from a server that is
    answering with an error page. A Range request is not enough here --
    Drive kept serving ranges from cache while plain GETs already returned
    the quota page, which made the block look transient when it was not.
    """
    try:
        request = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read(600).decode("utf-8", "replace")
    except Exception:
        return ""


def fetch_clip(source: str, *, start: float, length: float, out: Path,
               ffmpeg: Optional[Path] = None, attempts: int = 4,
               first_backoff_sec: float = 15.0) -> Path:
    """Pull `length` seconds from `start` into `out`. Returns the path.

    `source` may be a local path or an http(s) URL. Remote sources need a
    server that honours Range requests -- Google Drive does.

    A remote fetch is retried with a lengthening backoff, because Drive
    throttles. Measured 2026-08-14 on the Nate Herk source: it served the
    file, refused a burst, then served it again a minute later, failing
    either as

        Unexpected offset: expected 4489591448, got 0

    -- Drive ignoring the Range header and replaying from byte 0 -- or as
    a plain "Invalid data found when processing input". Neither means what
    the old error message said it did.

    Local sources are NOT retried. A missing file will not fix itself, and
    retrying only makes the failure slower to report.
    """
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)

    command = build_cut_command(source, start=start, length=length,
                                out=out, ffmpeg=ffmpeg)

    remote = str(source).startswith(("http://", "https://"))
    tries = max(1, attempts if remote else 1)
    last = ""
    last_was_empty = False

    for attempt in range(1, tries + 1):
        last_was_empty = False
        result = subprocess.run(command, capture_output=True, text=True)

        if result.returncode != 0:
            # Drive answers a plain GET with an HTML page once the file's
            # public download quota is spent, and ffmpeg reports that as
            # "Invalid data found" -- which reads like a corrupt file. Look
            # at what the server actually said before blaming the footage.
            if remote:
                page = _peek_at_source(str(source))
                if "quota exceeded" in page.lower():
                    raise SourceUnavailable(
                        "Google Drive has cut off this file: its public "
                        "download quota is used up.\n"
                        "Nothing is wrong with the file, the link or the "
                        "sharing settings, and retrying will not help -- "
                        "the quota resets on a timer, usually within 24 "
                        "hours.\n"
                        "Note that seeking into a .mov whose index sits at "
                        "the end of the file re-reads that index every "
                        "time, so many small cuts cost far more quota than "
                        "their seconds suggest. Prefer ONE long read, then "
                        "cut it locally."
                    )
            last = result.stderr.strip()[:400]
        elif not out.exists() or out.stat().st_size == 0:
            # ffmpeg can exit 0 having written nothing when the range came
            # back empty. That is the same transient, not a success.
            last = f"ffmpeg reported success but {out.name} is empty."
            last_was_empty = True
        else:
            # A non-empty file is NOT proof the read finished. On
            # 2026-08-15 a 210s window came back as 7.2 seconds: ffmpeg
            # exited 0 and wrote 25 MB, which is the ordinary shape of a
            # dropped connection. Nothing checked, the file stayed on
            # disk, and every later run reused it -- so one silent
            # truncation cost the rest of the day and looked like a
            # transcript bug.
            try:
                got = probe_duration(str(out))
            except SourceUnavailable as exc:
                last = f"{out.name} was written but is not readable: {exc}"
                out.unlink(missing_ok=True)
                got = None

            if got is not None:
                # -c copy lands on keyframes, so a second or two short is
                # normal. Anything more means the read did not finish.
                if got + 3.0 >= length or got >= length * 0.97:
                    return out
                last = (
                    f"Asked for {length:g}s and got {got:.1f}s. The read did "
                    "not finish -- usually the connection dropped part way."
                )
                out.unlink(missing_ok=True)

        if attempt < tries:
            wait = first_backoff_sec * attempt
            print(f"  source refused the read (attempt {attempt}/{tries}); "
                  f"waiting {wait:.0f}s -- this is usually Drive throttling")
            time.sleep(wait)

    hint = (
        f"Is {start}s past the end of the footage?"
        if last_was_empty else
        "Check the file is still shared to anyone-with-the-link -- a "
        "private file returns an HTML page, not video."
    )
    raise SourceUnavailable(
        f"Cutting {length}s at {start}s failed after {tries} "
        f"{'attempt' if tries == 1 else 'attempts'}.\n"
        f"{last}\n"
        f"{hint}"
    )
