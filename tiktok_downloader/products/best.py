"""Best videos to repost: ranks the Reels you posted (facebook_posts.json) by how likely they are to go
viral AGAIN, using each Reel's own Facebook numbers (plays, reach, watch time, reactions, comments, shares).

Why not just "most views"? Your Page's normal reach changes from week to week, so a 5,000-play Reel can be a
flop one month and a hit the next. Each Reel is compared with the Reels you posted around the same days
(± 15 days, same Page). What counts, per Reel:

  • Breakout  (45%) — plays vs. your normal at that time, as "× normal". Proof the algorithm pushed it.
  • Hold      (20%) — average watch time ÷ video length. A strong hook still works the 2nd time.
  • Action    (25%) — (reactions + 2×comments + 3×shares) per play, smoothed so 3 plays with 1 like
                      don't beat 30,000 plays.
  • Shares    (10%) — shares per play. Shares are what spread a Reel outside your followers.

Each part becomes a robust z-score (median/MAD, per Page) so one giant Reel doesn't squash the rest.
Then: posted in the last 2 days → too new (numbers still growing); same product posted again recently →
small "tiredness" penalty (0.9× per extra day it was posted, never below 0.5×), because the same audience already saw it.

Numbers are cached in best_cache.json; Reels older than 14 days are only re-read every 7 days."""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import shutil
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from ..config import CONFIG_PATH
from ..errors import log_line
from . import facebook

CACHE = CONFIG_PATH.parent / "best_cache.json"
MIN_AGE_H = 48            # younger Reels are still growing
FRESH_DAYS = 14           # Reels younger than this are re-read every run
STALE_DAYS = 7            # older ones every 7 days
WINDOW_DAYS = 15          # "normal" = Reels of the same Page posted within ± this many days
SMOOTH_PLAYS = 500        # smoothing for engagement rates
TIRED_DAYS = 14
WEIGHTS = {"breakout": .45, "hold": .20, "action": .25, "shares": .10}
BATCH = 25                # videos per Graph batch (2 calls each = 50, Facebook's max)


# --------------------------------------------------------------------------- reading from Facebook

def _num(v) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, dict):
        return float(sum(x for x in v.values() if isinstance(x, (int, float))))
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _parse_insights(data: list) -> dict:
    m = {}
    for row in data or []:
        vals = row.get("values") or [{}]
        m[row.get("name", "")] = vals[-1].get("value", 0)
    social = {str(k).lower(): v for k, v in (m.get("post_video_social_actions") or m.get("total_video_stories_by_action_type") or {}).items()} \
        if isinstance(m.get("post_video_social_actions") or m.get("total_video_stories_by_action_type"), dict) else {}
    plays = _num(m.get("blue_reels_play_count")) or _num(m.get("fb_reels_total_plays")) or _num(m.get("total_video_views"))
    reactions = _num(m.get("post_video_likes_by_reaction_type")) or _num(m.get("total_video_reactions_by_type_total")) \
        or _num(social.get("like"))
    return {
        "plays": plays,
        "reach": _num(m.get("post_impressions_unique")) or _num(m.get("total_video_impressions_unique")),
        "avg_ms": _num(m.get("post_video_avg_time_watched")) or _num(m.get("total_video_avg_time_watched")),
        "reactions": reactions,
        "comments": _num(social.get("comment")),
        "shares": _num(social.get("share")),
    }


def _batch(client: facebook.FacebookClient, video_ids: list[str]) -> dict[str, dict]:
    calls = []
    for vid in video_ids:
        calls.append({"method": "GET", "relative_url": f"{vid}?fields=description,length,created_time,permalink_url"})
        calls.append({"method": "GET", "relative_url": f"{vid}/video_insights"})
    res = client._call("POST", facebook.GRAPH, {"batch": json.dumps(calls), "include_headers": "false"}, timeout=120)
    out: dict[str, dict] = {}
    if not isinstance(res, list):
        return out
    for i, vid in enumerate(video_ids):
        meta_r, ins_r = (res[2 * i] or {}), (res[2 * i + 1] or {})
        try:
            meta = json.loads(meta_r.get("body") or "{}")
            ins = json.loads(ins_r.get("body") or "{}")
        except ValueError:
            continue
        if meta_r.get("code") != 200:
            err = (meta.get("error") or {}).get("message", "")
            out[vid] = {"gone": True, "error": err[:200]}
            continue
        row = {"description": meta.get("description", ""), "length": float(meta.get("length") or 0),
               "permalink": meta.get("permalink_url", ""), "read": dt.datetime.now().isoformat(timespec="seconds")}
        if ins_r.get("code") == 200:
            row.update(_parse_insights(ins.get("data")))
        else:
            row["insights_error"] = (ins.get("error") or {}).get("message", "")[:200]
        out[vid] = row
    return out


def _load_cache() -> dict:
    try:
        d = json.loads(CACHE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(d: dict) -> None:
    try:
        tmp = CACHE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        tmp.replace(CACHE)
    except OSError:
        pass


def _needs_read(entry: dict | None, posted: dt.datetime, now: dt.datetime) -> bool:
    if not entry or "plays" not in entry and not entry.get("gone"):
        return True
    if entry.get("gone"):
        return False
    try:
        read = dt.datetime.fromisoformat(entry["read"])
    except (KeyError, ValueError):
        return True
    if (now - posted).days < FRESH_DAYS:
        return (now - read).total_seconds() > 6 * 3600
    return (now - read).days >= STALE_DAYS


def refresh(pages: list[dict], days: int, on_progress=lambda done, total, msg: None) -> dict:
    """Read the numbers of every Reel posted in the last ``days`` days on ``pages`` (dicts with id/token).
    Returns {"read": n, "errors": [..]}."""
    log = facebook.load_log()
    now = dt.datetime.now()
    since = now - dt.timedelta(days=days)
    cache = _load_cache()
    tokens = {p["id"]: p.get("token", "") for p in pages if p.get("id")}
    todo: dict[str, list[str]] = {}
    for _p, entry in facebook.all_posts():
        vid, page = entry.get("video_id"), entry.get("page_id")
        if not vid or page not in tokens:
            continue
        try:
            posted = dt.datetime.strptime(entry.get("posted_at", ""), "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        if posted < since:
            continue
        if _needs_read(cache.get(vid), posted, now):
            todo.setdefault(page, []).append(vid)
    total = sum(len(v) for v in todo.values())
    done, errors = 0, []
    on_progress(0, total, "Reading your Reels' numbers from Facebook…" if total else "Using saved numbers.")
    for page, vids in todo.items():
        if not tokens[page]:
            errors.append(f"Page {page}: no token (connect it in Settings).")
            continue
        client = facebook.FacebookClient(tokens[page], page)
        for i in range(0, len(vids), BATCH):
            chunk = vids[i:i + BATCH]
            try:
                got = _batch(client, chunk)
            except facebook.FacebookError as exc:
                errors.append(str(exc))
                log_line("best videos", str(exc))
                if "permission" in str(exc).lower() or "token" in str(exc).lower():
                    break
                continue
            cache.update(got)
            done += len(chunk)
            on_progress(done, total, f"Read {done} of {total} Reels…")
            _save_cache(cache)
    missing = [v.get("insights_error") for v in cache.values() if v.get("insights_error")]
    if missing and all("permission" in (m or "").lower() for m in missing[-5:]):
        errors.append("Facebook didn't give the view numbers: your token needs the read_insights permission. "
                      "Get a new token with read_insights ticked, then Connect again in Settings.")
    return {"read": done, "errors": errors}


# --------------------------------------------------------------------------- ranking

def _product(description: str) -> str:
    """Caption 'Dito mabibili: <link>\\nProduct Name' → 'Product Name'."""
    lines = [ln.strip() for ln in (description or "").splitlines() if ln.strip()]
    lines = [ln for ln in lines if "http" not in ln.lower() and not ln.lower().startswith("dito mabibili")]
    return lines[0][:80] if lines else ""


def _link(description: str) -> str:
    """The Shopee link in the caption (your boss's converted link, already yours: no shop name needed)."""
    m = re.search(r"https?://[^\s]+", description or "")
    return m.group(0).rstrip(".,)") if m else ""


def _key(product: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", product.lower()) if len(w) > 2]
    return " ".join(sorted(words[:4]))


def _robust_z(values: list[float], top: float = 4.0) -> list[float]:
    if not values:
        return []
    med = median(values)
    mad = median(abs(v - med) for v in values) * 1.4826 or (max(values) - min(values)) / 4 or 1.0
    return [max(-3.0, min(top, (v - med) / mad)) for v in values]


def rank(pages: list[dict], days: int, one_per_product: bool = True, keep=None, weights: dict | None = None) -> dict:
    """``keep(row)``: only return the Reels it says yes to (they are still scored against all the others)."""
    log = facebook.load_log()
    cache = _load_cache()
    now = dt.datetime.now()
    since = now - dt.timedelta(days=days)
    names = {p["id"]: (p.get("code") or p.get("name") or p["id"]) for p in pages}
    rows = []
    for path, entry in facebook.all_posts():
        vid, page = entry.get("video_id"), entry.get("page_id")
        if page not in names or not vid:
            continue
        try:
            posted = dt.datetime.strptime(entry.get("posted_at", ""), "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        c = cache.get(vid)
        if posted < since or not c or c.get("gone") or "plays" not in c:
            continue
        product = _product(c.get("description", ""))
        rows.append({"video_id": vid, "post_id": entry.get("post_id", ""), "page_id": page, "page": names[page],
                     "posted": posted, "file": path, "product": product or Path(path).stem, "pkey": _key(product),
                     "link": _link(c.get("description", "")),
                     **{k: c.get(k, 0) for k in ("plays", "reach", "avg_ms", "reactions", "comments", "shares", "length")},
                     "permalink": c.get("permalink", "")})
    if not rows:
        return {"rows": [], "counted": 0, "too_new": 0}

    # tiredness: same product posted again in the last TIRED_DAYS (any Page)
    recent_days: dict[str, set] = {}
    for r in rows:   # distinct DAYS the product was posted lately (a batch of 5 of the same product = 1 day)
        if r["pkey"] and (now - r["posted"]).days <= TIRED_DAYS:
            recent_days.setdefault(r["pkey"], set()).add(r["posted"].date())
    recent = {k: len(v) for k, v in recent_days.items()}
    total_posts: dict[str, int] = {}
    for r in rows:
        total_posts[r["pkey"]] = total_posts.get(r["pkey"], 0) + 1

    ready = [r for r in rows if (now - r["posted"]).total_seconds() >= MIN_AGE_H * 3600]
    too_new = len(rows) - len(ready)
    out = []
    for page in {r["page_id"] for r in ready}:
        group = sorted((r for r in ready if r["page_id"] == page), key=lambda r: r["posted"])
        logs = [math.log1p(r["plays"]) for r in group]
        page_med = median(logs)
        p_rate = sum(r["reactions"] + 2 * r["comments"] + 3 * r["shares"] for r in group) / max(1, sum(r["plays"] for r in group))
        s_rate = sum(r["shares"] for r in group) / max(1, sum(r["plays"] for r in group))
        feats = {"breakout": [], "hold": [], "action": [], "shares": []}
        for i, r in enumerate(group):
            near = [logs[j] for j, o in enumerate(group) if j != i and abs((o["posted"] - r["posted"]).days) <= WINDOW_DAYS]
            base = median(near) if len(near) >= 5 else page_med
            r["x_normal"] = math.exp(logs[i] - base)
            r["retention"] = min(1.5, (r["avg_ms"] / 1000) / r["length"]) if r["length"] and r["avg_ms"] else 0.0
            act = (r["reactions"] + 2 * r["comments"] + 3 * r["shares"] + SMOOTH_PLAYS * p_rate) / (r["plays"] + SMOOTH_PLAYS)
            shr = (r["shares"] + SMOOTH_PLAYS * s_rate) / (r["plays"] + SMOOTH_PLAYS)
            feats["breakout"].append(logs[i] - base)
            feats["hold"].append(r["retention"])
            feats["action"].append(math.log(act + 1e-6))
            feats["shares"].append(math.log(shr + 1e-6))
        has_hold = any(feats["hold"])
        # Fill (own weights) wants the biggest hits first: 120,000 views must beat 30,000, so views aren't capped there
        z = {k: _robust_z(v, 12.0 if weights and k == "breakout" else 4.0) for k, v in feats.items()}
        for i, r in enumerate(group):
            w = dict(weights or WEIGHTS)
            if not has_hold:                      # no watch-time numbers: spread its weight
                w["breakout"] += w.pop("hold") * .6
                w["action"] += .08
                w["shares"] += .04
            raw = sum(w[k] * z[k][i] for k in w)
            extra = max(0, recent.get(r["pkey"], 1) - 1) if r["pkey"] else 0
            factor = max(0.5, 0.9 ** extra)
            r["score"] = raw * factor if raw > 0 else raw - 0.1 * extra
            r["tired"] = extra
            r["times_posted"] = total_posts.get(r["pkey"], 1)
            out.append(r)

    # percentile per Page → verdict
    for page in {r["page_id"] for r in out}:
        group = sorted((r for r in out if r["page_id"] == page), key=lambda r: -r["score"])
        for rank_i, r in enumerate(group):
            pct = rank_i / max(1, len(group))
            r["top_pct"] = round(pct * 100, 1)
            if pct <= .05 and r["x_normal"] >= 2.5:
                r["verdict"] = "Repost now"
            elif pct <= .15 and r["x_normal"] >= 1.5:
                r["verdict"] = "Strong"
            elif pct <= .35:
                r["verdict"] = "Good"
            else:
                r["verdict"] = "Skip"
    if keep:
        out = [r for r in out if keep(r)]
    out.sort(key=lambda r: -r["score"])
    if one_per_product:
        seen, kept = set(), []
        for r in out:
            if r["pkey"] and r["pkey"] in seen:
                continue
            seen.add(r["pkey"])
            kept.append(r)
        out = kept
    res = []
    for r in out:
        res.append({k: r[k] for k in ("video_id", "post_id", "page_id", "page", "product", "verdict", "top_pct",
                                      "times_posted", "tired", "permalink", "link")}
                   | {"posted": r["posted"].strftime("%b %d"), "score": round(r["score"], 2),
                      "plays": int(r["plays"]), "reach": int(r["reach"]), "x_normal": round(r["x_normal"], 1),
                      "retention": round(r["retention"] * 100), "length": round(r["length"]),
                      "reactions": int(r["reactions"]), "comments": int(r["comments"]), "shares": int(r["shares"]),
                      "file_name": Path(r["file"]).name})
    return {"rows": res, "counted": len(rows), "too_new": too_new}


# --------------------------------------------------------------------------- getting the video back

def download(token: str, page_id: str, video_id: str, folder: Path, product: str, dest: Path | None = None) -> Path:
    """Saves your posted Reel (the same file Facebook has) into ``folder`` as the next number."""
    client = facebook.FacebookClient(token, page_id)
    info = client._call("GET", f"{facebook.GRAPH}/{video_id}", {"fields": "source"})
    url = info.get("source") or ""
    host = (urlsplit(url).hostname or "").lower()
    if not url.startswith("https://") or not (host.endswith(".fbcdn.net") or host.endswith(".facebook.com")):
        raise facebook.FacebookError("Facebook didn't give a download link for this Reel.")
    folder.mkdir(parents=True, exist_ok=True)
    nums = [int(m.group()) for p in folder.glob("*.mp4") if (m := re.match(r"\d+", p.name))]
    slug = re.sub(r"[^a-z0-9]+", "-", product.lower()).strip("-")[:40] or "repost"
    dest = dest or folder / f"{(max(nums) + 1) if nums else 1:02d}_repost_{slug}.mp4"
    tmp = dest.with_suffix(".part")
    with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=120) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    tmp.replace(dest)
    return dest
