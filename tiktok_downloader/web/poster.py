"""Post to Pages in the new-look window: the same posting logic the classic Facebook tab had, without tkinter.

Safety rules kept exactly as before:
- a links file without a "Convert Link" column with links is refused (nothing is posted);
- only links from the converted column are used; a video without one is never posted;
- rows are routed by their sub ID code (IC rows -> the IC Page, DT rows -> the DT Page);
- videos already in the posting log show as posted and are never posted twice;
- the order check compares each video's saved scan with its Excel row.
"""

from __future__ import annotations

import datetime as dt
import re
import threading
from concurrent.futures import ThreadPoolExecutor
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Settings
from ..errors import log_line
from ..models import QueueItem, Status
from ..products import photo_posts
from ..products import excel, facebook, scan_memory
from ..products.gemini import nice_names
from ..products.subid import caption_name, slug_from_subid, split_known, split_words

GUIDE = ("Tokens that don't expire, for all your Pages at once: 1) Graph API Explorer → pick your app → "
         "'User Token' with pages_show_list, pages_read_engagement, pages_manage_posts, pages_manage_engagement "
         "→ Generate Access Token. 2) Click the blue (i) next to the token → Open in Access Token Tool → "
         "Extend Access Token → copy the new long token. 3) Paste it here and click Connect.")


MIN_GAP = 15   # seconds from one Reel to the next on ONE Page: never faster than this
DEFAULT_GAP = 30  # used until you set another number (about the pace of posting by hand)
START_GAP = 4  # seconds between the first Reels of different Pages


@dataclass
class Job:
    video: Path
    link: str
    sub_id: str
    product: str
    post_id: str = ""
    state: str = "waiting"   # waiting | working | done | failed
    video_id: str = ""
    page_id: str = ""
    token: str = ""
    page_name: str = ""
    caption: str = ""
    match: str = ""
    match_cls: str = "wait"
    text: str = "Waiting"
    text_cls: str = "wait"
    url: str = ""
    row: int = 0             # its place in the Excel (shown and posted in this order)
    extra: dict = field(default_factory=dict)


def gap_of(seconds) -> int:
    """Seconds between two Reels on one Page. Small numbers saved by older versions meant something else (an extra
    wait on top of the fixed minute), so they become the default."""
    try:
        n = int(seconds or 0)
    except (TypeError, ValueError):
        n = 0
    return min(n, 3600) if n >= MIN_GAP else DEFAULT_GAP


class Poster:
    def __init__(self, engine) -> None:
        self.engine = engine                      # for product names from the scan
        self.settings = Settings.load()
        self.jobs: list[Job] = []
        self.routing = ""
        self.running = False
        self.runs = 0                             # how many times posting started (phone notifications)
        self.uneven: list[str] = []               # Pages whose files and links don't add up
        self._stop = threading.Event()
        self.status, self.status_cls = "Pick the converted links file from your boss, then Load.", "wait"
        self.folder = self.settings.output_dir
        self.sheet = ""
        self.template = self.settings.fb_template or facebook.DEFAULT_TEMPLATE
        self._warned = False
        self.log = self.log_run = self.log_load = lambda *a, **k: None      # set by the app: writes to Logs
        self._pending: dict = {}                  # plans waiting for a yes (update links / delete)

    # ------------------------------------------------------------------ helpers

    def _caption_for(self, video: Path, link: str, product: str) -> str:
        """A photo post keeps sir's ready-made caption (his link swapped for the converted one); Reels use the template."""
        if photo_posts.is_image(video):
            ready = photo_posts.info(video).get("caption", "")
            if ready:
                return photo_posts.with_link(ready, link)
        return facebook.caption(self.template, link, product)

    def _say(self, text: str, cls: str = "wait") -> None:
        self.status, self.status_cls = text, cls

    def reload(self) -> None:
        self.settings = Settings.load()

    def _active(self) -> dict | None:
        return next((p for p in self.settings.fb_pages if p["id"] == self.settings.fb_page_id), None)

    def video_names(self) -> dict:
        """Captions name the product each VIDEO shows (its own saved scan), not the Excel row's sub ID. For a file
        whose sub IDs were made in the wrong order while the links follow the videos. Links and sub IDs stay as
        converted."""
        if self.running:
            return self.state()
        fixed = 0
        for job in self.jobs:
            if job.state == "done":
                continue
            item = QueueItem(index=0, url="", status=Status.DONE, saved_path=str(job.video))
            if scan_memory.restore(item) and item.product.short_name:
                name = item.product.short_name.title()
                if name != job.product:
                    job.product = name
                    job.caption = self._caption_for(job.video, job.link, name)
                    fixed += 1
        self._refresh_ready()
        self._say(f"Captions now use each video's own product name ({fixed} changed). Links and sub IDs are "
                  "unchanged. Check a few captions, then Start posting.", "ok")
        return self.state()

    def _names(self) -> tuple[dict[str, str], dict[str, str]]:
        by_file, by_slug = {}, {}
        for item in self.engine.items:
            if item.product and item.saved_path:
                by_file[Path(item.saved_path).name.lower()] = item.product.short_name.title()
            if item.product and item.product.sub_id:
                by_slug[slug_from_subid(item.product.sub_id)] = item.product.short_name.title()
        return by_file, by_slug

    # ------------------------------------------------------------------ Pages / tokens

    def connect(self, token: str) -> dict:
        token = (token or "").strip()
        if not token:
            self._say("Paste a token first.", "bad")
            return self.state()
        s = self.settings = Settings.load()
        saved = {p["id"]: p for p in s.fb_pages}
        try:
            client = facebook.FacebookClient(token)
            kind, pages = client.token_pages()
            if kind == "page":
                one = client.connect()
                if s.fb_pages:                        # keep what works: this can't add another Page anyway
                    self._say(f"That token is only for {one.name}, so nothing changed. In Graph API Explorer, under "
                              "“User or Page”, pick User Token (not a Page name), then generate it again.", "bad")
                    return self.state()
                pages = [(one.id, one.name, token)]
            left = client.hours_left()
        except Exception as exc:
            message = str(exc) or "Couldn't connect."
            log_line("facebook connect failed", message[:300])
            self._say(message, "bad")
            return self.state()
        usable = [p for p in pages if p[2]]
        blocked = [p[1] for p in pages if not p[2]]
        if left is not None and left < 48:            # its Page tokens would die with it and replace good ones
            self._say(f"This token stops working in about {max(1, round(left))} hour(s), so nothing changed. Press the blue (i) → "
                      "Open in Access Token Tool → Extend Access Token, then paste the long one.", "bad")
            return self.state()
        if not usable:
            self._say((f"You can't post on {', '.join(blocked)} yet. Ask for content access on it." if blocked else
                       "This token has no Pages in it. Generate it again: add business_management and tick your Pages when Facebook asks."), "bad")
            return self.state()
        for page_id, name, page_token in usable:
            old = saved.get(page_id, {})
            s.fb_pages = [p for p in s.fb_pages if p.get("id") != page_id]
            s.fb_pages.append({"id": page_id, "name": name, "token": page_token, "code": old.get("code", ""),
                               "folder": old.get("folder", ""),
                               # a Page added later may have other people posting on it: only count your own posts
                               "shared": old.get("shared", bool(saved)),
                               "one_word": bool(old.get("one_word"))})
        ids = {p[0] for p in usable}
        keep = s.fb_page_id if s.fb_page_id in {p["id"] for p in s.fb_pages} else usable[0][0]
        page = next(p for p in s.fb_pages if p["id"] == keep)
        s.fb_token, s.fb_page_id, s.fb_page_name = page["token"], page["id"], page["name"]
        s.save()
        new = [n for i, n, _t in usable if i not in saved]
        missing = [p["name"] for i, p in saved.items() if i not in ids]
        note = f"Connected: {', '.join(n for _i, n, _t in usable)}."
        if saved:
            note += f" New: {', '.join(new)}. Set its code and folder above." if new else \
                " These were already connected. If you expected a new Page, generate the token again: add business_management and tick that Page when Facebook asks."
        if blocked:
            note += f" You can't post on {', '.join(blocked)} yet: ask for content access."
        if missing:
            note += f" Not in this token: {', '.join(missing)}. Next time tick all your Pages."
        self._say(note, "warn" if (saved and not new) or blocked or missing else "ok")
        return self.state()

    def remove_page(self, page_id: str) -> dict:
        if self.running:
            return self.state()
        s = self.settings = Settings.load()
        name = next((p["name"] for p in s.fb_pages if p["id"] == page_id), page_id)
        s.fb_pages = [p for p in s.fb_pages if p["id"] != page_id]
        if s.fb_page_id == page_id:
            if s.fb_pages:
                p = s.fb_pages[0]
                s.fb_token, s.fb_page_id, s.fb_page_name = p["token"], p["id"], p["name"]
            else:
                s.fb_token = s.fb_page_id = s.fb_page_name = ""
        s.save()
        self._say(f"Removed {name}.")
        return self.state()

    # ------------------------------------------------------------------ load

    def load(self, folder: str, sheet: str, template: str) -> dict:
        self.reload()
        if self.running:
            return self.state()
        folder_p, sheet_p = Path(folder or self.settings.output_dir), Path(sheet or "")
        self.folder, self.sheet = str(folder_p), str(sheet_p) if sheet else ""
        self.template = (template or "").strip() or facebook.DEFAULT_TEMPLATE
        self.jobs, self.routing, self.uneven = [], "", []
        if not folder_p.is_dir():
            self._say("Choose the folder with your numbered videos.", "bad")
            return self.state()
        if not sheet or not sheet_p.is_file():
            self._say("Choose the converted links Excel file from your boss.", "bad")
            return self.state()
        try:
            if not excel.has_converted_links(sheet_p):
                self._say(f"⛔ {sheet_p.name} is NOT a converted file (no “Convert Link” column with links). "
                          "Nothing will be posted. Choose the converted file from your boss.", "bad")
                return self.state()
            pairs = excel.read_rows(sheet_p)     # only the Convert Link column is used
        except Exception as exc:
            self._say(f"Couldn't read the Excel file: {exc}", "bad")
            return self.state()
        from ..products.subid import date_prefix
        sheet_day = excel._date([[sb] for _l, sb in pairs])
        def _folder_days() -> set:
            from ..products import scan_memory
            days = set()
            for pg in self.settings.fb_pages:
                if pg.get("folder") and Path(pg["folder"]).is_dir():
                    for cols in scan_memory._read_note(Path(pg["folder"])).values():
                        days.add(excel._date([[cols[5]]]))
            return days
        if sheet_day and sheet_day != date_prefix() and sheet_day not in _folder_days():   # e.g. after midnight: fine
            self._say(f"This Excel is for {sheet_day}, but no video in the folders is from {sheet_day}, so they "
                      "can't match. For an older day's ads rows use Tools → Post IDs by date: pick that date and Page, "
                      "choose this Excel, Get posts, then Copy ads rows.", "bad")
            self.jobs = []
            return self.state()
        from ..products import fill
        ic = fill.ic_page(self.settings)
        fill.keep_last(self.settings)
        fill.redate(self.settings)
        pairs, filled = fill.add_rows(pairs, Path(ic["folder"]) if ic and ic.get("folder") else None)
        self._filled = filled
        by_file, by_slug = self._names()
        s = self.settings
        active = self._active() or {"id": s.fb_page_id, "token": s.fb_token, "name": s.fb_page_name,
                                    "code": s.subid_code}
        if self._active() is not None and not active.get("folder"):
            active["folder"] = str(folder_p)
            s.save()
        groups: dict[str, list[tuple[str, str]]] = {}
        places: dict[str, list[int]] = {}
        for place, (link, sub_id) in enumerate(pairs, 1):
            groups.setdefault(excel.code_of(sub_id), []).append((link, sub_id))
            places.setdefault(excel.code_of(sub_id), []).append(place)
        own = (active.get("code") or "").upper()
        auto = len([c for c in groups if c]) > 1 or any(c and c != own for c in groups)
        plan: list[tuple[dict, Path, list[tuple[str, str]]]] = []
        if not auto:
            plan.append((active, folder_p, pairs))
        else:
            for code, rows in groups.items():
                page = next((p for p in s.fb_pages if (p.get("code") or "").upper() == code), None)
                if code and code == own:
                    page = active
                if page is None:
                    self._say(f"No Page has the code {code or '(none)'}. Set that Page's code in Settings first.", "bad")
                    return self.state()
                saved = (page.get("folder") or "").strip()
                where = folder_p if page is active else (Path(saved) if saved else None)
                if where is None or not where.is_dir():
                    self._say(f"Set {page['name']}'s videos folder in Settings once, then Load again.", "bad")
                    return self.state()
                plan.append((page, where, rows))
        counts, videos = [], []
        for page, where, rows in plan:
            page_videos = facebook.post_files(where)          # Reels and photo posts, in number order
            if auto and not page_videos:
                self._say(f"No videos found for {page['name']} in {where}. Check its folder in Settings.", "bad")
                self.jobs = []
                return self.state()
            videos += page_videos
            counts.append(f"{page['name']}: {len(page_videos)} videos / {len(rows)} links")
            if len(page_videos) != len(rows):
                self.uneven.append(f"{page['name']}: {len(page_videos)} files in the folder but {len(rows)} links")
            for i, video in enumerate(page_videos):
                link, sub_id = rows[i] if i < len(rows) else ("", "")
                slug = slug_from_subid(sub_id)
                name = by_slug.get(slug) or (by_file.get(video.name.lower(), "") if not sub_id else "")
                place = (places.get(excel.code_of(sub_id), []) if auto else range(1, len(rows) + 1)) if i < len(rows) else []
                self.jobs.append(Job(video, link, sub_id, caption_name(sub_id, name), page_id=page["id"],
                                     row=place[i] if i < len(place) else len(pairs) + 1 + i,
                                     token=page.get("token", ""), page_name=page.get("name", "")))
        self.routing = "  ·  ".join(counts) if auto else ""
        self.jobs.sort(key=lambda job: job.row)          # shown and posted in the Excel's order
        s.fb_template = self.template
        s.save()
        from ..products import photo_posts
        for job in self.jobs:
            job.caption = self._caption_for(job.video, job.link, job.product)
        matched, wrong, unknown = self._check_order()
        note = "" if len(videos) == len(pairs) else f"  ⚠ {len(videos)} videos but {len(pairs)} links: check the order."
        if self.routing:
            note = f"  Auto Pages → {self.routing}." + note
        if wrong:
            note += f"  ⚠ {wrong} video(s) don't match their Excel row (red)."
        elif matched and not unknown:
            note += f"  ✓ All {matched} videos match their Excel rows."
        elif matched:
            note += f"  ✓ {matched} match, {unknown} couldn't be checked (no saved sub ID)."
        missing = sum(1 for j in self.jobs if not j.product)
        hint = f"  {missing} without a product name: type it in the caption." if missing else ""
        if getattr(self, "_filled", 0):
            hint += f"  {self._filled} fill video(s) added after the IC rows (links from the old posts)."
        self._say(f"{len(self.jobs)} videos loaded. Check the captions, then Start posting.{note}{hint}",
                  "bad" if "⚠" in note else ("ok" if "✓" in note else "wait"))
        self._restore_posted()
        self._refresh_ready()
        self._name_missing()
        self.log_load(self.sheet, len(self.jobs))
        return self.state()

    def _check_order(self) -> tuple[int, int, int]:
        from ..products.scan_memory import _read_note
        from ..products.shorten import name_fits
        notes: dict[Path, dict] = {}
        info = []
        for job in self.jobs:
            saved = notes.setdefault(job.video.parent, _read_note(job.video.parent))
            cols = saved.get(job.video.name.lower())
            slug = slug_from_subid(job.sub_id)
            if not cols or not slug:
                info.append((slug, "", "?"))
                continue
            name, scan_slug = cols[1], slug_from_subid(cols[5])
            words = [w for w in re.findall(r"[a-z]+", f"{name} {cols[2]}".lower()) if len(w) >= 4]
            fits = (slug == scan_slug or slug in re.findall(r"[a-z0-9]+", f"{name} {cols[2]}".lower())   # "oil", "set"
                    or name_fits(slug, name) or name_fits(slug, scan_slug) or name_fits(scan_slug, slug)
                    or any(w in slug for w in words))
            info.append((slug, name, "ok" if fits else "no"))
        matched = wrong = unknown = 0
        for i, job in enumerate(self.jobs):
            slug, name, verdict = info[i]
            where = f"→ {job.page_name}  " if self.routing else ""
            if verdict == "?":
                unknown += 1
                job.match, job.match_cls = f"{where}? can't check", "wait"
            elif verdict == "ok":
                matched += 1
                job.match, job.match_cls = f"{where}✓ {job.sub_id}", "ok"
            else:
                mine = [j for j, x in enumerate(self.jobs) if x.page_id == job.page_id]   # compare within the Page
                at = mine.index(i)
                near = mine[max(0, at - 1):at] + mine[at + 1:at + 2]
                same = [info[j][2] for j in near if info[j][0] == slug and info[j][2] != "?"]
                if same and all(v == "ok" for v in same):
                    matched += 1
                    job.match, job.match_cls = f"{where}≈ probably {job.sub_id} (scan saw “{name[:40]}”)", "warn"
                else:
                    wrong += 1
                    job.match, job.match_cls = f"{where}✕ video looks like “{name[:40]}”, row is {slug}: check it", "bad"
        return matched, wrong, unknown

    def _restore_posted(self) -> None:
        log = facebook.load_log()
        earlier = 0
        for job in self.jobs:
            entry = facebook.posted_entry(log, job.video)
            if not entry:
                continue
            earlier += 1
            job.state, job.video_id, job.post_id = "done", entry.get("video_id", ""), entry.get("post_id", "")
            if job.post_id:
                number = facebook.split_id(job.post_id)[1]
                job.url = facebook.post_url(entry.get("page_id") or self.settings.fb_page_id, number)
                job.text, job.text_cls = f"✓ Posted earlier · {number}", "ok"
            else:
                job.url = f"https://www.facebook.com/reel/{job.video_id}"
                job.text, job.text_cls = "✓ Posted earlier · post ID pending (press Fix post IDs)", "warn"
        if earlier:
            self._say(f"{earlier} of these were already posted (they won't be posted again).")

    def _name_missing(self) -> None:
        missing = {slug_from_subid(j.sub_id) for j in self.jobs if not j.product and j.sub_id}
        missing.discard("")
        if not missing:
            return
        key = self.settings.gemini_api_key
        self._say(f"Making product names for {len(missing)} sub ID(s)…")

        def work() -> None:
            names = {slug: split_known(slug) for slug in missing}
            unknown = sorted(slug for slug, name in names.items() if not name)
            if unknown and key:
                try:
                    names.update({k: v for k, v in nice_names(key, unknown).items() if v})
                except Exception as exc:
                    log_line("gemini names failed", str(exc)[:300])
            for slug in missing:
                names[slug] = names.get(slug) or split_words(slug)
            fixed = 0
            for job in self.jobs:
                name = caption_name(job.sub_id, names.get(slug_from_subid(job.sub_id), ""))
                if not job.product and name:
                    job.product = name
                    job.caption = self._caption_for(job.video, job.link, name)
                    fixed += 1
            self._refresh_ready()
            left = sum(1 for j in self.jobs if not j.product)
            self._say(f"{len(self.jobs)} videos loaded, {fixed} product names filled in."
                      + (f" {left} still without a name: type it in the caption." if left else
                         " Check the captions, then Start posting."), "bad" if left else "wait")

        threading.Thread(target=work, daemon=True).start()

    def set_caption(self, index: int, text: str) -> dict:
        if 0 <= int(index) < len(self.jobs):
            self.jobs[int(index)].caption = str(text).strip()
            self._refresh_ready()
        return self.state()

    def _ready(self, job: Job) -> bool:
        return bool(job.link) and not self._no_name(job)

    def _no_name(self, job: Job) -> bool:
        """The caption should have a product name under the link but doesn't (sir's ready-made captions never need one)."""
        if photo_posts.is_image(job.video) and photo_posts.info(job.video).get("caption"):
            return False
        return "{product}" in self.template and len(job.caption.splitlines()) < 2

    def _refresh_ready(self) -> None:
        if self.running:
            return
        for job in self.jobs:
            if job.state == "waiting":
                if not job.link:
                    job.text, job.text_cls = "⚠ no converted link", "bad"
                elif not self._ready(job):
                    job.text, job.text_cls = "⚠ add the product name", "warn"
                else:
                    job.text, job.text_cls = "Ready ✓", "ok"

    # ------------------------------------------------------------------ posting

    def start(self, delay: int, comment: bool, force: bool = False) -> dict:
        self.reload()
        s = self.settings
        token = s.fb_token
        if not token and not any(j.token for j in self.jobs):
            self._say("Connect your Page first (Settings → Add or reconnect a Page).", "bad")
            return self.state()
        if self.running or not self.jobs:
            return self.state()
        delay = gap_of(delay)
        s.fb_delay = delay
        s.save()
        if "{product}" in self.template:
            short = [i + 1 for i, j in enumerate(self.jobs) if j.state != "done" and self._no_name(j)]
            if short and not force:
                self._say(f"⚠ Video {', '.join(map(str, short[:8]))} has no product name in its caption. Type it in, "
                          "or press Start posting again to post anyway.", "bad")
                return {**self.state(), "confirm_short": True}
        captions = [j.caption for j in self.jobs]
        todo = [i for i, j in enumerate(self.jobs) if j.state != "done" and j.link.lower().startswith("http")]
        skipped = sum(1 for j in self.jobs if j.state != "done" and not j.link.lower().startswith("http"))
        if skipped:
            self._say(f"⚠ {skipped} video(s) have no converted link and will NOT be posted.", "warn")
        self.running = True
        self.runs += 1
        self._stop.clear()

        def finish(client: facebook.FacebookClient, job: Job, video_id: str, page_id: str, text: str) -> None:
            try:
                result = client.after_publish(video_id, text)
            except Exception as exc:     # published already: never mark it failed (that would re-post it)
                log_line("after publish failed", f"{job.video.name}: {exc}")
                job.text, job.text_cls = "✓ Posted · post ID pending (press Fix post IDs)", "warn"
                return
            job.post_id = result.post_id
            facebook.save_to_log(job.video, video_id, result.post_id, page_id)
            number = facebook.split_id(result.post_id)[1] if result.post_id else ""
            if number:
                job.url = facebook.post_url(page_id, number) if page_id else f"https://www.facebook.com/{number}"
            job.text = f"✓ Posted · {number}" if number else "✓ Posted · post ID pending"
            job.text_cls = "ok"
            if result.note:
                job.text, job.text_cls = f"{job.text} · ⚠ {result.note}", "warn"

        # One line of Reels per Page: each Page keeps its own order and its own pace, no Page waits for another.
        lines: dict[str, list[int]] = {}
        for i in todo:
            lines.setdefault(self.jobs[i].page_id or s.fb_page_id, []).append(i)
        left = {page: len(line) for page, line in lines.items()}
        after = ThreadPoolExecutor(max_workers=min(8, 1 + 2 * max(1, len(lines))))
        followups: list = []
        clients: dict[str, facebook.FacebookClient] = {}
        trouble: list[str] = []

        def progress() -> None:
            done = sum(1 for j in self.jobs if j.state == "done")
            text = f"Posted {done} of {len(self.jobs)}."
            longest = max(left.values(), default=0)
            if longest and not self._stop.is_set():
                pages = [f"{excel.code_of(self.jobs[line[0]].sub_id) or self.jobs[line[0]].page_name}: {left[page]} left"
                         for page, line in lines.items() if left[page]]
                minutes = max(1, round(longest * delay / 60))
                text += ("  " + " \u00b7 ".join(pages) if len(lines) > 1 else "") + f"  About {minutes} min left."
            if trouble:
                text += "  \u26a0 " + " ".join(trouble)
            self._say(text, "bad" if trouble else "run")

        def post_page(page: str, line: list[int], after_s: float) -> None:
            if after_s and self._stop.wait(after_s):       # don't start every Page in the same second
                return
            for n, i in enumerate(line):
                if self._stop.is_set():
                    return
                job = self.jobs[i]
                began = time.monotonic()
                job.state, job.text, job.text_cls = "working", "Starting\u2026", "run"
                stage = (lambda st, j=job: (setattr(j, "text", st), setattr(j, "text_cls", "run")))
                try:
                    client = clients.get(page) or clients.setdefault(page, facebook.FacebookClient(job.token or token, page))
                    if photo_posts.is_image(job.video):            # a photo post: published at once, no processing
                        stage("Posting the photo\u2026")
                        photo_id, post_id = client.publish_photo(job.video, captions[i])
                        job.state, job.video_id, job.post_id = "done", photo_id, post_id
                        facebook.save_to_log(job.video, photo_id, post_id, page)
                        number = facebook.split_id(post_id)[1] if post_id else photo_id
                        job.url = facebook.post_url(page, number) if page else f"https://www.facebook.com/{number}"
                        job.text, job.text_cls = f"\u2713 Posted photo \u00b7 {number}", "ok"
                    else:
                        video_id = client.publish_reel(job.video, captions[i], on_stage=stage)
                        # Published: log it NOW so it can never be posted twice, even if the app closes.
                        job.state, job.video_id = "done", video_id
                        facebook.save_to_log(job.video, video_id, "", page)
                        job.url = f"https://www.facebook.com/reel/{video_id}"
                        job.text, job.text_cls = "\u2713 Published \u00b7 Facebook is processing it\u2026", "ok"
                        # Processing + post ID + link comment run in the background; the next Reel doesn't wait.
                        followups.append(after.submit(finish, client, job, video_id, page, captions[i] if comment else ""))
                except facebook.FacebookError as exc:
                    if job.state != "done":
                        job.state, job.text, job.text_cls = "failed", f"\u2715 {exc}", "bad"
                    if "token" in str(exc).lower() or "permission" in str(exc).lower():
                        trouble.append(f"{job.page_name or 'Page'} stopped: {exc}")
                        left[page] = 0
                        return     # every next post on this Page would fail the same way; the other Pages go on
                except Exception as exc:
                    if job.state != "done":
                        job.state, job.text, job.text_cls = "failed", f"\u2715 {exc or 'unexpected error'}", "bad"
                    else:
                        log_line("after posting", f"{job.video.name}: {exc}")
                left[page] -= 1
                progress()
                if n < len(line) - 1:
                    # ``delay`` counts from the start of this Reel, so uploading and publishing are part of it.
                    if self._stop.wait(max(1, delay - (time.monotonic() - began))):
                        return

        def work() -> None:
            try:
                progress()
                workers = [threading.Thread(target=post_page, args=(page, line, n * START_GAP), daemon=True)
                           for n, (page, line) in enumerate(lines.items())]
                for w in workers:
                    w.start()
                for w in workers:
                    w.join()
                self._say("Waiting for Facebook to finish the last Reel(s) and comment the links\u2026", "run")
                for future in followups:
                    future.exception()
                after.shutdown(wait=True)
                for client in list(clients.values()):
                    self._fix_missing_ids(client)
            finally:
                self.running = False
            posted = [self.jobs[i] for i in todo if self.jobs[i].state == "done"]
            if posted:
                self.log_run(posted)
            done = sum(1 for j in self.jobs if j.state == "done")
            failed = sum(1 for j in self.jobs if j.state == "failed")
            self._say(f"Done: {done} posted" + (f", {failed} failed (press Start posting to retry them)" if failed else "")
                      + "." + ("  \u26a0 " + " ".join(trouble) if trouble else ""), "bad" if failed else "ok")

        threading.Thread(target=work, daemon=True).start()
        return self.state()

    def stop(self) -> dict:
        self._stop.set()
        self._say("Stopping after the video(s) being posted now…")
        return self.state()

    def _fix_missing_ids(self, client: "facebook.FacebookClient") -> int:
        fixed = 0
        for job in self.jobs:
            if job.state != "done" or job.post_id or not job.video_id:
                continue
            if job.page_id and client.page_id and job.page_id != client.page_id:
                continue
            try:
                post_id = client.find_post_id(job.video_id)
            except facebook.FacebookError:
                post_id = ""
            if post_id:
                job.post_id, fixed = post_id, fixed + 1
                page_id = job.page_id or self.settings.fb_page_id
                facebook.save_to_log(job.video, job.video_id, post_id, page_id)
                number = facebook.split_id(post_id)[1]
                job.url, job.text, job.text_cls = facebook.post_url(page_id, number), f"✓ Posted · {number}", "ok"
        return fixed

    def fix_post_ids(self) -> dict:
        self.reload()
        pending = [j for j in self.jobs if j.state == "done" and not j.post_id and j.video_id]
        if not pending:
            self._say("Every posted video already has its post ID ✓", "ok")
            return self.state()
        self._say(f"Getting {len(pending)} missing post ID(s) from Facebook…", "run")

        def work() -> None:
            pages = {(j.page_id or self.settings.fb_page_id): (j.token or self.settings.fb_token) for j in pending}
            fixed = sum(self._fix_missing_ids(facebook.FacebookClient(t, pid)) for pid, t in pages.items())
            left = len(pending) - fixed
            self._say(f"Fixed {fixed} post ID(s)." + (f" {left} still pending: try again in a few minutes." if left
                                                      else " ✓"), "warn" if left else "ok")

        threading.Thread(target=work, daemon=True).start()
        return self.state()

    # ------------------------------------------------------------------ copying

    def _excel_order(self) -> list[Job]:
        return sorted(self.jobs, key=lambda j: j.row)

    def ads_rows(self, account: str) -> dict:
        posted = [j for j in self._excel_order() if j.state == "done"]
        if not posted:
            self._say("Nothing posted in this list yet. Load the videos + links you posted first.", "bad")
            return {"text": "", "count": 0}
        s = self.settings = Settings.load()
        s.ad_account = (account or "").strip()
        s.save()
        lines, missing = [], 0
        for job in posted:
            page_id = job.page_id or s.fb_page_id
            page_name = job.page_name or s.fb_page_name
            post = facebook.split_id(job.post_id)[1] if job.post_id else ""
            if not post:
                missing += 1
            lines.append("\t".join([s.ad_account, page_name, job.sub_id, f"{page_id}_{post}" if post else ""]))
        self._say(f"Copied {len(lines)} rows (ad account · Page · sub ID · post ID). Click cell A of the first empty "
                  "row in the ads sheet and paste." + (f"  ⚠ {missing} post ID(s) still missing: press Fix post IDs "
                                                       "first." if missing else ""), "warn" if missing else "ok")
        return {"text": "\n".join(lines), "count": len(lines)}

    def post_ids(self) -> dict:
        ids = []
        for job in self._excel_order():
            if not job.post_id:
                ids.append("")
                continue
            page_id = job.page_id or self.settings.fb_page_id
            _, post = facebook.split_id(job.post_id)
            ids.append(f"{page_id}_{post}" if page_id else post)
        pending = sum(1 for j in self.jobs if j.state == "done" and not j.post_id)
        self._say(f"Copied {sum(1 for i in ids if i)} post IDs (pageid_postid), one per line in video order."
                  + (f" ⚠ {pending} still pending (blank lines): press Fix post IDs." if pending else ""),
                  "warn" if pending else "ok")
        return {"text": "\n".join(ids), "count": sum(1 for i in ids if i)}

    # ------------------------------------------------------------------ update links

    def update_links_plan(self, day: str = "") -> dict:
        """Step 1: what would be updated. Posted videos in this list if there are any; otherwise the posts of
        ``day`` from the posting log, paired with the loaded Excel rows in order (needs a yes)."""
        if self.running:
            return {"ok": False}
        jobs = [(i, j) for i, j in enumerate(self.jobs) if j.state == "done" and j.video_id and j.link]
        if jobs:
            self._pending["update"] = (jobs, {i: self.jobs[i].caption for i, _j in jobs})
            return {"ok": True, "ask": f"Update the caption and link comment of the {len(jobs)} posted Reels in this "
                                       "list to the captions shown? (No re-upload: views and likes stay.)"}
        if not self.sheet or not Path(self.sheet).is_file():
            self._say("Load the CORRECT converted Excel first, then press Update links.", "bad")
            return {"ok": False}
        if not day:
            return {"ok": False, "need_day": True}
        self.reload()
        s = self.settings
        page_id = s.fb_page_id
        log = facebook.load_log()
        posts = sorted(((v.get("posted_at", ""), k, v) for k, v in log.items()
                        if v.get("page_id") == page_id and v.get("posted_at", "").startswith(day.strip())
                        and v.get("video_id")), key=lambda t: t[0])
        try:
            pairs = [(l, sid) for l, sid in excel.read_rows(Path(self.sheet)) if l]
        except Exception as exc:
            self._say(f"Couldn't read the Excel file: {exc}", "bad")
            return {"ok": False}
        code = (self._active() or {}).get("code", "").upper()
        mine = [p for p in pairs if excel.code_of(p[1]) == code] or pairs
        if not posts or not mine:
            self._say(f"No posts on {s.fb_page_name} on {day}, or no rows in the Excel.", "bad")
            return {"ok": False}
        n = min(len(posts), len(mine))
        jobs, captions = [], {}
        for i in range(n):
            _when, path, entry = posts[i]
            link, sub_id = mine[i]
            job = Job(Path(path), link, sub_id, caption_name(sub_id, ""), post_id=entry.get("post_id", ""),
                      state="done", video_id=entry.get("video_id", ""), page_id=page_id, token=s.fb_token,
                      page_name=s.fb_page_name)
            jobs.append((i, job))
            captions[i] = self._caption_for(job.video, link, job.product)
        self._pending["update"] = (jobs, captions)
        return {"ok": True, "ask": f"{len(posts)} posts on {s.fb_page_name} on {day}, {len(mine)} rows in the Excel.\n\n"
                                   f"Update the first {n} posts, in posting order, with rows 1–{n}?\n"
                                   f"(First: {Path(posts[0][1]).name} → {mine[0][1]})"}

    def update_links_run(self) -> dict:
        plan = self._pending.pop("update", None)
        if not plan or self.running:
            return self.state()
        jobs, captions = plan
        token = self.settings.fb_token
        self.running = True

        def work() -> None:
            clients: dict[str, facebook.FacebookClient] = {}
            done = partial = 0
            for n, (i, job) in enumerate(jobs, 1):
                self._say(f"Updating links {n}/{len(jobs)}…", "run")
                page_id = job.page_id or self.settings.fb_page_id
                if page_id not in clients:
                    clients[page_id] = facebook.FacebookClient(job.token or token, page_id)
                try:
                    caption_ok, comments = clients[page_id].update_links(job.video_id, job.post_id, captions[i])
                except Exception as exc:
                    caption_ok, comments = False, 0
                    log_line("update links failed", f"{job.video.name}: {exc}")
                if caption_ok and comments:
                    done += 1
                    job.text, job.text_cls = "✓ Links updated (caption + comment)", "ok"
                else:
                    partial += 1
                    what = ("caption ✓" if caption_ok else "caption ✕") + (" · comment ✓" if comments else " · comment ✕")
                    log_line("update links partial", f"{job.video.name}: {what}")
                    job.text, job.text_cls = f"⚠ {what}: fix it on Facebook", "warn"
                time.sleep(2)
            self.running = False
            self.log(f"Updated the links on {done} posts", f"{partial} need a manual check" if partial else "",
                     [["New captions", "\n\n".join(captions[i] for i, _j in jobs)]])
            self._say(f"Links updated on {done} post(s)." + (f" {partial} need a manual check." if partial else " ✓"),
                      "warn" if partial else "ok")

        threading.Thread(target=work, daemon=True).start()
        return self.state()

    # ------------------------------------------------------------------ delete a wrong batch

    def delete_find(self, sheet: str, day: str) -> dict:
        """Step 1: posts on ``day`` whose caption has a link from the wrong Excel. Nothing is deleted here."""
        self.reload()
        s = self.settings
        try:
            when = dt.date.fromisoformat(day.strip())
            _h, entries = excel.read_table(Path(sheet))
        except Exception as exc:
            self._say(f"Couldn't use that: {exc}", "bad")
            return {"ok": False}
        links = {v.strip().rstrip("/") for row in entries for v in row if v.lower().startswith("http")}
        try:
            posts = facebook.FacebookClient(s.fb_token, s.fb_page_id).posts_on_day(s.fb_page_id, when)
        except Exception as exc:
            self._say(f"Couldn't read the Page's posts: {exc}", "bad")
            return {"ok": False}
        hits = [p for p in posts if any(link in p["message"] for link in links)]
        if not hits:
            self._say(f"None of the {len(posts)} posts on {s.fb_page_name} on {when} have links from {Path(sheet).name}.",
                      "warn")
            return {"ok": False}
        self._pending["delete"] = (hits, s.fb_token, s.fb_page_id)
        sample = "\n".join(f"{p['time']}  {p['message'].splitlines()[-1][:40]}" for p in hits[:12])
        more = f"\n… and {len(hits) - 12} more" if len(hits) > 12 else ""
        return {"ok": True, "ask": f"PERMANENTLY delete {len(hits)} of the {len(posts)} posts on {s.fb_page_name} on "
                                   f"{when}?\n(their captions have links from {Path(sheet).name})\n\n{sample}{more}\n\n"
                                   "This can't be undone."}

    def delete_run(self) -> dict:
        plan = self._pending.pop("delete", None)
        if not plan or self.running:
            return self.state()
        hits, token, page_id = plan
        self.running = True

        def work() -> None:
            client = facebook.FacebookClient(token, page_id)
            gone, failed = set(), 0
            for n, post in enumerate(hits, 1):
                self._say(f"Deleting {n}/{len(hits)}…", "run")
                try:
                    client.delete_post(post["id"])
                    gone.add(facebook.split_id(post["id"])[1])
                except Exception as exc:
                    failed += 1
                    log_line("delete post failed", f"{post['id']}: {str(exc)[:200]}")
                time.sleep(1.5)
            facebook.forget_posts(gone)
            self.running = False
            self.log(f"Deleted {len(gone)} posts from Facebook", "This can't be undone",
                     [["Their captions", "\n\n".join(p["message"] for p in hits if facebook.split_id(p["id"])[1] in gone)]])
            self._say(f"Deleted {len(gone)} post(s)." + (f" {failed} couldn't be deleted (see error log)." if failed
                                                         else " ✓ Those videos can be posted again."),
                      "warn" if failed else "ok")

        threading.Thread(target=work, daemon=True).start()
        return self.state()

    # ------------------------------------------------------------------ state

    def state(self) -> dict:
        total = len(self.jobs)
        done = sum(1 for j in self.jobs if j.state == "done")
        failed = sum(1 for j in self.jobs if j.state == "failed")
        ready = sum(1 for j in self.jobs if j.state == "waiting" and self._ready(j))
        groups = []
        seen: set[str] = set()
        rows = []
        place = {id(j): i for i, j in enumerate(self.jobs)}
        for j in self._excel_order():            # shown like the Excel; "i" stays the job's own number
            i = place[id(j)]
            if self.routing and j.page_id not in seen:       # once per Page
                seen.add(j.page_id)
                code = excel.code_of(j.sub_id) or "?"
                count = sum(1 for x in self.jobs if x.page_id == j.page_id)
                groups.append({"at": i, "text": f"{code} rows \u2192 {j.page_name} ({count} videos from {j.video.parent.name})"})
            rows.append({"i": i, "row": j.row, "video": j.video.name, "code": excel.code_of(j.sub_id), "sub_id": j.sub_id,
                         "link": j.link, "caption": j.caption, "match": j.match, "match_cls": j.match_cls,
                         "text": j.text, "cls": j.text_cls, "url": j.url, "state": j.state, "page": j.page_name})
        return {"rows": rows, "groups": groups, "status": self.status, "cls": self.status_cls,
                "running": self.running, "total": total, "done": done, "failed": failed, "ready": ready,
                "folder": self.folder, "sheet": self.sheet, "template": self.template,
                "delay": gap_of(self.settings.fb_delay), "ad_account": self.settings.ad_account,
                "connected": bool(self.settings.fb_token), "page": self.settings.fb_page_name}
