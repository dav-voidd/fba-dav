"""Bridge between the web screens (index.html) and the app's Python code.

Every public method here can be called from JavaScript as ``pywebview.api.<name>(...)``.
They only read/write the same files the classic app uses (settings.json, facebook_posts.json,
sub_ids.txt), so connections, tokens and saved scans are shared.
"""

from __future__ import annotations

import base64
import re
import datetime as dt
import os
import subprocess
import threading
import sys
from pathlib import Path

from .. import __app_name__, __version__
from ..config import Settings
from ..products import facebook, scan_memory, weekly

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
# the new-look window writes a screen name here; the open classic window switches to it
CLASSIC_CMD = Path(os.environ.get("APPDATA") or Path.home()) / "TikTokDownloader" / "classic_screen.txt"


def _asset(name: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", "")) / "tiktok_downloader" if getattr(sys, "frozen", False) \
        else Path(__file__).resolve().parent.parent
    return base / "assets" / name


def _data_uri(path: Path) -> str:
    try:
        return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()
    except OSError:
        return ""


def _gap(seconds) -> int:
    from .poster import gap_of
    return gap_of(seconds)


def _ordered(pages: list[dict]) -> list[dict]:
    """IC first, DT second, others after (same order as the draft)."""
    rank = {"IC": 0, "DT": 1}
    return sorted(pages, key=lambda p: (rank.get((p.get("code") or "").upper(), 2), p.get("name", "")))


class Api:
    def __init__(self) -> None:
        self.settings = Settings.load()
        self._window = None          # set by run(), for the folder picker
        self._release = None
        self._update = {"state": "", "pct": 0}
        from .engine import Engine
        from .poster import Poster
        self.engine = Engine()
        self.poster = Poster(self.engine)
        self._cover = {"busy": False, "msg": "", "cls": "wait", "done": []}
        self._open_logs()

    def _open_logs(self) -> None:
        """Logs for the profile in use. The engine and poster tell it what finished (also when the phone started it)."""
        from .history import History
        self.history = h = History(self)
        self.engine.log = lambda title, detail="", copy=None: h.add(title, detail, copy)
        self.poster.log = lambda title, detail="", copy=None: h.add(title, detail, copy)
        self.poster.log_run = h.posted_run
        self.poster.log_load = lambda sheet, n: h.add(f"Loaded {Path(sheet).name}", f"{n} rows to post",
                                                      again={"screen": "post", "sheet": sheet, "folder": self.poster.folder})
        threading.Thread(target=h.catch_up, daemon=True).start()

    def attach(self, window) -> None:
        self._window = window
        from ..products import shortener_bridge as bridge
        bridge.on_favs = self._favs                  # TikTok Favorites → Batch, from the fba-dav Chrome extension
        try:
            bridge.install_files()                   # keep the extension's files current
        except OSError:
            pass
        bridge.start()
        from .phone import Phone
        self._phone = Phone(self)                    # fba-dav on your phone (off until turned on in Settings)

    def ph_info(self) -> dict:
        return self._phone.info()

    def ph_set(self, on: bool) -> dict:
        self._phone.set_on(on)
        return self._phone.info()

    def ph_password(self, password: str) -> dict:
        return {"error": self._phone.set_password(password), **{"info": self._phone.info()}}

    def ph_logout(self) -> dict:
        self._phone.logout_all()
        return self._phone.info()

    def ph_test(self) -> int:
        return self._phone.notify("fba-dav", "Notifications work.")

    def _add_links(self, text: str, source: str = "") -> int:
        had = {id(i) for i in self.engine.items}
        r = self.engine.add(text)
        new = [i.url for i in self.engine.items if id(i) not in had]
        if new:
            self.history.add(f"Added {len(new)} TikTok link{'s' if len(new) > 1 else ''}", source and f"From {source}",
                             [["Links", "\n".join(new)]], {"type": "links", "added": True, "urls": new})
        if r.get("drive"):
            self.history.add(f"Added {r['drive']} Drive folder{'s' if r['drive'] > 1 else ''}", "", [["What you pasted", text]])
        return len(new)

    def _favs(self, links: list[str]) -> dict:
        one: dict = {}                               # one row per video ID, also when TikTok gives two links for it
        for link in links:
            found = re.search(r"/(?:video|photo)/(\d+)", link)
            one.setdefault(found.group(1) if found else link, link)
        links = list(one.values())
        added = self._add_links("\n".join(links), "TikTok Favorites")
        return {"added": added, "skipped": len(links) - added}

    # ---------------------------------------------------------------- profiles

    def profiles(self) -> dict:
        from . import profiles
        return profiles.listing()

    def use_profile(self, profile_id: str) -> dict:
        """Switch every screen to this profile's settings, posting log and scans."""
        from . import profiles
        from .engine import Engine
        from .poster import Poster
        if self.engine.downloader.is_running or self.engine.scanner.is_running or self.engine.drive_running \
                or self.poster.running:
            return {"ok": False, "msg": "Wait for the download, scan or posting to finish first."}
        profile = profiles.activate(profile_id)
        self.profile = profile
        self.settings = Settings.load()
        self.engine = Engine()
        self.poster = Poster(self.engine)
        self._open_logs()
        return {"ok": True, "profile": profile, "info": self.info()}

    # ------------------------------------------------------------ old videos

    def _page_folders(self) -> list[tuple[dict, Path]]:
        s = self.settings = Settings.load()
        out, seen = [], set()
        for p in _ordered(s.fb_pages):
            folder = (p.get("folder") or "").strip()
            if folder and Path(folder).is_dir() and folder.lower() not in seen:
                seen.add(folder.lower())
                out.append((p, Path(folder)))
        return out

    def old_cleanup(self) -> dict:
        """On login: delete what was moved to _old videos 6+ days ago."""
        from ..products import old_videos
        deleted = 0
        for _page, folder in self._page_folders():
            try:
                deleted += old_videos.clean(folder)
            except Exception as exc:
                self.log(f"old videos clean: {exc}")
        return {"deleted": deleted}

    def old_status(self) -> dict:
        """For the banner: how many videos sit in each Page's folder right now."""
        from ..products import old_videos
        pages = [{"id": p["id"], "code": p.get("code") or p["name"], "name": p["name"], "folder": str(f),
                  "videos": len(old_videos.videos_in(f)), "kept": old_videos.kept(f)} for p, f in self._page_folders()]
        return {"pages": pages, "total": sum(p["videos"] for p in pages), "days": old_videos.KEEP_DAYS}

    def old_move(self) -> dict:
        from ..products import old_videos
        if self.engine.downloader.is_running or self.engine.scanner.is_running or self.engine.drive_running \
                or self.poster.running:
            return {"ok": False, "msg": "Wait for the download, scan or posting to finish first."}
        moved, parts = 0, []
        for page, folder in self._page_folders():
            try:
                n = old_videos.move_all(folder)
            except Exception as exc:
                self.log(f"old videos move: {exc}")
                return {"ok": False, "msg": f"Couldn't move {page.get('code') or page['name']}'s videos: {exc}"}
            if n:
                moved += n
                parts.append(f"{page.get('code') or page['name']} {n}")
        self.engine.clear()
        return {"ok": True, "msg": f"Moved {moved} videos ({', '.join(parts)}) to “_old videos”. "
                                   f"They're deleted for good in {old_videos.KEEP_DAYS} days." if moved
                else "No videos to move."}

    def open_old(self) -> bool:
        from ..products import old_videos
        for _page, folder in self._page_folders():
            if (folder / old_videos.OLD).is_dir():
                return self.open_path(str(folder / old_videos.OLD))
        return False

    def add_profile(self, name: str, copy_current: bool) -> dict:
        from . import profiles
        current = getattr(self, "profile", None)
        return profiles.add(name, current["id"] if copy_current and current else None)

    def rename_profile(self, profile_id: str, name: str) -> dict:
        from . import profiles
        profiles.rename(profile_id, name)
        return profiles.listing()

    def profile_picture(self, profile_id: str) -> str:
        import webview
        if not self._window:
            return ""
        picked = self._window.create_file_dialog(webview.OPEN_DIALOG, file_types=(
            "Pictures (*.png;*.jpg;*.jpeg;*.webp;*.gif)",))
        if not picked:
            return ""
        from . import profiles
        try:
            return profiles.set_avatar(profile_id, picked[0])
        except Exception as exc:
            self.log(f"profile picture: {exc}")
            return ""

    def remove_profile(self, profile_id: str) -> dict:
        from . import profiles
        if getattr(self, "profile", {}).get("id") == profile_id:
            return {"ok": False, "msg": "Switch to another profile before removing this one."}
        profiles.remove(profile_id)
        return {"ok": True, **profiles.listing()}

    # ---------------------------------------------------------------- app info

    def info(self) -> dict:
        s = self.settings
        return {"name": __app_name__, "version": __version__, "logo": _data_uri(_asset("logo.png")),
                "pages": [{"id": p["id"], "name": p["name"], "code": p.get("code", ""), "folder": p.get("folder", "")}
                          for p in _ordered(s.fb_pages)],
                "active": s.fb_page_id, "rate": int(s.pay_rate or 30), "gemini": bool(s.gemini_api_key)}

    # ------------------------------------------------------------------- pages

    def set_page(self, page_id: str) -> dict:
        """Same as picking a Page in the classic app: token, ID, code and folder all follow."""
        s = self.settings = Settings.load()       # pick up changes made in the classic window
        page = next((p for p in s.fb_pages if p["id"] == page_id), None)
        if page:
            s.fb_token, s.fb_page_id, s.fb_page_name = page["token"], page["id"], page["name"]
            if page.get("code"):
                s.subid_code = page["code"]
            if page.get("folder"):
                s.output_dir = page["folder"]
            s.save()
            self.engine.reload_settings()
            self.engine.refresh_subids()
        return self.info()

    # ------------------------------------------------------------------- today

    # -------------------------------------------------------------------- week

    def week(self, offset: int = 0) -> dict:
        """Posts per Page per day for a Sunday–Saturday week (from Facebook; log if offline). Slow: runs in its
        own thread on pywebview's side, so the window stays responsive."""
        s = self.settings = Settings.load()
        offset = min(0, int(offset or 0))
        days = weekly.week_of(dt.date.today() + dt.timedelta(days=7 * offset))
        pages = _ordered(weekly.pages_with_tokens(s))
        counts, source = weekly.count_posts(pages, days) if pages else ({}, "nothing yet: connect a Page first")
        names = [p["name"] for p in pages]
        codes = {p["name"]: (p.get("code") or p["name"]) for p in pages}
        rate = int(s.pay_rate if s.pay_rate is not None else 30)
        rate_other = int(s.pay_rate_other if s.pay_rate_other is not None else 20)
        tiktok = weekly.tiktok_counts(pages, days) if pages else {}
        photos = weekly.photo_counts(pages, days) if pages else {}
        rate_photo = int(getattr(s, "pay_rate_photo", 10) if getattr(s, "pay_rate_photo", None) is not None else 10)
        split = {}
        for d, tt, other in weekly.split(counts, tiktok, days, names):
            ph = min(other, sum(photos.get(str(d), {}).get(n, 0) for n in names))
            split[str(d)] = (tt, other - ph, ph)
        today = dt.date.today()
        rows = []
        for day in days:
            c = counts.get(str(day), {})
            tt, other, ph = split[str(day)]
            rows.append({"label": day.strftime("%b%d").upper(), "dow": day.strftime("%a").upper(),
                         "future": day > today, "today": day == today, "tiktok": tt, "other": other, "photo": ph,
                         "parts": [{"code": codes[n], "n": c.get(n, 0)} for n in names], "total": sum(c.values())})
        total = sum(r["total"] for r in rows)
        tt_total = sum(r["tiktok"] for r in rows)
        ph_total = sum(r["photo"] for r in rows)
        other_total = total - tt_total - ph_total
        per_page = [{"code": codes[n], "n": sum(counts.get(str(d), {}).get(n, 0) for d in days)} for n in names]
        return {"offset": offset, "range": f"{days[0].strftime('%a %b %d')} – {days[-1].strftime('%a %b %d')}",
                "days": rows, "per_page": per_page, "total": total, "rate": rate, "rate_other": rate_other,
                "tiktok": tt_total, "other": other_total, "photo": ph_total, "rate_photo": rate_photo,
                "pay": tt_total * rate + other_total * rate_other + ph_total * rate_photo,
                "source": source,
                "summary": weekly.summary(counts, days, names, rate, tiktok, rate_other, photos, rate_photo)}

    def overall(self) -> dict:
        """Everything posted with the app (this profile's posting log): pay per week, per Page, per month."""
        s = self.settings = Settings.load()
        rate = int(s.pay_rate if s.pay_rate is not None else 30)
        other_rate = int(s.pay_rate_other if s.pay_rate_other is not None else 20)
        pages = {p["id"]: (p.get("code") or p["name"]) for p in s.fb_pages}
        record = weekly._record()
        weeks: dict[str, list[int]] = {}
        per_page: dict[str, list[int]] = {}
        months: dict[str, list[int]] = {}
        for path, entry in facebook.all_posts():
            when = entry.get("posted_at", "")[:10]
            try:
                day = dt.date.fromisoformat(when)
            except ValueError:
                continue
            tt = weekly.is_tiktok(path, entry.get("posted_at", ""), record)
            col = 2 if weekly.is_photo(path) else 0 if tt else 1
            sunday = str(weekly.week_of(day)[0])
            for bucket, key in ((weeks, sunday), (per_page, pages.get(entry.get("page_id", ""), "Other")),
                                (months, when[:7])):
                bucket.setdefault(key, [0, 0, 0])[col] += 1
        if weeks:          # every week from the first one to this one, empty weeks too
            first = dt.date.fromisoformat(min(weeks))
            this = weekly.week_of(dt.date.today())[0]
            while first <= this:
                weeks.setdefault(str(first), [0, 0, 0])
                first += dt.timedelta(days=7)
        photo_rate = int(getattr(s, "pay_rate_photo", 10) if getattr(s, "pay_rate_photo", None) is not None else 10)
        pay = lambda c: c[0] * rate + c[1] * other_rate + c[2] * photo_rate
        week_rows = [{"start": k, "label": dt.date.fromisoformat(k).strftime("%b %d"), "tiktok": c[0], "other": c[1],
                      "photo": c[2], "posts": sum(c), "pay": pay(c)} for k, c in sorted(weeks.items())]
        tt = sum(r["tiktok"] for r in week_rows)
        ot = sum(r["other"] for r in week_rows)
        ph = sum(r["photo"] for r in week_rows)
        done = [r for r in week_rows[:-1]] or week_rows       # finished weeks, for the average
        best = max(week_rows, key=lambda r: r["pay"]) if week_rows else None
        order = {p.get("code") or p["name"]: i for i, p in enumerate(_ordered(s.fb_pages))}
        return {"rate": rate, "rate_other": other_rate, "tiktok": tt, "other": ot, "photo": ph, "posts": tt + ot + ph,
                "pay": tt * rate + ot * other_rate + ph * photo_rate, "since": week_rows[0]["start"] if week_rows else "",
                "weeks": week_rows, "average": round(sum(r["pay"] for r in done) / len(done)) if done else 0,
                "best": best,
                "pages": [{"code": k, "posts": sum(c), "pay": pay(c)}
                          for k, c in sorted(per_page.items(), key=lambda kv: order.get(kv[0], 99))],
                "months": [{"label": dt.date.fromisoformat(k + "-01").strftime("%B %Y"), "posts": sum(c),
                            "pay": pay(c)} for k, c in sorted(months.items())]}

    def money_hidden(self, hidden=None) -> bool:
        """The eye button on Report & pay. None = just read it."""
        s = self.settings = Settings.load()
        if hidden is not None:
            s.hide_money = bool(hidden)
            s.save()
        return bool(getattr(s, "hide_money", False))

    def set_rate(self, rate: int, other=None) -> int:
        s = self.settings = Settings.load()
        s.pay_rate = max(0, int(rate))
        if other is not None:
            s.pay_rate_other = max(0, int(other))
        s.save()
        return s.pay_rate

    # -------------------------------------------------------- collect + sub IDs

    def c_state(self) -> dict:
        return self.engine.state()

    # ------------------------------------------------------------------ logs

    def l_view(self) -> dict:
        return self.history.view()

    def l_flip(self, entry_id: str) -> dict:
        r = self.history.flip(str(entry_id))
        return {**r, "view": self.history.view()}

    def l_copy(self, entry_id: str, which: int) -> bool:
        e = next((x for x in self.history.entries if x["id"] == entry_id), None)
        return bool(e and 0 <= int(which) < len(e["copy"]) and self._clip(e["copy"][int(which)][1]))

    def l_again(self, entry_id: str) -> dict:
        """Load a logged links file into Post again, or give the File screen its text back."""
        e = next((x for x in self.history.entries if x["id"] == entry_id), None)
        a = (e or {}).get("again") or {}
        if a.get("screen") == "file":
            return {"ok": True, "screen": "file", "links": a["links"], "subs": a["subs"]}
        if a.get("screen") != "post" or not Path(a["sheet"]).is_file():
            return {"ok": False, "msg": "That file isn't on this PC any more."}
        if self.poster.running:
            return {"ok": False, "msg": "Posting is running. Wait until it's done."}
        self.poster.load(a["folder"], a["sheet"], self.poster.template)
        return {"ok": True, "screen": "post"}

    def c_add(self, text: str) -> dict:
        self._add_links(text)
        return self.engine.state()

    def c_start(self) -> dict:
        return self.engine.start()

    def c_stop(self) -> dict:
        self.engine.stop()
        return self.engine.state()

    def c_retry(self) -> dict:
        return self.engine.retry_failed()

    def c_clear(self) -> dict:
        waiting = [i.url for i in self.engine.items if not i.saved_path]
        had = len(self.engine.items)
        self.engine.clear()
        if had and not self.engine.items:
            self.history.add(f"Cleared the list ({had})", "Videos on your PC were kept",
                             [["Links not downloaded", "\n".join(waiting)]],
                             {"type": "links", "added": False, "urls": waiting} if waiting else None)
        return self.engine.state()

    def c_scan(self) -> dict:
        return self.engine.scan()

    def c_load_saved(self) -> dict:
        return self.engine.scan_folder("")

    def c_scan_folder(self) -> dict:
        picked = self.pick_folder(self.engine.settings.output_dir)
        return self.engine.scan_folder(picked) if picked else self.engine.state()

    def c_still(self, index: int) -> str:
        return self.engine.still(index)

    def c_open_video(self, index: int) -> bool:
        return self.engine.open_video(index)

    def s_date(self, text: str = "", days_ahead=None) -> dict:
        before = self.engine.date
        r = self.engine.set_date(text, None if days_ahead is None else int(days_ahead))
        if self.engine.date != before:
            self.history.add(f"Changed the sub ID date to {self.engine.date}", f"It was {before}", None,
                             {"type": "date", "before": before, "after": self.engine.date})
        return r

    def s_code(self, code: str) -> dict:
        return self.engine.set_code(code)

    def s_one_word(self, on: bool) -> dict:
        r = self.engine.set_one_word(bool(on))
        self.history.add("One-word sub IDs turned " + ("on" if on else "off"), self.engine.folder.name,
                         [["Sub IDs", self.engine.all_subids()]])
        return r

    def s_shop(self, indexes: list, shop: str) -> dict:
        self.history.subid_step(lambda: self.engine.set_shop(indexes, shop), f"Set the shop on {len(indexes)} sub IDs")
        return self.engine.state()

    def s_shops_list(self, text: str, start_index=None) -> dict:
        self.history.subid_step(lambda: self.engine.shops_from_list(text, start_index), "Added shops from your list")
        return self.engine.state()

    def s_split_plan(self) -> dict:
        return self.engine.split_plan()

    def s_split_apply(self, plan: list) -> dict:
        def title(moves: list) -> str:
            n = sum(1 for _c, a, b in moves if a and b and Path(a).parent != Path(b).parent)
            return f"Split: moved {n} video{'' if n == 1 else 's'} to another Page"
        return self.history.files_step(title, lambda: self.engine.split_apply(plan))

    def s_delete(self, indexes: list) -> dict:
        from ..products.old_videos import OLD

        def title(moves: list) -> str:
            n = sum(1 for _c, a, b in moves if b and OLD in Path(b).parts and OLD not in Path(a).parts)
            return f"Deleted {n} video{'' if n == 1 else 's'} from Batch"
        return self.history.files_step(title, lambda: self.engine.delete_videos(indexes))

    def s_edit(self, index: int, text: str) -> dict:
        self.history.subid_step(lambda: self.engine.edit_subid(index, text), "Changed sub IDs")
        return self.engine.state()

    def s_copy_all(self) -> int:
        text = self.engine.all_subids()
        return len(text.splitlines()) if text and self.copy(text) else 0

    def s_copy_one(self, index: int) -> str:
        row = next((r for r in self.engine.state()["rows"] if r["n"] == int(index)), None)
        if row and row["subid"] and self.copy(row["subid"]):
            return row["subid"]
        return ""

    def s_shopee(self, index: int) -> bool:
        url = self.engine.shopee_url(index)
        if url:
            import webbrowser
            webbrowser.open(url)
        return bool(url)

    def set_quality(self, quality: str) -> dict:
        self.save_settings({"quality": quality})
        self.engine.reload_settings()
        return self.engine.state()

    def set_auto_scan(self, on: bool) -> dict:
        self.save_settings({"auto_scan": bool(on)})
        self.engine.reload_settings()
        return self.engine.state()

    # --------------------------------------------------------- post to pages

    def p_state(self) -> dict:
        return self.poster.state()

    def p_pick_sheet(self) -> str:
        files = self._pick_xlsx(False)
        return files[0] if files else ""

    def p_choose_sheet(self) -> dict:
        """Post to Pages: pick the converted links file and keep it (the screen refreshes from this)."""
        files = self._pick_xlsx(False)
        if files:
            self.poster.sheet = files[0]
        return self.poster.state()

    def p_choose_folder(self) -> dict:
        picked = self.pick_folder(self.poster.folder)
        if picked:
            self.poster.folder = picked
        return self.poster.state()

    def p_load(self, folder: str, sheet: str, template: str) -> dict:
        return self.poster.load(folder, sheet, template)

    def p_caption(self, index: int, text: str) -> dict:
        return self.poster.set_caption(index, text)

    def p_start(self, delay: int, comment: bool, force: bool = False) -> dict:
        return self.poster.start(delay, comment, force)

    def p_stop(self) -> dict:
        return self.poster.stop()

    def p_video_names(self) -> dict:
        return self.poster.video_names()

    def p_fix_ids(self) -> dict:
        return self.poster.fix_post_ids()

    def p_ads(self, account: str) -> dict:
        r = self.poster.ads_rows(account)
        if r["text"]:
            self.copy(r["text"])
        return {**self.poster.state(), "copied": r["count"]}

    def p_ids(self) -> dict:
        r = self.poster.post_ids()
        if r["text"]:
            self.copy(r["text"])
        return {**self.poster.state(), "copied": r["count"]}

    def p_update_plan(self, day: str = "") -> dict:
        return self.poster.update_links_plan(day)

    def p_update_run(self) -> dict:
        return self.poster.update_links_run()

    def p_delete_find(self, day: str) -> dict:
        sheet = self.p_pick_sheet()
        if not sheet:
            return {"ok": False}
        return self.poster.delete_find(sheet, day)

    def p_delete_run(self) -> dict:
        return self.poster.delete_run()

    def p_connect(self, token: str) -> dict:
        r = self.poster.connect(token)
        self.engine.reload_settings()
        return r

    def p_remove_page(self, page_id: str) -> dict:
        return self.poster.remove_page(page_id)

    def open_url(self, url: str) -> bool:
        if str(url).startswith("https://"):
            import webbrowser
            webbrowser.open(url)
            return True
        return False

    # ----------------------------------------------------------------- tools

    def t_check(self, text: str, page_id: str = "") -> dict:
        """Post IDs -> full IDs + links, each checked on Facebook with its own Page's token."""
        s = self.settings = Settings.load()
        page = "".join(ch for ch in str(page_id or s.fb_page_id) if ch.isdigit())
        tokens = {p["id"]: p.get("token", "") for p in s.fb_pages if p.get("token")}
        rows, bad = [], 0
        for n, line in enumerate([l.strip() for l in str(text).splitlines() if l.strip()], 1):
            pid, post = facebook.split_id(line, page)
            if not pid or not post:
                bad += 1
                continue
            rows.append({"n": n, "page_id": pid, "post_id": post, "full": f"{pid}_{post}",
                         "url": facebook.post_url(pid, post), "ok": None, "text": ""})
        if not s.fb_token and not tokens:
            return {"rows": rows, "msg": "Connect your Page first (Settings).", "bad": bad}
        clients: dict = {}
        found = 0
        for r in rows:
            token = tokens.get(r["page_id"], s.fb_token)
            client = clients.setdefault(token, facebook.FacebookClient(token, r["page_id"]))
            try:
                link = client.check_post(r["page_id"], r["post_id"])
                r.update(ok=True, text="✓ Found", url=link or r["url"])
                found += 1
                continue
            except facebook.FacebookError as exc:
                message = str(exc)
            try:
                real = facebook.split_id(client.find_post_id(r["post_id"], attempts=3))[1]
            except facebook.FacebookError:
                real = ""
            if real:
                found += 1
                r.update(ok=True, post_id=real, full=f"{r['page_id']}_{real}",
                         url=facebook.post_url(r["page_id"], real), text="✓ Fixed (was a video ID)")
            else:
                r.update(ok=False, text=f"✕ {message}")
        missing = len(rows) - found
        return {"rows": rows, "bad": bad, "msg": f"{found} of {len(rows)} posts found on Facebook."
                + (f" {missing} not found: check those IDs." if missing else " All good ✓")}

    def sc_check(self, text: str) -> dict:
        """Sir's message -> the posts it is about, their live captions and what to fix. Changes nothing."""
        from ..errors import log_line
        from ..products import sir_check
        s = self.settings = Settings.load()
        try:
            items = sir_check.check(str(text), s.fb_pages)
        except facebook.FacebookError as exc:
            return {"ok": False, "msg": str(exc), "items": []}
        except Exception as exc:                     # noqa: BLE001
            log_line("sir check", repr(exc)[:300])
            return {"ok": False, "msg": "Something went wrong. Try again.", "items": []}
        if not items:
            return {"ok": False, "msg": "No sub ID, Shopee link or Reel link in that text.", "items": []}
        self._sir = {"text": str(text), "items": items}
        done = getattr(self, "_sir_ai", None)
        if done and done["text"] == str(text):       # checked again after a fix: keep what the AI said
            from ..products import sir_ai
            sir_ai.merge(items, done["ai"])
        return {"ok": True, "items": items, "reply": sir_check.reply(items), "msg": "",
                "ai": bool(done and done["text"] == str(text)), "other": done["ai"]["other"] if done and done["text"] == str(text) else []}

    def sc_delete(self, item: int, post: int, full: str) -> dict:
        """Delete one mismatched post from the list on screen. The page asks him first, every time."""
        from ..products import sir_check
        if self.poster.running:
            return {"ok": False, "msg": "Posting is running. Wait until it's done."}
        try:
            p = self._sir["items"][int(item)]["posts"][int(post)]
        except (AttributeError, IndexError, KeyError):
            p = {}
        if not full or p.get("full") != full:
            return {"ok": False, "msg": "The list changed. Check again."}
        r = sir_check.delete(Settings.load().fb_pages, p)
        if r["ok"]:
            self.history.add("Deleted a post from Facebook", f"{p.get('file') or p['full']}. This can't be undone",
                             [["Its caption", p.get("message", "")], ["Its sub ID", p.get("sub_id", "")]])
        return r

    def sc_ai(self) -> dict:
        """Let Gemini watch the videos and read the message that was just checked. Changes nothing on Facebook."""
        from ..products import sir_ai, sir_check
        now = getattr(self, "_sir", None)
        s = Settings.load()
        if not now:
            return {"ok": False, "msg": "Check the message first."}
        if not s.gemini_api_key:
            return {"ok": False, "msg": "To use AI, add your Gemini key in Settings."}
        folders = [Path(f) for f in dict.fromkeys([s.output_dir, *(p.get("folder") or "" for p in s.fb_pages)]) if f]
        self._sir_say = "AI is starting…"
        try:
            ai = sir_ai.read_with_limit(s.gemini_api_key, s.gemini_model, now["text"], now["items"], folders,
                                        lambda t: setattr(self, "_sir_say", t))
        except Exception as exc:                     # noqa: BLE001
            return {"ok": False, "msg": f"AI couldn't help this time ({str(exc)[:120]}). The check below still works."}
        self._sir_ai = {"text": now["text"], "ai": ai}
        sir_ai.merge(now["items"], ai)
        return {"ok": True, "items": now["items"], "reply": sir_check.reply(now["items"]), "other": ai["other"], "msg": ""}

    def sc_ai_state(self) -> str:
        return getattr(self, "_sir_say", "")

    def sc_fix(self, page_id: str, post: str, video_id: str, photo: bool, old: str, new: str) -> dict:
        from ..products import sir_check
        if self.poster.running:
            return {"ok": False, "msg": "Posting is running. Wait until it's done."}
        s = self.settings = Settings.load()
        r = sir_check.put_link(s.fb_pages, page_id, post, video_id, bool(photo), old, new)
        if r["ok"]:
            url = f"https://www.facebook.com/reel/{video_id}" if video_id and not photo else facebook.post_url(page_id, post)
            self.history.add("Changed the link on a post", f"{old} → {new}", [["Post link", url]],
                             {"type": "caption", "page_id": page_id, "post": post, "video_id": video_id, "photo": bool(photo),
                              "old": old, "new": new})
        return r

    def _check_pairs(self, pairs: list) -> dict:
        """Rows (link, sub ID) against the videos in every Page's folder."""
        import re
        from ..products import excel_check
        from ..products.sir_check import _parts
        s = self.settings = Settings.load()
        videos: dict[str, list[dict]] = {}
        for p in _ordered(s.fb_pages):
            code = re.sub(r"[^A-Za-z]", "", p.get("code") or "").upper()
            if not code:
                continue
            days = [_parts(x)[0] for _l, x in pairs if _parts(x)[1] == code]
            items = self._page_items(p, max(set(days), key=days.count) if days else self.engine.date)
            videos[code] = [{"path": i.saved_path, "sub_id": i.product.display_sub_id if i.product else "",
                             "name": i.product.name if i.product else "", "shop": i.product.shop if i.product else ""}
                            for i in items]
        return excel_check.check(pairs, videos, s.fb_pages)

    def x_check(self, links_text: str = "", subs_text: str = "", pick: bool = False, rows_in: list | None = None) -> dict:
        """Check what's in the File screen, or a saved Excel (``pick``)."""
        from itertools import zip_longest
        from ..errors import log_line
        from ..products import excel
        name = ""
        if rows_in:                                      # the same rows again, after something was checked
            pairs = [(str(l), str(x)) for l, x in rows_in]
        elif pick:
            picked = self._pick_xlsx(False)
            if not picked:
                return {"ok": False, "msg": ""}
            name = Path(picked[0]).name
            try:
                pairs = excel.read_rows(Path(picked[0]))
            except Exception as exc:                     # noqa: BLE001 — not a sheet, or damaged
                return {"ok": False, "msg": f"Couldn't read {name}: {exc}"}
        else:
            rows = [excel.tidy(l) for l in (links_text or "").splitlines()]     # empty rows count: links stay in place
            while rows and not rows[-1]:
                rows.pop()
            pairs = list(zip_longest(rows, excel.lines(subs_text), fillvalue=""))
        if not pairs:
            return {"ok": False, "msg": f"No rows with links in {name}." if name else "Paste links and sub IDs first."}
        try:
            return {"ok": True, "name": name, **self._check_pairs(pairs)}
        except Exception as exc:                         # noqa: BLE001
            log_line("excel check", repr(exc)[:300])
            return {"ok": False, "msg": f"The check didn't work: {exc}"}

    # ---- the real Shopee products: pages you open yourself, screenshots, photo comparison

    def x_products(self, rows: list) -> dict:
        """Start: open the first product this app doesn't know yet (in your Chrome); you go through the rest."""
        from ..products import chrome_profile, excel, link_book, product_book, shortener_bridge as bridge
        pairs = [(excel.tidy(str(l)), str(x)) for l, x in rows]
        links = [l for l, _x in pairs]
        self._pc = {"pairs": pairs, "phase": "pages", "msg": "", "stop": False}
        known, todo = product_book.info(links), {}
        book = link_book.load()
        for link in links:
            if not link or known.get(link, {}).get("real"):
                continue
            key, p = product_book.key_of(link, book)
            if p:                                        # a converted link of unknown origin is never opened
                todo.setdefault(key, {"item": key, "shop": p["shop"], "url": f"https://shopee.ph/product/{p['shop']}/{key}"})
        if not todo:
            self._compare_products()
            return {"ok": True, "open": 0}
        err = bridge.start()
        if err:
            return {"ok": False, "msg": err}
        bridge.on_product = product_book.save
        bridge.look_at(list(todo.values()))
        s = self.settings = Settings.load()
        ok, who = chrome_profile.open_url(s.shopee_chrome_email, next(iter(todo.values()))["url"])
        if not ok:
            bridge.look_at([])
            return {"ok": False, "msg": who}
        return {"ok": True, "open": len(todo)}

    def x_products_state(self) -> dict:
        from ..products import shortener_bridge as bridge
        pc = getattr(self, "_pc", None)
        if not pc:
            return {"phase": ""}
        pages = bridge.pages_state()
        if pc["phase"] == "pages" and pages["total"] and not pages["left"]:
            self._compare_products()
        return {"phase": pc["phase"], "msg": pc["msg"], **pages}

    def x_products_stop(self) -> bool:
        """Stop opening pages, or stop comparing. What was saved stays."""
        pc = getattr(self, "_pc", None)
        if pc and pc["phase"] == "pages":
            self._compare_products()
        elif pc:
            pc["stop"] = True
        return True

    def _compare_products(self) -> None:
        import threading
        from ..products import shortener_bridge as bridge
        pc = self._pc
        if pc["phase"] == "ai":
            return
        pc["phase"], pc["msg"] = "ai", "Comparing videos with Shopee's photos…"
        bridge.look_at([])

        def work() -> None:
            from ..products import product_ai, product_book
            from ..products.gemini import GeminiClient
            try:
                s = Settings.load()
                known, seen = product_book.info(l for l, _s in pc["pairs"]), product_book.verdicts()
                jobs: dict[str, list] = {}
                for r in self._check_pairs(pc["pairs"])["rows"]:
                    k = known.get(r["link"], {})
                    if r["path"] and k.get("real") and not seen.get(f"{product_book.video_key(r['path'])}@{k['item']}", {}).get("match"):
                        jobs.setdefault(k["item"], [k["name"], []])[1].append(Path(r["path"]))
                if not jobs:
                    pc["msg"] = ""
                elif not s.gemini_api_key:
                    pc["msg"] = "Add your Gemini key in Settings to compare the videos with Shopee's photos."
                else:
                    say = lambda t: pc.update(msg=t)
                    done, failed = product_ai.compare(GeminiClient(s.gemini_api_key, s.gemini_model, None),
                                                      [(k, t, v) for k, (t, v) in jobs.items()], say, lambda: pc["stop"])
                    left = sum(len(v) for _t, v in jobs.values()) - done
                    pc["msg"] = f"{left} video(s) couldn't be compared. Press Check products to try them again." if left else ""
            except Exception as exc:                     # noqa: BLE001
                from ..errors import log_line
                log_line("check products", repr(exc)[:300])
                pc["msg"] = f"The comparison stopped: {exc}"
            pc["phase"] = "done"
        threading.Thread(target=work, daemon=True).start()

    def x_shot(self, data_url: str) -> dict:
        """A pasted screenshot of a product page: Gemini reads the product and shop name; you confirm them."""
        import base64
        from ..products import product_ai
        from ..products.gemini import GeminiClient
        s = Settings.load()
        if not s.gemini_api_key:
            return {"ok": False, "msg": "Add your Gemini key in Settings first."}
        try:
            raw = base64.b64decode(str(data_url).split(",", 1)[1])
            return {"ok": True, **product_ai.read_screenshot(GeminiClient(s.gemini_api_key, s.gemini_model, None), raw)}
        except Exception as exc:                         # noqa: BLE001
            return {"ok": False, "msg": f"Couldn't read the screenshot: {exc}"}

    def x_shot_save(self, link: str, name: str, shop: str, data_url: str) -> dict:
        import base64
        from ..products import excel, product_book
        key, p = product_book.key_of(excel.tidy(link))
        if not key or not str(name).strip() or not str(shop).strip():
            return {"ok": False, "msg": "Fill in the product and the shop name."}
        product_book.save(key, p.get("shop", ""), name, shop, raw=base64.b64decode(str(data_url).split(",", 1)[1]))
        return {"ok": True}

    def x_fix(self, rows: list, numbers: list) -> dict:
        """Use the link the check suggested on these rows (and the shop that link belongs to). Returns the new rows."""
        pairs = [(str(l), str(x)) for l, x in rows]
        try:
            found = {r["n"]: r for r in self._check_pairs(pairs)["rows"]}
        except Exception as exc:                         # noqa: BLE001
            return {"ok": False, "msg": f"Couldn't change it: {exc}"}
        old, said = list(pairs), []
        for n in (int(x) for x in numbers):
            r = found.get(n)
            if not r or not r["fix"]:
                continue
            fix = r["fix"]
            if fix["sub_id"] != r["sub_id"] and r["path"] and not self._set_video_shop(r["code"], r["path"], fix["shop"]):
                continue
            pairs[n - 1] = (fix["link"], fix["sub_id"])
            said.append(f"{r['sub_id']} \u2192 {fix['sub_id']}" if fix["sub_id"] != r["sub_id"] else r["sub_id"])
        if not said:
            return {"ok": False, "msg": "Nothing was changed."}
        self.history.add(f"Fixed the link on {len(said)} row{'s' if len(said) > 1 else ''}", "; ".join(said[:3]),
                         [["Old links", "\n".join(l for l, _x in old)], ["Old sub IDs", "\n".join(x for _l, x in old)]],
                         again={"screen": "file", "links": "\n".join(l for l, _x in old), "subs": "\n".join(x for _l, x in old)})
        return {"ok": True, "rows": [list(p) for p in pairs], "changed": len(said)}

    def _set_video_shop(self, code: str, path: str, shop: str) -> bool:
        """The video keeps the shop its sub ID says, in the list and in the saved scans."""
        import re
        page = next((p for p in self.settings.fb_pages if re.sub(r"[^A-Za-z]", "", p.get("code") or "").upper() == code), None)
        item = next((i for i in self._page_items(page, self.engine.date) if i.saved_path == path and i.product), None) if page else None
        if not item:
            return False
        item.product.shop = shop
        scan_memory.remember([item])
        for i in self.engine.items:
            if i.product and i.saved_path and os.path.normcase(i.saved_path) == os.path.normcase(path):
                i.product.shop = shop
        return True

    def x_same_shop(self, key: str, tag: str) -> bool:
        from ..products import product_book
        product_book.same_shop(str(key), str(tag))
        return True

    def x_still(self, path: str) -> str:
        """A picture of a video in one of the Pages' folders."""
        folders = {Path(p["folder"]).resolve() for p in Settings.load().fb_pages if p.get("folder")}
        return self.engine.still_of(path) if path and Path(path).resolve().parent in folders else ""

    def x_play(self, path: str) -> bool:
        folders = {Path(p["folder"]).resolve() for p in Settings.load().fb_pages if p.get("folder")}
        return bool(path) and Path(path).resolve().parent in folders and self.open_path(path)

    def _excel_warnings(self, links: list[str], subs: list[str]) -> list[str]:
        from itertools import zip_longest
        from ..errors import log_line
        from ..products import excel_check
        try:
            return excel_check.summary(self._check_pairs(list(zip_longest(links, subs, fillvalue=""))))
        except Exception as exc:                     # noqa: BLE001 — a failed check must not block saving
            log_line("excel check", repr(exc)[:300])
            return []

    def t_posted_ids(self) -> str:
        return "\n".join(facebook.split_id(j.post_id)[1] for j in self.poster.jobs if j.post_id)

    def t_posts(self, day: str, page_id: str = "", sheet: str = "") -> dict:
        """Every post on a Page on one day (oldest first); with an Excel: in its row order, by link."""
        import re
        from ..products import excel
        from ..products.subid import shop_from_subid
        s = self.settings = Settings.load()
        try:
            when = dt.date.fromisoformat(str(day).strip())
        except ValueError:
            return {"ok": False, "msg": "Type the date like 2026-12-11."}
        if str(page_id) == "both":
            targets = [(p["id"], p.get("token"), p.get("name", "")) for p in _ordered(s.fb_pages) if p.get("token")]
        else:
            page = "".join(ch for ch in str(page_id or s.fb_page_id) if ch.isdigit())
            token = next((p.get("token") for p in s.fb_pages if p.get("id") == page and p.get("token")), None) or s.fb_token
            targets = [(page, token, next((p.get("name", "") for p in s.fb_pages if p.get("id") == page), ""))]
        if not targets or not all(t[0] and t[1] for t in targets):
            return {"ok": False, "msg": "Connect your Page first (Settings)."}
        posts = []
        try:
            for page, token, name in targets:
                posts += [{**p, "page_name": name} for p in facebook.FacebookClient(token, page).posts_on_day(page, when)]
        except facebook.FacebookError as exc:
            return {"ok": False, "msg": f"Couldn't get the posts: {exc}"}
        posts.sort(key=lambda p: p["created"])
        shared = {p["id"] for p in s.fb_pages if p.get("shared")}
        hidden = 0
        if shared and not sheet:                      # other people's posts must not end up in your ads rows
            mine = {facebook.split_id(e.get("post_id", ""))[1] for _p, e in facebook.all_posts()} - {""}
            keep = [p for p in posts if facebook.split_id(p["id"])[0] not in shared or facebook.split_id(p["id"])[1] in mine]
            hidden, posts = len(posts) - len(keep), keep

        def key(url: str) -> str:
            return url.strip().rstrip("/").split("?")[0].lower().replace("http://", "https://")

        out = []
        if sheet:
            try:
                rows = excel.read_rows(Path(sheet))
            except Exception as exc:
                return {"ok": False, "msg": f"Couldn't read the Excel file: {exc}"}
            by_link: dict = {}
            for post in posts:
                for url in re.findall(r"https?://\S+", post["message"]):
                    by_link.setdefault(key(url), post)
            for link, sub_id in rows:
                post = by_link.get(key(link)) if link else None
                out.append({**post, "sub_id": sub_id} if post else
                           {"id": "", "time": "", "link": "", "sub_id": sub_id, "page_name": "",
                            "message": f"NOT FOUND · {link or '(no link)'}\n{sub_id}"})
        else:
            out = [dict(p) for p in posts]
        rows_out = []
        for p in out:
            pid, post = facebook.split_id(p.get("id", "")) if p.get("id") else ("", "")
            shop = re.search(r"https?://\S+", p.get("message", ""))
            rows_out.append({"id": p.get("id", ""), "time": p.get("time", ""), "link": p.get("link", ""),
                             "page_name": p.get("page_name", ""),
                             "message": p.get("message", ""), "sub_id": p.get("sub_id", ""),
                             "shop": shop_from_subid(p.get("sub_id", "")),
                             "has_link": "http" in p.get("message", "").lower(),
                             "url": (p.get("link") or facebook.post_url(pid, post)) if p.get("id") else "",
                             "shop_link": shop.group(0) if shop else ""})
        return {"ok": True, "posts": rows_out, "excel": bool(sheet), "hidden": hidden}

    # ---------------------------------------------------------------- fill the day (IC)

    def _reload_fill_items(self) -> None:
        """The list keeps each video's product in memory: re-read the fill videos' saved scans (new date)."""
        e = self.engine
        with e._lock:
            for item in e.items:
                if item.saved_path and "_fill_" in Path(item.saved_path).name:
                    scan_memory.restore(item)
        e.refresh_subids()

    def f_info(self) -> dict:
        from ..products import fill
        s = self.settings = Settings.load()
        e = self.engine
        idle = not getattr(self, "_fill", {}).get("busy") and not e.downloader.is_running \
            and not e.drive_running and not e.scanner.is_running
        if idle and fill.keep_last(s):
            ic = fill.ic_page(s)
            if ic and Path(ic.get("folder") or "") == e.folder:
                e.scan_folder(str(e.folder))  # fill videos moved after the boss's: reload the list in order
        if idle and fill.redate(s, e.date):
            self._reload_fill_items()        # old-dated fill sub IDs were just moved to today's date
        c = fill.counts(s)
        c["ic"] = bool(fill.ic_page(s))
        c["redo"] = len(fill.to_redo(s))
        st = getattr(self, "_fill", None) or {}
        return {**c, **{k: st.get(k) for k in ("busy", "msg", "done", "result", "errors", "removed")}, "steps": st.get("total")}

    def f_redo(self) -> dict:
        """Swap today's fill videos for a new pick (the old ones go to _old videos)."""
        from ..products import fill
        s = self.settings = Settings.load()
        e = self.engine
        if self.poster.running or e.downloader.is_running or e.drive_running or e.scanner.is_running:
            return {**self.f_info(), "msg": "Wait for the download, scan or posting to finish first."}
        return self.f_run(len(fill.to_redo(s)), redo=True)

    def f_run(self, n: int, redo: bool = False) -> dict:
        from ..products import fill
        if getattr(self, "_fill", {}).get("busy"):
            return self.f_info()
        s = self.settings = Settings.load()
        n = max(0, min(60, int(n or 0)))      # past 30 is fine: some days are bigger
        if not n:
            return {**self.f_info(), "msg": "Pick how many to fill first."}
        self._fill = {"busy": True, "msg": "Ranking your IC Reels…", "done": 0, "total": n, "result": [], "errors": [], "removed": []}

        def progress(done, total, msg):
            if msg:
                self._fill.update(done=done, total=total, msg=msg)

        def work():
            from . import history as hist
            folders = self.history.folders()
            before, fills = hist.snapshot(folders), hist._fill_files()
            try:
                res = (fill.redo(s, progress, prefix=self.engine.date) if redo
                       else fill.run(s, n, progress, prefix=self.engine.date))
                ok = len(res["done"])
                rebuilt = sum(1 for d in res["done"] if not d.get("exact"))
                self.history.log_files(lambda m: (f"Swapped today's fills for {ok} new ones" if redo else f"Filled {ok} videos"),
                                       before, hist.snapshot(folders), fills, hist._fill_files(),
                                       only=lambda p: "_fill_" in p.lower(), detail="IC",
                                       copy=[["Sub IDs", "\n".join(d["sub_id"] for d in res["done"])]])
                note = (f" {rebuilt} had no saved sub ID, so it was rebuilt from the product (the link is still "
                        "the original).") if rebuilt else ""
                self._fill.update(busy=False, result=res["done"], errors=res["errors"], removed=res.get("removed") or [],
                                  msg=(f"Filled {ok} video(s) into the IC folder. Sub IDs and links are ready; "
                                       "Post to Pages adds them after the boss's IC rows." + note) if ok else
                                      ("Nothing filled. " + " ".join(res["errors"])))
                ic = fill.ic_page(Settings.load())
                if res.get("removed"):               # the swapped-out videos leave the list too
                    with self.engine._lock:
                        self.engine.items = [i for i in self.engine.items if not i.saved_path or Path(i.saved_path).is_file()]
                if ok and ic and Path(ic.get("folder") or "") == self.engine.folder:
                    self.engine._folder_first()          # show them in the Collect list
            except Exception as exc:
                from ..errors import log_exception
                log_exception(exc, "fill")
                self._fill.update(busy=False, msg=f"Fill stopped: {exc}", errors=[str(exc)])

        threading.Thread(target=work, daemon=True).start()
        return self.f_info()

    # ---------------------------------------------------------------- best videos to repost

    def b_run(self, days: int = 60, page_id: str = "", one_per_product: bool = True) -> dict:
        """Read the numbers of your posted Reels (background) and rank them. Poll with b_state()."""
        from ..products import best
        if getattr(self, "_best", {}).get("busy"):
            return self.b_state()
        s = self.settings = Settings.load()
        pages = [p for p in s.fb_pages if p.get("id") and (not page_id or p["id"] == page_id)]
        if not pages:
            return {"busy": False, "msg": "Connect your Pages first (Settings).", "rows": [], "error": True}
        self._best = {"busy": True, "msg": "Starting…", "done": 0, "total": 0, "rows": [], "errors": []}

        def progress(done, total, msg):
            self._best.update(done=done, total=total, msg=msg)

        def work():
            try:
                days_n = max(7, min(365, int(days or 60)))
                got = best.refresh(pages, days_n, progress)
                ranked = best.rank(pages, days_n, bool(one_per_product))
                n = len(ranked["rows"])
                msg = (f"Ranked {n} {'products' if one_per_product else 'Reels'} from {ranked['counted']} Reels "
                       f"(last {days_n} days).")
                if ranked["too_new"]:
                    msg += f" {ranked['too_new']} posted in the last 2 days are left out (still growing)."
                self._best.update(busy=False, rows=ranked["rows"], errors=got["errors"],
                                  msg=msg if n else "No Reels with numbers yet. " + " ".join(got["errors"]))
            except Exception as exc:
                from ..errors import log_exception
                log_exception(exc, "best videos")
                self._best.update(busy=False, msg=f"Couldn't rank the Reels: {exc}", error=True)

        threading.Thread(target=work, daemon=True).start()
        return self.b_state()

    def b_state(self) -> dict:
        b = getattr(self, "_best", None) or {"busy": False, "msg": "", "rows": []}
        out = {k: b.get(k) for k in ("busy", "msg", "done", "total", "rows", "errors", "error")}
        out["template"] = self.settings.fb_template or facebook.DEFAULT_TEMPLATE
        return out

    def b_download(self, index: int) -> dict:
        """Save that Reel into the Videos folder of the Page picked in the sidebar (next number)."""
        from ..products import best
        rows = (getattr(self, "_best", None) or {}).get("rows") or []
        if not 0 <= int(index) < len(rows):
            return {"ok": False, "msg": "Rank the videos first."}
        r = rows[int(index)]
        s = self.settings = Settings.load()
        src = next((p for p in s.fb_pages if p.get("id") == r["page_id"]), None)
        dest = next((p for p in s.fb_pages if p.get("id") == s.fb_page_id), None) or src
        if not src or not src.get("token"):
            return {"ok": False, "msg": "That Page isn't connected anymore."}
        folder = Path((dest or {}).get("folder") or s.output_dir)
        try:
            path = best.download(src["token"], src["id"], r["video_id"], folder, r["product"])
        except Exception as exc:
            return {"ok": False, "msg": f"Couldn't download it: {exc}"}
        return {"ok": True, "msg": f"Saved to {dest.get('name', 'your')} folder as {path.name}", "path": str(path)}

    def v_load(self, folder: str = "") -> dict:
        from ..products import cover
        path = Path(folder or self.engine.settings.output_dir)
        videos = facebook.video_files(path) if path.is_dir() else []
        return {"folder": str(path), "videos": [{"path": str(v), "name": v.name,
                                                  "covered": (path / cover.ORIGINALS / v.name).exists()} for v in videos]}

    def v_frame(self, video: str) -> str:
        import tempfile
        from ..products import cover
        try:
            out = cover.frame(Path(video), Path(tempfile.gettempdir()) / f"fba-cover-{Path(video).stem}.png")
            return _data_uri(out)
        except Exception as exc:
            self._cover["msg"], self._cover["cls"] = str(exc), "bad"
            return ""

    def v_cover(self, videos: list, boxes: list, style: str) -> dict:
        from ..products import cover
        if self._cover["busy"]:
            return self._cover
        if not videos:
            return {**self._cover, "msg": "Load a folder first.", "cls": "bad"}
        if not boxes:
            return {**self._cover, "msg": "Drag a box over the mark first.", "cls": "bad"}
        shapes = [cover.Box(float(b["x"]), float(b["y"]), float(b["w"]), float(b["h"])) for b in boxes]
        style = style if style in cover.STYLES else cover.STYLES[0]
        self._cover = {"busy": True, "msg": "Starting…", "cls": "run", "done": []}

        def work() -> None:
            failed = 0
            for n, video in enumerate(videos, 1):
                self._cover["msg"] = f"Covering {n}/{len(videos)}: {Path(video).name}…"
                try:
                    cover.cover(Path(video), shapes, style)
                    self._cover["done"].append(video)
                except Exception as exc:
                    failed += 1
                    self._cover["msg"] = f"{Path(video).name}: {exc}"
            self._cover.update(busy=False, cls="bad" if failed else "ok",
                               msg=f"Done: {len(videos) - failed} covered" + (f", {failed} failed." if failed else
                                   '. Originals are in the "originals" folder.'))

        threading.Thread(target=work, daemon=True).start()
        return self._cover

    def v_status(self) -> dict:
        return self._cover

    def v_restore(self, video: str) -> bool:
        from ..products import cover
        return bool(cover.restore(Path(video)))

    # -------------------------------------------------------------- boss file

    def x_info(self) -> dict:
        e = self.engine
        e.reload_settings()
        from ..products import fill
        skip = fill.today_subids()   # fill videos come in with the "Add fill" button, with their links
        subids = "\n".join(x for x in e.all_subids().splitlines() if x not in skip)
        from ..products import photo_posts       # sir's Drive folders carry each product's link: fill those in too
        links = [photo_posts.info(i.saved_path).get("link", "") if i.saved_path else ""
                 for i in e.items if i.product and i.product.display_sub_id and i.product.display_sub_id not in skip]
        return {"name": f"{e.date}{e.settings.subid_code}", "subids": subids, "folder": e.settings.output_dir,
                "links": "\n".join(links) if any(links) else ""}

    def x_other(self) -> dict:
        """The other Pages' sub IDs (all of them, IC and DT first), each from its videos folder in video order."""
        s = self.settings = Settings.load()
        others = [self._page_subids(p) for p in _ordered(s.fb_pages) if p.get("id") != s.fb_page_id]
        if not others:
            return {"code": "", "subids": [], "msg": "Only one Page is connected.", "pages": []}
        full = [o for o in others if o["subids"]]
        links = [l for o in full for l in (o["links"] or [""] * len(o["subids"]))]
        return {"code": " + ".join(o["code"] for o in full or others), "subids": [x for o in full for x in o["subids"]],
                "links": links if any(links) else [], "msg": " ".join(o["msg"] for o in others if o["msg"]),
                "pages": [{"code": o["code"], "subids": o["subids"]} for o in others]}

    def _page_items(self, other: dict, prefix: str) -> list:
        """The videos in a Page's folder with their saved scans and sub IDs."""
        folder = Path(other.get("folder") or "")
        if not other.get("folder") or not folder.is_dir():
            return []
        from ..models import QueueItem, Status
        from ..products.subid import assign_subids, clean_code
        code = clean_code(other.get("code") or "")
        items = []
        for n, v in enumerate(facebook.post_files(folder), 1):
            item = QueueItem(index=n, url=v.as_uri(), status=Status.DONE, saved_path=str(v))
            scan_memory.restore(item)
            if item.product and item.product.custom_sub_id:
                # an own edit made under the wrong Page code (DEC21IC… in the DT folder): put the Page's code in
                item.product.custom_sub_id = re.sub(r"^([A-Za-z]{3}\d{1,2})[A-Z]+(?=[a-z0-9])", r"\1" + code,
                                                    item.product.custom_sub_id)
            items.append(item)
        assign_subids(items, code, prefix=prefix, single=bool(other.get("one_word")))
        return items

    def _page_subids(self, other: dict) -> dict:
        if not other.get("folder") or not Path(other["folder"]).is_dir():
            return {"code": other.get("code") or other.get("name", ""), "subids": [], "links": [],
                    "msg": f"Set {other.get('name')}'s videos folder in Settings."}
        items = self._page_items(other, self.engine.date)     # this Page's code, today's date
        subs = [i.product.display_sub_id if i.product else "" for i in items]
        missing = sum(1 for x in subs if not x)
        from ..products import photo_posts
        links = [photo_posts.info(i.saved_path).get("link", "") for i, x in zip(items, subs) if x]
        return {"code": other.get("code") or other.get("name", ""), "subids": [x for x in subs if x],
                "links": links if any(links) else [],
                "msg": f"{missing} {other.get('code')} video(s) have no sub ID yet: scan them first." if missing else ""}

    def x_fill(self) -> dict:
        """Today's fill videos as (link, sub ID), IC video order."""
        from ..products import fill
        rows = fill.today_rows(Settings.load(), self.engine.date)
        self._reload_fill_items()            # Collect / Sub IDs show the new dates too
        return {"rows": [{"link": l, "sub_id": sb} for l, sb in rows]}

    def x_create(self, links_text: str, subs_text: str, name: str, anyway: bool = False) -> dict:
        import webview
        from ..products import excel
        links, subs = excel.lines(links_text), excel.lines(subs_text)
        if not links and not subs:
            return {"ok": False, "msg": "Nothing to save yet: paste links and sub IDs first."}
        raw = [l.strip() for l in (links_text or "").splitlines()]
        while raw and not raw[-1]:
            raw.pop()
        gaps = [n for n, l in enumerate(raw, 1) if not l]
        if gaps:            # an empty row in the middle would shift every link after it onto the wrong sub ID
            return {"ok": False, "msg": f"Row {gaps[0]} has no link yet ({len(gaps)} empty). Paste links to fill them first."}
        warn = [] if anyway else self._excel_warnings(links, subs)
        if warn:
            return {"ok": False, "msg": "", "ask": "Check this before you send it to sir:\n\n" + "\n\n".join(warn) + "\n\nSave anyway?"}
        picked = self._window.create_file_dialog(webview.SAVE_DIALOG, directory=self.engine.settings.output_dir or "",
                                                 save_filename=excel.safe_filename(name),
                                                 file_types=("Excel file (*.xlsx)",)) if self._window else None
        path = picked if isinstance(picked, str) else (picked[0] if picked else "")
        if not path:
            return {"ok": False, "msg": ""}
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            rows = excel.build(links, subs, Path(path))
        except PermissionError:
            return {"ok": False, "msg": "Can't save: that file is open in Excel. Close it and try again."}
        except Exception as exc:
            return {"ok": False, "msg": f"Couldn't save: {exc}"}
        self.history.add(f"Saved {Path(path).name}", f"{rows} rows",
                         [["Sub IDs", "\n".join(subs)], ["Links", "\n".join(links)],
                          ["Links + sub IDs", "\n".join("\t".join(x) for x in zip(links, subs)) if len(links) == len(subs) else ""]],
                         again={"screen": "file", "links": "\n".join(links), "subs": "\n".join(subs)})
        return {"ok": True, "msg": f"Saved {rows} rows to {Path(path).name} ✓", "path": path}

    def _pick_xlsx(self, multiple: bool) -> list[str]:
        import webview
        if not self._window:
            return []
        picked = self._window.create_file_dialog(webview.OPEN_DIALOG, directory=self.engine.settings.output_dir or "",
                                                 allow_multiple=multiple, file_types=("Excel (*.xlsx)",))
        return list(picked or [])

    def x_shorten(self, links: list) -> dict:
        """Send raw links to the fba-dav shortener extension in your logged-in Chrome (Custom Link page)."""
        from ..products import chrome_profile, shortener_bridge as bridge
        from ..products import excel
        links = [excel.tidy(str(l)) for l in links if str(l).strip()]
        if not links:
            return {"ok": False, "msg": "No links to shorten (they're all s.shopee.ph already)."}
        err = bridge.start()
        if err:
            return {"ok": False, "msg": err}
        bridge.new_job(links)
        s = self.settings = Settings.load()
        ok, who = chrome_profile.open_url(s.shopee_chrome_email, chrome_profile.CUSTOM_LINK)
        if not ok:
            bridge.cancel()
            return {"ok": False, "msg": who}
        return {"ok": True, "msg": f"Opened Custom Link in Chrome ({who}). Shortening {len(links)} links…"}

    def x_shorten_state(self) -> dict:
        from ..products import shortener_bridge as bridge
        return bridge.state()

    def x_shorten_cancel(self) -> bool:
        from ..products import shortener_bridge as bridge
        bridge.cancel()
        return True

    def x_install_ext(self) -> dict:
        """One-time: write the extension, open its folder and Chrome's extensions page in the Shopee profile."""
        from ..products import chrome_profile, shortener_bridge as bridge
        folder = bridge.install_files()
        self.open_path(str(folder))
        s = self.settings = Settings.load()
        chrome_profile.open_url(s.shopee_chrome_email, "chrome://extensions/")
        return {"ok": True, "folder": str(folder),
                "msg": "In Chrome: turn on Developer mode (top right) → Load unpacked → pick the folder that just "
                       "opened (chrome-extension). Done once; after that Shorten links works by itself."}

    def open_path(self, path: str) -> bool:
        if path and os.path.exists(path):
            if sys.platform == "win32":
                os.startfile(path)   # noqa: S606 — the user's own file or folder
            return True
        return False

    def read_clipboard(self) -> str:
        """For the Paste buttons (Windows clipboard)."""
        if sys.platform != "win32":
            return ""
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"], capture_output=True,
                                 text=True, encoding="utf-8", timeout=10, creationflags=NO_WINDOW)
            return out.stdout or ""
        except Exception:
            return ""

    # --------------------------------------------------------------- settings

    def get_settings(self) -> dict:
        s = self.settings = Settings.load()
        key = s.gemini_api_key or ""
        return {"pages": [{"id": p["id"], "name": p["name"], "code": p.get("code", ""), "folder": p.get("folder", ""),
                           "connected": bool(p.get("token")), "shared": bool(p.get("shared"))} for p in _ordered(s.fb_pages)],
                "active": s.fb_page_id,
                "gemini": bool(key), "gemini_hint": (key[:4] + "…" + key[-4:]) if len(key) > 10 else "",
                "quality": s.quality, "numbered": s.numbered_filenames, "auto_scan": s.auto_scan,
                "output_dir": s.output_dir, "rate": int(s.pay_rate or 30), "ad_account": s.ad_account,
                "rate_other": int(s.pay_rate_other if s.pay_rate_other is not None else 20),
                "rate_photo": int(getattr(s, "pay_rate_photo", 10) if getattr(s, "pay_rate_photo", None) is not None else 10),
                "template": s.fb_template, "delay": _gap(s.fb_delay), "shopee_email": s.shopee_chrome_email,
                "chrome_profiles": [p["email"] for p in __import__("tiktok_downloader.products.chrome_profile",
                                    fromlist=["profiles"]).profiles() if p["email"]]}

    def save_settings(self, data: dict) -> dict:
        """Saves only the fields sent. Page code/folder edits are matched by Page id."""
        s = self.settings = Settings.load()
        if "quality" in data and data["quality"] in ("balanced", "max"):
            s.quality = data["quality"]
        for key, attr in (("numbered", "numbered_filenames"), ("auto_scan", "auto_scan")):
            if key in data:
                setattr(s, attr, bool(data[key]))
        if "rate" in data:
            s.pay_rate = max(0, int(data["rate"] or 0))
        if "rate_other" in data:
            s.pay_rate_other = max(0, int(data["rate_other"] or 0))
        if "rate_photo" in data and str(data["rate_photo"]).strip() != "":
            s.pay_rate_photo = max(0, int(data["rate_photo"] or 0))
        if "delay" in data:
            s.fb_delay = _gap(data["delay"])
        if "ad_account" in data:
            s.ad_account = str(data["ad_account"]).strip()
        if "template" in data:
            s.fb_template = str(data["template"])
        if "shopee_email" in data:
            s.shopee_chrome_email = str(data["shopee_email"]).strip().lower()
        warn = ""
        for edit in data.get("pages", []):
            page = next((p for p in s.fb_pages if p["id"] == edit.get("id")), None)
            if not page:
                continue
            others = [p for p in s.fb_pages if p is not page]
            if "shared" in edit:
                page["shared"] = bool(edit["shared"])
            if "code" in edit:                        # letters only: sub IDs are read as date + CODE + product
                code = re.sub(r"[^A-Za-z]", "", str(edit["code"])).upper()
                twin = next((p for p in others if code and (p.get("code") or "").upper() == code), None)
                if twin:
                    warn = f"{twin['name']} already uses {code}. Pick a different code."
                else:
                    page["code"] = code
            if "folder" in edit:
                same = lambda a, b: os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))
                twin = next((p for p in others if edit["folder"] and p.get("folder") and same(p["folder"], str(edit["folder"]))), None)
                if twin:                              # one folder for two Pages would post every video twice
                    warn = f"{twin['name']} already uses that folder. Each Page needs its own."
                else:
                    page["folder"] = str(edit["folder"])
            if page["id"] == s.fb_page_id:
                s.subid_code = page.get("code") or s.subid_code
                s.output_dir = page.get("folder") or s.output_dir
        s.save()
        return {**self.get_settings(), "warn": warn}

    def set_gemini_key(self, key: str) -> dict:
        key = str(key or "").strip()
        if key:
            s = self.settings = Settings.load()
            s.gemini_api_key = key
            s.save()
        return self.get_settings()

    def pick_folder(self, start: str = "") -> str:
        if not self._window:
            return ""
        import webview
        picked = self._window.create_file_dialog(webview.FOLDER_DIALOG, directory=start or "")
        return picked[0] if picked else ""

    def open_folder(self, path: str) -> bool:
        if path and os.path.isdir(path) and sys.platform == "win32":
            os.startfile(path)   # noqa: S606 — opens Explorer on the user's own folder
            return True
        return False

    # ------------------------------------------------------------------- misc

    def copy(self, text: str) -> bool:
        """Put text on the Windows clipboard and keep it in Logs."""
        ok = self._clip(text)
        if ok and str(text).strip() and ".ts.net" not in str(text):
            from .history import label_for
            self.history.add(f"Copied: {label_for(str(text))}", "", [["Copy again", str(text)]])
        return ok

    def _clip(self, text: str) -> bool:
        try:
            if sys.platform == "win32":
                subprocess.run(["clip"], input=str(text).encode("utf-16"), check=True, creationflags=NO_WINDOW)
            else:
                subprocess.run(["xclip", "-selection", "clipboard"], input=str(text).encode(), check=True)
            return True
        except Exception:
            return False

    # --------------------------------------------------------------- shortcut

    def make_shortcut(self) -> dict:
        """fba-dav shortcut on the Desktop and in the Start menu (pin it from there: Windows doesn't let
        apps pin themselves to the taskbar)."""
        if sys.platform != "win32":
            return {"ok": False, "msg": "Shortcuts are made on Windows only."}
        if getattr(sys, "frozen", False):
            target, args, icon = sys.executable, "", sys.executable
            workdir = str(Path(sys.executable).parent)
        else:
            main_py = Path(__file__).resolve().parents[2] / "main.py"
            exe = Path(sys.executable)
            pythonw = exe.with_name("pythonw.exe") if exe.name.lower() == "python.exe" else exe
            target, args, icon = str(pythonw), f'"{main_py}"', str(_asset("logo.ico"))
            workdir = str(main_py.parent)

        def ps(text: str) -> str:
            return text.replace("'", "''")

        script = (
            "$sh = New-Object -ComObject WScript.Shell; "
            "foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) { "
            "$s = $sh.CreateShortcut((Join-Path $dir 'fba-dav.lnk')); "
            f"$s.TargetPath = '{ps(target)}'; $s.Arguments = '{ps(args)}'; $s.WorkingDirectory = '{ps(workdir)}'; "
            f"$s.IconLocation = '{ps(icon)}'; $s.Description = 'fba-dav'; $s.Save() }}")
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                                 capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW)
            if out.returncode != 0:
                self.log(f"shortcut: {out.stderr[:300]}")
                return {"ok": False, "msg": "Couldn't make the shortcut (details in error.log)."}
        except Exception as exc:
            self.log(f"shortcut: {exc}")
            return {"ok": False, "msg": "Couldn't make the shortcut (details in error.log)."}
        return {"ok": True, "msg": "Shortcut added to your Desktop and Start menu ✓"}

    def first_run_shortcut(self) -> None:
        """The .exe adds its Desktop shortcut once, the first time it opens (later deleting it is respected)."""
        if sys.platform != "win32" or not getattr(sys, "frozen", False):
            return
        from . import profiles
        flag = profiles.ROOT / "shortcut_made.txt"
        if flag.exists():
            return
        if self.make_shortcut().get("ok"):
            try:
                flag.write_text(sys.executable, encoding="utf-8")
            except OSError:
                pass

    # ----------------------------------------------------------------- updates

    def check_update(self) -> dict | None:
        """A newer GitHub release, if there is one (same check the app always had)."""
        from .. import updates
        try:
            release = self._release = updates.newer_release()
        except Exception:
            return None
        if not release:
            return None
        return {"version": release.version, "label": "Update now" if updates.can_self_update(release) else "Download"}

    def start_update(self) -> dict:
        from .. import updates
        release = self._release
        if not release:
            return {"state": "none"}
        if not updates.can_self_update(release):
            import webbrowser
            webbrowser.open(release.page_url)     # running from source: get it from GitHub
            return {"state": "opened"}
        if self._update["state"] == "downloading":
            return self._update
        self._update = {"state": "downloading", "pct": 0}

        def progress(fraction: float) -> None:
            self._update["pct"] = int(fraction * 100)

        def work() -> None:
            from ..errors import log_exception
            try:
                new_exe = updates.download_update(release, progress)
            except Exception as exc:
                log_exception(exc, "self-update")
                self._update = {"state": "failed", "pct": 0}
                return
            self._update = {"state": "restarting", "pct": 100}
            updates.install_and_restart(new_exe)
            import threading as _t
            _t.Timer(0.5, lambda: os._exit(0)).start()

        import threading
        threading.Thread(target=work, daemon=True).start()
        return self._update

    def update_status(self) -> dict:
        return self._update

    def log(self, message: str) -> bool:
        """JavaScript errors from the new look go to error.log too."""
        from ..errors import log_line
        log_line("new look", str(message)[:500])
        return True

