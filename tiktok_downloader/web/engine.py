"""The work behind Collect and Sub IDs in the new-look window: the same downloader, Drive, Gemini scanner
and sub ID code the classic window used, without any tkinter. The web page polls ``state()``."""

from __future__ import annotations

import base64
import re
import subprocess
import sys
import threading
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from ..config import Settings
from ..errors import log_exception
from ..downloader import assign_numbers, Downloader
from ..links import extract_links
from ..models import Quality, QueueItem, Status
from ..network import NO_INTERNET, has_internet
from ..products import renumber, gdrive, scan_memory, photo_posts, product_book, to_mp4
from ..products.facebook import post_files, video_files
from ..products.scanner import Scanner
from ..products.shopee import search_url
from ..products.subid import assign_subids, date_prefix

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
STAGE_TEXT = {"retry": "Gemini busy · retrying in a minute", "uploading": "Uploading to Gemini…", "uploaded": "Uploaded · waiting for Gemini",
              "analyzing": "Gemini is watching…"}


class _DownloadListener:
    def __init__(self, engine: "Engine") -> None:
        self.e = engine

    def on_item_started(self, item): self.e._changed(item)
    def on_item_info(self, item): self.e._changed(item)
    def on_item_progress(self, item): pass
    def on_item_finished(self, item): self.e._finished_one(item)
    def on_queue_progress(self, fraction): self.e.progress = fraction
    def on_all_finished(self, succeeded, failed): self.e._all_finished(succeeded, failed)


class _ScanListener:
    def __init__(self, engine: "Engine") -> None:
        self.e = engine

    def on_scan_item(self, item): self.e._scanned(item)
    def on_scan_progress(self, done, total): self.e.scan_progress = (done, total)
    def on_scan_finished(self, found, failed): self.e._scan_finished()
    def on_scan_status(self, message): self.e.scan_status = message
    def on_scan_model(self, model): pass


def facebook_log() -> dict:
    from ..products import facebook
    return facebook.load_log()


class Engine:
    def __init__(self) -> None:
        self.settings = Settings.load()
        self.items: list[QueueItem] = []
        self._next = 1
        self._lock = threading.RLock()
        self._auto_retries: dict[int, int] = {}
        self.downloader = Downloader(_DownloadListener(self))
        self.scanner = Scanner(_ScanListener(self))
        self.status, self.status_error = "", False
        self.progress = 0.0
        self.scan_progress = (0, 0)
        self.scan_status = ""
        self.date = date_prefix()
        # Google Drive
        self.drive_files: list[dict] = []     # {file, folder_n, folder_name, number, state, pct}
        self.drive_save: Path | None = None
        self.drive_running = False
        self._reading = False
        self._go = False                  # Download pressed and not finished: Drive folders read later start too
        self._drive_stop = threading.Event()
        self._still_cache: dict[str, str] = {}
        self.log = lambda *a, **k: None       # set by the app: writes to Logs
        self._logged_subs = ""

    # ------------------------------------------------------------------ helpers

    def _say(self, text: str, error: bool = False) -> None:
        self.status, self.status_error = text, error

    def reload_settings(self) -> None:
        self.settings = Settings.load()

    @property
    def folder(self) -> Path:
        return Path(self.settings.output_dir)

    # ------------------------------------------------------------------ adding links

    def add(self, text: str) -> dict:
        """TikTok links go in the list right away; Drive folder links are read in the background."""
        self.reload_settings()
        links = all_links = extract_links(text, keep_repeats=True)   # a link twice in the list = 2 rows, so 2 videos
        known = Counter(i.url for i in self.items)
        added = 0
        with self._lock:
            for item in self.items:                   # pasting a failed link again = try it again
                if item.url in links and item.status is Status.FAILED:
                    item.reset()
                    added += 1
            seen: Counter = Counter()
            for url in links:                             # in the list's order; pasting it again adds nothing
                seen[url] += 1
                if seen[url] > known[url]:
                    self.items.append(QueueItem(index=self._next, url=url))
                    self._next += 1
                    added += 1
            if len(links) != len(set(links)):
                links = list(dict.fromkeys(links))
        drive = gdrive.folder_links(text)
        files = gdrive.file_ids(text)
        if drive or files:
            threading.Thread(target=self._read_drive, args=(drive, files), daemon=True).start()
        if not links and not drive and not files:
            self._say("No TikTok or Google Drive links found in the box.", True)
        else:
            repeats = [u for u, n in Counter(all_links).items() if n > 1]
            names = ", ".join(sorted({"@" + u.split("/@")[1].split("/")[0] if "/@" in u else u[-19:] for u in repeats}))
            parts = ([f"Added {added} TikTok video(s)."] if links else []) + \
                    ([f"⚠ {len(repeats)} link(s) are in your list twice ({names}): each one is kept as its own "
                      "video, so the count matches your Excel."] if repeats else []) + \
                    ([f"Reading {len(drive)} Drive folder(s)…"] if drive else []) + \
                    ([f"Reading {len(files)} Drive video link(s)…"] if files else [])
            self._say(" ".join(parts), bool(repeats))
        return {"tiktok": added, "drive": len(drive)}

    def _read_drive(self, links: list[str], file_ids: list[str] | None = None) -> None:
        self._reading = True
        try:
            self._read_drive_now(links, file_ids)
        finally:
            self._reading = False

    def _read_drive_now(self, links: list[str], file_ids: list[str] | None = None) -> None:
        groups, errors = [], []
        extra: dict[str, dict] = {}                # Drive file ID -> caption / product link / folder (photo posts)
        for n, link in enumerate(links, 1):
            self._say(f"Reading Drive folder {n}/{len(links)}…")
            try:
                name, files = gdrive.list_folder(link)
                posts = gdrive.sort_files(files, "name")
                images = [f for f in posts if f.is_image]
                if images:                         # sir's product folder: 1 video + photos + ready-made captions
                    texts = [gdrive.fetch_text(c) for c in gdrive.captions(files)]
                    texts = [t for t in texts if t]
                    link_of = next((photo_posts.first_link(t) for t in texts if photo_posts.first_link(t)), "")
                    group = gdrive.folder_id(link)
                    for f in posts:
                        extra[f.id] = {"link": link_of, "group": group}
                    for k, f in enumerate(images):
                        if k < len(texts):
                            extra[f.id]["caption"] = texts[k]
                            extra[f.id]["link"] = photo_posts.first_link(texts[k]) or link_of
                    if len(texts) < len(images):
                        errors.append(f"#{n}: {len(images)} photos but {len(texts)} caption(s) — "
                                      "photos without one get the normal caption")
                groups.append((name or f"Folder {n}", posts, gdrive.folder_id(link)))
            except gdrive.DriveError as exc:
                errors.append(f"#{n}: {exc}")
        if file_ids:                               # single video links, in the order pasted
            self._say(f"Reading {len(file_ids)} Drive video link(s)…")
            groups.append(("Drive videos", [gdrive.file_info(i) for i in file_ids], ""))
        if not groups:
            self._say("Couldn't read any Drive folder. " + (errors[0] if errors else ""), True)
            return
        # always straight into the Page's videos folder, numbered with everything else (fill videos move after)
        save = self.folder
        files = [(f, n, name) for n, (name, fs, _id) in enumerate(groups, 1) for f in fs]
        if not files:
            self._say("No videos or photos found in those Drive links.", True)
            return
        number = gdrive.start_number(save, [f for f, _n, _name in files])
        if save == self.folder and self.settings.numbered_filenames:
            # Same number line as the TikTok links: they keep theirs (in list order), Drive goes after them,
            # even when Download was pressed before this folder finished reading.
            with self._lock:
                assign_numbers([i for i in self.items if i.status is Status.WAITING], self.folder)
                number = max([number] + [i.file_number + 1 for i in self.items if i.file_number])
        rows = []
        for f, n, name in files:
            have = gdrive.already_have(save, f)
            if have:                                   # an iPhone .mov saved by an older version
                have = to_mp4.convert(have)
                have = have if have.suffix.lower() not in to_mp4.OTHER else None
            shown = int(have.name.split("_", 1)[0]) if have and have.name.split("_", 1)[0].isdigit() else number
            if not have:
                number += 1
            x = extra.get(f.id, {})
            if have and x:
                photo_posts.remember(have, x.get("caption", ""), x.get("link", ""), x.get("group", ""))
            if have:
                product_book.remember_folder(have, groups[n - 1][2], name)
            rows.append({"file": f, "folder_n": n, "folder_name": name, "folder_id": groups[n - 1][2], "number": shown, "extra": x,
                         "state": "saved" if have else "waiting", "pct": 100 if have else 0, "error": ""})
        with self._lock:
            self.drive_files, self.drive_save = rows, save
        waiting = sum(1 for r in rows if r["state"] == "waiting")
        if waiting and self._go and not self.drive_running:      # Download was already pressed: start them too
            threading.Thread(target=self._download_drive, args=([r for r in rows if r["state"] == "waiting"],),
                             daemon=True).start()
        photos = sum(1 for r in rows if r["file"].is_image)
        self._say(f"{len(rows) - photos} Drive video(s)" + (f" + {photos} photo(s)" if photos else "")
                  + f" from {len(groups)} folder(s), {waiting} to download"
                  + (". " + " · ".join(errors) if errors else "."), bool(errors))

    # ------------------------------------------------------------------ downloading

    def _repair_numbers(self, folder: Path) -> None:
        """Two videos with the same number (an older version's bug): the later ones move to the end, in order."""
        if self.downloader.is_running or self.drive_running:
            return                       # files are still being written
        try:
            moved = renumber.fix(folder)
        except Exception as exc:
            log_exception(exc, "renumber")
            return
        if moved:
            with self._lock:             # the list's paths follow the files
                names = {str(folder / a).lower(): str(folder / b) for a, b in moved}
                for item in self.items:
                    if item.saved_path and item.saved_path.lower() in names:
                        item.saved_path = names[item.saved_path.lower()]
            first, last = moved[0][1][:3], moved[-1][1][:3]
            self._say(f"Fixed numbering: {len(moved)} video(s) had the same number as another one. "
                      f"They're now {first}–{last}, in order. Scans kept.", True)

    def _folder_first(self, folder: Path | None = None) -> list[QueueItem]:
        """Put the videos already in the folder (preloaded, Drive, earlier downloads) at the top of the list, in
        their 001_ number order, with their saved scans; links still to download come after them. Returns the
        folder videos that still need a Gemini scan."""
        folder = folder or self.folder
        if not self.drive_running:
            to_mp4.convert_folder(folder)
        self._repair_numbers(folder)
        videos = post_files(folder) if folder.is_dir() else []
        with self._lock:
            known = {str(Path(i.saved_path)).lower(): i for i in self.items if i.saved_path}
            ordered = []
            for video in videos:
                item = known.pop(str(video).lower(), None)
                if item is None:
                    item = QueueItem(index=0, url=video.as_uri(), status=Status.DONE, progress=1.0,
                                     title=video.stem, saved_path=str(video))
                    scan_memory.restore(item)
                ordered.append(item)
            in_folder = {id(i) for i in ordered}
            rest = [i for i in self.items if id(i) not in in_folder]
            self.items = ordered + rest
            for number, item in enumerate(self.items, 1):
                item.index = number
            self._next = len(self.items) + 1
        self.refresh_subids()
        return [i for i in ordered if not i.product and Path(i.saved_path).exists()]

    def start(self) -> dict:
        self.reload_settings()
        self._go = True
        unscanned = self._folder_first() if not self.downloader.is_running else []
        if unscanned and self.settings.auto_scan and self.settings.gemini_api_key:
            self.scan(items=unscanned, flush=False)      # the folder's own videos are scanned first
        pending = [i for i in self.items if i.status is Status.WAITING]
        drive_jobs = [r for r in self.drive_files if r["state"] in ("waiting", "failed")]
        if not pending and not drive_jobs and self._reading:
            self._say("Reading the Drive folders… they start downloading as soon as they're read.")
            return self.state()
        if not pending and not drive_jobs:
            self._go = False
            if unscanned and self.scanner.is_running:
                self.scanner.flush()
                self._say(f"Scanning {len(unscanned)} video(s) already in the folder…")
                return self.state()
            self._say("Nothing to download. Paste some links first.")
            return self.state()
        if not has_internet():
            self._say(NO_INTERNET, True)
            return self.state()
        if pending and drive_jobs and not self.downloader.is_running and not self.drive_running \
                and self.settings.numbered_filenames and self.drive_save == self.folder:
            # One number line for both, in list order: TikTok videos first, then the Drive videos after them
            # (each used to count from the folder on its own, so both started at the same number).
            assign_numbers(pending, self.folder)
            after = max(i.file_number or 0 for i in pending) + 1
            for row in self.drive_files:
                if row["state"] == "waiting":
                    row["number"], after = after, after + 1
        if pending and not self.downloader.is_running:
            self.progress = 0.0
            self._say(f"Downloading {len(pending)} TikTok video(s)…")
            self.downloader.start(pending, self.settings.output_dir, self.settings.numbered_filenames,
                                  Quality(self.settings.quality if self.settings.quality in ("balanced", "max")
                                          else "balanced"))
        if drive_jobs and not self.drive_running:
            threading.Thread(target=self._download_drive, args=(drive_jobs,), daemon=True).start()
        return self.state()

    def _download_drive(self, jobs: list[dict]) -> None:
        self.drive_running = True
        self._drive_stop.clear()
        folder = self.drive_save or self.folder
        failed = 0
        for row in jobs:
            if self._drive_stop.is_set():
                break
            row["state"], row["pct"] = "downloading", 0
            try:
                saved = gdrive.download(row["file"], folder / gdrive.numbered_name(row["number"], row["file"].name),
                                        lambda f, r=row: r.__setitem__("pct", int(f * 100)))
                saved = to_mp4.convert(saved)            # iPhone .mov files: the rest of the app reads .mp4
                if saved.suffix.lower() in to_mp4.OTHER:
                    raise gdrive.DriveError(f"downloaded, but {saved.suffix} couldn't be turned into .mp4")
                product_book.remember_folder(saved, row.get("folder_id", ""), row["folder_name"])
                x = row.get("extra") or {}
                if x:
                    photo_posts.remember(saved, x.get("caption", ""), x.get("link", ""), x.get("group", ""))
                row["state"], row["pct"] = "saved", 100
            except gdrive.DriveError as exc:
                failed += 1
                row["state"], row["error"] = "failed", str(exc)[:120]
        self.drive_running = False
        if not self.downloader.is_running:
            self._go = False
        if self._drive_stop.is_set():
            self._say("Drive download stopped.")
            return
        self.log(f"Downloaded {len(jobs) - failed} Drive files", folder.name + (f", {failed} failed" if failed else ""))
        self._say("Drive files saved." + (f" {failed} failed: press Download again to retry." if failed else ""),
                  bool(failed))
        if folder == self.folder:
            unscanned = self._folder_first(folder)         # in number order with what's already there
            if self.settings.auto_scan and unscanned:
                self.scan(items=unscanned, flush=not self.downloader.is_running)
        elif self.settings.auto_scan and not self.downloader.is_running:
            self.scan_folder(str(folder), replace=True)     # a folder's own subfolder: load it and scan

    def stop(self) -> None:
        self.downloader.stop()
        self._drive_stop.set()
        self._say("Stopping after the current video…")

    def retry_failed(self) -> dict:
        """Failed downloads go back in the queue (works while Gemini is still scanning the others).
        Failed scans are sent to Gemini again."""
        for item in self.items:
            if item.status is Status.FAILED:
                item.reset()
        state = self.start() if any(i.status is Status.WAITING for i in self.items) else self.state()
        if any(i.status is Status.DONE and not i.product and i.scan_error for i in self.items):
            state = self.scan()
        return state

    def clear(self) -> None:
        if self.downloader.is_running or self.scanner.is_running or self.drive_running:
            self._say("Stop the download/scan first.", True)
            return
        with self._lock:
            self.items, self._next = [], 1
            self.drive_files, self.drive_save = [], None
        self._say("List cleared. Videos on your PC are not deleted.")

    def _changed(self, item: QueueItem) -> None:
        if item.status is Status.DOWNLOADING:
            self._say(f"Downloading #{item.index:02d}" + (f" · @{item.post.author}" if item.post else "…"))

    def _finished_one(self, item: QueueItem) -> None:
        if item.status is Status.DONE and self.settings.auto_scan and self.settings.gemini_api_key:
            self.scan(items=[item], flush=False)          # upload while the rest downloads
        elif item.status is Status.FAILED:
            self._say(f"#{item.index:02d} failed: {(item.error or 'unknown error')[:100]}", True)

    def _all_finished(self, succeeded: int, failed: int) -> None:
        if getattr(self, "_again", False) and any(i.status is Status.WAITING for i in self.items):
            self._again = False           # videos shared from the phone while downloading: get them now
            self.start()
            return
        self._again = False
        self._go = self._reading          # Drive folders still being read: they start when they're read
        if not self.drive_running:
            self._folder_first()          # videos that finished late go back to their number's place
        self._say(f"Done. {succeeded} saved" + (f", {failed} failed. Press Retry failed." if failed else "."),
                  bool(failed))
        if succeeded:
            links = [i.url for i in self.items if i.url.startswith("http")]
            self.log(f"Downloaded {succeeded} video{'' if succeeded == 1 else 's'}", self.folder.name + (f", {failed} failed" if failed else ""),
                     [["Links", "\n".join(links)]])
        if self.settings.auto_scan and succeeded:
            self.scan()
        elif self.scanner.is_running:
            self.scanner.flush()                          # nothing new: scan the folder videos already queued

    # ------------------------------------------------------------------ scanning / sub IDs

    def scan(self, items: list[QueueItem] | None = None, flush: bool = True) -> dict:
        self.reload_settings()
        with self._lock:
            targets = [i for i in (items if items is not None else self.items)
                       if i.status is Status.DONE and not i.product and i.saved_path and Path(i.saved_path).exists()]
            if not targets:
                if flush and self.scanner.is_running:
                    self.scanner.flush()
                elif items is None:
                    self._say("Every downloaded video is already scanned.")
                return self.state()
            if not self.settings.gemini_api_key:
                self._say("Add your Gemini key in Settings to scan products.", True)
                return self.state()
            for item in targets:
                item.scan_error = None
            self.scanner.enqueue(targets, self.settings.gemini_api_key, self.settings.gemini_model, flush=flush)
        return self.state()

    def _scanned(self, item: QueueItem) -> None:
        if item.product and item.shop_hint and not item.product.shop:
            item.product.shop = item.shop_hint
        if item.scan_error and ("API key" in item.scan_error or item.scan_error == NO_INTERNET):
            self._say(item.scan_error, True)

    def _scan_finished(self) -> None:
        self.refresh_subids()
        self.remember()
        done = [i for i in self.items if i.status is Status.DONE]
        scanned = sum(1 for i in done if i.product)
        failed = sum(1 for i in done if i.scan_error)
        retry = [i for i in done if i.scan_error and not i.product and i.scan_error != NO_INTERNET
                 and "API key" not in i.scan_error and self._auto_retries.get(id(i), 0) < 2]
        if retry and self.settings.auto_scan:
            # Google busy/slow is usually over in a minute: try those again by themselves (twice at most).
            for item in retry:
                self._auto_retries[id(item)] = self._auto_retries.get(id(item), 0) + 1
                item.scan_stage = "retry"
            self.scan_status = ""
            self._say(f"Google's Gemini is busy. Retrying {len(retry)} failed scan(s) in 60s…", False)
            threading.Timer(60, lambda: self.scan(items=retry)).start()
            return
        if not self.downloader.is_running:
            subs = self.all_subids()
            if scanned and subs != self._logged_subs:
                self._logged_subs = subs
                self.log(f"Sub IDs ready: {scanned} of {len(done)}", self.folder.name, [["Sub IDs", subs]])
            self._say(f"Sub IDs ready: {scanned} of {len(done)}" + (f", {failed} failed" if failed else ""),
                      bool(failed and not scanned))
        self.scan_status = ""

    @property
    def one_word(self) -> bool:
        """This Page's sub IDs use one word for the product (DEC29LGcollagen1 instead of DEC29LGavocadocollagen1)."""
        s = self.settings
        return any(p.get("one_word") for p in s.fb_pages if p.get("id") == s.fb_page_id)

    def refresh_subids(self) -> None:
        if not self.scanner.is_running:
            assign_subids(self.items, self.settings.subid_code, prefix=self.date, single=self.one_word)

    def remember(self) -> None:
        scan_memory.remember(self.items)

    # ------------------------------------------------------------------ split posts between the Pages

    def split_plan(self) -> dict:
        """The posts in this Page's folder with a suggested Page each: IC, DT, IC, DT… (even)."""
        self.reload_settings()
        from .api import _ordered
        pages = [p for p in _ordered(self.settings.fb_pages) if p.get("folder")]
        posted = {k.replace("\\", "/").lower() for k in facebook_log()}
        files = [f for f in post_files(self.folder)
                 if str(f.resolve()).replace("\\", "/").lower() not in posted]
        rows = [{"name": f.name, "kind": "photo" if photo_posts.is_image(f) else "video",
                 "page": pages[k % len(pages)]["id"] if pages else ""} for k, f in enumerate(files)]
        return {"pages": [{"id": p["id"], "code": p.get("code") or p["name"], "name": p["name"]} for p in pages],
                "rows": rows, "here": self.settings.fb_page_id}

    def split_apply(self, plan: list) -> dict:
        """Move each post to its Page's folder (numbered after what's there, same order); renumber this one."""
        import os
        import shutil
        self.reload_settings()
        if self.downloader.is_running or self.scanner.is_running or self.drive_running:
            self._say("Wait for the download/scan to finish first.", True)
            return self.state()
        folders = {p["id"]: Path(p["folder"]) for p in self.settings.fb_pages if p.get("folder")}
        here = self.folder
        moved: dict[str, int] = {}
        renames, before = [], {}
        for row in plan or []:
            src = here / str(row.get("name", ""))
            dest_dir = folders.get(str(row.get("page", "")))
            if not src.is_file() or not dest_dir or dest_dir.resolve() == here.resolve():
                continue
            dest_dir.mkdir(parents=True, exist_ok=True)
            from ..downloader import highest_number
            rest = re.sub(r"^\d+_", "", src.name)
            dest = dest_dir / f"{highest_number(dest_dir) + 1:03d}_{rest}"
            before[str(src)] = scan_memory._print(src)
            shutil.move(str(src), str(dest))
            renames.append((str(src), str(dest)))
            code = next((p.get("code") or p["name"] for p in self.settings.fb_pages if p["id"] == row.get("page")), "?")
            moved[code] = moved.get(code, 0) + 1
        scan_memory.carry(renames, before)          # scans follow the videos/photos
        try:
            renumber.close_gaps(here)
        except Exception as exc:
            log_exception(exc, "split renumber")
        with self._lock:
            self.items = [i for i in self.items if not i.saved_path or Path(i.saved_path).parent != here]
        self._folder_first(here)
        self._say("Split done: " + (", ".join(f"{n} to {c}" for c, n in moved.items()) or "nothing moved")
                  + ". Switch Page to see the other Page's posts.")
        return self.state()

    def delete_videos(self, indexes: list) -> dict:
        """Delete videos from the list: their files move to "_old videos\\<today>" (gone for good after 6 days),
        then the rest are numbered 001, 002… again so the order has no gaps."""
        import shutil
        from ..products import old_videos
        self.reload_settings()
        if self.downloader.is_running or self.scanner.is_running or self.drive_running:
            self._say("Wait for the download/scan to finish first.", True)
            return self.state()
        wanted = {int(i) for i in indexes or []}
        folder = self.folder
        target = folder / old_videos.OLD / date.today().isoformat()
        moved = 0
        with self._lock:
            for item in [i for i in self.items if i.index in wanted]:
                path = Path(item.saved_path) if item.saved_path else None
                if path and path.is_file():
                    target.mkdir(parents=True, exist_ok=True)
                    dest, n = target / path.name, 2
                    while dest.exists():
                        dest = target / f"{path.stem} ({n}){path.suffix}"
                        n += 1
                    try:
                        shutil.move(str(path), str(dest))
                        moved += 1
                    except OSError as exc:
                        self._say(f"Couldn't delete {path.name}: {exc}", True)
                        return self.state()
                self.items.remove(item)
        try:
            renamed = renumber.close_gaps(folder)
        except Exception as exc:
            log_exception(exc, "close gaps")
            renamed = []
        with self._lock:                 # the folder's files may have new names: reload them from the folder
            self.items = [i for i in self.items if not i.saved_path or Path(i.saved_path).parent != folder]
        self._folder_first(folder)
        note = (" The rest were renumbered 001 onward." if renamed else "") if renamed is not None else \
            " Not renumbered: a video in this folder was already posted."
        self._say(f"Deleted {moved} video(s) (kept in “_old videos” for 6 days).{note}")
        return self.state()

    def scan_folder(self, folder: str = "", replace: bool = True) -> dict:
        """Load the videos already in a folder (in 001_ order): saved scans come back, new ones get scanned."""
        self.reload_settings()
        if self.downloader.is_running or self.scanner.is_running:
            self._say("Wait for the current download/scan to finish first.", True)
            return self.state()
        path = Path(folder or self.settings.output_dir)
        to_mp4.convert_folder(path)
        self._repair_numbers(path)
        videos = post_files(path) if path.is_dir() else []
        if not videos:
            self._say(f"No videos or photos in {path.name or 'that folder'}.", True)
            return self.state()
        new_items = []
        for number, video in enumerate(videos, 1):
            item = QueueItem(index=number, url=video.as_uri(), status=Status.DONE, progress=1.0,
                             title=video.stem, saved_path=str(video))
            scan_memory.restore(item)
            new_items.append(item)
        with self._lock:
            self.items, self._next = new_items, len(new_items) + 1
            self.drive_files = []
        self.refresh_subids()
        saved = sum(1 for i in new_items if i.product)
        new = len(new_items) - saved
        self._say(f"Loaded {len(new_items)} videos from {path.name}: {saved} from memory"
                  + (f", scanning {new} new…" if new else ", all ready."))
        if new:
            self.scan()
        return self.state()

    # ---------------------------------------------------------------- Sub IDs edits

    def set_date(self, text: str = "", days_ahead: int | None = None) -> dict:
        if days_ahead is not None:
            self.date = date_prefix(date.today() + timedelta(days=days_ahead))
        else:
            self.date = "".join(ch for ch in str(text) if ch.isalnum()).upper()[:6] or date_prefix()
        self.refresh_subids()
        return self.state()

    def set_code(self, code: str) -> dict:
        s = self.settings = Settings.load()
        s.subid_code = "".join(ch for ch in str(code) if ch.isalnum()).upper()
        page = next((p for p in s.fb_pages if p.get("id") == s.fb_page_id), None)
        if page:
            page["code"] = s.subid_code
        s.save()
        self.refresh_subids()
        return self.state()

    def set_one_word(self, on: bool) -> dict:
        if self.scanner.is_running:
            self._say("Wait for the scan to finish first.", True)
            return self.state()
        s = self.settings = Settings.load()
        page = next((p for p in s.fb_pages if p.get("id") == s.fb_page_id), None)
        if not page:
            self._say("Pick a Page first.", True)
            return self.state()
        page["one_word"] = on
        s.save()
        self.refresh_subids()
        self.remember()
        edited = sum(1 for i in self.items if i.product and i.product.custom_sub_id)
        self._say(f"{page.get('code') or page['name']}: " + ("one-word" if on else "normal") + " sub IDs."
                  + (f" {edited} you typed yourself stayed the same." if edited else ""))
        return self.state()

    def _by_index(self, indexes: list[int]) -> list[QueueItem]:
        wanted = set(int(i) for i in indexes)
        return [i for i in self.items if i.index in wanted]

    def set_shop(self, indexes: list[int], shop: str) -> dict:
        tag = "".join(ch for ch in str(shop) if ch.isascii() and ch.isalnum()).upper()
        chosen = [i for i in self._by_index(indexes) if i.product]
        for item in chosen:
            item.product.shop = tag
        self.remember()
        self._say((f"Added {tag} to {len(chosen)} sub ID(s)." if tag else f"Removed the shop from {len(chosen)}.")
                  if chosen else "Select scanned rows first.", not chosen)
        return self.state()

    def shops_from_list(self, text: str, start_index: int | None = None) -> dict:
        counts = scan_memory.parse_shop_counts(text)
        if not counts:
            self._say("No 'SHOP - number' lines found.", True)
            return self.state()
        start = next((n for n, i in enumerate(self.items) if i.index == start_index), 0) if start_index else 0
        tags = [tag for tag, n in counts for _ in range(n)]
        done = 0
        for item, tag in zip(self.items[start:], tags):
            if item.product:
                item.product.shop = tag
            else:
                item.shop_hint = tag            # added as soon as this video is scanned
            done += 1
        self.remember()
        extra = len(tags) - done
        self._say(f"Added shops to {done} video(s)." + (f" {extra} more in the list than videos." if extra > 0 else ""))
        return self.state()

    def edit_subid(self, index: int, text: str) -> dict:
        item = next((i for i in self.items if i.index == int(index)), None)
        if item and item.product:
            product = item.product
            text = "".join(ch for ch in str(text) if ch.isalnum())
            if product.shop and text.endswith(product.shop):
                text = text[: -len(product.shop)]     # the shop tag is kept separately
            product.custom_sub_id = "" if not text or text == product.sub_id else text
            self.remember()
        return self.state()

    def all_subids(self) -> str:
        return "\n".join(i.product.display_sub_id for i in self.items if i.product and i.product.display_sub_id)

    def shopee_url(self, index: int) -> str:
        item = next((i for i in self.items if i.index == int(index)), None)
        return search_url(item.product.name) if item and item.product else ""

    # ---------------------------------------------------------------- preview

    def still(self, index: int) -> str:
        """A still frame of the video (data URI) for the preview panel."""
        item = next((i for i in self.items if i.index == int(index)), None)
        return self.still_of(item.saved_path if item else "")

    def still_of(self, path: str) -> str:
        if not path or not Path(path).is_file():
            return ""
        if path in self._still_cache:
            return self._still_cache[path]
        if photo_posts.is_image(path):                       # a photo post: show the photo itself
            try:
                uri = f"data:{photo_posts.mime(path)};base64," + base64.b64encode(Path(path).read_bytes()).decode()
                self._still_cache[path] = uri
                return uri
            except OSError:
                return ""
        try:
            from ..products.cover import ffmpeg
            for seek in ("1", "0"):
                out = subprocess.run([ffmpeg(), "-v", "error", "-ss", seek, "-i", path, "-frames:v", "1",
                                      "-vf", "scale=360:-2", "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "4", "-"],
                                     capture_output=True, timeout=20, creationflags=NO_WINDOW)
                if out.stdout:
                    uri = "data:image/jpeg;base64," + base64.b64encode(out.stdout).decode()
                    self._still_cache[path] = uri
                    return uri
        except Exception:
            pass
        return ""

    def open_video(self, index: int) -> bool:
        item = next((i for i in self.items if i.index == int(index)), None)
        if item and item.saved_path and Path(item.saved_path).exists() and sys.platform == "win32":
            import os
            os.startfile(item.saved_path)   # noqa: S606 — the user's own video in their default player
            return True
        return False

    # ---------------------------------------------------------------- state for the page

    def state(self) -> dict:
        downloading = self.downloader.is_running
        scanning = self.scanner.is_running
        ready = bool(self.items) and not scanning and any(i.product for i in self.items)
        rows = []
        for item in list(self.items):
            p = item.product
            if item.status is Status.DOWNLOADING:
                st, cls = f"Downloading {int(item.progress * 100)}%", "run"
            elif item.status is Status.WAITING:
                st, cls = "Waiting", "wait"
            elif item.status is Status.FAILED:
                st, cls = "Failed: " + (item.error or "")[:60], "bad"
            elif item.scan_stage in STAGE_TEXT and not p:
                st, cls = STAGE_TEXT[item.scan_stage], "run"
            elif item.scan_error and not p:
                st, cls = "Scan failed: " + item.scan_error[:60], "bad"
            elif p and ready:
                st, cls = "✓ Ready" if p.shop else "✓ Ready · no shop", "ok" if p.shop else "warn"
            elif p:
                st, cls = "✓ Named", "ok"
            else:
                st, cls = "Saved · not scanned", "wait"
            source = (f"@{item.post.author}" if item.post else Path(item.saved_path).name if item.saved_path
                      else item.url.split("?")[0][-40:])
            rows.append({"n": item.index, "source": source, "product": p.name if p else "",
                         "short": p.short_name if p else "", "shop": p.shop if p else "",
                         "subid": p.display_sub_id if p and ready else "", "edited": bool(p and p.custom_sub_id),
                         "status": st, "cls": cls, "has_file": bool(item.saved_path),
                         "kind": "photo" if item.saved_path and photo_posts.is_image(item.saved_path) else "video",
                         "thumb": (item.post.cover_url or "") if item.post else "",
                         "preview": (item.post.preview_url or "") if item.post else "",
                         "pct": 100 if item.saved_path or item.status is Status.DONE
                         else int(item.progress * 100) if item.status is Status.DOWNLOADING else 0})
        drive = [{"n": r["number"], "source": f"Drive · {r['folder_name']}", "name": r["file"].name,
                  "status": {"waiting": "Waiting", "downloading": f"Downloading {r['pct']}%", "saved": "✓ Saved",
                             "failed": "Failed: " + r["error"]}[r["state"]],
                  "cls": {"waiting": "wait", "downloading": "run", "saved": "ok", "failed": "bad"}[r["state"]]}
                 for r in self.drive_files]
        total = len(self.items)
        named = sum(1 for i in self.items if i.product)
        return {"rows": rows, "drive": drive, "status": self.status, "error": self.status_error,
                "downloading": downloading, "scanning": scanning, "drive_running": self.drive_running,
                "busy": downloading or scanning or self.drive_running,
                "progress": self.progress, "scan_progress": list(self.scan_progress), "scan_status": self.scan_status,
                "total": total, "named": named, "ready": ready,
                "with_shop": sum(1 for i in self.items if i.product and i.product.shop),
                "pending": sum(1 for i in self.items if i.status is Status.WAITING)
                + sum(1 for r in self.drive_files if r["state"] in ("waiting", "failed")),
                "failed": sum(1 for i in self.items if i.status is Status.FAILED),
                "scan_failed": sum(1 for i in self.items if i.status is Status.DONE and not i.product and i.scan_error),
                "date": self.date, "code": self.settings.subid_code, "one_word": self.one_word, "folder": str(self.folder),
                "quality": self.settings.quality, "auto_scan": self.settings.auto_scan,
                "gemini": bool(self.settings.gemini_api_key)}
