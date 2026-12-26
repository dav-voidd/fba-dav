"""Old videos: move a Page's videos out of its folder into "_old videos\\<date moved>", and delete those day
folders for good 6 days after they were moved (checked each time someone logs in)."""

from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path

OLD = "_old videos"
KEEP_DAYS = 6
VIDEO = (".mp4", ".mov", ".m4v", ".webm", ".jpg", ".jpeg", ".png", ".webp")   # photo posts move too
ALSO = ("sub_ids.txt",)          # the old notepad goes with its videos


def videos_in(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in VIDEO)
    except OSError:
        return []


def move_all(folder: Path) -> int:
    """Moves every video (and the old notepad) into _old videos\\<today>. Returns how many videos moved."""
    target = folder / OLD / dt.date.today().isoformat()
    moved = 0
    for path in videos_in(folder) + [folder / name for name in ALSO if (folder / name).is_file()]:
        target.mkdir(parents=True, exist_ok=True)
        dest = target / path.name
        n = 2
        while dest.exists():                         # moved twice in one day: keep both
            dest = target / f"{path.stem} ({n}){path.suffix}"
            n += 1
        shutil.move(str(path), str(dest))
        moved += path.suffix.lower() in VIDEO
    return moved


def clean(folder: Path, today: dt.date | None = None) -> int:
    """Deletes day folders in _old videos that were moved 6 or more days ago. Returns how many videos were deleted."""
    today = today or dt.date.today()
    base = folder / OLD
    deleted = 0
    if not base.is_dir():
        return 0
    for day_dir in base.iterdir():
        try:
            moved_on = dt.date.fromisoformat(day_dir.name)
        except ValueError:
            continue                                   # not one of ours: never touched
        if day_dir.is_dir() and (today - moved_on).days >= KEEP_DAYS:
            deleted += len(videos_in(day_dir))
            shutil.rmtree(day_dir, ignore_errors=True)
    return deleted


def kept(folder: Path) -> list[dict]:
    """What's waiting in _old videos: [{"moved": date, "videos": n, "deletes_on": date}]."""
    base = folder / OLD
    out = []
    if base.is_dir():
        for day_dir in sorted(base.iterdir()):
            try:
                moved_on = dt.date.fromisoformat(day_dir.name)
            except ValueError:
                continue
            out.append({"moved": str(moved_on), "videos": len(videos_in(day_dir)),
                        "deletes_on": str(moved_on + dt.timedelta(days=KEEP_DAYS))})
    return out
