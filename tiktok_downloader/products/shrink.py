"""Small copy of a big video for Gemini: 480p, low bitrate, first 60 s.

Gemini only needs to recognise the product, so a 80 MB HD video uploads as ~3 MB instead
(big uploads were timing out). The original file is never touched."""

from __future__ import annotations

import tempfile
from pathlib import Path

LIMIT = 12 * 1024 * 1024   # bigger than this gets a small copy


def small_copy(video: Path) -> Path | None:
    """Path of a temporary small copy, or None (small enough already, or ffmpeg missing/failed)."""
    try:
        if video.stat().st_size <= LIMIT:
            return None
        from .cover import _run
        out = Path(tempfile.mkdtemp(prefix="fba-scan-")) / (video.stem[:40] + ".mp4")
        result = _run(["-y", "-t", "60", "-i", str(video), "-vf", "scale=-2:'min(480,ih)'", "-r", "15",
                       "-c:v", "libx264", "-preset", "veryfast", "-crf", "32", "-c:a", "aac", "-b:a", "48k",
                       "-ac", "1", "-movflags", "+faststart", str(out)], 300)
        if result.returncode == 0 and out.exists() and 0 < out.stat().st_size < video.stat().st_size:
            return out
    except Exception:
        pass
    return None
