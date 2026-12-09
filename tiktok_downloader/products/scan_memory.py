"""Remembers every Gemini scan (also written as sub_ids.txt next to the videos, a notepad you can open) (product name + shop + edited sub ID) per video file,
so a folder can be loaded again later without scanning it again.

A video is recognised by its file name + size, so moving the folder doesn't lose it."""

from __future__ import annotations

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


def _key(path: str | Path) -> str | None:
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
    try:
        lines = (folder / NOTE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    rows = {}
    for line in lines:
        if line.startswith("#") or "|" not in line:
            continue
        cols = [c.strip() for c in line.split("|")] + [""] * 6
        if cols[0] and cols[1]:
            rows[cols[0].lower()] = cols
    return rows


def _write_notes(items) -> None:
    """sub_ids.txt in each videos folder: one line per scanned video, in order."""
    folders: dict[Path, list] = {}
    for item in items:
        if getattr(item, "product", None) and getattr(item, "saved_path", None):
            path = Path(item.saved_path)
            if path.is_file():
                folders.setdefault(path.parent, []).append(item)
    for folder, group in folders.items():
        rows = _read_note(folder)   # keep videos that aren't in the list right now
        for item in group:
            p = item.product
            key = Path(item.saved_path).name.lower()
            old = rows.get(key)
            if old and not p.shop and len(old) > 3 and old[3]:
                p.shop = old[3]   # never wipe a shop name the file already has (e.g. added outside the app)
            rows[key] = [Path(item.saved_path).name, p.name, p.short_name, p.shop, p.custom_sub_id, p.display_sub_id]

        def order(cols):
            match = re.match(r"\d+", cols[0])
            return (0, int(match.group()), cols[0].lower()) if match else (1, 0, cols[0].lower())
        body = "".join(" | ".join(cols[:6]) + "\n" for cols in sorted(rows.values(), key=order))
        try:
            (folder / NOTE).write_text(NOTE_HEAD + body, encoding="utf-8")
        except OSError:
            pass


def remember(items) -> None:
    """Save the scan of every item that has one (call after scans, shop changes and edits)."""
    _write_notes(items)
    data, changed = _load(), False
    for item in items:
        product, path = getattr(item, "product", None), getattr(item, "saved_path", None)
        key = _key(path) if product and path else None
        if not key:
            continue
        entry = {"name": product.name, "short_name": product.short_name, "confidence": product.confidence,
                 "custom_sub_id": product.custom_sub_id, "shop": product.shop}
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
    """Give the item its saved product (sub_ids.txt first, then the app's memory). True when found."""
    if item.saved_path:
        cols = _read_note(Path(item.saved_path).parent).get(Path(item.saved_path).name.lower())
        if cols:
            item.product = Product(cols[1], cols[2] or cols[1], 1.0, custom_sub_id=cols[4], shop=cols[3])
            return True
    key = _key(item.saved_path) if item.saved_path else None
    entry = _load().get(key) if key else None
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
