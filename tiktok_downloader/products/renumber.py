"""Repair a folder where two videos got the same 001_ number (e.g. TikTok and Drive downloads that counted on
their own). For each clashing number the earlier file keeps it; the later ones move to the end of the folder, in
their number order. Posted videos are never renamed. Scans and the TikTok-rate record follow the new names."""

from __future__ import annotations

import os
import re
from pathlib import Path

from ..errors import log_line
from . import facebook, scan_memory, weekly

_NUMBERED = re.compile(r"^(\d{3,5})_(.+)$")


def clashes(folder: Path) -> list[Path]:
    """Files that would move (empty when every number is used once)."""
    by_number: dict[int, list[Path]] = {}
    for p in folder.iterdir() if folder.is_dir() else []:
        m = _NUMBERED.match(p.name)
        if m and p.is_file() and p.suffix.lower() == ".mp4":
            by_number.setdefault(int(m.group(1)), []).append(p)
    posted = {k.replace("\\", "/").lower() for k in facebook.load_log()}
    def was_posted(p: Path) -> bool:
        return str(p.resolve()).replace("\\", "/").lower() in posted
    movers = []
    for number, files in by_number.items():
        if len(files) < 2:
            continue
        files.sort(key=lambda p: (not was_posted(p), p.stat().st_mtime, p.name))   # posted / oldest keeps it
        movers += [p for p in files[1:] if not was_posted(p)]
    return sorted(movers, key=lambda p: (int(_NUMBERED.match(p.name).group(1)), p.stat().st_mtime, p.name))


def fix(folder: Path) -> list[tuple[str, str]]:
    """Renumber the clashing files. Returns [(old name, new name)]."""
    movers = clashes(folder)
    if not movers:
        return []
    from ..downloader import highest_number
    number = highest_number(folder) + 1
    before = {str(p): scan_memory._print(p) for p in movers}
    record = weekly._record()
    files = record.get("files", {})
    done: list[tuple[str, str]] = []
    for p in movers:
        rest = _NUMBERED.match(p.name).group(2)
        new = p.with_name(f"{number:03d}_{rest}")
        while new.exists():
            number += 1
            new = p.with_name(f"{number:03d}_{rest}")
        try:
            os.rename(p, new)
        except OSError as exc:
            log_line("renumber failed", f"{p.name}: {exc}")
            continue
        if p.name.lower() in files:
            files[new.name.lower()] = files[p.name.lower()]
        done.append((str(p), str(new)))
        number += 1
    scan_memory.carry(done, before)
    if done and files:
        try:
            import json
            tmp = weekly._record_path().with_suffix(".tmp")
            tmp.write_text(json.dumps(record), encoding="utf-8")
            tmp.replace(weekly._record_path())
        except OSError:
            pass
    log_line("renumbered clashing videos", "; ".join(f"{Path(a).name} -> {Path(b).name}" for a, b in done)[:2000])
    return [(Path(a).name, Path(b).name) for a, b in done]


def close_gaps(folder: Path) -> list[tuple[str, str]] | None:
    """After videos were deleted: number the rest 001, 002, 003… again, same order. Scans, the TikTok-rate
    record and today's fill list follow the new names. None = skipped because a video here was already posted
    (its posting record is tied to its file name, so renaming could mix up what's been posted)."""
    vids = [p for p in sorted(folder.iterdir()) if p.is_file() and p.suffix.lower() in (".mp4", ".jpg", ".jpeg", ".png", ".webp")
            and _NUMBERED.match(p.name)] \
        if folder.is_dir() else []
    vids.sort(key=lambda p: (int(_NUMBERED.match(p.name).group(1)), p.name))
    posted = {k.replace("\\", "/").lower() for k in facebook.load_log()}
    if any(str(p.resolve()).replace("\\", "/").lower() in posted for p in vids):
        return None
    width = max([3] + [len(_NUMBERED.match(p.name).group(1)) for p in vids])
    plan = [(p, p.with_name(f"{n:0{width}d}_{_NUMBERED.match(p.name).group(2)}")) for n, p in enumerate(vids, 1)]
    plan = [(a, b) for a, b in plan if a.name != b.name]
    if not plan:
        return []
    before = {str(a): scan_memory._print(a) for a, _ in plan}
    temps = []
    for a, b in plan:                                  # two steps: a new name never lands on an old one
        t = a.with_name("~renum_" + a.name)
        os.rename(a, t)
        temps.append((a, t, b))
    done = []
    for a, t, b in temps:
        os.rename(t, b)
        done.append((str(a), str(b)))
    scan_memory.carry(done, before)
    record = weekly._record()
    files = record.get("files", {})
    if files:
        for a, b in done:
            if Path(a).name.lower() in files:
                files[Path(b).name.lower()] = files.pop(Path(a).name.lower())
        try:
            import json
            tmp = weekly._record_path().with_suffix(".tmp")
            tmp.write_text(json.dumps(record), encoding="utf-8")
            tmp.replace(weekly._record_path())
        except OSError:
            pass
    try:
        from . import fill
        state = fill._read(fill.TODAY, {})
        names = {Path(a).name: Path(b).name for a, b in done}
        if state.get("rows"):
            for r in state["rows"]:
                r["file"] = names.get(r.get("file"), r.get("file"))
            fill._write(fill.TODAY, state)
    except Exception as exc:                            # noqa: BLE001 — the renames themselves are done
        log_line("renumber fill list", str(exc))
    log_line("renumbered after delete", "; ".join(f"{Path(a).name} -> {Path(b).name}" for a, b in done)[:2000])
    return [(Path(a).name, Path(b).name) for a, b in done]
