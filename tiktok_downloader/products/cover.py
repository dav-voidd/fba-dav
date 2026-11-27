"""✂ Cover: hide parts of a video (a shop name, a logo) with blur, pixelate or a solid box.

You draw the boxes yourself on a frame of the video. Boxes are kept as fractions of the
picture, so the same boxes work on every video of the folder, whatever its size.
The original is moved to an "originals" folder first, then the covered video takes its name,
so numbering, sub IDs and the Facebook order stay the same.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

STYLES = ("Blur", "Pixelate", "Solid box")
ORIGINALS = "originals"
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0   # no black console flashing up


class CoverError(Exception):
    pass


@dataclass
class Box:
    """Fractions of the picture: 0..1 from the top-left corner."""
    x: float
    y: float
    w: float
    h: float


def ffmpeg() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        found = shutil.which("ffmpeg")
        if found:
            return found
    raise CoverError("ffmpeg is missing. Restart the app so it can install imageio-ffmpeg.")


def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run([ffmpeg(), "-hide_banner", *args], capture_output=True, timeout=timeout,
                          creationflags=_NO_WINDOW)


def video_size(video: Path) -> tuple[int, int]:
    result = _run(["-i", str(video)], 30)
    text = result.stderr.decode("utf-8", "replace")
    match = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", text)
    if not match:
        raise CoverError(f"Couldn't read {video.name}.")
    width, height = int(match.group(1)), int(match.group(2))
    rotate = re.search(r"rotate\s*:\s*(-?\d+)|displaymatrix: rotation of (-?[\d.]+)", text)
    if rotate and int(float(rotate.group(1) or rotate.group(2))) % 180:
        width, height = height, width
    return width, height


def frame(video: Path, out: Path, second: float = 1.0) -> Path:
    """Save one picture of the video (to draw the boxes on)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    for at in (second, 0):
        _run(["-y", "-ss", str(at), "-i", str(video), "-frames:v", "1", str(out)], 60)
        if out.exists() and out.stat().st_size:
            return out
    raise CoverError(f"Couldn't take a picture from {video.name}.")


def _even(value: float) -> int:
    return max(2, int(value) // 2 * 2)


def filter_graph(boxes: list[Box], style: str, width: int, height: int) -> tuple[str, str]:
    parts, last = [], "0:v"
    for n, box in enumerate(boxes):
        x, y = _even(box.x * width) if box.x > 0 else 0, _even(box.y * height) if box.y > 0 else 0
        w = min(_even(box.w * width), width - x)
        h = min(_even(box.h * height), height - y)
        if w < 2 or h < 2:
            continue
        if style == "Solid box":
            parts.append(f"[{last}]drawbox=x={x}:y={y}:w={w}:h={h}:color=black@1:t=fill[v{n}]")
        else:
            if style == "Pixelate":
                block = max(4, min(w, h) // 8)
                effect = (f"scale={max(1, w // block)}:{max(1, h // block)},"
                          f"scale={w}:{h}:flags=neighbor")
            else:
                radius = max(4, min(w, h, 160) // 4)
                effect = f"boxblur={radius}:3"
            parts.append(f"[{last}]split[a{n}][b{n}];[b{n}]crop={w}:{h}:{x}:{y},{effect}[c{n}];"
                         f"[a{n}][c{n}]overlay={x}:{y}[v{n}]")
        last = f"v{n}"
    if not parts:
        raise CoverError("Draw at least one box first.")
    return ";".join(parts), f"[{last}]"


def cover(video: Path, boxes: list[Box], style: str) -> Path:
    """Cover the boxes in this video. The untouched original goes to originals/ (only the first time)."""
    width, height = video_size(video)
    graph, output = filter_graph(boxes, style, width, height)
    keep = video.parent / ORIGINALS / video.name
    source = keep if keep.exists() else video   # covering again starts from the original
    temp = video.with_name(video.stem + ".covering.mp4")
    result = _run(["-y", "-i", str(source), "-filter_complex", graph, "-map", output, "-map", "0:a?",
                   "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                   "-c:a", "copy", "-movflags", "+faststart", str(temp)], 1800)
    if result.returncode != 0 or not temp.exists() or temp.stat().st_size == 0:
        temp.unlink(missing_ok=True)
        tail = result.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["unknown error"]
        raise CoverError(f"ffmpeg failed: {tail[0][:200]}")
    if not keep.exists():
        keep.parent.mkdir(exist_ok=True)
        shutil.move(str(video), str(keep))
    temp.replace(video)
    return video


def restore(video: Path) -> bool:
    """Put the original back."""
    keep = video.parent / ORIGINALS / video.name
    if not keep.exists():
        return False
    keep.replace(video)
    return True
