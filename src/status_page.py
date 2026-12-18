#!/usr/bin/env python3
"""
The status page: Status in, HTML out. Pure, so it is testable without a
browser and cannot be the thing that breaks a build.

TWO RULES, BOTH LOAD-BEARING

1. NOTHING EXTERNAL. No script, stylesheet, font or image is fetched.
   Chrome on this Mac freezes outright on the Content Rewards dashboard,
   and the phone copy is a snapshot that may be opened with no network.
   A test holds this.

2. IT SAYS WHEN IT WAS MADE, at the top. A hosted page cannot read files
   on this Mac, so the phone link is a snapshot republished by hand. A
   snapshot that cannot be told from a live view is worse than no page.
"""

from __future__ import annotations

from html import escape
from typing import List

from status import STAGES, Status

# Deliberately small. Colour carries one job -- making `dead` impossible
# to scroll past -- and nothing else competes with it.
CSS = """
:root { color-scheme: light dark; }
* { box-sizing: border-box; }
body { margin: 0; padding: 1.2rem; line-height: 1.5;
       font: 16px/1.5 -apple-system, BlinkMacSystemFont, "Helvetica Neue",
             Arial, sans-serif;
       background: #f6f6f4; color: #1a1a1a; }
h1 { font-size: 1.1rem; margin: 0 0 .2rem; letter-spacing: .02em;
     text-transform: uppercase; opacity: .55; }
h2 { font-size: .8rem; margin: 1.6rem 0 .5rem; letter-spacing: .08em;
     text-transform: uppercase; opacity: .55; }
.card { background: #fff; border: 1px solid #e2e2dd; border-radius: 10px;
        padding: 1rem 1.1rem; margin-bottom: .7rem; }
.asof { font-size: .78rem; opacity: .55; margin-top: .6rem; }
.state { font-size: 1.15rem; font-weight: 600; margin: 0 0 .3rem;
         padding-left: .7rem; border-left: 4px solid #999; }
.state.running  { border-color: #1a7f37; }
.state.finished { border-color: #1a7f37; }
.state.dead     { border-color: #c1121f; color: #c1121f; }
.state.failed   { border-color: #c1121f; color: #c1121f; }
.state.unknown, .state.none { border-color: #b58900; }
.detail { font-size: .85rem; opacity: .7; word-break: break-word;
          white-space: pre-wrap; margin: 0; }
.chain { list-style: none; display: flex; flex-wrap: wrap; gap: .35rem;
         padding: 0; margin: .8rem 0 0; }
.stage { font-size: .75rem; padding: .18rem .55rem; border-radius: 99px;
         border: 1px solid #d8d8d2; }
.stage.done { opacity: .5; }
.stage.now  { font-weight: 700; border-color: #1a1a1a; }
.stage.todo { opacity: .32; }
table { width: 100%; border-collapse: collapse; font-size: .88rem; }
th { text-align: left; font-weight: 600; opacity: .5; font-size: .72rem;
     text-transform: uppercase; letter-spacing: .05em;
     padding: 0 .5rem .35rem 0; }
td { padding: .38rem .5rem .38rem 0; border-top: 1px solid #eee;
     vertical-align: top; overflow-wrap: anywhere; }
.tag { font-size: .7rem; padding: .1rem .4rem; border-radius: 4px;
       background: #ffeaa7; white-space: nowrap; }
.note { color: #8a5a00; font-size: .88rem; margin: 0; }
.quiet { opacity: .55; }
@media (prefers-color-scheme: dark) {
  body { background: #16161a; color: #e8e8e6; }
  .card { background: #1f1f24; border-color: #33333a; }
  .stage { border-color: #3d3d45; }
  .stage.now { border-color: #e8e8e6; }
  td { border-color: #2a2a30; }
  .state.dead, .state.failed { color: #ff6b6b; }
  .tag { background: #4a3d00; }
}
"""


def _e(value) -> str:
    return escape(str(value), quote=True)


def _now_block(status: Status) -> str:
    live = status.liveness
    parts = [
        '<section class="card">',
        f'<div class="state {_e(live.state)}">{_e(live.headline)}</div>',
    ]
    if live.detail:
        parts.append(f'<p class="detail">{_e(live.detail)}</p>')

    if status.run is not None:
        reached = status.run.stage_names
        current = status.run.current
        chips: List[str] = []
        for stage in STAGES:
            if stage == current:
                css = "now"
            elif stage in reached:
                css = "done"
            else:
                css = "todo"
            chips.append(f'<li class="stage {css}">{_e(stage)}</li>')
        parts.append(f'<ul class="chain">{"".join(chips)}</ul>')
        if status.run.campaign:
            parts.append(f'<p class="asof">campaign: '
                         f'{_e(status.run.campaign)}</p>')

    parts.append(
        f'<p class="asof">Generated '
        f'{_e(status.generated_at.strftime("%Y-%m-%d %H:%M"))} — this is a '
        f'snapshot, not a live view. It only changes when it is '
        f'regenerated.</p>')
    parts.append("</section>")
    return "".join(parts)


def _clips_block(status: Status) -> str:
    if status.clips.note:
        return (f'<section class="card"><p class="note">'
                f'{_e(status.clips.note)}</p></section>')
    if not status.clips.rows:
        return ('<section class="card"><p class="quiet">No clips yet.</p>'
                '</section>')

    rows: List[str] = []
    for clip in status.clips.rows:
        link = (f'<a href="{_e(clip.url)}">{_e(clip.video_id)}</a>'
                if clip.url else '<span class="quiet">no video id</span>')
        tag = ('<span class="tag">awaiting you</span>'
               if clip.awaiting else "")
        rows.append(
            "<tr>"
            f"<td>{_e(clip.campaign)} {_e(clip.name)}</td>"
            f"<td>{clip.length:.1f}s</td>"
            f"<td>{link}</td>"
            f'<td class="quiet">{_e(clip.published_at[:16])}</td>'
            f"<td>{tag}</td>"
            "</tr>")
    return (
        '<section class="card"><table>'
        "<tr><th>clip</th><th>length</th><th>video</th><th>uploaded</th>"
        "<th></th></tr>"
        + "".join(rows) +
        "</table></section>")


def _campaigns_block(status: Status) -> str:
    if status.campaigns.note:
        return (f'<section class="card"><p class="note">'
                f'{_e(status.campaigns.note)}</p></section>')
    if not status.campaigns.rows:
        return ('<section class="card"><p class="quiet">'
                'No campaigns in the roster.</p></section>')

    cards: List[str] = []
    for campaign in status.campaigns.rows:
        lines = [
            '<section class="card">',
            f'<div class="state {"running" if campaign.status == "joined" else "unknown"}">'
            f'{_e(campaign.slug)} — {_e(campaign.status)}</div>',
            f'<p class="detail">{campaign.used} of {campaign.cap} clips '
            f'used'
            + (f', joined {_e(campaign.joined_date)}'
               if campaign.joined_date else "")
            + (f', uploads as {_e(campaign.category)}'
               if campaign.category else "")
            + "</p>",
            f'<p class="detail">{_e(campaign.budget)}</p>',
        ]
        for window in campaign.windows:
            lines.append(
                f'<p class="detail">window {_e(window.name)} — '
                f'{window.size_mb:.0f} MB, unused {window.days_unused:.1f} '
                f'days, {window.days_left:.1f} days before cleanup takes '
                f'it</p>')
        if not campaign.windows:
            lines.append('<p class="detail quiet">no window on disk</p>')
        lines.append("</section>")
        cards.append("".join(lines))

    return "".join(cards)


def _quota_block(status: Status) -> str:
    """Rendered on its own, never inside the campaigns block.

    It used to be appended at the end of _campaigns_block, which returns
    early for an unreadable roster and for an empty one -- so the quota
    silently left the page in exactly the two cases where something was
    already wrong. A missing quota line does not look broken, it looks
    like there was nothing to say, and "blocked" disappearing quietly is
    how a build gets started into a wall. The roster and the quota are
    read from different files and fail independently.
    """
    return (f'<section class="card"><p class="detail">Drive quota: '
            f'<strong>{_e(status.quota_state)}</strong> — '
            f'{_e(status.quota_detail)}</p></section>')


def render_page(status: Status) -> str:
    """The whole page, self-contained, in one string."""
    return (
        "<!doctype html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>Pipeline status</title>"
        f"<style>{CSS}</style></head><body>"
        "<h1>Now</h1>" + _now_block(status) +
        "<h2>Clips</h2>" + _clips_block(status) +
        "<h2>Campaigns</h2>" + _campaigns_block(status) +
        _quota_block(status) +
        "</body></html>\n"
    )


def summary_line(status: Status) -> str:
    """One line for the terminal, saying the same thing as the page."""
    if status.clips.note:
        clips = "clips unknown"
    else:
        count = len(status.clips.rows)
        clips = f"{count} clip{'s' if count != 1 else ''}"
    return (f"{status.liveness.headline} | {clips} | "
            f"quota {status.quota_state} | "
            f"as of {status.generated_at.strftime('%H:%M')}")
