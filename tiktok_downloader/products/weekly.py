"""Posts per Page per day (from Facebook, or this PC's posting log if Facebook can't be reached)."""

from __future__ import annotations

import datetime as dt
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


def summary(counts: dict[str, dict[str, int]], days: list[dt.date], names: list[str], rate: int) -> str:
    """The copyable text: DEC06 - 30 … Total: 194 x 30 = 5,820"""
    per_day = [(day, sum(counts.get(str(day), {}).get(n, 0) for n in names)) for day in days]
    total = sum(n for _d, n in per_day)
    text = "\n".join(f"{day.strftime('%b%d').upper()} - {n}" for day, n in per_day)
    return text + f"\n\nTotal: {total} x {rate} = {total * rate:,}"
