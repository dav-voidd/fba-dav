"""Open Shopee's Custom Link page in YOUR Chrome, in the profile that is logged into Shopee Affiliate
(so Shopee sees a normal, logged-in browser). Nothing is read from the profile except its name/email."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

CUSTOM_LINK = "https://affiliate.shopee.ph/offer/custom_link"


def _user_data() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Google" / "Chrome" / "User Data"


def chrome_exe() -> str:
    for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
        if base and (Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe").is_file():
            return str(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    return ""


def profiles() -> list[dict]:
    """[{"dir": "Profile 2", "email": "...", "name": "..."}] from Chrome's Local State."""
    try:
        state = json.loads((_user_data() / "Local State").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    cache = (state.get("profile") or {}).get("info_cache") or {}
    return [{"dir": d, "email": (v.get("user_name") or "").lower(), "name": v.get("name") or d} for d, v in cache.items()]


def open_url(email: str, url: str) -> tuple[bool, str]:
    exe = chrome_exe()
    if not exe:
        return False, "Chrome isn't installed in the usual place."
    found = next((p for p in profiles() if email and p["email"] == email.strip().lower()), None)
    if not found:
        have = ", ".join(p["email"] or p["name"] for p in profiles()) or "none"
        return False, f"No Chrome profile signed in as {email or '(not set)'}. Profiles: {have}. Set it in Settings."
    subprocess.Popen([exe, f"--profile-directory={found['dir']}", url], creationflags=0x08000000)
    return True, found["email"]


def open_custom_link(email: str) -> tuple[bool, str]:
    exe = chrome_exe()
    if not exe:
        return False, "Chrome isn't installed in the usual place."
    found = next((p for p in profiles() if email and p["email"] == email.strip().lower()), None)
    if not found:
        have = ", ".join(p["email"] or p["name"] for p in profiles()) or "none"
        return False, f"No Chrome profile signed in as {email or '(not set)'}. Profiles: {have}. Set it in Settings."
    subprocess.Popen([exe, f"--profile-directory={found['dir']}", CUSTOM_LINK], creationflags=0x08000000)
    return True, f"Opened Custom Link in Chrome ({found['email']}). Click fba-dav shortener on the bookmarks bar."
