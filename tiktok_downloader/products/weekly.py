"""Posts per Page per day (from Facebook, or this PC's posting log if Facebook can't be reached)."""

from __future__ import annotations

import datetime as dt
import re
from typing import Callable

from . import facebook
from ..errors import log_line


def week_of(day: dt.date) -> list[dt.date]:
    """Sunday to Saturday around ``day``."""
    sunday = day - dt.timedelta(days=(day.weekday() + 1) % 7)
    return [sunday + dt.timedelta(days=i) for i in range(7)]


def pages_with_tokens(settings) -> list[dict]:
    return [p for p in settings.fb_pages if p.get("token")] or (
        [{"id": settings.fb_page_id, "name": settings.fb_page_name, "token": settings.fb_token}]
        if settings.fb_token else [])


def count_posts(pages: list[dict], days: list[dt.date],
                progress: Callable[[str], None] | None = None) -> tuple[dict[str, dict[str, int]], str]:
    """({"2026-12-09": {"Inday Cart PH": 56, ...}}, where the numbers came from). Runs in a thread."""
    counts: dict[str, dict[str, int]] = {}
    source = "Facebook (every post on the Page, by hand or by the app)"
    today = dt.date.today()
    try:
        for page in pages:
            client = facebook.FacebookClient(page["token"], page["id"])
            for day in days:
                if day > today:
                    counts.setdefault(str(day), {})[page["name"]] = 0
                    continue
                if progress:
                    progress(f"Counting {page['name']}: {day}…")
                counts.setdefault(str(day), {})[page["name"]] = len(client.posts_on_day(page["id"], day))
    except Exception as exc:
        log_line("posted count from Facebook failed", str(exc)[:200])
        source = "this PC's posting log only (Facebook couldn't be reached)"
        names = {p["id"]: p["name"] for p in pages}
        counts = {}
        first, last = str(days[0]), str(days[-1])
        for entry in facebook.load_log().values():
            day = entry.get("posted_at", "")[:10]
            if first <= day <= last:
                name = names.get(entry.get("page_id", ""), "?")
                counts.setdefault(day, {}).setdefault(name, 0)
                counts[day][name] += 1
    return counts, source


TIKTOK_FILE = re.compile(r"_\d{17,20}\.mp4$", re.IGNORECASE)   # 029_elanfinds_7712294194961763592.mp4


def is_tiktok(path: str) -> bool:
    """Downloaded by the app's TikTok downloader (ends in the TikTok video ID). Drive and preloaded videos don't."""
    return bool(TIKTOK_FILE.search((path or "").replace("\\", "/").rsplit("/", 1)[-1]))


def tiktok_counts(pages: list[dict], days: list[dt.date]) -> dict[str, dict[str, int]]:
    """From this PC's posting log: TikTok-downloaded videos posted per day per Page ({day: {page name: n}})."""
    names = {p["id"]: p["name"] for p in pages}
    first, last = str(days[0]), str(days[-1])
    out: dict[str, dict[str, int]] = {}
    for path, entry in facebook.load_log().items():
        day = entry.get("posted_at", "")[:10]
        name = names.get(entry.get("page_id", ""))
        if name and first <= day <= last and is_tiktok(path):
            out.setdefault(day, {}).setdefault(name, 0)
            out[day][name] += 1
    return out


def split(counts: dict, tiktok: dict, days: list[dt.date], names: list[str]) -> list[tuple[dt.date, int, int]]:
    """(day, TikTok posts, preloaded + Drive posts). Everything that isn't a TikTok download counts as the other."""
    rows = []
    for day in days:
        total = sum(counts.get(str(day), {}).get(n, 0) for n in names)
        tt = min(total, sum(tiktok.get(str(day), {}).get(n, 0) for n in names))
        rows.append((day, tt, total - tt))
    return rows


def summary(counts: dict[str, dict[str, int]], days: list[dt.date], names: list[str], rate: int,
            tiktok: dict | None = None, rate_other: int = 20) -> str:
    """The copyable text: DEC06 - 30 … then TikTok x 30, preloaded + Drive x 20, total."""
    rows = split(counts, tiktok or {}, days, names)
    text = "\n".join(f"{day.strftime('%b%d').upper()} - {tt + other}" for day, tt, other in rows)
    tt = sum(r[1] for r in rows)
    other = sum(r[2] for r in rows)
    return (text + "\n\nTotal:"
            f"\nTikTok downloads: {tt} x {rate} = {tt * rate:,}"
            f"\nPreloaded + GDrive: {other} x {rate_other} = {other * rate_other:,}"
            f"\nTotal = {tt + other} posts = {tt * rate + other * rate_other:,}")
