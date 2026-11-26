"""Remembers every Gemini scan (product name + shop + edited sub ID) per video file,
so a folder can be loaded again later without scanning it again.

A video is recognised by its file name + size, so moving the folder doesn't lose it."""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..config import CONFIG_PATH
from ..models import Product

PATH = CONFIG_PATH.parent / "scans.json"
LIMIT = 5000   # oldest entries are dropped past this


def _key(path: str | Path) -> str | None:
    try:
        p = Path(path)
        return f"{p.name.lower()}|{p.stat().st_size}"
    except OSError:
        return None


def _load() -> dict:
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(items) -> None:
    """Save the scan of every item that has one (call after scans, shop changes and edits)."""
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
    """Give the item its saved product. True when it was found."""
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
