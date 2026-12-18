#!/usr/bin/env python3
"""
Captions: timed words become an animated .ass subtitle file.

`.ass` (Advanced SubStation Alpha) is a subtitle format that carries
animation instructions -- colour changes, scale, fades, per-word timing.
ffmpeg renders it through libass. That is why animated captions cost
nothing here: the motion is text instructions interpreted at render time,
not extra video processing.

THE STYLES
----------
    ChunkPop  the default for the whole clip. 1-3 words punch in as a
              block and are replaced as a block.
    Karaoke   the alternative base: the phrase sits on screen and each
              word lights up as it is spoken. Chosen with `base_style`.
    Kill      the same punch as ChunkPop, larger, around the marked
              moment. Size is what separates the moment from the rest.

The switch to `Kill` is automatic because the pipeline already knows when
the good part happens -- it is the timestamp written in the marks file. No
decision is required per clip.

ChunkPop became the default on 2026-08-15, measured off @mussy.02's clip
(docs/caption-reference.md): his entire edit is chunk replacement with the
WHOLE chunk coloured, roughly one caption in three. There is no karaoke
word-fill anywhere in it. Karaoke is kept because it was approved and
looks good, not because anything still defaults to it.

Both styles share one font. The Shorts skill's rule 12 says do not change
fonts mid-video; different fonts between different videos is fine.

Everything below is pure: words in, subtitle text out. No ffmpeg, no
filesystem. The rules about what appears when are the part that can be
wrong in ways nobody notices until a clip is already published, so they
are kept where they can be tested exhaustively in milliseconds.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from transcribe import Word  # noqa: E402

# ASS colours are &HAABBGGRR -- alpha, then BLUE, GREEN, RED. Not RGB.
WHITE = "&H00FFFFFF"
BLACK = "&H00000000"
YELLOW = "&H0000E5FF"
SHADOW_BLACK = "&H80000000"

DEFAULTS: Dict = {
    "width": 1080,
    "height": 1920,

    "font": "Arial Bold",
    # Sized against the usable width: 1080 less the side margins leaves
    # ~740px, which is roughly 16 Arial Bold characters at this size.
    # Bigger looked better in isolation and overflowed on real speech.
    "font_size": 92,
    "kill_font_size": 104,

    "primary_color": WHITE,
    "highlight_color": YELLOW,
    "outline_color": BLACK,
    "back_color": SHADOW_BLACK,
    "outline_width": 7,
    "shadow": 4,

    # 5 = centred horizontally and vertically. The centre band is the only
    # place clear of YouTube's top menu and bottom button furniture.
    "alignment": 5,
    "margin_l": 120,
    "margin_r": 220,      # wider: the right edge holds like/comment/share
    "margin_v": 0,

    # Which style carries the clip outside the marked moment.
    # "ChunkPop" or "Karaoke" -- see the module docstring.
    "base_style": "ChunkPop",

    # "chunk" colours the whole caption, "word" colours one word inside it.
    # Measured: @mussy.02 colours whole chunks. Word-level is the older
    # behaviour, kept switchable.
    "emphasis_scope": "chunk",
    # Roughly one caption in three carries the highlight colour. Colour on
    # every caption is the same as colour on none of them.
    "emphasis_every_n": 3,

    # The shortest a caption may sit on screen. the operator, 2026-08-20, on the
    # first published clip: "there was a slight sec that subtitle jumped in
    # early seconds." Measured there: the opening caption lasted 0.23s and
    # the next 0.41s, each with a pop animation, which reads as a flicker.
    # Nothing was out of sync -- speech began at 0.10s and whisper's first
    # word at 0.09s. The chunks were simply too short to read.
    #
    # Worst at the start, because whisper crams a clip's opening words: it
    # timed "This" at 0.07s and "a" at 0.04s.
    "min_chunk_sec": 0.5,
    "max_words_per_chunk": 3,
    "max_chars_per_chunk": 20,
    # A pause longer than this ends the caption rather than letting it sit
    # on screen through silence.
    "gap_split_sec": 0.6,

    "kill_window_before_sec": 1.0,
    "kill_window_after_sec": 2.0,

    # How hard ChunkPop punches in, as a percentage of normal size.
    "pop_scale_percent": 118,
    "pop_in_ms": 100,
    "pop_out_ms": 200,
}


BASE_STYLES = ("ChunkPop", "Karaoke")
EMPHASIS_SCOPES = ("chunk", "word")


def _config(overrides: Optional[Dict]) -> Dict:
    merged = dict(DEFAULTS)
    if overrides:
        merged.update({k: v for k, v in overrides.items() if v is not None})

    # A typo in editing.yaml must not quietly fall back to a look nobody
    # chose. Renders are cheap to redo and impossible to un-upload.
    if merged["base_style"] not in BASE_STYLES:
        raise ValueError(
            f"base_style {merged['base_style']!r} is not one of "
            f"{', '.join(BASE_STYLES)} -- check config/editing.yaml"
        )
    if merged["emphasis_scope"] not in EMPHASIS_SCOPES:
        raise ValueError(
            f"emphasis_scope {merged['emphasis_scope']!r} is not one of "
            f"{', '.join(EMPHASIS_SCOPES)} -- check config/editing.yaml"
        )
    return merged


def _timestamp(seconds: float) -> str:
    """ASS wants h:mm:ss.cc, centiseconds, single-digit hour."""
    seconds = max(0.0, seconds)
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    whole = seconds % 60
    return f"{hours}:{minutes:02d}:{whole:05.2f}"


def _escape(text: str) -> str:
    """
    Make speech safe to put in a Dialogue line.

    A literal `{` opens an override block in ASS, so an unescaped brace
    silently swallows the rest of the caption. A newline would end the
    line and break the file.
    """
    return (
        text.replace("{", "").replace("}", "")
            .replace("\\", "")
            .replace("\r\n", "\\N").replace("\n", "\\N").replace("\r", "\\N")
    )


def _chunk(words: List[Word], config: Dict) -> List[List[Word]]:
    """Group words into what appears on screen together."""
    chunks: List[List[Word]] = []
    current: List[Word] = []

    for word in words:
        if current:
            gap = word.start - current[-1].end
            would_be = sum(len(w.text) + 1 for w in current) + len(word.text)
            if (
                gap > config["gap_split_sec"]
                or len(current) >= config["max_words_per_chunk"]
                or would_be > config["max_chars_per_chunk"]
            ):
                chunks.append(current)
                current = []
        current.append(word)

    if current:
        chunks.append(current)

    return _merge_short(chunks, config)


def _merge_short(chunks: List[List[Word]], config: Dict) -> List[List[Word]]:
    """Fold any chunk too brief to read into the one after it.

    Merging forward rather than splitting keeps every word: the words go
    on screen together and simply stay up longer. The last chunk has
    nothing to merge into, so build_ass holds it instead -- dropping the
    closing words to satisfy a timing rule would be a worse trade.
    """
    floor = float(config.get("min_chunk_sec") or 0)
    if floor <= 0 or not chunks:
        return chunks

    out: List[List[Word]] = []
    carry: List[Word] = []
    for chunk in chunks:
        merged = carry + chunk
        if merged[-1].end - merged[0].start < floor:
            carry = merged          # still too brief, keep gathering
            continue
        out.append(merged)
        carry = []

    if carry:
        # Nothing left to merge into. Keep the words; build_ass extends
        # the final caption so it is readable.
        out.append(carry) if not out else out[-1].extend(carry)
    return out


def _key_word_index(chunk: List[Word]) -> int:
    """
    Which word gets the colour.

    The longest word carries the most meaning in almost every short
    phrase ("dies" over "she", "headshot" over "the"). Falling back to the
    last word keeps it deterministic when everything is short.
    """
    best_index = len(chunk) - 1
    best_length = 0
    for index, word in enumerate(chunk):
        length = len(word.text)
        if length >= 4 and length > best_length:
            best_index, best_length = index, length
    return best_index


def _karaoke_text(chunk: List[Word]) -> str:
    """Whole phrase visible, each word lighting up on cue."""
    parts = []
    for index, word in enumerate(chunk):
        # \k is in centiseconds and applies to the word that follows it.
        duration_cs = max(1, int(round((word.end - word.start) * 100)))
        gap_cs = 0
        if index > 0:
            gap_cs = max(0, int(round((word.start - chunk[index - 1].end) * 100)))
        if gap_cs:
            parts.append(f"{{\\k{gap_cs}}}")
        parts.append(f"{{\\k{duration_cs}}}{_escape(word.text)}")
    return " ".join(parts).replace("} {", "}{").replace("  ", " ")


def _emphasised_indexes(chunks: List[List[Word]], every_n: int) -> set:
    """
    Which chunks carry the highlight colour.

    One in every `every_n`, and within each group the chunk holding the
    longest word -- so the colour lands on "headshot" rather than on
    whichever caption the counter happened to stop at. Deterministic: the
    same speech always emphasises the same lines, which matters because a
    re-render has to look identical.
    """
    chosen = set()
    for group_start in range(0, len(chunks), max(1, every_n)):
        group = range(group_start, min(group_start + every_n, len(chunks)))
        best_index, best_length = group_start, -1
        for index in group:
            longest = max(len(w.text) for w in chunks[index])
            if longest > best_length:
                best_index, best_length = index, longest
        chosen.add(best_index)
    return chosen


def _chunk_pop_text(chunk: List[Word], config: Dict, *, emphasise: bool) -> str:
    """Words punch in together, as a block."""
    scale = config["pop_scale_percent"]
    pop_in = config["pop_in_ms"]
    pop_out = pop_in + config["pop_out_ms"]
    highlight = config["highlight_color"]
    primary = config["primary_color"]

    animation = (
        f"{{\\fad(60,0)}}"
        f"{{\\t(0,{pop_in},\\fscx{scale}\\fscy{scale})}}"
        f"{{\\t({pop_in},{pop_out},\\fscx100\\fscy100)}}"
    )

    words = [_escape(word.text) for word in chunk]

    if not emphasise:
        return animation + " ".join(words)

    if config["emphasis_scope"] == "chunk":
        # The whole caption changes colour. No reset tag: the chunk is
        # replaced wholesale on the next Dialogue line anyway.
        return animation + f"{{\\c{highlight}}}" + " ".join(words)

    key = _key_word_index(chunk)
    words[key] = f"{{\\c{highlight}}}{words[key]}{{\\c{primary}}}"
    return animation + " ".join(words)


def _styles(config: Dict) -> str:
    fields = (
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding"
    )

    def style(name: str, size: int, primary: str, secondary: str) -> str:
        return (
            f"Style: {name},{config['font']},{size},"
            f"{primary},{secondary},"
            f"{config['outline_color']},{config['back_color']},"
            f"1,0,0,0,100,100,0,0,1,"
            f"{config['outline_width']},{config['shadow']},"
            f"{config['alignment']},{config['margin_l']},{config['margin_r']},"
            f"{config['margin_v']},1"
        )

    # Karaoke: \k fills from SecondaryColour to PrimaryColour, so the
    # PRIMARY colour is what a word turns once it has been spoken. The
    # highlight has to follow the voice, not run ahead of it.
    #
    # ChunkPop / Kill: no \k, the chunk appears at once and the colour is
    # set inline, so primary is just the base text colour. Kill is the same
    # treatment one size up -- with both using the same animation, size is
    # the only thing left marking the moment.
    return "\n".join([
        "[V4+ Styles]",
        fields,
        style("Karaoke", config["font_size"],
              primary=config["highlight_color"],
              secondary=config["primary_color"]),
        style("ChunkPop", config["font_size"],
              primary=config["primary_color"],
              secondary=config["highlight_color"]),
        style("Kill", config["kill_font_size"],
              primary=config["primary_color"],
              secondary=config["highlight_color"]),
    ])


def build_ass(
    words: List[Word],
    *,
    kill_moment_sec: Optional[float] = None,
    config: Optional[Dict] = None,
) -> str:
    """
    Turn timed words into an animated subtitle file.

    `kill_moment_sec` is the marked moment, in the same clock as the words.
    Captions overlapping the window around it get the punchy style.
    """
    settings = _config(config)

    header = "\n".join([
        "[Script Info]",
        "; Generated by src/captions.py -- do not hand-edit, it is rebuilt",
        "; every render. Change config/editing.yaml instead.",
        "ScriptType: v4.00+",
        f"PlayResX: {settings['width']}",
        f"PlayResY: {settings['height']}",
        # 0 = wrap onto a second line when a caption is too wide. WrapStyle 2
        # means "never wrap", which does not keep text inside the frame --
        # it just lets it run off both edges, unreadably.
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
    ])

    events = [
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
        "Effect, Text",
    ]

    window_start = window_end = None
    if kill_moment_sec is not None:
        window_start = kill_moment_sec - settings["kill_window_before_sec"]
        window_end = kill_moment_sec + settings["kill_window_after_sec"]

    chunks = _chunk(words, settings)
    emphasised = _emphasised_indexes(chunks, settings["emphasis_every_n"])

    for index, chunk in enumerate(chunks):
        start = chunk[0].start
        end = chunk[-1].end

        in_window = (
            window_start is not None
            and start <= window_end
            and end >= window_start
        )

        if in_window:
            # The marked moment always carries colour, whatever the rate.
            style_name = "Kill"
            text = _chunk_pop_text(chunk, settings, emphasise=True)
        elif settings["base_style"] == "Karaoke":
            style_name = "Karaoke"
            text = _karaoke_text(chunk)
        else:
            style_name = "ChunkPop"
            text = _chunk_pop_text(chunk, settings,
                                   emphasise=index in emphasised)

        events.append(
            f"Dialogue: 0,{_timestamp(start)},{_timestamp(end)},{style_name},"
            f",0,0,0,,{text}"
        )

    return header + _styles(settings) + "\n\n" + "\n".join(events) + "\n"
