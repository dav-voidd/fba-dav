"""What Shopee's own page says about a product: its real name, its shop and its photo.

Filled in only while YOU look at the page (the extension's panel, one page at a time) or from a screenshot you paste.
Each product is kept, so it's opened once. Also keeps which Drive folder a video came from, and what the photo
comparison said about a video."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import threading
from pathlib import Path
from urllib.request import Request, urlopen

from ..config import CONFIG_PATH
from ..errors import log_line
from . import link_book

DIR = CONFIG_PATH.parent
PRODUCTS, FOLDERS, VERDICTS = "products.json", "drive_folders.json", "product_matches.json"
_lock = threading.RLock()
_KEYS: dict[tuple, str] = {}
_PHOTO = re.compile(r"^https://[\w.-]+\.susercontent\.com/[\w./@-]+$")


def _load(name: str) -> dict:
    try:
        data = json.loads((DIR / name).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _put(name: str, key: str, value, limit: int = 8000) -> None:
    with _lock:
        data = _load(name)
        data.pop(key, None)
        data[key] = value
        data = dict(list(data.items())[-limit:])
        DIR.mkdir(parents=True, exist_ok=True)
        temp = (DIR / name).with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=0), encoding="utf-8")
        temp.replace(DIR / name)


def key_of(link: str, book: dict | None = None) -> tuple[str, dict]:
    """(product key, what the link itself says). Short links this app didn't make get a key of their own."""
    link = (link or "").strip()
    p = link_book.parse(link) or (book if book is not None else link_book.load()).get(link)
    if p:
        return p["item"], p
    m = link_book.SHORT.match(link)
    return ("s-" + link.rsplit("/", 1)[1], {}) if m else ("", {})


def info(links) -> dict[str, dict]:
    """{link: {"item", "shop", "name", "real", "shop_name", "tags", "clash"}} for the links something is known about."""
    book, products, out = link_book.load(), _load(PRODUCTS), {}
    for link in set(links):
        key, p = key_of(link, book)
        real = products.get(key) if key else None
        if not p and not real:
            continue
        out[link] = {"item": key, "shop": p.get("shop") or (real or {}).get("shop", ""),
                     "name": (real or {}).get("name") or p.get("name", ""), "real": bool(real),
                     "shop_name": (real or {}).get("shop_name", ""), "tags": (real or {}).get("tags", []),
                     "clash": bool(p.get("clash"))}
    return out


def photo_path(key: str) -> Path:
    return DIR / "product_photos" / (re.sub(r"[^\w-]", "", key) + ".jpg")


def save(key: str, shop: str, name: str, shop_name: str, image: str = "", raw: bytes = b"") -> None:
    """Keep one product. ``image``: the address of its photo on Shopee's picture server; ``raw``: a screenshot."""
    old = _load(PRODUCTS).get(key, {})
    _put(PRODUCTS, key, {"shop": shop, "name": " ".join(name.split())[:200], "shop_name": " ".join(shop_name.split())[:80],
                         "tags": old.get("tags", []), "at": dt.date.today().isoformat()})
    if not raw and _PHOTO.match(image or ""):
        try:
            with urlopen(Request(image, headers={"User-Agent": "Mozilla/5.0"}), timeout=15) as r:
                raw = r.read(6_000_000)
        except (OSError, ValueError) as exc:
            log_line("product photo", str(exc)[:200])
    if raw[:3] == b"\xff\xd8\xff" or raw[:8] == b"\x89PNG\r\n\x1a\n" or raw[8:12] == b"WEBP":
        path = photo_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    with _lock:                                   # a new photo or name: compare its videos again
        old_verdicts = _load(VERDICTS)
        for k in [k for k in old_verdicts if k.endswith("@" + key)]:
            _put(VERDICTS, k, {})


def same_shop(key: str, tag: str) -> None:
    """You said this sub ID shop name belongs to this Shopee shop: remember it for all of that shop's products."""
    with _lock:
        products = _load(PRODUCTS)
        me = products.get(key)
        if not me:
            return
        for k, p in products.items():
            if k == key or (me.get("shop") and p.get("shop") == me["shop"]):
                if tag not in p.setdefault("tags", []):
                    p["tags"].append(tag)
        temp = (DIR / PRODUCTS).with_suffix(".tmp")
        temp.write_text(json.dumps(products, ensure_ascii=False, indent=0), encoding="utf-8")
        temp.replace(DIR / PRODUCTS)


# ---------------------------------------------------------------- videos

def video_key(path) -> str:
    """The video itself, whatever its file name is now."""
    try:
        p = Path(path)
        st = p.stat()
        cache = (str(p).lower(), st.st_size, st.st_mtime)
        if cache not in _KEYS:
            with open(p, "rb") as f:
                h = hashlib.sha1(f.read(65536))
                f.seek(max(0, st.st_size - 65536))
                h.update(f.read())               # the end too: two videos can start with the same intro
            _KEYS[cache] = f"{st.st_size}|{h.hexdigest()[:16]}"
        return _KEYS[cache]
    except OSError:
        return ""


def remember_folder(path, folder_id: str, folder_name: str) -> None:
    key = video_key(path)
    if key and folder_id:
        _put(FOLDERS, key, {"id": folder_id, "name": folder_name, "at": dt.date.today().isoformat()})


def folders() -> dict:
    return _load(FOLDERS)


def verdicts() -> dict:
    return _load(VERDICTS)


def keep_verdict(path, product: str, match: str, saw: str) -> None:
    key = video_key(path)
    if key:
        _put(VERDICTS, f"{key}@{product}", {"match": match, "saw": saw[:120]})
