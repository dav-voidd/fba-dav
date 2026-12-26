"""Photo posts: sir's Drive folders now hold 1 video, 2 photos and 2 ready-made captions per product.

Each photo is posted with its own caption, with the link inside swapped for the converted short link.
Captions are kept by the photo's CONTENT (size + start of the file), so renaming, renumbering or moving a
photo to the other Page's folder never loses its caption. The video of the same Drive folder keeps that
folder's product link too, so the File can be filled with links by itself.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

from ..config import _config_dir

IMAGES = (".jpg", ".jpeg", ".png", ".webp")
CAPTIONS = (".txt", ".docx")
_URL = re.compile(r"https?://[^\s<>\"']+")


def is_image(path) -> bool:
    return str(path).lower().endswith(IMAGES)


def mime(path) -> str:
    ext = str(path).lower().rsplit(".", 1)[-1]
    return {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}.get(ext, "image/jpeg")


def _store() -> Path:
    return _config_dir() / "photo_posts.json"


def _load() -> dict:
    try:
        data = json.loads(_store().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    try:
        path = _store()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def content_key(path) -> str:
    """Same file = same key, whatever its name or folder."""
    p = Path(path)
    try:
        with open(p, "rb") as f:
            head = f.read(256 * 1024)
        return f"{p.stat().st_size}:{hashlib.sha1(head).hexdigest()[:20]}"
    except OSError:
        return ""


def remember(path, caption: str = "", link: str = "", group: str = "") -> None:
    key = content_key(path)
    if not key:
        return
    data = _load()
    entry = data.get(key, {})
    if caption:
        entry["caption"] = caption
    if link:
        entry["link"] = link
    if group:
        entry["group"] = group
    data[key] = entry
    _save(data)


def info(path) -> dict:
    key = content_key(path)
    return _load().get(key, {}) if key else {}


def caption_text(raw: bytes, name: str) -> str:
    """Text of a caption file: .txt, or .docx (Word), or a Google Doc exported as text."""
    if name.lower().endswith(".docx") or raw[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                xml = z.read("word/document.xml").decode("utf-8", "replace")
            paras = re.findall(r"<w:p[ >].*?</w:p>", xml, re.S)
            lines = []
            for p in paras:
                p = re.sub(r"<w:br[^>]*/>", "\n", p)
                p = re.sub(r"<w:tab[^>]*/>", "\t", p)
                lines.append("".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", p, re.S)))
            import html
            return html.unescape("\n".join(lines)).strip()
        except (zipfile.BadZipFile, KeyError):
            pass
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return raw.decode(enc).strip()
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace").strip()


def first_link(text: str) -> str:
    links = _URL.findall(text or "")
    shopee = [l for l in links if "shopee" in l.lower()]
    return (shopee or links or [""])[0].rstrip(".,)")


def with_link(caption: str, link: str) -> str:
    """Sir's caption with its Shopee link(s) swapped for the converted one (added at the end if it had none)."""
    if not link:
        return caption
    if any("shopee" in l.lower() for l in _URL.findall(caption)):
        return _URL.sub(lambda m: link if "shopee" in m.group(0).lower() else m.group(0), caption)
    if _URL.search(caption):
        return _URL.sub(link, caption, count=1)
    return f"{caption.rstrip()}\n\nDito mabibili:\n{link}"
