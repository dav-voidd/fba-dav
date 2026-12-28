"""Logs: what was done since the app opened (and before), with the text to copy back and a safe Undo / Redo.

Undo never guesses. Every undoable step keeps what it changed, before and after. Undo first checks that things are
still exactly as that step left them; if anything changed since, it refuses and says why. Files are recognized by
their content, not their name, and are only moved, never deleted.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
from collections import Counter
from pathlib import Path

from ..errors import log_line
from ..products import facebook, fill, scan_memory, sir_check, weekly
from ..products.old_videos import OLD
from ..products.photo_posts import IMAGES

KEEP_DAYS = 30
KEEP = 400
MEDIA = (".mp4",) + IMAGES


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _path() -> Path:
    from .. import config
    return config.CONFIG_PATH.parent / "activity.json"        # each profile has its own


def _content(path: Path) -> str:
    """size|fingerprint: the same video whatever its name or folder."""
    return "|".join((scan_memory._print(path) or "").split("|")[2:])


def snapshot(folders: list[Path]) -> dict[str, str]:
    """{content (with #n for a second copy): path} for the posts in these folders and today's _old videos."""
    out: dict[str, str] = {}
    for folder in dict.fromkeys(folders):
        for place in (folder, folder / OLD / dt.date.today().isoformat()):
            try:
                files = sorted(p for p in place.iterdir() if p.is_file() and p.suffix.lower() in MEDIA)
            except OSError:
                continue
            for p in files:
                c, n = _content(p), 1
                if not c:
                    continue
                while f"{c}#{n}" in out:
                    n += 1
                out[f"{c}#{n}"] = str(p)
    return out


def _fill_files() -> dict:
    return {p.name: fill._read(p, {}) for p in (fill.TODAY, fill.HISTORY)}


def label_for(text: str) -> str:
    """What a copied text is, from its shape."""
    lines = [l for l in text.strip().splitlines() if l.strip()]
    n = len(lines)
    if not lines:
        return ""
    s = "" if n == 1 else "s"
    if all(l.count("\t") == 3 for l in lines):
        return f"{n} ads row{s}"
    if all(re.fullmatch(r"\d{6,}(_\d+)?", l.strip()) for l in lines):
        return f"{n} post ID{s}"
    if all(sir_check.SID.fullmatch(l.strip()) for l in lines):
        return f"{n} sub ID{s}"
    if all(re.fullmatch(r"https://(www\.)?facebook\.com/\S+", l.strip()) for l in lines):
        return f"{n} post link{s}"
    if re.match(r"[A-Z]{3}\d{1,2} - \d+", lines[0]) and "Total" in text:
        return "Pay summary"
    if "Dito mabibili" in text:
        return "Captions"
    return lines[0][:60] + ("…" if n > 1 or len(lines[0]) > 60 else "")


class History:
    def __init__(self, api) -> None:
        self.api = api
        self.lock = threading.RLock()
        self.busy = threading.Lock()                  # one undo/redo at a time
        self.session = _now()
        self.entries = self._read()

    # ------------------------------------------------------------ store
    def _read(self) -> list[dict]:
        try:
            data = json.loads(_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        first = (dt.date.today() - dt.timedelta(days=KEEP_DAYS)).isoformat()
        return [e for e in data if isinstance(e, dict) and e.get("at", "") >= first][-KEEP:] if isinstance(data, list) else []

    def _save(self) -> None:
        try:
            path = _path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.entries[-KEEP:], ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            log_line("logs", str(exc)[:200])

    def add(self, title: str, detail: str = "", copy: list | None = None, undo: dict | None = None,
            again: dict | None = None, at: str = "", **extra) -> None:
        """``copy`` = [[label, text]]; ``undo`` = what changed; ``again`` = something to load back into a screen."""
        with self.lock:
            copy = [[l, t] for l, t in (copy or []) if t]
            last = self.entries[-1] if self.entries else {}
            if not undo and last.get("title") == title and last.get("copy") == copy and last.get("session") == self.session \
                    and last.get("detail") == detail:
                last["at"] = at or _now()             # the same thing again: one line, newest time
            else:
                self.entries.append({"id": f"{dt.datetime.now().timestamp():.6f}", "session": self.session, "at": at or _now(),
                                     "title": title, "detail": detail, "copy": copy, "undo": undo, "again": again,
                                     "undone": False, "undone_at": 0, **extra})
            self.entries = self.entries[-KEEP:]
            self._save()

    def catch_up(self) -> None:
        """Posts in the posting record that Logs never saw (before Logs existed, or the app closed while posting)."""
        try:
            with self.lock:
                known = {v for e in self.entries for v in e.get("videos", [])}
                first = (dt.date.today() - dt.timedelta(days=7)).isoformat()
                pages = {p["id"]: p for p in self.api.settings.fb_pages}
                groups: dict[tuple, list[dict]] = {}
                for r in sir_check._records(list(pages.values())):
                    if r["posted_at"] >= first and r["video_id"] and r["video_id"] not in known:
                        groups.setdefault((r["posted_at"][:10], r["page_id"]), []).append(r)
                for (day, page_id), rows in groups.items():
                    rows.sort(key=lambda r: r["posted_at"])
                    self._posted(rows, pages.get(page_id, {}).get("name", ""), at=rows[-1]["posted_at"].replace(" ", "T") + ":00",
                                 detail="From your posting record", session=day)
                if groups:
                    self.entries.sort(key=lambda e: e["at"])
                    self._save()
        except Exception as exc:                      # noqa: BLE001 — Logs must never stop the app from opening
            log_line("logs catch up", repr(exc)[:300])

    def _posted(self, rows: list[dict], page: str, at: str = "", detail: str = "", session: str = "") -> None:
        account = self.api.settings.ad_account or "ad account 4"
        ads = "\n".join("\t".join([account, r.get("page_name") or page, r["sub_id"],
                                   f"{r['page_id']}_{r['post']}" if r["post"] else ""]) for r in rows)
        links = "\n".join(f"https://www.facebook.com/reel/{r['video_id']}" if not r["photo"] else
                          facebook.post_url(r["page_id"], r["post"]) for r in rows)
        n, missing = len(rows), sum(1 for r in rows if not r["post"])
        nosub = sum(1 for r in rows if not r["sub_id"])
        notes = [detail] + ([f"{missing} without a post ID yet"] if missing else []) + ([f"{nosub} without a saved sub ID"] if nosub else [])
        self.add(f"Posted {n} to {page or 'your Page'}", ". ".join(x for x in notes if x),
                 [["Ads rows", ads], ["Post IDs", "\n".join(f"{r['page_id']}_{r['post']}" for r in rows if r["post"])],
                  ["Links", links]], at=at, videos=[r["video_id"] for r in rows])
        if session:
            self.entries[-1]["session"] = session

    def posted_run(self, jobs: list) -> None:
        """Called by the poster when a run ends."""
        groups: dict[str, list[dict]] = {}
        for j in jobs:
            page_id = j.page_id or self.api.settings.fb_page_id
            groups.setdefault(page_id, []).append({
                "page_id": page_id, "post": facebook.split_id(j.post_id)[1] if j.post_id else "", "video_id": j.video_id,
                "sub_id": j.sub_id, "photo": j.video.suffix.lower() in IMAGES, "page_name": j.page_name})
        for page_id, rows in groups.items():
            name = rows[0]["page_name"] or next((p["name"] for p in self.api.settings.fb_pages if p["id"] == page_id), "")
            self._posted(rows, name)

    # ------------------------------------------------------------ wrapping an action
    def folders(self) -> list[Path]:
        s = self.api.engine.settings
        return [Path(f) for f in dict.fromkeys([s.output_dir, *(p.get("folder") or "" for p in s.fb_pages)]) if f]

    def files_step(self, title, action, only=None):
        """Run ``action`` and log which files it moved. ``title(changes)`` gives the words; ``only(path)`` limits it."""
        before, fills = snapshot(self.folders()), _fill_files()
        result = action()
        after, fills2 = snapshot(self.folders()), _fill_files()
        self.log_files(title, before, after, fills, fills2, only)
        return result

    def log_files(self, title, before, after, fills, fills2, only=None, detail: str = "", copy=None) -> None:
        moves = [[c, before.get(c, ""), after.get(c, "")] for c in dict.fromkeys([*before, *after]) if before.get(c) != after.get(c)]
        if only:
            moves = [m for m in moves if only(m[1]) or only(m[2])]
        if moves:
            self.add(title(moves), detail, copy, {"type": "files", "moves": moves, "fills": [fills, fills2]})

    def subid_state(self) -> dict[str, list[str]]:
        return {i.saved_path: [i.product.custom_sub_id, i.product.shop, i.product.display_sub_id]
                for i in list(self.api.engine.items) if i.saved_path and i.product}

    def subid_step(self, action, title: str):
        before = self.subid_state()
        result = action()
        self.api.engine.refresh_subids()
        after = self.subid_state()
        changed = {k: [before[k], v] for k, v in after.items() if k in before and before[k][:2] != v[:2]}
        if changed:
            one = next(iter(changed.values()))
            self.add(title if len(changed) > 1 else "Changed 1 sub ID",
                     f"{one[0][2]} → {one[1][2]}" + (f" and {len(changed) - 1} more" if len(changed) > 1 else ""),
                     [["Sub IDs", self.api.engine.all_subids()]], {"type": "subids", "items": changed})
        return result

    # ------------------------------------------------------------ undo / redo
    def view(self) -> dict:
        with self.lock:
            keys = ("id", "session", "at", "title", "detail", "copy", "again", "undone")
            rows = [{**{k: e.get(k) for k in keys}, "can": bool(e.get("undo")), "live": (e.get("undo") or {}).get("type") == "caption"}
                    for e in reversed(self.entries)]
            now = [e for e in self.entries if e["session"] == self.session and e.get("undo")]
            undo = next((e["id"] for e in reversed(now) if not e["undone"]), "")
            last = max((e for e in now if e["undone"]), key=lambda e: e["undone_at"], default=None)
            # like any Redo: once you did something new after the undo, only the button on the row itself redoes it
            newer = last and any(float(e["id"]) > last["undone_at"] for e in now)
            redo = last["id"] if last and not newer else ""
            return {"rows": rows, "session": self.session, "undo": undo, "redo": redo}

    def flip(self, entry_id: str) -> dict:
        """Undo the step, or redo it when it was undone."""
        with self.lock:
            e = next((x for x in self.entries if x["id"] == entry_id and x.get("undo")), None)
        if not e:
            return {"ok": False, "msg": "That can't be undone."}
        if not self.busy.acquire(blocking=False):
            return {"ok": False, "msg": "Wait for the last undo to finish."}
        try:
            eng, back = self.api.engine, not e["undone"]
            if self.api.poster.running or eng.downloader.is_running or eng.scanner.is_running or eng.drive_running \
                    or (getattr(self.api, "_fill", None) or {}).get("busy"):
                return {"ok": False, "msg": "Wait for the download, scan, fill or posting to finish first."}
            wrong = getattr(self, "_do_" + e["undo"]["type"])(e["undo"], back)
            if wrong:
                return {"ok": False, "msg": wrong}
            with self.lock:
                e["undone"], e["undone_at"] = back, dt.datetime.now().timestamp() if back else 0
                self._save()
            return {"ok": True, "msg": ("Undone: " if back else "Redone: ") + e["title"]}
        except Exception as exc:                      # noqa: BLE001
            log_line("undo", repr(exc)[:300])
            return {"ok": False, "msg": "Something went wrong, so check your videos before you continue."}
        finally:
            self.busy.release()

    def _do_files(self, u: dict, back: bool) -> str:
        plan = []                                     # (from, to); a video that didn't exist before goes to _old videos
        for content, before, after in u["moves"]:
            src, dest = (after, before) if back else (before, after)
            if not src:
                src = self._parked(content, dest)
                if not src:
                    return "A video from this step isn't on this PC any more."
            p = Path(src)
            if not p.is_file() or _content(p) != content.split("#")[0]:
                return f"{p.name} was moved, renamed or deleted since then, so this can't be undone."
            if not dest:
                old = p.parent / OLD / dt.date.today().isoformat()
                dest, n = str(old / p.name), 2
                while Path(dest).exists() or any(d == dest for _s, d in plan):
                    dest, n = str(old / f"{p.stem} ({n}){p.suffix}"), n + 1
            plan.append((str(p), dest))
        log = facebook.load_log()
        if any(facebook.posted_entry(log, Path(s)) for s, _d in plan):
            return "Some of these videos were already posted, so they stay where they are."
        moving = {os.path.normcase(s) for s, _d in plan}
        for _s, d in plan:
            if Path(d).exists() and os.path.normcase(d) not in moving:
                return f"There's already another {Path(d).name} there, so this can't be undone."
        plan = [(s, d) for s, d in plan if s != d]
        prints = {s: scan_memory._print(s) for s, _d in plan}
        done: list[tuple[str, str]] = []
        try:                                          # two steps, so a name being freed is never written over
            for s, _d in plan:
                t = str(Path(s).with_name("~undo_" + Path(s).name))
                os.rename(s, t)
                done.append((s, t))
            for k, (s, d) in enumerate(plan):
                Path(d).parent.mkdir(parents=True, exist_ok=True)
                os.rename(done[k][1], d)
                done[k] = (s, d)
        except OSError as exc:
            for s, now in reversed(done):             # put everything back the way it was
                try:
                    os.rename(now, s)
                except OSError:
                    log_line("undo rollback", f"{now} -> {s}")
            return f"A video is open in another program, so nothing was changed ({exc.strerror or 'in use'})."
        data = scan_memory._load()                    # a name it had before keeps the sub ID saved for it back then
        scan_memory.carry([(s, d) for s, d in plan if (scan_memory._print(d) or "") not in data], prints)
        self._follow_names(plan)
        self._fills(u.get("fills"), back)
        self._reload()
        return ""

    @staticmethod
    def _parked(content: str, dest: str) -> str:
        """Where an undo put a video that had no earlier place (today's or an earlier day's _old videos)."""
        root = Path(dest).parent / OLD if dest else None
        if root and root.is_dir():
            for day in sorted((d for d in root.iterdir() if d.is_dir()), reverse=True):
                for p in day.iterdir():
                    if p.suffix.lower() in MEDIA and _content(p) == content.split("#")[0]:
                        return str(p)
        return ""

    @staticmethod
    def _follow_names(plan: list[tuple[str, str]]) -> None:
        """The TikTok pay-rate record is by file name: keep it with the video."""
        record = weekly._record()
        files = record.get("files") or {}
        names = [(Path(s).name.lower(), Path(d).name.lower()) for s, d in plan if Path(s).name.lower() != Path(d).name.lower()]
        taken = [(d, files.pop(s)) for s, d in names if s in files]
        if taken:
            files.update(taken)
            tmp = weekly._record_path().with_suffix(".tmp")
            tmp.write_text(json.dumps(record), encoding="utf-8")
            tmp.replace(weekly._record_path())

    @staticmethod
    def _fills(states, back: bool) -> None:
        """Today's fill list goes back too, but only if nothing else changed it since."""
        if not states:
            return
        now, want = (states[1], states[0]) if back else (states[0], states[1])
        for path in (fill.TODAY, fill.HISTORY):
            if want.get(path.name) != now.get(path.name) and fill._read(path, {}) == now.get(path.name):
                fill._write(path, want.get(path.name) or {})

    def _reload(self) -> None:
        eng, poster = self.api.engine, self.api.poster
        eng.reload_settings()
        with eng._lock:
            eng.items = [i for i in eng.items if not i.saved_path]
        eng._folder_first()
        if any(not j.video.is_file() for j in poster.jobs):
            poster.jobs = []
            poster._say("Your videos changed. Load the links file again.", "warn")

    def _do_subids(self, u: dict, back: bool) -> str:
        items = {i.saved_path: i for i in self.api.engine.items if i.saved_path and i.product}
        for path, (before, after) in u["items"].items():
            now, i = (after if back else before), items.get(path)
            if not i:
                return f"{Path(path).name} isn't in the Batch list. Pick its Page and press Load saved, then try again."
            if [i.product.custom_sub_id, i.product.shop] != now[:2]:
                return f"The sub ID of {Path(path).name} was changed again after this. Undo the newer change first."
        for path, (before, after) in u["items"].items():
            items[path].product.custom_sub_id, items[path].product.shop = (before if back else after)[:2]
        self.api.engine.refresh_subids()
        self.api.engine.remember()
        return ""

    def _do_date(self, u: dict, back: bool) -> str:
        if self.api.engine.date != (u["after"] if back else u["before"]):
            return "The date was changed again after this."
        self.api.engine.set_date(u["before"] if back else u["after"])
        return ""

    def _do_links(self, u: dict, back: bool) -> str:
        """Links put in (added=True) or taken out of the Batch list (added=False), not downloaded yet."""
        eng = self.api.engine
        if u["added"] != back:
            eng.add("\n".join(u["urls"]))
            return ""
        need = Counter(u["urls"])
        with eng._lock:
            gone = []
            for i in reversed(eng.items):
                if need[i.url] and not i.saved_path:
                    need[i.url] -= 1
                    gone.append(i)
            if not gone:
                return "Those videos are already downloaded. Use Delete videos for them."
            eng.items = [i for i in eng.items if not any(i is g for g in gone)]
        eng.refresh_subids()
        return ""

    def _do_caption(self, u: dict, back: bool) -> str:
        old, new = (u["new"], u["old"]) if back else (u["old"], u["new"])
        r = sir_check.put_link(self.api.settings.fb_pages, u["page_id"], u["post"], u["video_id"], u["photo"], old, new)
        return "" if r["ok"] else r["msg"]
