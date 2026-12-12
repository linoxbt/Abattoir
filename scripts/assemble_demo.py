"""Burn the captions into the recorded demo take.

Usage: python3 scripts/assemble_demo.py <out-dir>

Reads take.mp4 and captions.json from <out-dir> (written by scripts/record_demo.sh) and writes
abattoir_demo.mp4 (H.264, 1920x1080, 30 fps, with a silent AAC track so every player and upload form
accepts it) and abattoir_demo.srt (the same captions, for YouTube).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

STYLE = ("Style: Cap,Inter,38,&H00FFFFFF,&H00FFFFFF,&H28000000,&H28000000,0,0,0,0,100,100,0,0,3,18,0,2,"
         "220,220,46,1")


def run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def duration(path: Path) -> float:
    return float(run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)))


def stamp(t: float, srt: bool) -> str:
    t = max(t, 0.0)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    if srt:
        ms = min(int(round((s % 1) * 1000)), 999)
        return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{ms:03d}"
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def main(out: Path) -> None:
    meta = json.loads((out / "captions.json").read_text())
    caps = [(c["start"], c["end"] if c["end"] is not None else meta["duration"], c["text"]) for c in meta["captions"]]

    (out / "abattoir_demo.srt").write_text(
        "\n".join(f"{i}\n{stamp(a, True)} --> {stamp(b, True)}\n{t}\n" for i, (a, b, t) in enumerate(caps, 1)))
    ass = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1920", "PlayResY: 1080", "WrapStyle: 0", "",
           "[V4+ Styles]",
           "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
           "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
           "MarginL, MarginR, MarginV, Encoding",
           STYLE, "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    ass += [f"Dialogue: 0,{stamp(a, False)},{stamp(b, False)},Cap,,0,0,0,,{t}" for a, b, t in caps]
    (out / "captions.ass").write_text("\n".join(ass) + "\n")

    dest = out / "abattoir_demo.mp4"
    run("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(out / "take.mp4"),
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
        "-t", f"{meta['duration']:.2f}", "-vf", f"ass={out / 'captions.ass'}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k", "-shortest", "-movflags", "+faststart", str(dest))
    total = duration(dest)
    print(f"{dest.name}: {total:.1f} s ({int(total // 60)}:{int(total % 60):02d}), {len(caps)} captions, "
          f"take {duration(out / 'take.mp4'):.1f} s")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python3 scripts/assemble_demo.py <out-dir>")
    main(Path(sys.argv[1]))
