"""Fill the day: top up today's videos toward the usual 30 (some days go past it) with your best IC Reels, reposted.

    boss gives 10 IC + 9 DT = 19  ->  fill 11 on IC

The fill Reels come from "Best to repost" (IC Page only). Each one is downloaded from Facebook into the IC
folder AFTER the boss's videos (next numbers), with its product, its ORIGINAL sub ID and its Shopee link taken
from the old post, so there's nothing to scan with Gemini and nothing to send to the boss.

Post to Pages adds the fill rows after the boss file's IC rows by itself (in video order), so the
videos, links and sub IDs stay in step.

A Reel used for filling is skipped for 7 days (by the Reel and by its product); after that it can come back
if it still ranks well."""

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
REST_DAYS = 7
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
        for e in same_day:
            slug = slug_from_subid(e["sub_id"])
            if slug and (name_fits(slug, product) or name_fits(slug, e.get("name", ""))):
                return e
        return same_day[0] if len(same_day) == 1 else None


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


def pick(s: Settings, n: int, days: int = 60, on_progress=lambda d, t, m: None) -> tuple[list[dict], list[str]]:
    page = ic_page(s)
    if not page or not page.get("token"):
        return [], ["Connect the IC Page first (Settings)."]
    release_deleted(s)
    got = best.refresh([page], days, on_progress)
    ranked = best.rank([page], days, one_per_product=True)["rows"]
    history = _read(HISTORY, {})
    today = dt.date.today()

    def resting(key: str) -> bool:
        when = history.get(key)
        try:
            return bool(when) and (today - dt.date.fromisoformat(when)).days < REST_DAYS
        except ValueError:
            return False

    # products the boss already gave today (scanned names in the folders) aren't filled again
    today_keys = set()
    for p in s.fb_pages:
        if p.get("folder") and Path(p["folder"]).is_dir():
            for cols in scan_memory._read_note(Path(p["folder"])).values():
                today_keys.add(best._key(cols[1]))
    usable = [r for r in ranked if r["link"] and not resting("v:" + r["video_id"])
              and not resting("p:" + best._key(r["product"])) and best._key(r["product"]) not in today_keys]
    strong = [r for r in usable if r["verdict"] != "Skip"]
    chosen = (strong + [r for r in usable if r["verdict"] == "Skip"])[:n]
    errors = list(got["errors"])
    if len(chosen) < n:
        errors.append(f"Only {len(chosen)} Reels can be used right now (others were reposted in the last "
                      f"{REST_DAYS} days, have no link, or are today's products).")
    return chosen, errors


def _next_name(folder: Path, slug: str) -> Path:
    vids = facebook.video_files(folder)
    nums = [(int(m.group()), len(m.group())) for v in vids if (m := re.match(r"\d+", v.name))]
    top = max((x[0] for x in nums), default=0)
    width = max((x[1] for x in nums), default=2)
    return folder / f"{top + 1:0{width}d}_fill_{slug}.mp4"


def run(s: Settings, n: int, on_progress=lambda d, t, m: None, prefix: str | None = None) -> dict:
    """Download ``n`` fill Reels into the IC folder. Returns {"done": [...], "errors": [...]}."""
    page = ic_page(s)
    if not page:
        return {"done": [], "errors": ["No Page has the code IC."]}
    folder = Path(page.get("folder") or "")
    if not page.get("folder") or not folder.is_dir():
        return {"done": [], "errors": ["Set the IC Page's videos folder in Settings first."]}
    keep_last(s)
    chosen, errors = pick(s, n, on_progress=on_progress)
    log = facebook.load_log()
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
                              "from": r["video_id"], "exact_sub_id": bool(exact)})
        done.append({"file": saved.name, "product": r["product"], "sub_id": sub_id, "verdict": r["verdict"],
                     "x_normal": r["x_normal"], "exact": bool(exact)})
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
