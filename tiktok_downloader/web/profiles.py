"""Profiles ("Who's logging in?"): each person who uses this PC gets their own settings, posting log and saved
scans, so their work doesn't get mixed up.

The first profile is the data the app always had (%APPDATA%\\TikTokDownloader): nothing is moved or deleted.
Other profiles live in %APPDATA%\\TikTokDownloader\\profiles\\<id>\\. Stickers and the error log stay shared.
"""

from __future__ import annotations

import base64
import json
import re
import shutil
import time
from io import BytesIO
from pathlib import Path

from .. import config
from ..products import scan_memory

ROOT = config._config_dir()
INDEX = ROOT / "profiles.json"
COLORS = ["#C8102E", "#2563EB", "#16803C", "#B45309", "#7C3AED", "#DB2777"]


def _load() -> dict:
    try:
        data = json.loads(INDEX.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("profiles"):
            return data
    except (OSError, ValueError):
        pass
    return {"profiles": [{"id": "main", "name": _pc_user(), "color": COLORS[0]}], "last": "main"}


def _pc_user() -> str:
    """First run on a PC: name the profile after the Windows user (rename it in Manage profiles)."""
    import os
    name = re.sub(r"[^A-Za-z0-9 ._-]", "", os.environ.get("USERNAME") or os.environ.get("USER") or "").strip()
    return name[:24].title() if name and name.lower() not in ("user", "admin", "administrator") else "Me"


def _save(data: dict) -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    temp = INDEX.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temp.replace(INDEX)


def folder(profile_id: str) -> Path:
    return ROOT if profile_id == "main" else ROOT / "profiles" / profile_id


def _avatar_uri(profile: dict) -> str:
    path = folder(profile["id"]) / "avatar.png"      # no picture yet: the first letter of the name shows
    try:
        return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()
    except OSError:
        return ""


def listing() -> dict:
    data = _load()
    return {"profiles": [{**p, "avatar": _avatar_uri(p)} for p in data["profiles"]], "last": data.get("last", "main")}


def activate(profile_id: str) -> dict:
    """Point the app's data files at this profile's folder."""
    data = _load()
    profile = next((p for p in data["profiles"] if p["id"] == profile_id), None)
    if profile is None:
        raise ValueError("No such profile")
    base = folder(profile_id)
    base.mkdir(parents=True, exist_ok=True)
    config.CONFIG_PATH = base / "settings.json"
    scan_memory.PATH = base / "scans.json"          # facebook_posts.json follows CONFIG_PATH by itself
    data["last"] = profile_id
    _save(data)
    return {**profile, "avatar": _avatar_uri(profile)}


def add(name: str, copy_from: str | None, color: str = "") -> dict:
    data = _load()
    name = (name or "").strip()[:24] or "New profile"
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "profile"
    profile_id = slug
    n = 2
    while any(p["id"] == profile_id for p in data["profiles"]) or profile_id == "main":
        profile_id, n = f"{slug}-{n}", n + 1
    base = folder(profile_id)
    base.mkdir(parents=True, exist_ok=True)
    if copy_from:
        source = folder(copy_from) / "settings.json"
        if source.is_file():
            shutil.copy2(source, base / "settings.json")   # same Pages + tokens + Gemini key; own log and scans
    profile = {"id": profile_id, "name": name, "color": color or COLORS[len(data["profiles"]) % len(COLORS)]}
    data["profiles"].append(profile)
    _save(data)
    return {**profile, "avatar": _avatar_uri(profile)}


def rename(profile_id: str, name: str) -> None:
    data = _load()
    for p in data["profiles"]:
        if p["id"] == profile_id and (name or "").strip():
            p["name"] = name.strip()[:24]
    _save(data)


def set_avatar(profile_id: str, image_path: str) -> str:
    from PIL import Image, ImageOps
    picture = ImageOps.exif_transpose(Image.open(image_path)).convert("RGB")
    picture = ImageOps.fit(picture, (256, 256))
    base = folder(profile_id)
    base.mkdir(parents=True, exist_ok=True)
    out = BytesIO()
    picture.save(out, "PNG")
    (base / "avatar.png").write_bytes(out.getvalue())
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


def remove(profile_id: str) -> None:
    """Takes the profile off the list. Its files are kept in profiles\\_removed (never deleted)."""
    if profile_id == "main":
        return
    data = _load()
    data["profiles"] = [p for p in data["profiles"] if p["id"] != profile_id]
    if data.get("last") == profile_id:
        data["last"] = "main"
    _save(data)
    base = folder(profile_id)
    if base.is_dir():
        target = ROOT / "profiles" / "_removed" / f"{profile_id}-{int(time.time())}"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(base), str(target))
