#!/usr/bin/env python3
"""
Transcribe: speech in a clip becomes words with start and end times.

    ./venv/bin/python src/transcribe.py <video> [--offset 120]

Wraps whisper.cpp. The interesting output is not the sentence -- it is the
per-word timing, because that is what makes captions land on the word being
spoken instead of sitting in a block.

Accuracy warning, measured on this project: `base.en` transcribed
"I wish I cared" as "I wish I could" on a 15-second clip and got it right
on a 60-second one -- more surrounding audio, better guess. Captions are
therefore never trustworthy enough to publish unreviewed, which is what the
approval step is for.

whisper-cli needs 16 kHz mono WAV. It will not take an mp4.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FFMPEG = Path(shutil.which("ffmpeg") or PROJECT_ROOT / "bin" / "ffmpeg")
WHISPER = "whisper-cli"
DEFAULT_MODEL = PROJECT_ROOT / "models" / "ggml-base.en.bin"


class TranscribeError(Exception):
    """Raised with a message already written in plain language."""


@dataclass
class Word:
    text: str
    start: float        # seconds
    end: float


def parse_whisper_json(data: dict, offset_sec: float = 0.0) -> List[Word]:
    """
    Read whisper.cpp's --output-json into words.

    `offset_sec` shifts every timing, for when the audio transcribed was a
    segment taken from further into a longer recording.
    """
    if "transcription" not in data:
        raise TranscribeError(
            "The transcription output was not in the expected shape -- it "
            "has no 'transcription' section.\n"
            "Fix: check whisper-cli ran with --output-json and did not fail "
            "part-way."
        )

    words: List[Word] = []
    for entry in data["transcription"]:
        text = (entry.get("text") or "").strip()
        if not text:
            continue
        # whisper marks a change of speaker with a bare "-", and emits
        # stray punctuation tokens. On screen these become a floating
        # dash in the middle of a caption.
        if not any(character.isalnum() for character in text):
            continue

        offsets = entry.get("offsets") or {}
        start_ms = offsets.get("from")
        end_ms = offsets.get("to")
        if start_ms is None or end_ms is None or end_ms <= start_ms:
            # A word with no duration cannot be shown.
            continue

        words.append(Word(
            text=text,
            start=round(start_ms / 1000.0 + offset_sec, 3),
            end=round(end_ms / 1000.0 + offset_sec, 3),
        ))

    return words


def _normalise(text: str) -> str:
    """For matching only -- case and punctuation must not block a fix."""
    return re.sub(r"[^\w']+", "", text.lower())


def _spread(texts: Sequence[str], start: float, end: float) -> List[Word]:
    """Lay replacement words evenly across the time the wrong ones filled."""
    span = (end - start) / max(1, len(texts))
    return [
        Word(
            text=text,
            start=round(start + index * span, 3),
            end=round(start + (index + 1) * span, 3),
        )
        for index, text in enumerate(texts)
    ]


def apply_corrections(
    words: Sequence[Word],
    corrections: Iterable[Tuple[str, str]],
) -> List[Word]:
    """
    Replace phrases whisper got wrong, keeping the timing.

    Needed because a campaign can *require* captions that match the words
    being said -- at which point a mishearing is a compliance failure, not
    a cosmetic one. Correcting here rather than in the generated .ass file
    matters because that file is rebuilt from scratch on every render, so a
    hand-edit would silently vanish.
    """
    result = list(words)

    for wrong, right in corrections:
        wanted = [_normalise(part) for part in wrong.split()]
        replacement = right.split()
        if not wanted or not replacement:
            continue

        rebuilt: List[Word] = []
        index = 0
        while index < len(result):
            window = result[index:index + len(wanted)]
            matches = (
                len(window) == len(wanted)
                and [_normalise(word.text) for word in window] == wanted
            )
            if matches:
                rebuilt.extend(
                    _spread(replacement, window[0].start, window[-1].end)
                )
                index += len(wanted)
            else:
                rebuilt.append(result[index])
                index += 1
        result = rebuilt

    return result


def extract_audio(video: Path, wav_path: Path, ffmpeg: Path = FFMPEG) -> Path:
    """16 kHz mono WAV -- the only input whisper-cli accepts."""
    result = subprocess.run(
        [
            str(ffmpeg), "-y", "-loglevel", "error", "-i", str(video),
            "-map", "0:a:0", "-ar", "16000", "-ac", "1",
            "-c:a", "pcm_s16le", str(wav_path),
        ],
        capture_output=True, text=True,
    )
    if result.returncode != 0 or not wav_path.exists():
        raise TranscribeError(
            f"Could not get the audio out of {Path(video).name}.\n"
            f"Most likely the file has no audio track.\n"
            f"(Technical: {result.stderr.strip()[:300]})"
        )
    return wav_path


def transcribe(
    video: Path,
    *,
    offset_sec: float = 0.0,
    model: Path = DEFAULT_MODEL,
    whisper_bin: str = WHISPER,
    ffmpeg: Path = FFMPEG,
) -> List[Word]:
    """Video in, timed words out."""
    model = Path(model)
    if not model.exists():
        raise TranscribeError(
            f"The speech model is missing at {model}\n"
            f"Fix: bash scripts/install_tools.sh"
        )

    with tempfile.TemporaryDirectory(prefix="transcribe-") as workspace:
        wav = Path(workspace) / "audio.wav"
        extract_audio(Path(video), wav, ffmpeg=ffmpeg)

        stem = Path(workspace) / "out"
        result = subprocess.run(
            [
                whisper_bin, "-m", str(model), "-f", str(wav),
                # One word per entry, split on words rather than tokens.
                "-ml", "1", "-sow",
                "-oj", "-of", str(stem), "--no-prints",
            ],
            capture_output=True, text=True,
        )
        json_path = stem.with_suffix(".json")
        if result.returncode != 0 or not json_path.exists():
            raise TranscribeError(
                f"Transcribing {Path(video).name} failed.\n"
                f"(Technical: {result.stderr.strip()[:300]})"
            )

        return parse_whisper_json(
            json.loads(json_path.read_text()), offset_sec=offset_sec
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Transcribe a clip to words.")
    parser.add_argument("video")
    parser.add_argument("--offset", type=float, default=0.0)
    args = parser.parse_args()

    try:
        words = transcribe(Path(args.video), offset_sec=args.offset)
    except TranscribeError as exc:
        print(f"\nSTOPPED\n{'-' * 60}\n{exc}\n", file=sys.stderr)
        return 1

    if not words:
        print("No speech found. A clip with no talking is fine -- it just "
              "gets no captions.")
        return 0

    for word in words:
        print(f"{word.start:8.2f} {word.end:8.2f}  {word.text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
