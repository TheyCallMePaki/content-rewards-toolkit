#!/usr/bin/env python3
"""
Turn a marked moment in a wide recording into a vertical Short.

This is scripts/wato_clip_draft.py grown up. The draft produced the first
three real clips, but it had the What Are the Odds crop boxes written into
its source, so a second campaign meant editing code. Here the camera is
described in config/campaigns/<slug>.yaml and the code stays still.

The chain, unchanged from the draft because it works:

    cut -> transcribe (cached) -> captions -> shot list -> render

Measured at 35 seconds end to end for a 13.5s clip on this Mac.

WHY THE FILE IS SPLIT THE WAY IT IS

Everything above `--- ffmpeg from here down ---` is pure: config in, plain
data out, no subprocess and no filesystem. That is the part that can be
wrong in ways nobody notices until a clip is already public, so that is
the part with tests. The ffmpeg calls below it are thin on purpose.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"


class RenderError(Exception):
    """Raised with a message already written in plain language."""


# ---------------------------------------------------------------- layout


CROP = re.compile(r"^crop=(\d+):(\d+):(\d+):(\d+)$")


@dataclass
class Speaker:
    """One person, and the ways the camera can be cropped onto them.

    face_box is only used to work out who is talking. It is optional
    because gameplay footage has nobody to detect.
    """
    name: str
    framings: Dict[str, str]
    face_box: Optional[str] = None


@dataclass
class Layout:
    """A description of the source camera. Fixed framing is assumed --
    these crops are only reliable because the camera does not move."""
    source_width: int
    source_height: int
    speakers: Dict[str, Speaker]
    stack: List[str] = field(default_factory=list)

    @property
    def has_stack(self) -> bool:
        """Whether there is a 'both people' shot to cut away to."""
        return len(self.stack) == 2

    @property
    def can_detect_speakers(self) -> bool:
        """Face-motion detection needs at least two faces to compare."""
        return sum(1 for s in self.speakers.values() if s.face_box) >= 2


def _check_crop(expression: str, where: str, width: int, height: int) -> None:
    """A crop that leaves the frame does not fail -- ffmpeg clamps it and
    renders something plausible and wrong. So it is checked here instead."""
    match = CROP.match(str(expression).strip())
    if not match:
        raise RenderError(
            f"{where} is not a crop expression: '{expression}'\n"
            "It must look exactly like  crop=WIDTH:HEIGHT:X:Y\n"
            "  e.g. crop=608:1080:0:0"
        )
    crop_w, crop_h, x, y = (int(g) for g in match.groups())
    if x + crop_w > width:
        raise RenderError(
            f"{where} runs off the right edge: x={x} plus width={crop_w} "
            f"is {x + crop_w}, but the source is only {width} wide.\n"
            f"Fix: lower x to at most {width - crop_w}, or narrow the crop."
        )
    if y + crop_h > height:
        raise RenderError(
            f"{where} runs off the bottom edge: y={y} plus height={crop_h} "
            f"is {y + crop_h}, but the source is only {height} tall.\n"
            f"Fix: lower y to at most {height - crop_h}, or shorten the crop."
        )


def load_layout(raw: dict) -> Layout:
    """Validate the `layout:` block of a campaign config.

    Everything is checked up front because the alternative is finding out
    after a render and an upload, and an upload-only token cannot take a
    video back down.
    """
    if not isinstance(raw, dict):
        raise RenderError(
            "The campaign config has no `layout:` block.\n"
            "Copy the one from config/campaigns/_template.yaml and set the "
            "crop boxes for this camera."
        )

    for key in ("source_width", "source_height"):
        if key not in raw:
            raise RenderError(
                f"`layout.{key}` is missing.\n"
                "Fix: run  ./bin/ffprobe <the footage>  and copy the source "
                "resolution into the campaign config."
            )
    width, height = int(raw["source_width"]), int(raw["source_height"])

    raw_speakers = raw.get("speakers") or {}
    if not raw_speakers:
        raise RenderError(
            "`layout.speakers` is empty -- there is nothing to point the "
            "camera at.\n"
            "Fix: add at least one speaker with a `framings:` map. Gameplay "
            "footage usually has exactly one, named whatever you like."
        )

    speakers = {}
    for name, spec in raw_speakers.items():
        framings = (spec or {}).get("framings") or {}
        if not framings:
            raise RenderError(
                f"Speaker '{name}' has no framings.\n"
                "Fix: give it at least one, e.g.\n"
                f"  {name}:\n    framings:\n      tight: crop=470:835:70:63"
            )
        for label, expression in framings.items():
            _check_crop(expression, f"layout.speakers.{name}.framings.{label} "
                                    f"('{name}' / '{label}')", width, height)
        speakers[name] = Speaker(
            name=name,
            framings=dict(framings),
            face_box=(spec or {}).get("face_box"),
        )

    stack = list(raw.get("stack") or [])
    if stack:
        if len(stack) != 2:
            raise RenderError(
                f"`layout.stack` has {len(stack)} panel(s). It needs exactly "
                "two -- a top and a bottom -- because it is stacked into one "
                "vertical frame.\n"
                "Fix: give two crops, or remove the block entirely."
            )
        for index, expression in enumerate(stack):
            side = "top" if index == 0 else "bottom"
            _check_crop(expression, f"layout.stack[{index}] ({side} panel)",
                        width, height)

    return Layout(source_width=width, source_height=height,
                  speakers=speakers, stack=stack)


# ---------------------------------------------------------------- config


@dataclass
class ClipConfig:
    """The editing standard with this campaign's overrides folded in."""
    campaign_name: str
    layout: Layout
    width: int
    height: int
    fps: int
    min_shot: float
    max_shot: float
    hard_min_sec: float
    hard_max_sec: float
    video_codec: str
    # Only meaningful for libx264. Measured 2026-08-16: veryfast and
    # medium differ by 0.012% SSIM on the real graph, for twice the time.
    x264_preset: str
    audio_bitrate: str
    target_lufs: float
    # Handed straight to captions.build_ass. Kept as a plain dict rather
    # than unpacked into fields because captions.py owns the defaults and
    # the key set, and duplicating it here would let the two drift.
    captions: Dict = field(default_factory=dict)


def _deep_merge(base: dict, override: dict) -> dict:
    """Fold override into base, one key at a time.

    A shallow merge would replace whole blocks, so a campaign setting only
    `length.hard_max_sec` would silently delete `length.hard_min_sec`.

    `null` means "not overridden", not "set to nothing". _template.yaml
    ships every override key as null, so reading those literally would
    blank the editing standard on every campaign that uses the template
    unedited.
    """
    out = dict(base)
    for key, value in (override or {}).items():
        if value is None:
            continue
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _read_yaml(path: Path) -> dict:
    try:
        return yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as exc:
        raise RenderError(
            f"{path.name} is not valid YAML.\n"
            "Usually this is an indentation slip or a missing quote.\n"
            f"Near: {getattr(exc, 'problem_mark', 'unknown position')}"
        ) from exc


def load_config(slug: str, config_dir=None,
                style: Optional[str] = None) -> ClipConfig:
    """Load config/editing.yaml with config/campaigns/<slug>.yaml on top.

    `style` names a preset from editing.yaml's `styles:` block and layers
    it last, so it beats both the standard and the campaign override. No
    style means no preset and the standard renders unchanged -- which is
    what every campaign except the one running the pacing test does.
    """
    config_dir = Path(config_dir or CONFIG_DIR)
    campaign_path = config_dir / "campaigns" / f"{slug}.yaml"
    if not campaign_path.exists():
        raise RenderError(
            f"No config for campaign '{slug}'.\n"
            f"Expected: {campaign_path}\n"
            "Fix: paste the campaign rules into the drop folder and run\n"
            "  ./venv/bin/python src/campaign_intake.py"
        )

    editing = _read_yaml(config_dir / "editing.yaml")
    campaign = _read_yaml(campaign_path)
    merged = _deep_merge(editing, campaign.get("editing_overrides") or {})

    # The style goes on LAST, over the campaign override. A campaign
    # setting a pacing value would otherwise beat the preset and both
    # clips would render the same, which fails silently -- the comparison
    # would look like it ran and mean nothing.
    styles = editing.get("styles") or {}
    if style:
        if style not in styles:
            known = ", ".join(sorted(styles)) or "(none defined)"
            raise RenderError(
                f"Unknown edit style {style!r}.\n"
                f"editing.yaml defines: {known}.\n"
                "Fix: use one of those, or add the preset to the `styles:` "
                "block in config/editing.yaml."
            )
        merged = _deep_merge(merged, styles[style])
    # `styles` is a catalogue of presets, not settings in its own right.
    merged.pop("styles", None)

    name = ((campaign.get("campaign") or {}).get("name") or "").strip()
    if not name:
        raise RenderError(
            f"`campaign.name` is blank in {campaign_path.name}.\n"
            "It goes straight into the output filenames, so it has to be "
            "the campaign's exact name.\n"
            'Fix: set it, e.g.  name: "What Are the Odds"'
        )
    if name == slug:
        raise RenderError(
            f"`campaign.name` in {campaign_path.name} is still the slug "
            f"('{slug}').\n"
            "campaign_intake.py writes the slug as a placeholder. Output "
            "files are named  [CampaignName] clipping vid1  and the "
            "campaign checks that name on submission.\n"
            "Fix: replace it with the campaign's exact name."
        )

    if "layout" not in campaign:
        raise RenderError(
            f"{campaign_path.name} has no `layout:` block, so there is no "
            "way to know how to crop this footage.\n"
            "Fix: copy the `layout:` block from "
            "config/campaigns/_template.yaml and set the crop boxes for "
            "this camera. docs/layout-boxes.md explains how to find them."
        )

    output = merged.get("output") or {}
    pacing = merged.get("pacing") or {}
    length = merged.get("length") or {}
    audio = merged.get("audio") or {}

    return ClipConfig(
        campaign_name=name,
        layout=load_layout(campaign["layout"]),
        width=int(output.get("width", 1080)),
        height=int(output.get("height", 1920)),
        fps=int(output.get("fps", 30)),
        min_shot=float(pacing.get("cut_every_min_sec", 2.0)),
        max_shot=float(pacing.get("cut_every_max_sec", 4.0)),
        hard_min_sec=float(length.get("hard_min_sec", 8)),
        hard_max_sec=float(length.get("hard_max_sec", 59)),
        video_codec=output.get("video_codec", "libx264"),
        x264_preset=str(output.get("x264_preset", "veryfast")),
        audio_bitrate=output.get("audio_bitrate", "192k"),
        target_lufs=float(audio.get("target_lufs", -14)),
        captions=dict(merged.get("captions") or {}),
    )


# ------------------------------------------------------- speaker detect


def motion_to_timeline(motion: Dict[str, List[float]], *, fps: int,
                       window: int, margin: float):
    """Decide who has the floor in each window.

    motion maps a speaker name to per-frame change in their face box.
    Returns [(seconds, speaker), ...], which is what plan_shots takes.

    The current speaker keeps the floor until another beats them by
    `margin`. Without that, two people listening to each other -- both
    faces moving about equally -- produces a cut on every window, which
    is a strobe rather than an edit.
    """
    names = list(motion)
    if not names:
        return []
    shortest = min(len(series) for series in motion.values())

    out = []
    holder = None
    for start in range(0, shortest - window + 1, window):
        averages = {
            name: sum(motion[name][start:start + window]) / window
            for name in names
        }
        leader = max(averages, key=lambda n: averages[n])
        if holder is None or holder not in averages:
            holder = leader
        elif leader != holder and averages[leader] > averages[holder] * margin:
            holder = leader
        out.append((start / fps, holder))
    return out


# ------------------------------------------------------------ shot plan


# Zoom moves. Every shot gets one -- a still crop reads as a screenshot
# with audio over it, and editing.yaml allows no static shots.
PUSH_SLOW = "min(zoom+0.00045,1.07)"
PUSH_FAST = "min(zoom+0.0011,1.12)"
PULL_OUT = "if(eq(on,0),1.09,max(zoom-0.0005,1.0))"
PUNCH = "min(zoom+0.0042,1.18)"


@dataclass
class Shot:
    """One cut. speaker/framing are None when it is the two-panel stack."""
    start: float
    end: float
    speaker: Optional[str]
    framing: Optional[str]
    zoom: str

    @property
    def is_stack(self) -> bool:
        return self.speaker is None

    @property
    def duration(self) -> float:
        return self.end - self.start


def _by_tightness(speaker: Speaker) -> List[str]:
    """Framing names, tightest first. Derived from the crop area rather
    than asked for in config -- a campaign can name its framings anything
    and the planner still knows which one is the close-up."""
    def area(label: str) -> int:
        match = CROP.match(speaker.framings[label])
        return int(match.group(1)) * int(match.group(2))
    return sorted(speaker.framings, key=area)


def _runs(timeline, length: float, fallback: str):
    """Collapse per-window speaker samples into runs of one speaker."""
    if not timeline:
        return [(0.0, length, fallback)]
    out, start, who = [], timeline[0][0], timeline[0][1]
    for time, speaker in timeline[1:]:
        if speaker != who:
            out.append((start, time, who))
            start, who = time, speaker
    out.append((start, length, who))
    return out


def plan_shots(timeline, *, length: float, kill_at: float, layout: Layout,
               min_shot: float, max_shot: float) -> List[Shot]:
    """Turn a speaker timeline into a shot list.

    timeline is [(seconds, speaker_name), ...] as speaker_timeline()
    produces it. It may be empty -- detection can find nothing on a still
    frame -- and that must still yield a watchable clip rather than an
    empty render.
    """
    names = list(layout.speakers)
    runs = _runs(timeline, length, names[0])

    # Absorb flickers. Two people talking over each other swap speaker
    # several times a second, and cutting on each swap is a strobe.
    merged: List[Tuple[float, float, str]] = []
    for begin, end, speaker in runs:
        if merged and end - begin < min_shot:
            merged[-1] = (merged[-1][0], end, merged[-1][2])
        else:
            merged.append((begin, end, speaker))

    # A too-short FIRST run has no earlier shot to be absorbed into, so the
    # loop above leaves it alone and the clip opens on a flash. Hand it
    # forward to the shot that follows instead.
    while len(merged) > 1 and merged[0][1] - merged[0][0] < min_shot:
        merged[1] = (merged[0][0], merged[1][1], merged[1][2])
        merged.pop(0)

    shots: List[Shot] = []
    index = 0
    for begin, end, speaker in merged:
        if speaker not in layout.speakers:
            speaker = names[0]
        framings = _by_tightness(layout.speakers[speaker])
        tightest, widest = framings[0], framings[-1]

        # Split anything over the maximum into equal pieces, so the frame
        # never sits still long enough to go flat. Pieces land between
        # max_shot/2 and max_shot, which is why min_shot is half of max.
        pieces = max(1, int((end - begin) // max_shot) + 1)
        step = (end - begin) / pieces

        for piece in range(pieces):
            piece_start = begin + piece * step
            piece_end = piece_start + step
            holds_punchline = piece_start <= kill_at < piece_end

            if holds_punchline:
                # Never cut away from the face on the punchline -- a wide
                # shot here throws the joke away.
                shot = Shot(piece_start, piece_end, speaker, tightest, PUNCH)
            elif index % 3 == 2 and layout.has_stack:
                # Every third shot shows both chairs. Without this, a long
                # single-speaker stretch is one face for twenty seconds.
                shot = Shot(piece_start, piece_end, None, None, PUSH_SLOW)
            elif index % 3 == 2:
                # Nothing to cut away to, so widen instead.
                shot = Shot(piece_start, piece_end, speaker, widest, PUSH_SLOW)
            elif index % 2:
                shot = Shot(piece_start, piece_end, speaker, widest, PULL_OUT)
            else:
                shot = Shot(piece_start, piece_end, speaker, tightest,
                            PUSH_FAST)

            shot.start = round(shot.start, 2)
            shot.end = round(shot.end, 2)
            shots.append(shot)
            index += 1

    # Float drift over many pieces leaves the last shot a few milliseconds
    # short, which renders as a black tail. editing.yaml allows no padding.
    shots[-1].end = length
    return shots


# ----------------------------------------------------------- filtergraph


# In a filtergraph, [ ] delimit stream labels, : separates arguments and
# , separates filters. This project's own paths contain all of them --
# "/workspace/clips/[What Are the Odds] clipping
# vid1.ass" would be parsed as syntax, not as a filename.
FILTER_SPECIALS = str.maketrans({
    "\\": r"\\", ":": r"\:", "'": r"\'",
    "[": r"\[", "]": r"\]", ",": r"\,", ";": r"\;",
})


def _escape_path(path) -> str:
    return str(path).translate(FILTER_SPECIALS)


def build_fit_frame_graph(*, ass_path, width: int, height: int, fps: int,
                          blur_sigma: int = 28,
                          fontsdir: str = "/System/Library/Fonts/Supplemental",
                          ) -> str:
    """Fit the WHOLE source frame over a blurred fill of itself.

    The measured crop is correct for the shot it was measured on -- Nate
    talking to camera -- and wrong for everything else. On the first
    published clip it sliced a full-frame graphic in half: "AI OUTPUT" was
    cut off, and that graphic was the whole reason the moment was chosen.

    So framing is a PER-MOMENT decision, not a per-campaign one. Talking
    head wants the crop; graphics and screen recordings want this.

    One pass, no zoompan, no shot planning -- there is nothing to cut
    between when the entire frame is already on screen. Measured 5m33s for
    a 28.4s clip, against over an hour for the zoompan version.

    NOTE the caption position: with this framing the video sits letterboxed
    in the middle of the frame, so centred captions land ON it. Pass
    alignment 2 with a margin_v that clears the band -- 520 on a 1920-tall
    frame, which is what the shipped clip used.
    """
    return (
        f"[0:v]split=2[bg][fg];"
        f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},gblur=sigma={blur_sigma}[bgb];"
        f"[fg]scale={width}:-2[fgs];"
        f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,fps={fps},"
        f"subtitles={_escape_path(ass_path)}"
        f":fontsdir={_escape_path(fontsdir)},setsar=1[v]"
    )


def build_shot_filter(shot: Shot, *, layout: Layout,
                      width: int, height: int, fps: int,
                      ken_burns: bool = False) -> str:
    """The filter chain for ONE shot, as a standalone -vf string.

    Exists because the single-pass graph kept one zoompan alive per shot.
    On a seven-shot clip ffmpeg reached 1.16 GB with ~2.9 GB free and swap
    at 12.4 of 13.3 GB, and was killed -- a non-zero exit with completely
    empty stderr, which reads like nothing went wrong at all.

    Rendering shots one at a time bounds memory to a single shot, however
    many there are and however little RAM is free.
    """
    trim = f"trim=start={shot.start}:end={shot.end},setpts=PTS-STARTPTS"
    # zoompan is OFF by default: measured 2026-08-17, it took over an hour
    # on a four-second shot, while the same clip rendered in 3m29s without
    # it. It is the most expensive filter in the chain and it is decoration.
    zoompan = (f"zoompan=z='{shot.zoom}':x='iw/2-(iw/zoom/2)'"
               f":y='ih/2-(ih/zoom/2)':d=1:s={width}x{height}:fps={fps}"
               if ken_burns else f"scale={width}:{height}")

    if shot.is_stack:
        if not layout.has_stack:
            raise RenderError(
                "The shot list asks for a two-panel stack, but this "
                "campaign's layout has no `stack:` block.\n"
                "Fix: add one with two crops, or re-plan the shots."
            )
        top, bottom = layout.stack
        # split rather than reading [0:v] twice: this chain is a -vf, so
        # there is no named input to read from a second time.
        return (f"{trim},split=2[t][b];"
                f"[t]{top},setsar=1[tt];[b]{bottom},setsar=1[bb];"
                f"[tt][bb]vstack=inputs=2,setsar=1,{zoompan},"
                f"fps={fps},setsar=1")

    crop = layout.speakers[shot.speaker].framings[shot.framing]
    return (f"{trim},{crop},scale={width}:{height}:flags=lanczos,"
            f"{zoompan},fps={fps},setsar=1")


def build_filtergraph(shots: List[Shot], *, layout: Layout, ass_path,
                      width: int, height: int, fps: int,
                      fontsdir: str = "/System/Library/Fonts/Supplemental",
                      ) -> str:
    """Build the -filter_complex string for one clip.

    Pure: no file is read and nothing is rendered, so the graph can be
    checked in a test instead of at 35 seconds a render.
    """
    if not shots:
        raise RenderError("There are no shots to render.")

    parts, labels = [], []
    for index, shot in enumerate(shots):
        trim = f"trim=start={shot.start}:end={shot.end},setpts=PTS-STARTPTS"
        zoompan = (f"zoompan=z='{shot.zoom}':x='iw/2-(iw/zoom/2)'"
                   f":y='ih/2-(ih/zoom/2)':d=1:s={width}x{height}:fps={fps}")

        if shot.is_stack:
            if not layout.has_stack:
                raise RenderError(
                    "The shot list asks for a two-panel stack, but this "
                    "campaign's layout has no `stack:` block.\n"
                    "Fix: add one with two crops, or re-plan the shots."
                )
            top, bottom = layout.stack
            parts.append(
                f"[0:v]{top},setsar=1[t{index}];"
                f"[0:v]{bottom},setsar=1[b{index}];"
                f"[t{index}][b{index}]vstack=inputs=2,setsar=1[st{index}]"
            )
            parts.append(f"[st{index}]{trim},{zoompan},setsar=1[v{index}]")
        else:
            crop = layout.speakers[shot.speaker].framings[shot.framing]
            parts.append(
                f"[0:v]{trim},{crop},"
                f"scale={width}:{height}:flags=lanczos,{zoompan},"
                f"setsar=1[v{index}]"
            )
        labels.append(f"[v{index}]")

    parts.append(f"{''.join(labels)}concat=n={len(shots)}:v=1:a=0[joined]")
    # Force the rate HERE, not with -r on the output. The Nate Herk
    # sources are 59.94 fps, and `-r 30` did not resample them -- all 1698
    # frames of a 28.3s cut survived and were relabelled 30 fps, so the
    # clip came out 56.6s and played at half speed. It has to come after
    # the concat: zoompan already emits at the target rate while a static
    # shot does not, so the joined stream is mixed-rate without this.
    parts.append(f"[joined]fps={fps}[timed]")
    parts.append(f"[timed]subtitles={_escape_path(ass_path)}"
                 f":fontsdir={_escape_path(fontsdir)}[v]")
    return ";".join(parts)


# --------------------------------------------- ffmpeg from here down ---
#
# Everything above is pure and tested. Everything below shells out, and is
# kept deliberately thin: it moves bytes, it does not make decisions.


import json          # noqa: E402
import shutil        # noqa: E402
import subprocess    # noqa: E402
import sys           # noqa: E402
from dataclasses import asdict  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from captions import build_ass                                # noqa: E402
from transcribe import Word, apply_corrections, transcribe    # noqa: E402

FFMPEG = Path(shutil.which("ffmpeg") or PROJECT_ROOT / "bin" / "ffmpeg")
FONTS_DIR = "/System/Library/Fonts/Supplemental"

# Face-motion sampling. 5 fps over a 32x32 grey thumbnail is enough to
# tell talking from sitting still, and costs almost nothing to decode.
MOTION_FPS = 5
MOTION_SIDE = 32
MOTION_WINDOW = 2
MOTION_MARGIN = 1.15


def _run(args, what: str) -> None:
    """Run ffmpeg, and translate a failure instead of dumping the trace."""
    result = subprocess.run([str(a) for a in args],
                            capture_output=True, text=True)
    if result.returncode != 0:
        tail = "\n".join(result.stderr.strip().splitlines()[-4:])
        raise RenderError(
            f"{what} failed.\n"
            f"What ffmpeg said (last few lines):\n{tail}"
        )


def face_motion(clip: Path, box: str, work: Path, name: str) -> List[float]:
    """Frame-to-frame change inside one face box. Talking moves; sitting
    still does not. Used only to work out who is speaking."""
    raw = work / f"face_{name}.raw"
    _run([FFMPEG, "-y", "-loglevel", "error", "-i", clip,
          "-vf", f"crop={box},scale={MOTION_SIDE}:{MOTION_SIDE},"
                 f"format=gray,fps={MOTION_FPS}",
          "-f", "rawvideo", raw],
         f"Measuring face motion for '{name}'")

    data = raw.read_bytes()
    size = MOTION_SIDE * MOTION_SIDE
    frames = [data[i * size:(i + 1) * size] for i in range(len(data) // size)]
    return [
        sum(abs(a - b) for a, b in zip(frames[i], frames[i + 1])) / size
        for i in range(len(frames) - 1)
    ]


def speaker_timeline(clip: Path, layout: Layout, work: Path):
    """Who holds the floor, window by window. Empty when the layout has
    no face boxes to compare -- gameplay footage, a single camera."""
    if not layout.can_detect_speakers:
        return []
    motion = {
        name: face_motion(clip, speaker.face_box, work, name)
        for name, speaker in layout.speakers.items() if speaker.face_box
    }
    return motion_to_timeline(motion, fps=MOTION_FPS, window=MOTION_WINDOW,
                              margin=MOTION_MARGIN)


def cut_source(source: Path, start: float, length: float, out: Path) -> None:
    """Pull the window out of the full recording first.

    Everything downstream re-reads this file several times, and seeking
    inside a 680 MB source each time is the slow part. ultrafast/crf18 is
    a throwaway intermediate -- quality is set by the final encode.
    """
    _run([FFMPEG, "-y", "-loglevel", "error", "-ss", start, "-i", source,
          "-t", length, "-map", "0:v:0", "-map", "0:a:0",
          "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18",
          "-c:a", "aac", "-b:a", "192k", out],
         "Cutting the clip out of the source")


def render_clip(clip: Path, shots: List[Shot], config: ClipConfig,
                ass_path: Path, out: Path, work: Optional[Path] = None,
                framing: str = "crop") -> None:
    """The final encode: framing, captions, loudness, container.

    TWO PASSES, ON PURPOSE. Pass one renders each shot on its own; pass
    two joins them, burns the captions and lays the audio back over.

    The single-pass version held one zoompan alive per shot and ffmpeg
    was killed at 1.16 GB on this machine -- twice, each time as a
    non-zero exit with empty stderr, which looks like no error at all.
    Two passes cost one extra encode and make the memory cost independent
    of how many shots the clip has.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    work = Path(work) if work else out.parent / ".shots"
    work.mkdir(parents=True, exist_ok=True)

    if framing == "fit":
        # One pass. There is nothing to cut between when the whole frame
        # is already on screen, so no shots, no intermediates, no concat.
        graph = build_fit_frame_graph(ass_path=ass_path, width=config.width,
                                      height=config.height, fps=config.fps,
                                      fontsdir=FONTS_DIR)

        def encode_fit(codec: str) -> None:
            preset = ["-preset", config.x264_preset] if "x264" in codec else []
            _run([FFMPEG, "-y", "-loglevel", "error", "-i", clip,
                  "-filter_complex", graph, "-map", "[v]", "-map", "0:a:0",
                  "-af", f"loudnorm=I={config.target_lufs}:TP=-1.5:LRA=11",
                  "-c:v", codec, *preset, "-b:v", "10M",
                  "-pix_fmt", "yuv420p", "-c:a", "aac",
                  "-b:a", config.audio_bitrate, "-movflags", "+faststart", out],
                 f"Rendering the clip with {codec}")

        try:
            encode_fit(config.video_codec)
        except RenderError:
            print(f"  {config.video_codec} unavailable, falling back to "
                  f"libx264 (slower)", file=sys.stderr)
            encode_fit("libx264")
        return

    # crf 16 is visually lossless as an intermediate. It is not the final
    # quality -- pass two re-encodes at the configured bitrate -- so it
    # only has to survive one more generation without showing it.
    pieces: List[Path] = []
    for index, shot in enumerate(shots):
        piece = work / f"{out.stem}_shot{index:02d}.mp4"
        chain = build_shot_filter(shot, layout=config.layout,
                                  width=config.width, height=config.height,
                                  fps=config.fps)
        flag = "-filter_complex" if shot.is_stack else "-vf"
        _run([FFMPEG, "-y", "-loglevel", "error", "-i", clip,
              flag, chain, "-an", "-c:v", "libx264", "-preset",
              config.x264_preset, "-crf", "16", "-pix_fmt", "yuv420p", piece],
             f"Rendering shot {index + 1} of {len(shots)}")
        pieces.append(piece)

    listing = work / f"{out.stem}_shots.txt"
    listing.write_text("".join(
        # Single quotes escaped the way the concat demuxer wants them --
        # this project's own output lives under a path with a space in it.
        f"file '{str(p).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'\n"
        for p in pieces
    ))

    graph = (f"[0:v]subtitles={_escape_path(ass_path)}"
             f":fontsdir={_escape_path(FONTS_DIR)}[v]")

    def encode(codec: str) -> None:
        # -preset is an x264 option; videotoolbox rejects it outright.
        preset = ["-preset", config.x264_preset] if "x264" in codec else []
        # Video from the joined shots, audio straight from the cut -- the
        # shot files are deliberately silent, so the audio never went
        # through the per-shot generation at all.
        _run([FFMPEG, "-y", "-loglevel", "error",
              "-f", "concat", "-safe", "0", "-i", listing,
              "-i", clip,
              "-filter_complex", graph, "-map", "[v]", "-map", "1:a:0",
              "-af", f"loudnorm=I={config.target_lufs}:TP=-1.5:LRA=11",
              "-c:v", codec, *preset, "-b:v", "10M",
              "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
              "-b:a", config.audio_bitrate, "-movflags", "+faststart", out],
             f"Rendering the clip with {codec}")

    try:
        encode(config.video_codec)
    except RenderError:
        # The hardware encoder is ~4x faster but not always available.
        # Falling back is slower, not wrong -- say so rather than stopping.
        print(f"  {config.video_codec} unavailable, falling back to "
              f"libx264 (slower)", file=sys.stderr)
        encode("libx264")


def make_clip(slug: str, source: Path, *, start: float, length: float,
              kill_at: float, name: str, work: Path,
              framing: str = "crop",
              corrections=(), config_dir=None) -> dict:
    """The whole chain for one clip. Returns a record of what it did."""
    config = load_config(slug, config_dir=config_dir)

    if not Path(source).exists():
        raise RenderError(f"Footage not found: {source}")
    if length > config.hard_max_sec:
        raise RenderError(
            f"{length}s is longer than this campaign's limit of "
            f"{config.hard_max_sec}s."
        )
    if length < config.hard_min_sec:
        raise RenderError(
            f"{length}s is shorter than the {config.hard_min_sec}s minimum."
        )
    if not 0 <= kill_at <= length:
        raise RenderError(
            f"The marked moment (--kill {kill_at}) is outside the clip, "
            f"which runs 0 to {length}s.\n"
            "It is measured from the START of the clip, not of the episode."
        )

    work.mkdir(parents=True, exist_ok=True)
    clip = work / f"cut_{name}.mp4"

    print("cutting...")
    cut_source(Path(source), start, length, clip)

    # Whisper is not deterministic. The same 22 seconds came back three
    # different ways on three runs, so caption corrections kept missing as
    # the text moved underneath them -- at a full re-render each time.
    # Transcribe once, correct against something that holds still.
    cache = work / f"words_{name}.json"
    if cache.exists():
        words = [Word(**w) for w in json.loads(cache.read_text())]
        print("transcript: cached")
    else:
        print("transcribing...")
        words = transcribe(clip)
        cache.write_text(json.dumps([asdict(w) for w in words], indent=1))

    words = apply_corrections(words, list(corrections))
    print("  " + " ".join(w.text for w in words))

    print("captions...")
    ass_path = work / f"captions_{name}.ass"
    caption_config = dict(config.captions)
    if framing == "fit":
        # The source is letterboxed into the middle of the frame, so the
        # default centred captions sit ON the video -- on the first
        # published clip they covered the framework boxes. Bottom-aligned,
        # clear of the band. 520 on a 1920-tall frame is what shipped.
        caption_config.update({"alignment": 2, "margin_v": 520})
    ass_path.write_text(build_ass(words, kill_moment_sec=kill_at,
                                  config=caption_config))

    if framing == "fit":
        # Nothing to plan: the whole frame is on screen the whole time.
        shots = []
    else:
        print("planning shots...")
        timeline = speaker_timeline(clip, config.layout, work)
        shots = plan_shots(timeline, length=length, kill_at=kill_at,
                           layout=config.layout, min_shot=config.min_shot,
                           max_shot=config.max_shot)
    for shot in shots:
        where = "BOTH" if shot.is_stack else f"{shot.speaker}/{shot.framing}"
        print(f"  {shot.start:5.2f}-{shot.end:5.2f}  {where}")

    out = (PROJECT_ROOT / "pending_approval" /
           f"[{config.campaign_name}] clipping {name}.mp4")
    print("rendering...")
    render_clip(clip, shots, config, ass_path, out, work=work,
                framing=framing)
    print(f"done -> {out}")

    return {
        "campaign": config.campaign_name,
        "name": name,
        "path": str(out),
        "start": start,
        "length": length,
        "kill_at": kill_at,
        "shots": len(shots),
        "transcript": " ".join(w.text for w in words),
    }


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(
        description="Render one vertical Short from a marked moment.")
    ap.add_argument("--campaign", required=True, help="config slug")
    ap.add_argument("--source", required=True, help="the recording")
    ap.add_argument("--start", type=float, required=True,
                    help="seconds into the recording to start cutting")
    ap.add_argument("--length", type=float, required=True)
    ap.add_argument("--kill", type=float, required=True,
                    help="the moment, in seconds FROM THE START OF THE CLIP")
    ap.add_argument("--name", required=True, help="vid1, vid2, ...")
    ap.add_argument("--fix", action="append", default=[],
                    metavar="WRONG=RIGHT", help="fix a misheard word")
    ap.add_argument("--work", default=None,
                    help="scratch directory (default: work/<name>)")
    args = ap.parse_args()

    work = Path(args.work) if args.work else PROJECT_ROOT / "work" / args.name
    corrections = []
    for fix in args.fix:
        if "=" not in fix:
            print(f"--fix needs WRONG=RIGHT, got '{fix}'", file=sys.stderr)
            return 1
        corrections.append(tuple(fix.split("=", 1)))

    try:
        make_clip(args.campaign, Path(args.source), start=args.start,
                  length=args.length, kill_at=args.kill, name=args.name,
                  work=work, corrections=corrections)
    except RenderError as exc:
        print(f"\nRENDER FAILED\n{'-' * 46}\n{exc}\n", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
