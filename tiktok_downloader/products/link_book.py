"""Remembers which Shopee product each short link was made from.

Written once, when "Shorten links" gets the short links back: the app has both links in its hands at that moment.
Everything comes from the text of the original link (shop number, item number, and the product name when it's in there).
No link is ever opened."""
from __future__ import annotations

import datetime as dt
import json
import re
import threading
from urllib.parse import unquote, urlsplit

from ..config import CONFIG_PATH

PATH = CONFIG_PATH.parent / "links.json"
LIMIT = 6000
_lock = threading.Lock()
SHORT = re.compile(r"^https://s\.shopee\.ph/[A-Za-z0-9]+$")


def parse(link: str) -> dict | None:
    """{"shop", "item", "name"} from an original Shopee link; None when the numbers aren't in it."""
    parts = urlsplit((link or "").strip())
    host = (parts.hostname or "").lower()
    if host != "shopee.ph" and not host.endswith(".shopee.ph") or host == "s.shopee.ph":
        return None
    path = unquote(parts.path)
    m = re.search(r"/([^/]*?)-?i\.(\d+)\.(\d+)/?$", path)
    if m:
        return {"shop": m.group(2), "item": m.group(3), "name": " ".join(m.group(1).replace("-", " ").split())}
    m = re.search(r"^/[^/]+/(\d+)/(\d+)/?$", path)       # /product/<shop>/<item>, or /<shop name>/<shop>/<item>
    return {"shop": m.group(1), "item": m.group(2), "name": ""} if m else None


def load() -> dict[str, dict]:
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def record(raw: list[str], short: list[str]) -> list[str]:
    """Save original -> short, row by row. Returns the short links that Shopee's page gave for two different products
    (one of them must be wrong), so they can be made again."""
    if len(raw) != len(short):                           # can't be sure which belongs to which: save nothing
        return []
    products: dict[str, set] = {}
    found: dict[str, dict] = {}
    for r, s in zip(raw, short):
        s, p = (s or "").strip(), parse(r)
        if not SHORT.match(s):
            continue
        products.setdefault(s, set()).add((p["shop"], p["item"]) if p else r.split("?")[0])
        if p:
            found[s] = {**p, "at": dt.date.today().isoformat()}
    mixed = [s for s, items in products.items() if len(items) > 1]
    with _lock:
        book = load()
        for s, entry in found.items():
            old = book.pop(s, None)
            clash = s in mixed or bool(old and (old.get("item") != entry["item"] or old.get("clash")))
            if old and not entry["name"] and old.get("item") == entry["item"]:
                entry["name"] = old.get("name", "")
            book[s] = {**entry, **({"clash": True} if clash else {})}
            if clash and s not in mixed:
                mixed.append(s)
        if found:
            book = dict(list(book.items())[-LIMIT:])
            PATH.parent.mkdir(parents=True, exist_ok=True)
            temp = PATH.with_suffix(".tmp")
            temp.write_text(json.dumps(book, ensure_ascii=False, indent=0), encoding="utf-8")
            temp.replace(PATH)
    return mixed
