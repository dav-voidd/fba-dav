"""Bridge between the web screens (index.html) and the app's Python code.

Every public method here can be called from JavaScript as ``pywebview.api.<name>(...)``.
They only read/write the same files the classic app uses (settings.json, facebook_posts.json,
sub_ids.txt), so connections, tokens and saved scans are shared.
"""

from __future__ import annotations

import base64
import datetime as dt
import os
import subprocess
import sys
from pathlib import Path

from .. import __app_name__, __version__
from ..config import Settings
from ..products import facebook, scan_memory, weekly
from ..products.subid import date_prefix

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


def _ordered(pages: list[dict]) -> list[dict]:
    """IC first, DT second, others after (same order as the draft)."""
    rank = {"IC": 0, "DT": 1}
    return sorted(pages, key=lambda p: (rank.get((p.get("code") or "").upper(), 2), p.get("name", "")))


def _folder_stats(page: dict, log: dict, today: str) -> dict:
    folder = Path(page.get("folder") or "")
    ok = bool(page.get("folder")) and folder.is_dir()
    videos = len(facebook.video_files(folder)) if ok else 0
    notes = scan_memory._read_note(folder) if ok else {}
    with_id = sum(1 for cols in notes.values() if cols[5])
    with_shop = sum(1 for cols in notes.values() if cols[5] and cols[3])
    posted = sum(1 for e in log.values() if e.get("page_id") == page.get("id")
                 and e.get("posted_at", "")[:10] == today)
    return {"id": page.get("id", ""), "name": page.get("name", "?"), "code": page.get("code", ""),
            "folder": str(folder) if ok else "", "folder_name": folder.name if ok else "no folder",
            "videos": videos, "subids": with_id, "shops": with_shop, "posted_today": posted}


class Api:
    def __init__(self) -> None:
        self.settings = Settings.load()
        self._window = None          # set by run(), for the folder picker
        self._release = None
        self._update = {"state": "", "pct": 0}
        from .engine import Engine
        self.engine = Engine()

    def attach(self, window) -> None:
        self._window = window

    # ---------------------------------------------------------------- app info

    def info(self) -> dict:
        s = self.settings
        return {"name": __app_name__, "version": __version__, "logo": _data_uri(_asset("logo.png")),
                "pages": [{"id": p["id"], "name": p["name"], "code": p.get("code", ""), "folder": p.get("folder", "")}
                          for p in _ordered(s.fb_pages)],
                "active": s.fb_page_id, "rate": int(s.pay_rate or 30), "gemini": bool(s.gemini_api_key)}

    def stickers(self) -> list[str]:
        base = Path(os.environ.get("APPDATA") or Path.home()) / "TikTokDownloader" / "stickers"
        return [p.resolve().as_uri() for p in sorted(base.glob("*.png"))] if base.is_dir() else []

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

    def today(self, both: bool = False) -> dict:
        """Everything the Today screen shows, read from the Pages' folders and the posting log.
        ``both`` = the Both button: the next step and batch name cover every Page together."""
        self.settings = Settings.load()
        s = self.settings
        log = facebook.load_log()
        today = dt.date.today()
        pages = [_folder_stats(p, log, str(today)) for p in _ordered(s.fb_pages)]
        active = next((p for p in pages if p["id"] == s.fb_page_id), pages[0] if pages else None)
        if both and len(pages) > 1:
            active = {"id": "both", "name": "Both Pages", "code": "+".join(p["code"] or p["name"] for p in pages),
                      "folder": "", "folder_name": "both folders",
                      **{k: sum(p[k] for p in pages) for k in ("videos", "subids", "shops", "posted_today")}}

        code_of = {p.get("id"): (p.get("code") or p.get("name", "?")) for p in s.fb_pages}
        per_day: dict[str, dict[str, int]] = {}
        for entry in log.values():
            day = entry.get("posted_at", "")[:10]
            if day:
                key = code_of.get(entry.get("page_id"), "?")
                per_day.setdefault(day, {}).setdefault(key, 0)
                per_day[day][key] += 1
        recent = []
        for day in sorted(per_day, reverse=True)[:6]:
            try:
                label = dt.date.fromisoformat(day).strftime("%b%d").upper()
            except ValueError:
                label = day
            recent.append({"day": label, "parts": dict(sorted(per_day[day].items())),
                           "total": sum(per_day[day].values())})

        if not pages:
            step = {"n": 1, "title": "Connect your Facebook Pages", "detail": "Open Post to Pages → More → Page setup.",
                    "go": ["Open Post to Pages", "post"], "second": None}
        elif not active or not active["videos"]:
            step = {"n": 1, "title": "Get today's videos",
                    "detail": f"{active['name'] if active else 'This Page'}'s folder has no videos yet. "
                              "Paste TikTok links or Google Drive folder links.",
                    "go": ["Collect videos", "collect"], "second": ["Google Drive", "gdrive"]}
        elif active["subids"] < active["videos"]:
            step = {"n": 2, "title": f"Scan {active['videos'] - active['subids']} video(s) with Gemini",
                    "detail": "Products get named, then every sub ID is made at once.",
                    "go": ["Open Sub IDs", "subids"], "second": None}
        elif active["shops"] < active["subids"]:
            step = {"n": 2, "title": f"Add shop names ({active['subids'] - active['shops']} missing)",
                    "detail": "Use Shops from list, or select rows and add a shop.",
                    "go": ["Open Sub IDs", "subids"], "second": None}
        elif active["posted_today"] < active["videos"]:
            step = {"n": 3, "title": "Send the boss file, then post",
                    "detail": f"{active['subids']} sub IDs ready in {active['folder_name']}. Make the Excel, then load "
                              "his converted file in Post to Pages.",
                    "go": ["Make the Excel", "excel"], "second": ["Post to Pages", "post"]}
        else:
            step = {"n": 5, "title": "All posted today", "detail": "Copy the rows for the ads sheet and check the count.",
                    "go": ["Report & pay", "report"], "second": None}

        return {"date": today.strftime("%A, %b %d").replace(" 0", " "),
                "batch": date_prefix() + (active["code"] if active else ""),
                "pages": pages, "active": active["id"] if active else "", "recent": recent, "step": step,
                "both": bool(both and len(pages) > 1)}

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
        rate = int(s.pay_rate or 30)
        today = dt.date.today()
        rows = []
        for day in days:
            c = counts.get(str(day), {})
            rows.append({"label": day.strftime("%b%d").upper(), "dow": day.strftime("%a").upper(),
                         "future": day > today, "today": day == today,
                         "parts": [{"code": codes[n], "n": c.get(n, 0)} for n in names], "total": sum(c.values())})
        total = sum(r["total"] for r in rows)
        per_page = [{"code": codes[n], "n": sum(counts.get(str(d), {}).get(n, 0) for d in days)} for n in names]
        return {"offset": offset, "range": f"{days[0].strftime('%a %b %d')} – {days[-1].strftime('%a %b %d')}",
                "days": rows, "per_page": per_page, "total": total, "rate": rate, "pay": total * rate,
                "source": source, "summary": weekly.summary(counts, days, names, rate)}

    def set_rate(self, rate: int) -> int:
        s = self.settings = Settings.load()
        s.pay_rate = max(0, int(rate))
        s.save()
        return s.pay_rate

    # -------------------------------------------------------- collect + sub IDs

    def c_state(self) -> dict:
        return self.engine.state()

    def c_add(self, text: str) -> dict:
        self.engine.add(text)
        return self.engine.state()

    def c_start(self) -> dict:
        return self.engine.start()

    def c_stop(self) -> dict:
        self.engine.stop()
        return self.engine.state()

    def c_retry(self) -> dict:
        return self.engine.retry_failed()

    def c_clear(self) -> dict:
        self.engine.clear()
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
        return self.engine.set_date(text, None if days_ahead is None else int(days_ahead))

    def s_code(self, code: str) -> dict:
        return self.engine.set_code(code)

    def s_shop(self, indexes: list, shop: str) -> dict:
        return self.engine.set_shop(indexes, shop)

    def s_shops_list(self, text: str, start_index=None) -> dict:
        return self.engine.shops_from_list(text, start_index)

    def s_edit(self, index: int, text: str) -> dict:
        return self.engine.edit_subid(index, text)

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

    # -------------------------------------------------------------- boss file

    def x_info(self) -> dict:
        e = self.engine
        e.reload_settings()
        return {"name": f"{e.date}{e.settings.subid_code}", "subids": e.all_subids(), "folder": e.settings.output_dir}

    def x_create(self, links_text: str, subs_text: str, name: str) -> dict:
        import webview
        from ..products import excel
        links, subs = excel.lines(links_text), excel.lines(subs_text)
        if not links and not subs:
            return {"ok": False, "msg": "Nothing to save yet: paste links and sub IDs first."}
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
        return {"ok": True, "msg": f"Saved {rows} rows to {Path(path).name} ✓", "path": path}

    def _pick_xlsx(self, multiple: bool) -> list[str]:
        import webview
        if not self._window:
            return []
        picked = self._window.create_file_dialog(webview.OPEN_DIALOG, directory=self.engine.settings.output_dir or "",
                                                 allow_multiple=multiple, file_types=("Excel (*.xlsx)",))
        return list(picked or [])

    @staticmethod
    def _parts(parts: dict) -> str:
        return " · ".join(f"{code} {n}" for code, n in parts.items()) + f" · total {sum(parts.values())}"

    def x_fuse(self) -> dict:
        from ..products import excel
        files = self._pick_xlsx(True)
        if not files:
            return {"ok": False, "msg": ""}
        paths = sorted((Path(f) for f in files), key=lambda p: p.name.upper())
        try:
            out, _total = excel.fuse(paths, paths[0].parent)
            _header, entries = excel.read_table(out)
            parts: dict[str, int] = {}
            for code in excel._codes(entries):
                parts[code or "?"] = parts.get(code or "?", 0) + 1
            return {"ok": True, "msg": f"Saved {out.name}: {self._parts(parts)} links", "folder": str(out.parent)}
        except Exception as exc:
            return {"ok": False, "msg": f"Couldn't fuse: {exc}"}

    def x_split(self) -> dict:
        from ..products import excel
        files = self._pick_xlsx(False)
        if not files:
            return {"ok": False, "msg": ""}
        path = Path(files[0])
        try:
            result = excel.split(path, path.parent)
            names = ", ".join(out.name for out, _n in result.values())
            return {"ok": True, "msg": f"Saved {names}: {self._parts({c: n for c, (_o, n) in result.items()})} links",
                    "folder": str(path.parent)}
        except Exception as exc:
            return {"ok": False, "msg": f"Couldn't split: {exc}"}

    def x_shortener(self) -> str:
        from ..products.console_helper import setup_page
        page = setup_page(Path(self.engine.settings.output_dir or Path.home()) / "fba-dav shortener setup.html")
        self.open_path(str(page))
        return "Drag the red button onto Chrome's bookmarks bar (once). Then on Custom Link: click it → paste links " \
               "(+ sub IDs) → Shorten → Copy result."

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
                           "connected": bool(p.get("token"))} for p in _ordered(s.fb_pages)],
                "active": s.fb_page_id,
                "gemini": bool(key), "gemini_hint": (key[:4] + "…" + key[-4:]) if len(key) > 10 else "",
                "quality": s.quality, "numbered": s.numbered_filenames, "auto_scan": s.auto_scan,
                "output_dir": s.output_dir, "rate": int(s.pay_rate or 30), "ad_account": s.ad_account,
                "template": s.fb_template, "delay": int(s.fb_delay or 30)}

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
        if "delay" in data:
            s.fb_delay = max(1, int(data["delay"] or 30))
        if "ad_account" in data:
            s.ad_account = str(data["ad_account"]).strip()
        if "template" in data:
            s.fb_template = str(data["template"])
        for edit in data.get("pages", []):
            page = next((p for p in s.fb_pages if p["id"] == edit.get("id")), None)
            if not page:
                continue
            if "code" in edit:
                page["code"] = "".join(ch for ch in str(edit["code"]) if ch.isalnum()).upper()
            if "folder" in edit:
                page["folder"] = str(edit["folder"])
            if page["id"] == s.fb_page_id:
                s.subid_code = page.get("code") or s.subid_code
                s.output_dir = page.get("folder") or s.output_dir
        s.save()
        return self.get_settings()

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
        """Put text on the Windows clipboard."""
        try:
            if sys.platform == "win32":
                subprocess.run(["clip"], input=str(text).encode("utf-16"), check=True, creationflags=NO_WINDOW)
            else:
                subprocess.run(["xclip", "-selection", "clipboard"], input=str(text).encode(), check=True)
            return True
        except Exception:
            return False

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

    def open_classic(self, screen: str = "") -> bool:
        """Screens not moved to the new look yet open in ONE classic window: if it's already open it switches
        to that tab and comes to the front (no new window each click)."""
        proc = getattr(self, "_classic", None)
        if proc is not None and proc.poll() is None:
            try:
                CLASSIC_CMD.parent.mkdir(parents=True, exist_ok=True)
                CLASSIC_CMD.write_text(screen, encoding="utf-8")
                return True
            except OSError:
                pass
        try:
            CLASSIC_CMD.unlink()
        except OSError:
            pass
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--classic", "--screen", screen]
        else:
            cmd = [sys.executable, str(Path(__file__).resolve().parents[2] / "main.py"), "--classic", "--screen", screen]
        self._classic = subprocess.Popen(cmd, creationflags=NO_WINDOW)
        return True
