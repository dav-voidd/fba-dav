"""Every video becomes an .mp4. Sir's Drive folders sometimes hold iPhone .mov files: the list, the sub IDs, File and
Facebook only read .mp4, so those videos were downloaded but never shown.

The picture and sound are copied as they are (no quality loss, about a second per video). Only when a file can't be
copied that way is it encoded again. The original waits in "_old videos\\<today>" (gone after 6 days)."""

from __future__ import annotations

import datetime as dt
import shutil
import threading
from pathlib import Path

from ..errors import log_line

OTHER = (".mov", ".m4v", ".webm", ".mkv", ".avi")
_lock = threading.Lock()


def convert(video: Path) -> Path:
    """The .mp4 of this video (the same path when it already is one, or when it can't be converted)."""
    from . import gdrive, old_videos
    from .cover import _run
    if video.suffix.lower() not in OTHER:
        return video
    with _lock:
        if not video.is_file():                      # the other thread did it already
            done = video.with_suffix(".mp4")
            return done if done.is_file() else video
        out, n = video.with_suffix(".mp4"), 2
        while out.exists():
            out = video.with_name(f"{video.stem}_{n}.mp4")
            n += 1
        temp = out.with_name(out.name + ".part")     # never listed while it's being written
        keep = ["-map", "0:v:0", "-map", "0:a:0?", "-movflags", "+faststart", "-f", "mp4", str(temp)]
        ways = [["-c", "copy"],
                ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac"]]
        if video.suffix.lower() not in (".mov", ".m4v"):
            ways = ways[1:]                          # webm/mkv/avi codecs don't belong in an .mp4
        why = ""
        for way in ways:
            try:
                result = _run(["-y", "-i", str(video), *way, *keep], 900)
                if result.returncode == 0 and temp.is_file() and temp.stat().st_size > 1000:
                    break
                why = (result.stderr.decode("utf-8", "replace").strip().splitlines() or ["ffmpeg failed"])[-1]
            except Exception as exc:
                why = str(exc)
        else:
            temp.unlink(missing_ok=True)
            log_line("couldn't make an mp4", f"{video.name}: {why[:200]}")
            return video
        old = video.parent / old_videos.OLD / dt.date.today().isoformat()
        try:
            shutil.copystat(video, temp)             # its download time decides who keeps a shared number
            old.mkdir(parents=True, exist_ok=True)
            dest, n = old / video.name, 2
            while dest.exists():
                dest = old / f"{video.stem} ({n}){video.suffix}"
                n += 1
            shutil.move(str(video), str(dest))
            temp.replace(out)
        except OSError as exc:                       # open in a player: try again next time
            if video.is_file():
                temp.unlink(missing_ok=True)
            log_line("couldn't make an mp4", f"{video.name}: {exc}")
            return video
        for file_id, name in gdrive.downloaded(video.parent).items():     # so it isn't downloaded again
            if name == video.name:
                gdrive.mark_downloaded(video.parent, file_id, out.name)
        return out


def convert_folder(folder: Path) -> int:
    """Converts what's left in the folder from before. Returns how many."""
    if not folder.is_dir():
        return 0
    found = [p for p in sorted(folder.iterdir()) if p.is_file() and p.suffix.lower() in OTHER]
    return sum(convert(p) != p for p in found)
