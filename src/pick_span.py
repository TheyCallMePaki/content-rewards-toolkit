#!/usr/bin/env python3
"""
Find the sentence boundaries around a moment somebody already chose.

READ THIS BEFORE ASSUMING WHAT IT DOES

It is not kill-moment detection. It does not score footage, rank moments,
or decide what is interesting -- that is permanently out of scope and stays
that way. The moment comes in as `around`, chosen by a human.

All this does is stop the cut landing mid-word. HANDOFF has always
described the manual version -- "cut on sentence boundaries and end on the
payoff" -- and an unattended run needs that written down rather than
improvised.

Why it matters beyond tidiness: Nate Herk's brief bans "changing Nate's
words or meaning through editing", and cutting a sentence in half is
exactly that. A clip that opens halfway through a word is also an instant
scroll, which is the whole ballgame in the first two seconds.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence

from transcribe import Word

TERMINALS = (".", "!", "?")


@dataclass(frozen=True)
class Span:
    """A cut, in the clock of the file the words came from."""

    start: float
    length: float
    kill: float          # the moment, measured FROM THE START OF THE CLIP

    @property
    def end(self) -> float:
        return self.start + self.length


def _sentence_starts(words: Sequence[Word]) -> List[int]:
    """Indices of words that begin a sentence."""
    starts = [0]
    for i in range(1, len(words)):
        if words[i - 1].text.rstrip().endswith(TERMINALS):
            starts.append(i)
    return starts


def _sentence_ends(words: Sequence[Word]) -> List[int]:
    """Indices of words that end a sentence (last word always counts)."""
    ends = [i for i, w in enumerate(words)
            if w.text.rstrip().endswith(TERMINALS)]
    if not ends or ends[-1] != len(words) - 1:
        ends.append(len(words) - 1)
    return ends


def pick_span(words: Sequence[Word], *, around: float, target_sec: float,
              min_sec: float = 10.0, max_sec: float = 59.0,
              avoid: Optional[Sequence[Span]] = None) -> Span:
    """Return the span of whole sentences that best covers `around`.

    `avoid` holds spans already used, so a batch never cuts the same
    footage twice -- the campaign bans reposting the same edit, and
    YouTube treats duplicates as reused content.
    """
    if not words:
        raise ValueError(
            "There are no words to cut on.\n"
            "Either the transcript is empty or the window held no speech."
        )
    if min_sec > max_sec:
        raise ValueError(
            f"min_sec ({min_sec:.0f}s) is longer than max_sec "
            f"({max_sec:.0f}s), so no clip can satisfy both.\n"
            "This is a config mistake, not a footage problem -- check the "
            "campaign's `length:` overrides."
        )

    floor = min(w.start for w in words)
    for used in (avoid or []):
        floor = max(floor, used.end)

    starts = [i for i in _sentence_starts(words) if words[i].start >= floor - 1e-6]
    if not starts:
        raise ValueError(
            "Every sentence in this transcript is already used by another "
            "clip in this batch."
        )

    ends = _sentence_ends(words)
    best = None

    for si in starts:
        begin = words[si].start
        if begin > around + 1e-6:
            # A span starting after the moment cannot contain it.
            continue
        for ei in ends:
            if ei < si:
                continue
            finish = words[ei].end
            length = finish - begin
            if length < min_sec - 1e-6 or length > max_sec + 1e-6:
                continue
            if finish < around - 1e-6:
                continue
            # Prefer the length closest to target, then the start closest
            # to the moment -- a clip should open near what it is about.
            score = (abs(length - target_sec), around - begin)
            if best is None or score < best[0]:
                best = (score, Span(begin, length, around - begin))

    if best is None:
        total = max(w.end for w in words) - floor
        raise ValueError(
            f"No run of whole sentences around {around:.1f}s makes a clip "
            f"between {min_sec:.0f}s and {max_sec:.0f}s.\n"
            f"There is only {total:.1f}s of usable transcript left.\n"
            "Fix: fetch a longer window, or move the moment."
        )

    return best[1]
