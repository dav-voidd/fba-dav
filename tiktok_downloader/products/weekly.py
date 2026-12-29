"""Posts per Page per day (from Facebook, or this PC's posting log if Facebook can't be reached)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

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


_PAST_DAYS: dict[tuple[str, str], int] = {}


def count_posts(pages: list[dict], days: list[dt.date],
                progress: Callable[[str], None] | None = None) -> tuple[dict[str, dict[str, int]], str]:
    """({"2026-12-09": {"Inday Cart PH": 56, ...}}, where the numbers came from). Runs in a thread."""
    counts: dict[str, dict[str, int]] = {}
    source = "Facebook (every post on the Page, by hand or by the app)"
    today = dt.date.today()
    own: dict[tuple, int] = {}
    shared = [p.get("code") or p["name"] for p in pages if p.get("shared")]
    if shared:
        source += f". {', '.join(shared)}: only the posts you made with this app"
        for _path, entry in facebook.all_posts():
            k = (entry.get("page_id", ""), entry.get("posted_at", "")[:10])
            own[k] = own.get(k, 0) + 1

    def one(page: dict, day: dt.date) -> int:
        if day > today:
            return 0
        if page.get("shared"):                     # others post there too: only what this app posted is yours
            return own.get((page["id"], str(day)), 0)
        key = (page["id"], str(day))
        if day < today and key in _PAST_DAYS:      # a past day doesn't change: ask Facebook once per session
            return _PAST_DAYS[key]
        if progress:
            progress(f"Counting {page['name']}: {day}…")
        n = len(facebook.FacebookClient(page["token"], page["id"]).posts_on_day(page["id"], day))
        if day < today:
            _PAST_DAYS[key] = n
        return n

    try:
        with ThreadPoolExecutor(max_workers=7) as pool:    # all days of all Pages at once, not one by one
            jobs = {(page["name"], str(day)): pool.submit(one, page, day) for page in pages for day in days}
            for (name, day), job in jobs.items():
                counts.setdefault(day, {})[name] = job.result()
    except Exception as exc:
        log_line("posted count from Facebook failed", str(exc)[:200])
        source = "this PC's posting log only (Facebook couldn't be reached)"
        names = {p["id"]: p["name"] for p in pages}
        counts = {}
        first, last = str(days[0]), str(days[-1])
        for _p, entry in facebook.all_posts():
            day = entry.get("posted_at", "")[:10]
            if first <= day <= last:
                name = names.get(entry.get("page_id", ""), "?")
                counts.setdefault(day, {}).setdefault(name, 0)
                counts[day][name] += 1
    return counts, source


# The app's TikTok downloader names files <001_><author>_<video ID>.mp4, e.g. 029_elanfinds_7712294194961763592.mp4
_DOWNLOADER_NAME = re.compile(r"^(?:\d{3}_)?(?P<author>.+)_(?P<id>\d{17,20})\.mp4$", re.IGNORECASE)


def _record_path():
    from ..config import _config_dir
    return _config_dir() / "tiktok_downloads.json"       # shared by every profile


def _record() -> dict:
    import json
    try:
        data = json.loads(_record_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def remember_download(path: str) -> None:
    """Called by the downloader for every TikTok video it saves: from then on the rate comes from this list,
    not from guessing by file name."""
    import json
    data = _record()
    data.setdefault("since", dt.datetime.now().isoformat(timespec="seconds"))
    files = data.setdefault("files", {})
    files[str(path).replace("\\", "/").rsplit("/", 1)[-1].lower()] = dt.date.today().isoformat()
    try:
        _record_path().parent.mkdir(parents=True, exist_ok=True)
        tmp = _record_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(_record_path())
    except OSError:
        pass


def looks_downloaded(name: str) -> bool:
    """Name check for posts made before the list existed: author + TikTok ID. A Drive file named only by its
    ID (022_7700430615232990485.mp4) or with extras (…_7704477276687109394_hd.mp4) doesn't count."""
    match = _DOWNLOADER_NAME.match(name)
    return bool(match) and any(not ch.isdigit() for ch in match.group("author"))


def is_tiktok(path: str, posted_at: str = "", record: dict | None = None) -> bool:
    """Downloaded by the app's TikTok downloader -> the TikTok rate. Drive, preloaded and anything else -> the other rate."""
    name = (path or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    if is_photo(name):
        return False            # photo posts have their own rate
    record = _record() if record is None else record
    if name in record.get("files", {}):
        return True
    if "_fill_" in name:
        return True             # your own Reel reposted by Fill: your find, not sir's video -> the TikTok rate
    if posted_at and posted_at[:10] in record.get("extra", {}).get(name, []):
        return True             # marked by hand: this file, posted that day, counts at the TikTok rate
    since = record.get("since", "")
    if since and posted_at and posted_at >= since:
        return False            # posted after the list started and not on it: not a TikTok download
    return looks_downloaded(name)


def is_photo(path: str) -> bool:
    return (path or "").lower().endswith((".jpg", ".jpeg", ".png", ".webp"))


def photo_counts(pages: list[dict], days: list[dt.date]) -> dict[str, dict[str, int]]:
    """From this PC's posting log: photo posts per day per Page ({day: {page name: n}})."""
    names = {p["id"]: p["name"] for p in pages}
    first, last = str(days[0]), str(days[-1])
    out: dict[str, dict[str, int]] = {}
    for path, entry in facebook.all_posts():
        day = entry.get("posted_at", "")[:10]
        name = names.get(entry.get("page_id", ""))
        if name and first <= day <= last and is_photo(path):
            out.setdefault(day, {}).setdefault(name, 0)
            out[day][name] += 1
    return out


def tiktok_counts(pages: list[dict], days: list[dt.date]) -> dict[str, dict[str, int]]:
    """From this PC's posting log: TikTok-downloaded videos posted per day per Page ({day: {page name: n}})."""
    names = {p["id"]: p["name"] for p in pages}
    first, last = str(days[0]), str(days[-1])
    out: dict[str, dict[str, int]] = {}
    record = _record()
    for path, entry in facebook.all_posts():
        day = entry.get("posted_at", "")[:10]
        name = names.get(entry.get("page_id", ""))
        if name and first <= day <= last and is_tiktok(path, entry.get("posted_at", ""), record):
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
            tiktok: dict | None = None, rate_other: int = 20, photos: dict | None = None, rate_photo: int = 10) -> str:
    """The copyable text: DEC06 - 30 … then TikTok x 30, preloaded + Drive x 20, photos x 10, total."""
    rows = split(counts, tiktok or {}, days, names)
    text = "\n".join(f"{day.strftime('%b%d').upper()} - {tt + other}" for day, tt, other in rows)
    tt = sum(r[1] for r in rows)
    ph = min(sum(r[2] for r in rows), sum(sum((photos or {}).get(str(d), {}).get(n, 0) for n in names) for d in days))
    other = sum(r[2] for r in rows) - ph
    lines = (f"\nTikTok downloads: {tt} x {rate} = {tt * rate:,}"
             f"\nPreloaded + GDrive: {other} x {rate_other} = {other * rate_other:,}"
             + (f"\nPhoto posts: {ph} x {rate_photo} = {ph * rate_photo:,}" if ph else ""))
    return (text + "\n\nTotal:" + lines +
            f"\nTotal = {tt + other + ph} posts = {tt * rate + other * rate_other + ph * rate_photo:,}")
