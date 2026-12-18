#!/usr/bin/env python3
"""
Build and upload clips for one campaign, unattended.

    ./venv/bin/python scripts/build_clips.py --campaign sample-campaign
    ./venv/bin/python scripts/build_clips.py --campaign sample-campaign --dry-run
    ./venv/bin/python scripts/build_clips.py --campaign sample-campaign --plan-only

This replaces scripts/build_nate_clips.py, which had one campaign's source
id, window and moments written into it. Those now live in
config/roster.yaml and config/moments/<slug>.yaml, so a second campaign is
a config file rather than a second script -- the same lesson as the camera
crop boxes in session 3.

WHAT IT WILL AND WILL NOT DO

  * It builds ONLY for a campaign whose roster status is `joined`, which
    means only after the operator has said he joined it. Nothing infers that.
  * It respects the campaign's clip cap, counted against the ledger.
  * ONE long read from Drive, then every cut is made locally. Many small
    remote seeks are what exhausted the quota in session 5: these are .mov
    files with the index at the END of a 4.7 GB file, so each seek
    re-reads that index.
  * It does NOT choose which moments are good. It reads them from the
    plan, where a human or Claude wrote them down with reasons.
  * It uploads PRIVATE. youtube_upload refuses anything else. the operator
    pressing Publish is the approval step.
  * It does NOT join a campaign. Nobody may do that for him.
"""

from __future__ import annotations

import argparse
import sys
import traceback
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from build_plan import PlanError, load_plan, plan_path        # noqa: E402
from clip_ledger import ClipLedger, DuplicateClip             # noqa: E402
from compliance import load_compliance                        # noqa: E402
from description import build_description                     # noqa: E402
from fetch_clip import (SourceUnavailable, drive_url, fetch_clip,  # noqa: E402
                        probe_duration)
from pick_span import Span, pick_span                         # noqa: E402
from render import load_config, make_clip                     # noqa: E402
from roster import RosterError, find, load_roster             # noqa: E402
from transcribe import transcribe                             # noqa: E402

WORK = PROJECT_ROOT / "footage" / "work"
LOG = PROJECT_ROOT / "logs" / "build_clips.log"


def say(message: str) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] {message}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as handle:
        handle.write(line + "\n")


def hook_from(words, span: Span) -> str:
    """The clip's own opening sentence, for the description's first line.

    Taken from what was actually said. Nate Herk's brief bans manufactured
    controversy and misleading hooks, and CONTEXT.md makes accuracy of the
    hook an absolute rule that outranks any view-count instinct.
    """
    spoken = [w.text for w in words
              if span.start - 1e-6 <= w.start and w.end <= span.end + 1e-6]
    text = " ".join(spoken).strip()
    for stop in (". ", "! ", "? "):
        if stop in text:
            text = text.split(stop)[0] + stop.strip()
            break
    return (text[:180]).strip() or "a practical lesson worth 30 seconds"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--campaign", required=True,
                    help="roster slug, e.g. sample-campaign")
    ap.add_argument("--dry-run", action="store_true",
                    help="fetch and render, but do not upload or record")
    ap.add_argument("--plan-only", action="store_true",
                    help="validate the roster and plan, touch nothing else")
    ap.add_argument("--delete-window", action="store_true",
                    help="delete the fetched window when done (default is "
                         "to keep it -- see the retention rule below)")
    args = ap.parse_args()

    slug = args.campaign
    say(f"=== build_clips {slug} starting ===")

    # ---- who are we allowed to build for -------------------------------
    try:
        campaign = find(load_roster(), slug)
    except RosterError as exc:
        say(f"STOPPED -- {exc}")
        return 2

    ledger = ClipLedger()
    already = ledger.count(campaign=slug)
    remaining = campaign.clip_cap - already
    if remaining <= 0:
        say(f"STOPPED -- {slug} is at its clip cap "
            f"({already}/{campaign.clip_cap}). Raise clip_cap in "
            "config/roster.yaml if that is a decision the operator has made.")
        return 0

    say(f"{slug}: {already}/{campaign.clip_cap} clips posted, "
        f"{remaining} allowed now")

    # ---- what are we cutting -------------------------------------------
    try:
        plan = load_plan(plan_path(slug), sources=campaign.sources, slug=slug)
    except PlanError as exc:
        say(f"STOPPED -- {exc}")
        return 2

    plan = plan.limit(remaining)
    say(f"plan: {len(plan.moments)} moment(s) from {plan.source}, "
        f"window {plan.window_start:.0f}s +{plan.window_length:.0f}s")
    for moment in plan.moments:
        say(f"  {moment.at:.0f}s (+{moment.offset:.0f}s into the window): "
            f"{' '.join(moment.why.split())[:90]}")

    if args.plan_only:
        say("--plan-only: nothing fetched, nothing rendered.")
        return 0

    rules = load_compliance(slug)
    # The editing standard with this campaign's overrides folded in --
    # the clip-length bounds come from here, never from this file.
    clip_config = load_config(slug)
    # The span goes IN THE NAME. It used to be just "<slug>-window.mp4",
    # and the reuse check only compared duration -- so a plan pointing at a
    # different 60s window would find the previous one, match on length,
    # and cut from entirely the wrong part of the recording. The ledger
    # would then record that clip under the NEW coordinates, which is how
    # the same footage gets published twice under two different names.
    window_file = WORK / (f"{slug}-{plan.window_start:.0f}s"
                          f"+{plan.window_length:.0f}s.mp4")

    # ---- one read from Drive, then never again -------------------------
    # "Not empty" is not good enough. On 2026-08-15 a truncated 7.2s window
    # sat here claiming to be 210s, and every run reused it and failed at
    # the transcript, which is nowhere near the actual fault. Check the
    # duration, not the size.
    if window_file.exists() and window_file.stat().st_size > 0:
        try:
            have = probe_duration(str(window_file))
        except SourceUnavailable:
            have = -1.0
        if have + 3.0 >= plan.window_length:
            say(f"reusing the window already on disk: {window_file.name} "
                f"({have:.0f}s)")
        else:
            say(f"the window on disk is only {have:.0f}s, not "
                f"{plan.window_length:.0f}s -- deleting it and fetching again")
            window_file.unlink()

    if not window_file.exists():
        say(f"fetching ONE window: {plan.window_length:.0f}s from "
            f"{plan.window_start:.0f}s -- every cut after this is local")
        try:
            fetch_clip(drive_url(plan.source), start=plan.window_start,
                       length=plan.window_length, out=window_file)
        except SourceUnavailable as exc:
            say(f"STOPPED -- could not read the footage:\n{exc}")
            return 3
        say(f"got {window_file.stat().st_size / 1e6:.0f} MB")

    # ---- transcribe once, reuse for every clip -------------------------
    say("transcribing the window (once -- whisper is not deterministic, so "
        "re-running it would move the words under the captions)")
    words = transcribe(window_file, offset_sec=0.0)
    say(f"{len(words)} words")
    if not words:
        say("STOPPED -- no speech found in the window.")
        return 4

    # ---- cut, render ----------------------------------------------------
    # The ledger is in the source's clock; spans are in the window's.
    used = [Span(e.start - plan.window_start, e.length, 0.0)
            for e in ledger.used_spans(campaign=slug, source_id=plan.source)]
    if used:
        say(f"{len(used)} span(s) already published from this source -- "
            "they will not be cut again")

    built = []
    for moment in plan.moments:
        name = ledger.next_name(campaign=slug)
        say(f"--- {name}: {' '.join(moment.why.split())[:90]}")

        try:
            # From CONFIG, not from a number typed here. vid2 came out at
            # 15.1s -- "too short, felt like it ended mid way" -- because
            # this line hardcoded min_sec=10.0 and quietly overrode both
            # config/editing.yaml and build_plan's floor. A hardcoded
            # value that beats config is the same failure as a config
            # block nothing reads.
            span = pick_span(words, around=moment.offset,
                             target_sec=moment.target,
                             min_sec=clip_config.hard_min_sec,
                             max_sec=clip_config.hard_max_sec,
                             avoid=used)
        except ValueError as exc:
            say(f"  skipped -- {exc}")
            continue

        try:
            ledger.check(campaign=slug, source_id=plan.source,
                         start=span.start + plan.window_start,
                         length=span.length)
        except DuplicateClip as exc:
            say(f"  skipped -- {exc}")
            continue

        used.append(span)
        say(f"  cut {span.start:.1f}s +{span.length:.1f}s "
            f"(moment at {span.kill:.1f}s into the clip)")

        # The render is where the time goes -- 3m29s for a tight crop,
        # 5m33s for fit-frame -- and it is where two builds died in
        # session 6 with the log showing nothing after the cut. Without
        # this line src/status.py reads "cut" for the whole render and
        # cannot tell a live one from a dead one. render.py's own
        # "Rendering shot" prints go to stdout, not to this log.
        say(f"  rendering {name} ({span.length:.1f}s, "
            f"framing {moment.framing})")

        try:
            record = make_clip(slug, window_file, start=span.start,
                               length=span.length, kill_at=span.kill,
                               name=name, work=WORK,
                               framing=moment.framing)
            out = Path(record["path"])
        except Exception as exc:                       # noqa: BLE001
            say(f"  RENDER FAILED -- {exc}")
            continue

        hook = hook_from(words, span)
        try:
            text = build_description(hook, rules, paid=True)
        except Exception as exc:                       # noqa: BLE001
            say(f"  DESCRIPTION REFUSED -- {exc}")
            continue

        built.append((name, out, hook, text, span))
        say(f"  rendered {out.name}")

    if not built:
        say("STOPPED -- nothing rendered.")
        return 5

    if args.dry_run:
        say("--dry-run: not uploading, and NOT recording in the ledger. "
            "Descriptions that would ship:")
        for name, _out, _hook, text, _span in built:
            say(f"\n--- {name} ---\n{text}")
        return 0

    # ---- upload private -------------------------------------------------
    from youtube_upload import CATEGORIES, upload_video

    # The category lives on the ROSTER entry, not on the compliance rules.
    # Getting this wrong cost a 30-minute render: everything succeeded and
    # the crash landed on the last step, after the expensive work.
    category = CATEGORIES[campaign.youtube_category]
    for name, out, hook, text, span in built:
        # YouTube truncates around 100 chars. The campaign name is not part
        # of the title -- that convention is for the FILE, and make_clip
        # has already handled it.
        title = hook[:88].rstrip(" ,.;:") + " #shorts"
        say(f"uploading {name} as PRIVATE")
        try:
            info = upload_video(out, title=title, description=text,
                                privacy="private", category_id=category)
            say(f"  up: {info.get('url') or info.get('id')}")

            # Record ONLY after the upload lands. A clip recorded before a
            # failed upload would be locked out of ever being made again.
            ledger.record(campaign=slug, source_id=plan.source, name=name,
                          start=span.start + plan.window_start,
                          length=span.length,
                          published_at=datetime.now().isoformat(timespec="seconds"),
                          video_id=str(info.get("id", "")))
        except Exception as exc:                       # noqa: BLE001
            say(f"  UPLOAD FAILED -- {exc}")

    if args.delete_window and window_file.exists():
        window_file.unlink()
        say("deleted the window, as asked")
    elif window_file.exists():
        # KEPT ON PURPOSE. the operator, 2026-08-20: keep a window while it is
        # still producing clips; it goes when the campaign ends or when
        # nothing has cut from it for 14 days. src/cleanup.py enforces it.
        #
        # Deleting on use cost a day: this very window still held the
        # moment that became vid2, and Drive's quota was spent, so it
        # could not have been fetched again.
        #
        # Touch it so "unused for 14 days" measures use, not age.
        window_file.touch()
        say(f"keeping the window {window_file.name} -- more moments may "
            "still come out of it. It goes when the campaign ends or "
            "after 14 days unused.")

    say("=== done ===")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:                                   # noqa: BLE001
        say("CRASHED:\n" + traceback.format_exc())
        raise SystemExit(1)
