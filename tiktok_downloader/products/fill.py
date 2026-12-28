"""Fill the day: top up today's videos toward the usual 30 (some days go past it) with your best IC Reels, reposted.

    boss gives 10 IC + 9 DT = 19  ->  fill 11 on IC

The fill Reels come from "Best to repost" (IC Page only). Each one is downloaded from Facebook into the IC
folder AFTER the boss's videos (next numbers), with its product, its ORIGINAL sub ID and its Shopee link taken
from the old post, so there's nothing to scan with Gemini and nothing to send to the boss.

Post to Pages adds the fill rows after the boss file's IC rows by itself (in video order), so the
videos, links and sub IDs stay in step.

David's rules (2026-12-28): only Reels from LAST month, never this month's; only videos he downloaded from TikTok
himself, never the ones sir gave; best chance of views and sales first. The app can't see real sales, so "sales" is
judged by what people did: comments, shares, reactions and watch time. A product already reposted this month waits,
unless nobody saw that repost (a batch whose ads never started)."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from ..config import CONFIG_PATH, Settings
from ..models import Product
from . import best, facebook, scan_memory
from .subid import date_prefix, make_subid

HISTORY = CONFIG_PATH.parent / "fill_history.json"
TODAY = CONFIG_PATH.parent / "fill_today.json"
REST_DAYS = 7          # also across the month change: a fill of Jan 30 doesn't come back on Feb 1
MIN_OLD_DAYS = 28      # early in a month "last month" could mean last week: it must be about a month old too
LOOK_BACK = 65
SEEN = 100             # a repost with fewer views than this was never really shown to anyone
WEIGHTS = {"breakout": .40, "action": .30, "shares": .15, "hold": .15}     # views + signs of buying interest
# sir doesn't run ads on these (health claims, graphic skin videos), so they come last
NO_ADS = re.compile(r"acne|blackhead|pimple|wart|pain|joint|syrup|slimming|weight loss|fungus|turmeric|lice", re.I)
SEASONS = ((re.compile(r"christmas|xmas|santa|parol", re.I), (9, 1), (12, 20)),
           (re.compile(r"halloween", re.I), (10, 1), (10, 31)), (re.compile(r"valentine", re.I), (1, 20), (2, 14)))
DAILY_TARGET = 30      # the usual day; not a cap: you can fill or post past it


def _read(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path: Path, data) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def ic_page(s: Settings) -> dict | None:
    return next((p for p in s.fb_pages if (p.get("code") or "").upper() == "IC"), None)


def counts(s: Settings) -> dict:
    """Videos waiting in each Page's folder today, and how many to fill."""
    per = []
    for p in s.fb_pages:
        folder = Path(p.get("folder") or "")
        n = len(facebook.post_files(folder)) if p.get("folder") and folder.is_dir() else 0   # photo posts count too
        per.append({"code": p.get("code") or p.get("name", "?"), "videos": n})
    total = sum(x["videos"] for x in per)
    return {"pages": per, "total": total, "target": DAILY_TARGET, "fill": max(0, DAILY_TARGET - total)}


# --------------------------------------------------------------------------- original sub ID of an old post

class _Scans:
    def __init__(self) -> None:
        self.by_name: dict[str, list[dict]] = {}
        for f in (scan_memory.PATH, scan_memory.PATH.with_name("scans.before-renumber.json")):
            for key, entry in (_read(f, {}) or {}).items():
                parts = key.split("|")
                name = parts[1] if key.startswith("v2|") and len(parts) > 1 else key.split("/")[-1].split("|")[0]
                if entry.get("sub_id"):
                    self.by_name.setdefault(name.lower(), []).append(entry)

    def original(self, file_path: str, posted: dt.datetime, product: str) -> dict | None:
        """The scan saved for that file on the day it was posted (date in the sub ID ±1 day)."""
        from .shorten import name_fits
        from .subid import slug_from_subid
        cands = self.by_name.get(re.split(r"[\\/]", file_path)[-1].lower(), [])
        days = {date_prefix((posted + dt.timedelta(days=d)).date()) for d in (-1, 0, 1)}
        same_day = [e for e in cands if any(e["sub_id"].upper().startswith(p) for p in days)]
        if not same_day:
            return None
        for e in same_day:                       # must be the product in the caption: 08.mp4 is a new video every day
            slug = slug_from_subid(e["sub_id"])
            if slug and name_fits(slug, product):
                return e
        return None


class _LinkBook:
    """link -> sub ID from the boss's converted Excel files on this PC (Downloads, Desktop, Documents,
    Viber downloads and the Pages' folders). The surest source: it's the exact sub ID behind that link."""
    def __init__(self, s: Settings) -> None:
        from . import excel
        home = Path.home()
        places = [home / "Downloads", home / "Desktop", home / "Documents", home / "Documents" / "ViberDownloads"]
        places += [Path(p["folder"]) for p in s.fb_pages if p.get("folder")]
        places += [Path(p["folder"]).parent for p in s.fb_pages if p.get("folder")]
        self.by_link: dict[str, str] = {}
        seen = set()
        for place in places:
            try:
                files = sorted(place.glob("*.xlsx"), key=lambda f: f.stat().st_mtime)[-400:]
            except OSError:
                continue
            for f in files:
                if f in seen or f.name.startswith("~$"):
                    continue
                seen.add(f)
                try:
                    if not excel.has_converted_links(f):
                        continue
                    for link, sub_id in excel.read_rows(f):
                        if link and sub_id:
                            self.by_link[_norm(link)] = sub_id
                except Exception:
                    continue

    def sub_id(self, link: str) -> str:
        return self.by_link.get(_norm(link), "")


def _norm(url: str) -> str:
    return url.strip().rstrip("/").split("?")[0].lower().replace("http://", "https://")


def _dated(old_sub: str, short: str, prefix: str, taken: set[str]) -> str:
    """Fill sub ID with TODAY's date and no shop name (it goes to the boss and is posted today):
    NOV19ICfryingpan2ZIPPYCART -> DEC21ICfryingpan (number only if that product is already in today's batch)."""
    from .subid import slug_from_subid
    slug = slug_from_subid(old_sub) or "".join(re.findall(r"[a-z0-9]+", short.lower())[:2]) or "product"
    head = f"{prefix}IC{slug}"
    same = [t for t in taken if t.startswith(head) and slug_from_subid(t) == slug]
    return f"{head}{len(same) + 1 if same else ''}"          # no shop name on fill sub IDs


def _taken(folder: Path, rows: list[dict]) -> set[str]:
    out = {cols[5] for cols in scan_memory._read_note(folder).values() if cols[5]}
    return out | {r["sub_id"] for r in rows}


def redate(s: Settings, prefix: str | None = None) -> int:
    """Today's fill videos that still carry an old date or a shop name get today's date, no shop. Returns how many
    changed."""
    state = _read(TODAY, {})
    page = ic_page(s)
    if state.get("date") != dt.date.today().isoformat() or not page or not page.get("folder"):
        return 0
    prefix = prefix or date_prefix()
    folder = Path(page["folder"])
    changed = 0
    for row in state.get("rows", []):
        from .subid import shop_from_subid
        if row["sub_id"].upper().startswith(prefix) and not shop_from_subid(row["sub_id"]):
            continue
        video = folder / row["file"]
        if not video.is_file():
            continue
        others = [r for r in state["rows"] if r is not row]
        new = _dated(row["sub_id"], row.get("short", ""), prefix, _taken(folder, others) - {row["sub_id"]})
        from .subid import slug_from_subid

        class _Item:
            product = Product(row.get("product", ""), row.get("short") or slug_from_subid(row["sub_id"]), 1.0,
                              custom_sub_id=new, shop="")
            saved_path = str(video)
        scan_memory.remember([_Item()])
        row["old_sub_id"] = row.get("old_sub_id") or row["sub_id"]
        row["sub_id"] = new
        changed += 1
    if changed:
        _write(TODAY, state)
    return changed


def _short(product: str) -> str:
    stop = {"for", "with", "and", "the", "of", "set", "pcs", "new", "premium", "original", "mini"}
    words = [w for w in re.findall(r"[a-z0-9]+", product.lower()) if w not in stop and not w.isdigit()]
    return " ".join(words[-2:]) if words else "product"


# --------------------------------------------------------------------------- picking + downloading

def keep_last(s: Settings) -> list[tuple[str, str]]:
    """Fill videos always come AFTER the boss's videos in the IC folder. If boss videos arrived later (higher
    numbers), the fill videos are renumbered after them, scans kept. Never touches a posted video."""
    import os
    page = ic_page(s)
    if not page or not page.get("folder") or not Path(page["folder"]).is_dir():
        return []
    folder = Path(page["folder"])
    vids = facebook.video_files(folder)
    num = lambda p: int(m.group()) if (m := re.match(r"\d+", p.name)) else 0
    fills = [v for v in vids if "_fill_" in v.name]
    others = [v for v in vids if "_fill_" not in v.name and num(v)]
    if not fills or not others or min(num(f) for f in fills) > max(num(o) for o in others):
        return []
    posted = {k.replace("\\", "/").lower() for k in facebook.load_log()}
    if any(str(f.resolve()).replace("\\", "/").lower() in posted for f in fills):
        return []
    width = max(len(re.match(r"\d+", v.name).group()) for v in vids if re.match(r"\d+", v.name))
    start = max(num(o) for o in others) + 1
    before = {str(f): scan_memory._print(f) for f in fills}
    temps = []
    for f in fills:                                   # two steps, so new names never clash with old ones
        t = f.with_name("~fill_tmp_" + f.name)
        os.rename(f, t)
        temps.append((f, t))
    renames = []
    for k, (f, t) in enumerate(temps):
        rest = re.sub(r"^\d+", "", f.name)
        new = folder / f"{start + k:0{width}d}{rest}"
        os.rename(t, new)
        renames.append((str(f), str(new)))
    scan_memory.carry(renames, before)
    state = _read(TODAY, {})
    names = {Path(a).name: Path(b).name for a, b in renames}
    for r in state.get("rows", []):
        r["file"] = names.get(r["file"], r["file"])
    _write(TODAY, state)
    return renames


def release_deleted(s: Settings) -> int:
    """Fill videos deleted from the IC folder today are forgotten: they can be picked again right away."""
    state, page = _read(TODAY, {}), ic_page(s)
    today = dt.date.today().isoformat()
    if state.get("date") != today or not page or not page.get("folder"):
        return 0
    folder = Path(page["folder"])
    gone = [r for r in state.get("rows", []) if not (folder / r["file"]).is_file()]
    if not gone:
        return 0
    history = _read(HISTORY, {})
    for r in gone:
        for key in ("v:" + r.get("from", ""), "p:" + best._key(r.get("product", ""))):
            if history.get(key) == today:
                history.pop(key, None)
    state["rows"] = [r for r in state["rows"] if r not in gone]
    _write(HISTORY, history)
    _write(TODAY, state)
    return len(gone)


def cutoff(today: dt.date | None = None) -> dt.datetime:
    """Fills come from Reels posted before this: before this month began, and about a month ago."""
    today = today or dt.date.today()
    return dt.datetime.combine(min(today.replace(day=1), today - dt.timedelta(days=MIN_OLD_DAYS)), dt.time.min)


def used_this_month(today: dt.date | None = None) -> set[str]:
    """Products reposted by Fill this month that people actually saw (no numbers yet counts as seen)."""
    month = (today or dt.date.today()).strftime("%Y-%m")
    cache = best._load_cache()
    out = set()
    for path, e in facebook.all_posts():
        if "_fill_" not in path.lower() or not str(e.get("posted_at", "")).startswith(month):
            continue
        c = cache.get(e.get("video_id")) or {}
        if "plays" in c and c["plays"] < SEEN:
            continue
        out.add(best._key(best._product(c.get("description", ""))))
        out.add(best._key(re.split(r"_fill_", path.lower())[-1].rsplit(".", 1)[0].replace("-", " ")))
    return out - {""}


def in_season(product: str, today: dt.date) -> bool:
    return all(first <= (today.month, today.day) <= last for words, first, last in SEASONS if words.search(product))


def pick(s: Settings, n: int, on_progress=lambda d, t, m: None, replacing: list[dict] | None = None) -> tuple[list[dict], list[str]]:
    """``replacing``: today's fill rows that are about to be swapped out, so they don't count as used."""
    page = ic_page(s)
    if not page or not page.get("token"):
        return [], ["Connect the IC Page first (Settings)."]
    release_deleted(s)
    got = best.refresh([page], LOOK_BACK, on_progress)
    from . import weekly
    today, until, record = dt.date.today(), cutoff(), weekly._record()

    def mine(r: dict) -> bool:                       # last month's, and his own TikTok download (not a repost of one)
        return (r["posted"] < until and "_fill_" not in r["file"].lower() and in_season(r["product"], today)
                and weekly.is_tiktok(r["file"], r["posted"].strftime("%Y-%m-%d %H:%M"), record))
    ranked = best.rank([page], LOOK_BACK, one_per_product=True, keep=mine, weights=WEIGHTS)["rows"]
    history = _read(HISTORY, {})
    replacing = replacing or []
    free = {k for r in replacing for k in ("v:" + r.get("from", ""), "p:" + best._key(r.get("product", "")))}

    def resting(key: str) -> bool:
        try:
            when = dt.date.fromisoformat(history.get(key) or "")
        except ValueError:
            return False
        if when == today and key in free:
            return False
        return (today - when).days < REST_DAYS

    # products the boss already gave today (scanned names in the folders) aren't filled again
    today_keys, swapped = set(), {r["file"].lower() for r in replacing}
    for p in s.fb_pages:
        if p.get("folder") and Path(p["folder"]).is_dir():
            for name, cols in scan_memory._read_note(Path(p["folder"])).items():
                if name.lower() not in swapped:
                    today_keys.add(best._key(cols[1]))
    skip = today_keys | used_this_month(today)
    usable = [r for r in ranked if r["link"] and r["product"] and not resting("v:" + r["video_id"])
              and not resting("p:" + best._key(r["product"])) and best._key(r["product"]) not in skip]
    chosen = sorted(usable, key=lambda r: (bool(NO_ADS.search(r["product"])), -r["score"]))[:n]
    errors = list(got["errors"])
    if len(chosen) < n:
        errors.append(f"Only {len(chosen)} of your TikTok Reels from last month can be used (the others were already reposted "
                      "this month, have no link, or are today's products).")
    return chosen, errors


def to_redo(s: Settings) -> list[dict]:
    """Today's fill rows that can still be swapped: [] when there are none or one of them was already posted."""
    state, page = _read(TODAY, {}), ic_page(s)
    if state.get("date") != dt.date.today().isoformat() or not page or not page.get("folder"):
        return []
    folder, log = Path(page["folder"]), facebook.load_log()
    rows = [r for r in state.get("rows", []) if (folder / r["file"]).is_file()]
    return [] if any(facebook.posted_entry(log, folder / r["file"]) for r in rows) else rows


def redo(s: Settings, on_progress=lambda d, t, m: None, prefix: str | None = None) -> dict:
    """Swap today's fill videos for a new pick. The new ones are chosen first; only then do the old ones move to
    _old videos (kept 6 days), so a lost connection never leaves the folder empty."""
    import shutil
    from .old_videos import OLD
    old, page = to_redo(s), ic_page(s)
    if not old:
        return {"done": [], "errors": ["No fill videos to redo: there are none today, or some were already posted."], "removed": []}
    chosen, errors = pick(s, len(old), on_progress, replacing=old)
    if not chosen:
        return {"done": [], "errors": errors, "removed": []}
    folder = Path(page["folder"])
    target = folder / OLD / dt.date.today().isoformat()
    target.mkdir(parents=True, exist_ok=True)
    for r in old:
        src, dest, k = folder / r["file"], target / r["file"], 2
        while dest.exists():
            dest, k = target / f"{src.stem} ({k}){src.suffix}", k + 1
        shutil.move(str(src), str(dest))
    release_deleted(s)
    out = run(s, len(chosen), on_progress, prefix, chosen=chosen)
    return {"done": out["done"], "errors": errors + out["errors"], "removed": [{"link": r["link"], "sub_id": r["sub_id"]} for r in old]}


def _next_name(folder: Path, slug: str) -> Path:
    vids = facebook.video_files(folder)
    nums = [(int(m.group()), len(m.group())) for v in vids if (m := re.match(r"\d+", v.name))]
    top = max((x[0] for x in nums), default=0)
    width = max((x[1] for x in nums), default=2)
    return folder / f"{top + 1:0{width}d}_fill_{slug}.mp4"


def run(s: Settings, n: int, on_progress=lambda d, t, m: None, prefix: str | None = None,
        chosen: list[dict] | None = None) -> dict:
    """Download ``n`` fill Reels into the IC folder. Returns {"done": [...], "errors": [...]}."""
    page = ic_page(s)
    if not page:
        return {"done": [], "errors": ["No Page has the code IC."]}
    folder = Path(page.get("folder") or "")
    if not page.get("folder") or not folder.is_dir():
        return {"done": [], "errors": ["Set the IC Page's videos folder in Settings first."]}
    keep_last(s)
    errors: list[str] = []
    if chosen is None:
        chosen, errors = pick(s, n, on_progress=on_progress)
    by_vid = {e.get("video_id"): (path, e) for path, e in facebook.all_posts()}
    scans = _Scans()
    book = _LinkBook(s)
    history = _read(HISTORY, {})
    today = dt.date.today().isoformat()
    state = _read(TODAY, {})
    if state.get("date") != today:
        state = {"date": today, "rows": []}
    done = []
    for i, r in enumerate(chosen, 1):
        on_progress(i - 1, len(chosen), f"Downloading fill {i} of {len(chosen)}: {r['product']}…")
        path, entry = by_vid.get(r["video_id"], ("", {}))
        try:
            posted = dt.datetime.strptime(entry.get("posted_at", ""), "%Y-%m-%d %H:%M")
        except ValueError:
            posted = dt.datetime.now()
        orig = scans.original(path, posted, r["product"]) if path else None
        short = (orig or {}).get("short_name") or _short(r["product"])
        exact = book.sub_id(r["link"]) or (orig or {}).get("sub_id", "")
        old_sub = exact or make_subid(short, code="IC", prefix=date_prefix(posted.date()))
        sub_id = _dated(old_sub, short, prefix or date_prefix(), _taken(folder, state["rows"]))
        slug = re.sub(r"[^a-z0-9]+", "-", short.lower()).strip("-")[:30] or "repost"
        try:
            dest = _next_name(folder, slug)
            saved = best.download(page["token"], page["id"], r["video_id"], folder, r["product"], dest=dest)
        except Exception as exc:
            errors.append(f"{r['product']}: {exc}")
            continue

        class _Item:     # what scan_memory.remember needs
            product = Product((orig or {}).get("name") or r["product"], short, 1.0, custom_sub_id=sub_id, shop="")
            saved_path = str(saved)
        scan_memory.remember([_Item()])
        history["v:" + r["video_id"]] = today
        history["p:" + best._key(r["product"])] = today
        state["rows"].append({"file": saved.name, "link": r["link"], "sub_id": sub_id, "old_sub_id": old_sub,
                              "short": short, "product": r["product"],
                              "from": r["video_id"], "posted": r["posted"], "exact_sub_id": bool(exact)})
        done.append({"file": saved.name, "product": r["product"], "sub_id": sub_id, "verdict": r["verdict"],
                     "x_normal": r["x_normal"], "exact": bool(exact), "posted": r["posted"]})
        _write(HISTORY, history)
        _write(TODAY, state)
    on_progress(len(chosen), len(chosen), "")
    return {"done": done, "errors": errors}


# --------------------------------------------------------------------------- used by Post to Pages

def today_subids() -> set[str]:
    state = _read(TODAY, {})
    return {r["sub_id"] for r in state.get("rows", [])} if state.get("date") == dt.date.today().isoformat() else set()


def today_rows(s: Settings, prefix: str | None = None) -> list[tuple[str, str]]:
    """Today's fill (link, sub ID) pairs, in the order their videos sit in the IC folder (for the boss file)."""
    keep_last(s)
    redate(s, prefix)
    page = ic_page(s)
    folder = Path(page["folder"]) if page and page.get("folder") else None
    return add_rows([], folder)[0] if folder and folder.is_dir() else []


def add_rows(pairs: list[tuple[str, str]], ic_folder: Path | None) -> tuple[list[tuple[str, str]], int]:
    """Today's fill rows go after the boss file's rows, in the order their videos sit in the IC folder.
    Matched by the sub ID saved for each video, so renumbered files still line up."""
    state = _read(TODAY, {})
    if state.get("date") != dt.date.today().isoformat() or not state.get("rows") or not ic_folder:
        return pairs, 0
    have = {link for link, _ in pairs if link}
    have_subs = {sub for _, sub in pairs if sub}      # already in the boss file (he converted them): skip
    rows: dict[str, list[dict]] = {}
    for r in state["rows"]:
        if r.get("link") and r["link"] not in have and r["sub_id"] not in have_subs:
            rows.setdefault(r["sub_id"], []).append(r)
    saved = scan_memory._read_note(ic_folder)
    extra = []
    for video in facebook.video_files(ic_folder):
        cols = saved.get(video.name.lower())
        row = rows[cols[5]].pop(0) if cols and rows.get(cols[5]) else None
        if row:
            extra.append((row["link"], row["sub_id"]))
    return pairs + extra, len(extra)
