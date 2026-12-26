"""Remembers every Gemini scan (product name + shop + edited sub ID + sub ID) per video, in the app's own
data file (scans.json, one per profile), so a folder can be loaded again later without scanning it again.

A video is recognised by its file name + size + a fingerprint of its first 64 KB, so a NEW 01.mp4 never gets
an old 01.mp4's sub ID, and moving the folder doesn't lose anything. Nothing is written into the videos
folders any more (old sub_ids.txt notepads are ignored and can be deleted or kept)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from ..config import CONFIG_PATH
from ..models import Product

PATH = CONFIG_PATH.parent / "scans.json"
NOTE = "sub_ids.txt"   # in the videos folder
NOTE_HEAD = ("# fba-dav sub IDs, updated after every scan. Load saved reads this file.\n"
             "# video | product | short name | shop | your own sub ID edit | sub ID\n")
LIMIT = 5000   # oldest entries are dropped past this


_PRINTS: dict[tuple, str] = {}


def _print(path: str | Path) -> str | None:
    """name|size|content fingerprint — the same video, wherever it is; a different video, even with the same name."""
    try:
        p = Path(path)
        st = p.stat()
        cache = (str(p).lower(), st.st_size, st.st_mtime)
        if cache not in _PRINTS:
            with open(p, "rb") as f:
                digest = hashlib.sha1(f.read(65536)).hexdigest()[:12]
            _PRINTS[cache] = f"v2|{p.name.lower()}|{st.st_size}|{digest}"
        return _PRINTS[cache]
    except OSError:
        return None


def _key(path: str | Path) -> str | None:
    """Older key (folder/name|size), still read so scans saved before this version come back."""
    try:
        p = Path(path)
        return f"{p.parent.name.lower()}/{p.name.lower()}|{p.stat().st_size}"
    except OSError:
        return None


def _load() -> dict:
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _read_note(folder: Path) -> dict[str, list[str]]:
    """Saved scans for the videos in ``folder``: {file name: [video, product, short name, shop, own edit, sub ID]}.
    Read from the app's data file (matched by the video itself), not from a notepad."""
    data = _load()
    rows: dict[str, list[str]] = {}
    try:
        videos = [p for p in Path(folder).iterdir() if p.is_file() and p.suffix.lower() in
                  (".mp4", ".mov", ".m4v", ".jpg", ".jpeg", ".png", ".webp")]       # photo posts are checked too
    except OSError:
        return rows
    for video in videos:
        entry = data.get(_print(video) or "") or data.get(_key(video) or "")
        if entry and entry.get("name"):
            rows[video.name.lower()] = [video.name, entry["name"], entry.get("short_name", ""), entry.get("shop", ""),
                                        entry.get("custom_sub_id", ""), entry.get("sub_id", "")]
    return rows


def remember(items) -> None:
    """Save the scan of every item that has one (call after scans, shop changes and edits)."""
    data, changed = _load(), False
    for item in items:
        product, path = getattr(item, "product", None), getattr(item, "saved_path", None)
        key = _print(path) if product and path else None
        if not key:
            continue
        entry = {"name": product.name, "short_name": product.short_name, "confidence": product.confidence,
                 "custom_sub_id": product.custom_sub_id, "shop": product.shop, "sub_id": product.display_sub_id}
        if data.get(key) != entry:
            data.pop(key, None)
            data[key] = entry   # re-inserted = newest
            changed = True
    if not changed:
        return
    if len(data) > LIMIT:
        data = dict(list(data.items())[-LIMIT:])
    try:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        temp = PATH.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        temp.replace(PATH)
    except OSError:
        pass


def restore(item) -> bool:
    """Give the item its saved product (matched by the video itself). True when found."""
    if not item.saved_path:
        return False
    data = _load()
    entry = data.get(_print(item.saved_path) or "") or data.get(_key(item.saved_path) or "")
    if not entry or not entry.get("name"):
        return False
    item.product = Product(entry["name"], entry.get("short_name") or entry["name"],
                           float(entry.get("confidence") or 0), custom_sub_id=entry.get("custom_sub_id", ""),
                           shop=entry.get("shop", ""))
    return True


def parse_shop_counts(text: str) -> list[tuple[str, int]]:
    """'APPLIANCEFAMILY -4' / 'SALLYBEAUTYPH - 4' / 'PINKSHOP2: 9' -> [(TAG, count)]. Links are ignored."""
    out = []
    for line in text.splitlines():
        if "http" in line.lower():
            continue
        match = re.match(r"\s*(.+?)\s*[-–—:x×=]\s*(\d+)\s*$", line)
        if not match:
            continue
        tag = "".join(ch for ch in match.group(1) if ch.isascii() and ch.isalnum()).upper()
        if tag and int(match.group(2)) > 0:
            out.append((tag, int(match.group(2))))
    return out


def carry(renames: list[tuple[str, str]], before: dict[str, str | None]) -> None:
    """After files were renamed, save each scan again under the new name. ``before`` = {old path: _print(old)}
    taken before the rename."""
    data = _load()
    changed = False
    for old, new in renames:
        entry = data.get(before.get(old) or "") or None
        key = _print(new)
        if entry and key:
            data[key] = dict(entry)
            changed = True
    if not changed:
        return
    try:
        temp = PATH.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        temp.replace(PATH)
    except OSError:
        pass
