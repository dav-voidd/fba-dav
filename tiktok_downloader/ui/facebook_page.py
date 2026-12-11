"""📘 Facebook tab: post the numbered videos as Reels, in order, and comment each link.

Video 1 pairs with Excel row 1 (link + sub ID), video 2 with row 2, and so on.
Caption and first comment: "Dito mabibili: <link>" + the product name (editable per video).
"""

from __future__ import annotations

import threading
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog
from typing import Callable

import customtkinter as ctk

from ..errors import log_line
from ..products import excel, facebook
from ..products.gemini import nice_names
from ..products.subid import caption_name, slug_from_subid, split_known, split_words
from . import theme
from .widgets import Card, Eyebrow, GhostButton, PrimaryButton, Switch, TextButton

EXPLORER_URL = "https://developers.facebook.com/tools/explorer/"
GUIDE = ("Tokens that don't expire, for all your Pages at once: 1) Graph API Explorer → pick your app → "
         "'User Token' with pages_show_list, pages_read_engagement, pages_manage_posts, pages_manage_engagement "
         "→ Generate Access Token. 2) Click the blue (i) next to the token → Open in Access Token Tool → "
         "Extend Access Token → copy the new long token. 3) Paste it here and click Connect: every Page you "
         "manage is saved, and you switch with Switch Page.")


@dataclass
class Job:
    video: Path
    link: str
    sub_id: str
    product: str
    post_id: str = ""
    state: str = "waiting"   # waiting | working | done | failed
    video_id: str = ""       # the Reel's video ID (to fetch a missing post ID later)
    page_id: str = ""        # which Page this video goes to (IC rows -> IC Page, DT rows -> DT Page)
    token: str = ""
    page_name: str = ""


class FacebookPage(ctk.CTkFrame):
    def __init__(self, master, *, settings, get_products: Callable[[], dict[str, str]],
                 get_scan_names: Callable[[], dict[str, str]],
                 output_dir: Callable[[], str], schedule: Callable[[Callable[[], None]], None]):
        super().__init__(master, fg_color="transparent")
        self._settings = settings
        self._routing = ""
        self.on_switched: Callable[[], None] = lambda: None   # the app refreshes every tab
        self.on_posting_page: Callable[[str], None] = lambda _page_id: None   # top switcher shows the Page in use
        self._get_products = get_products
        self._get_scan_names = get_scan_names
        self._schedule = schedule
        self._jobs: list[Job] = []
        self._rows: list[JobRow] = []
        self._running = False
        self._stop = threading.Event()
        self._folder = ctk.StringVar(value=output_dir())
        self._excel = ctk.StringVar(value="")
        self._delay = ctk.StringVar(value=str(settings.fb_delay))
        self._comment = ctk.BooleanVar(value=True)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        # --- header
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(head, text="Facebook Reels", font=theme.font(18, "bold"), text_color=theme.TEXT).pack(side="left")
        self._start = PrimaryButton(head, "Start posting", self.start, width=160, height=36)
        self._start.pack(side="right")
        self._stop_btn = GhostButton(head, "Stop", self.stop, width=70)
        self._stop_btn.pack(side="right", padx=(0, 8))
        self._copy_ids = GhostButton(head, "📋 Copy for ads sheet", self._copy_ads_rows, width=160)
        self._copy_ids.pack(side="right", padx=(0, 8))
        self._more_btn = GhostButton(head, "More ▾", self._open_more, width=90)
        self._more_btn.pack(side="right", padx=(0, 8))
        self._more_items = [
            ("Copy post IDs only", self._copy_post_ids),
            ("Fix missing post IDs", self.fix_post_ids),
            None,
            ("✎ Update links on posted Reels", self.update_links),
            ("🗑 Delete a wrong batch…", self.delete_posts),
            None,
            ("📈 Posted count / weekly pay", self.show_counts),
            ("⚙ Page setup (token, switch Page)", self._toggle_setup),
        ]

        # --- page connection
        page = Card(self)
        page.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        self._page_card = page
        row = ctk.CTkFrame(page, fg_color="transparent")
        row.pack(fill="x", padx=theme.PAD, pady=14)
        Eyebrow(row, "Page token").pack(side="left", padx=(0, 8))
        self._token = ctk.CTkEntry(row, width=260, height=30, show="•", fg_color=theme.BACKGROUND,
                                   border_color=theme.BORDER_STRONG, text_color=theme.TEXT, font=theme.mono(12),
                                   placeholder_text="paste your Page access token")
        self._token.pack(side="left")
        for event in ("<KeyRelease>", "<FocusOut>", "<<Paste>>"):
            self._token.bind(event, lambda _e: self.after(50, self._save_token))
        PrimaryButton(row, "Connect", self.connect, width=100, height=30).pack(side="left", padx=8)
        Eyebrow(row, "Page ID").pack(side="left", padx=(8, 8))
        self._page_id = ctk.CTkEntry(row, width=160, height=30, fg_color=theme.BACKGROUND,
                                     border_color=theme.BORDER_STRONG, text_color=theme.TEXT, font=theme.mono(12),
                                     placeholder_text="filled in by Connect")
        self._page_id.pack(side="left")
        if settings.fb_page_id:
            self._page_id.insert(0, settings.fb_page_id)
        for event in ("<KeyRelease>", "<FocusOut>"):
            self._page_id.bind(event, lambda _e: self._save_page_id())
        TextButton(row, "How to get it", self._guide).pack(side="left")
        switch = ctk.CTkFrame(page, fg_color="transparent")
        switch.pack(fill="x", padx=theme.PAD, pady=(0, 14))
        Eyebrow(switch, "Switch Page").pack(side="left", padx=(0, 8))
        self._pages_menu = ctk.CTkOptionMenu(switch, values=["(none saved)"], command=self._pick_page, width=240,
                                             height=30, fg_color=theme.SURFACE_RAISED, button_color=theme.ACCENT,
                                             button_hover_color=theme.ACCENT_HOVER, text_color=theme.TEXT,
                                             dropdown_fg_color=theme.SURFACE, dropdown_text_color=theme.TEXT,
                                             dropdown_hover_color=theme.SURFACE_HOVER, font=theme.font(12))
        self._pages_menu.pack(side="left")
        TextButton(switch, "Remove this Page", self._remove_page).pack(side="left", padx=8)
        self._page_label = ctk.CTkLabel(switch, text="", font=theme.font(12, "bold"), text_color=theme.TEXT_MUTED)
        self._page_label.pack(side="right")

        # --- inputs
        inputs = Card(self)
        inputs.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        inputs.grid_columnconfigure(1, weight=1)
        self._path_row(inputs, 0, "Videos", self._folder, self._pick_folder)
        self._path_row(inputs, 1, "Links file", self._excel, self._pick_excel)
        Eyebrow(inputs, "Caption").grid(row=2, column=0, sticky="nw", padx=(theme.PAD, 8), pady=(6, 0))
        self._template = ctk.CTkTextbox(inputs, height=52, fg_color=theme.BACKGROUND, border_color=theme.BORDER,
                                        border_width=1, corner_radius=8, font=theme.mono(12), text_color=theme.TEXT)
        self._template.grid(row=2, column=1, sticky="ew", pady=(6, 0))
        self._template.insert("1.0", settings.fb_template or facebook.DEFAULT_TEMPLATE)
        options = ctk.CTkFrame(inputs, fg_color="transparent")
        options.grid(row=3, column=0, columnspan=3, sticky="ew", padx=theme.PAD, pady=(8, 14))
        PrimaryButton(options, "Load videos + links", self.load, width=170, height=30).pack(side="left")
        Switch(options, "Comment the caption on each post", self._comment).pack(side="left", padx=16)
        Eyebrow(options, "Wait between posts (s)").pack(side="left", padx=(8, 6))
        ctk.CTkEntry(options, textvariable=self._delay, width=52, height=28, fg_color=theme.BACKGROUND,
                     border_color=theme.BORDER_STRONG, text_color=theme.TEXT, font=theme.mono(12)).pack(side="left")
        ctk.CTkLabel(options, text="{link} and {product} get filled in", font=theme.font(11),
                     text_color=theme.TEXT_FAINT).pack(side="right")

        # --- list
        self._list = ctk.CTkScrollableFrame(self, fg_color=theme.SURFACE, corner_radius=theme.RADIUS_CARD,
                                            border_width=1, border_color=theme.BORDER,
                                            scrollbar_button_color=theme.BORDER)
        self._list.grid(row=3, column=0, sticky="nsew")
        self._list.grid_columnconfigure(0, weight=1)
        progress = ctk.CTkFrame(self, fg_color="transparent")
        progress.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        progress.grid_columnconfigure(1, weight=1)
        self._progress_label = ctk.CTkLabel(progress, text="Nothing loaded", width=230, anchor="w",
                                            font=theme.font(12, "bold"), text_color=theme.TEXT_MUTED)
        self._progress_label.grid(row=0, column=0, sticky="w")
        self._progress = ctk.CTkProgressBar(progress, height=10, corner_radius=5, fg_color=theme.SURFACE_RAISED,
                                            progress_color=theme.ACCENT)
        self._progress.grid(row=0, column=1, sticky="ew", padx=(8, 0))
        self._progress.set(0)
        self._status = ctk.CTkLabel(self, text="", font=theme.font(12), text_color=theme.TEXT_MUTED, anchor="w")
        self._status.grid(row=5, column=0, sticky="ew", pady=(6, 12))

        if settings.fb_token:
            self._token.insert(0, settings.fb_token)
            self._page_label.configure(text=f"Connected: {settings.fb_page_name} ✓" if settings.fb_page_name else "",
                                       text_color=theme.ACCENT_TEXT)
            if settings.fb_page_id and not any(p["id"] == settings.fb_page_id for p in settings.fb_pages):
                self._remember(settings.fb_page_id, settings.fb_page_name or settings.fb_page_id, settings.fb_token)
                settings.save()
        self._refresh_menu()
        if settings.fb_token and settings.fb_page_id:
            page.grid_remove()          # connected already: more room for the videos list
        self._refresh_buttons()
        self._say("Connect your Page, pick the videos folder and the Excel file, then Load.", theme.TEXT_MUTED)

    def _path_row(self, card, row: int, label: str, variable: ctk.StringVar, pick) -> None:
        Eyebrow(card, label).grid(row=row, column=0, sticky="w", padx=(theme.PAD, 8), pady=(14 if row == 0 else 6, 0))
        ctk.CTkEntry(card, textvariable=variable, height=30, fg_color=theme.BACKGROUND, border_color=theme.BORDER,
                     text_color=theme.TEXT_MUTED, font=theme.font(12)).grid(
            row=row, column=1, sticky="ew", pady=(14 if row == 0 else 6, 0))
        GhostButton(card, "Choose", pick, width=80, height=30).grid(
            row=row, column=2, padx=(8, theme.PAD), pady=(14 if row == 0 else 6, 0))

    # ------------------------------------------------------------- helpers

    on_say = None   # the Report page shows these messages too

    def _say(self, text: str, color: str = theme.TEXT_MUTED) -> None:
        self._status.configure(text=text, text_color=color)
        if self.on_say:
            self.on_say(text, color)

    def _job_ready(self, index: int) -> bool:
        """Has a converted link and a product name line in its caption."""
        job, row = self._jobs[index], self._rows[index]
        needs_name = "{product}" in self._template.get("1.0", "end")
        return bool(job.link) and (not needs_name or len(row.caption().splitlines()) >= 2)

    def refresh_progress(self) -> None:
        """Before posting: how many videos are ready. While posting: how many are done."""
        total = len(self._jobs)
        if not total:
            self._progress.set(0)
            self._progress_label.configure(text="Nothing loaded", text_color=theme.TEXT_MUTED)
            return
        done = sum(1 for j in self._jobs if j.state == "done")
        failed = sum(1 for j in self._jobs if j.state == "failed")
        if self._running or done:
            self._progress.configure(progress_color=theme.SUCCESS if done == total else theme.ACCENT)
            self._progress.set(done / total)
            text = f"Posted {done} / {total}" + (f" · {failed} failed" if failed else "")
            if done == total:
                text = f"All {total} posted ✓"
            self._progress_label.configure(text=text, text_color=theme.DANGER if failed else
                                           (theme.SUCCESS if done == total else theme.TEXT))
            return
        ready = sum(1 for i in range(total) if self._job_ready(i))
        self._progress.configure(progress_color=theme.SUCCESS if ready == total else theme.WARNING)
        self._progress.set(ready / total)
        self._progress_label.configure(
            text=f"Ready to post: {ready} / {total}" + (" ✓" if ready == total else f" · {total - ready} need a fix"),
            text_color=theme.SUCCESS if ready == total else theme.WARNING)
        for i, row in enumerate(self._rows):
            if self._jobs[i].state == "waiting":
                if not self._jobs[i].link:
                    row.show("⚠ no converted link", theme.DANGER)
                elif not self._job_ready(i):
                    row.show("⚠ add the product name", theme.WARNING)
                else:
                    row.show("Ready ✓", theme.SUCCESS)

    def _refresh_buttons(self) -> None:
        ready = bool(self._jobs) and not self._running
        self._start.configure(state="normal" if ready else "disabled",
                              text="Posting…" if self._running else "Start posting")
        self._stop_btn.configure(state="normal" if self._running else "disabled")
        self._copy_ids.configure(state="normal" if any(j.state == "done" for j in self._jobs) else "disabled")

    def _guide(self) -> None:
        webbrowser.open(EXPLORER_URL)
        self._say(GUIDE, theme.TEXT_MUTED)
        self._status.configure(wraplength=1100, justify="left")

    def _pick_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self, initialdir=self._folder.get() or None)
        if folder:
            self._folder.set(folder)
            page = self._active_page()
            if page is not None:
                page["folder"] = folder   # each Page keeps its own videos folder
                self._settings.save()

    def _open_more(self) -> None:
        """The less-used actions, in one menu instead of a row of buttons."""
        import tkinter as tk
        menu = tk.Menu(self, tearoff=0, font=("Segoe UI", 10), bg=theme.SURFACE, fg=theme.TEXT,
                       activebackground=theme.ACCENT_SOFT, activeforeground=theme.TEXT, bd=0)
        for item in self._more_items:
            if item is None:
                menu.add_separator()
            else:
                menu.add_command(label="  " + item[0] + "  ", command=item[1])
        x = self._more_btn.winfo_rootx()
        y = self._more_btn.winfo_rooty() + self._more_btn.winfo_height()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _toggle_setup(self) -> None:
        if self._page_card.winfo_ismapped():
            self._page_card.grid_remove()
        else:
            self._page_card.grid()

    def _active_page(self) -> dict | None:
        return next((p for p in self._settings.fb_pages if p["id"] == self._settings.fb_page_id), None)

    def _pick_excel(self) -> None:
        path = filedialog.askopenfilename(parent=self, initialdir=self._folder.get() or None,
                                          filetypes=[("Excel file", "*.xlsx")])
        if path:
            self._excel.set(path)

    # --------------------------------------------------------------- actions

    def _save_page_id(self) -> None:
        page = "".join(ch for ch in self._page_id.get() if ch.isdigit())
        if page != self._settings.fb_page_id:
            self._settings.fb_page_id = page
            self._settings.save()

    def _save_token(self) -> None:
        """Keep the token as soon as it's pasted (encrypted), even before Connect."""
        token = self._token.get().strip()
        if token != self._settings.fb_token:
            self._settings.fb_token = token
            if not token:
                self._settings.fb_page_id = self._settings.fb_page_name = ""
            self._settings.save()

    # ------------------------------------------------------------- saved Pages

    def _remember(self, page_id: str, name: str, token: str) -> None:
        old = next((p for p in self._settings.fb_pages if p.get("id") == page_id), {})
        pages = [p for p in self._settings.fb_pages if p.get("id") != page_id]
        pages.append({"id": page_id, "name": name, "token": token, "code": old.get("code", "")})
        self._settings.fb_pages = pages

    def _menu_label(self, page: dict) -> str:
        same = sum(1 for p in self._settings.fb_pages if p.get("name") == page.get("name"))
        return page["name"] if same == 1 else f"{page['name']} ({page['id'][-4:]})"

    def _refresh_menu(self) -> None:
        pages = self._settings.fb_pages
        labels = [self._menu_label(p) for p in pages] or ["(none saved)"]
        self._pages_menu.configure(values=labels)
        active = next((p for p in pages if p["id"] == self._settings.fb_page_id), None)
        self._pages_menu.set(self._menu_label(active) if active else labels[0])

    def _activate(self, page_id: str) -> None:
        page = next((p for p in self._settings.fb_pages if p["id"] == page_id), None)
        if not page:
            return
        s = self._settings
        s.fb_token, s.fb_page_id, s.fb_page_name = page["token"], page["id"], page["name"]
        s.save()
        self._token.delete(0, "end")
        self._token.insert(0, page["token"])
        self._page_id.delete(0, "end")
        self._page_id.insert(0, page["id"])
        self._page_label.configure(text=f"Connected: {page['name']} ✓", text_color=theme.ACCENT_TEXT)
        if page.get("folder"):
            self._folder.set(page["folder"])
        self._refresh_menu()
        self.on_switched()

    def label_for(self, page_id: str) -> str:
        page = next((p for p in self._settings.fb_pages if p["id"] == page_id), None)
        return self._menu_label(page) if page else ""

    def page_labels(self) -> tuple[list[str], str]:
        """Labels for the top switcher, and the active one."""
        active = next((p for p in self._settings.fb_pages if p["id"] == self._settings.fb_page_id), None)
        return [self._menu_label(p) for p in self._settings.fb_pages], (self._menu_label(active) if active else "")

    def switch_to(self, label: str) -> bool:
        """Called by the top switcher. False while posting."""
        self._pick_page(label)
        return not self._running

    def _pick_page(self, label: str) -> None:
        page = next((p for p in self._settings.fb_pages if self._menu_label(p) == label), None)
        if page and not self._running:
            self._activate(page["id"])
            self._say(f"Switched to {page['name']}.", theme.SUCCESS)
        elif page:
            self._refresh_menu()
            self._say("Stop posting before switching Pages.", theme.WARNING)

    def _remove_page(self) -> None:
        s = self._settings
        if not s.fb_page_id or self._running:
            return
        name = s.fb_page_name or s.fb_page_id
        s.fb_pages = [p for p in s.fb_pages if p["id"] != s.fb_page_id]
        if s.fb_pages:
            self._activate(s.fb_pages[0]["id"])
        else:
            s.fb_token = s.fb_page_id = s.fb_page_name = ""
            s.save()
            self._token.delete(0, "end")
            self._page_id.delete(0, "end")
            self._page_label.configure(text="")
            self._refresh_menu()
            self.on_switched()
        self._say(f"Removed {name}.", theme.TEXT_MUTED)

    def connect(self) -> None:
        self._save_token()
        token = self._token.get().strip()
        self._page_label.configure(text="Checking…", text_color=theme.TEXT_MUTED)

        def work() -> None:
            try:
                client = facebook.FacebookClient(token)
                found = client.pages()   # a user token brings every Page you manage, with tokens that don't expire
                pages = found or [(lambda p: (p.id, p.name, token))(client.connect())]
            except Exception as exc:
                message = str(exc) or "Couldn't connect."
                log_line("facebook connect failed", message[:300])
                self._schedule(lambda: self._page_label.configure(text=message, text_color=theme.DANGER))
                return

            def done() -> None:
                for page_id, name, page_token in pages:
                    self._remember(page_id, name, page_token)
                keep = self._settings.fb_page_id if any(p[0] == self._settings.fb_page_id for p in pages) else pages[0][0]
                self._activate(keep)
                if len(pages) > 1:
                    self._say(f"Saved {len(pages)} Pages. Pick one under Switch Page.", theme.SUCCESS)
            self._schedule(done)

        threading.Thread(target=work, daemon=True).start()

    def load(self) -> None:
        folder, sheet = Path(self._folder.get()), Path(self._excel.get())
        if not folder.is_dir():
            self._say("Choose the folder with your numbered videos.", theme.DANGER)
            return
        if not sheet.is_file():
            self._say("Choose the converted links Excel file from your boss.", theme.DANGER)
            return
        try:
            if not excel.has_converted_links(sheet):
                self._say(f"⛔ {sheet.name} is NOT a converted file (no “Convert Link” column with links). "
                          "Nothing will be posted. Choose the converted file from your boss.", theme.DANGER)
                self._jobs, self._rows = [], [r.destroy() for r in self._rows] and []
                self._refresh_buttons()
                return
            pairs = excel.read_rows(sheet)   # only the Convert Link column is used; rows without one stay empty
        except Exception as exc:
            self._say(f"Couldn't read the Excel file: {exc}", theme.DANGER)
            return
        by_file, by_slug = self._get_products(), self._get_scan_names()
        active = self._active_page() or {"id": self._settings.fb_page_id, "token": self._settings.fb_token,
                                         "name": self._settings.fb_page_name, "code": self._settings.subid_code}
        if self._active_page() is not None and not active.get("folder"):
            active["folder"] = str(folder)
            self._settings.save()
        # group the rows by their code (NOV27IC… / NOV27DT…): each code posts to the Page that has that code
        groups: dict[str, list[tuple[str, str]]] = {}
        for link, sub_id in pairs:
            groups.setdefault(excel.code_of(sub_id), []).append((link, sub_id))
        own = (active.get("code") or "").upper()
        auto = len([c for c in groups if c]) > 1 or any(c and c != own for c in groups)
        plan: list[tuple[dict, Path, list[tuple[str, str]]]] = []
        if not auto:
            plan.append((active, folder, pairs))
        else:
            for code, rows in groups.items():
                page = next((p for p in self._settings.fb_pages if (p.get("code") or "").upper() == code), None)
                if code and code == own:
                    page = active
                if page is None:
                    self._say(f"No Page has the code {code or '(none)'}. Pick that Page at the top and set its "
                              "code in 🛍 Sub IDs first.", theme.DANGER)
                    return
                saved = (page.get("folder") or "").strip()
                where = folder if page is active else (Path(saved) if saved else None)
                if where is None or not where.is_dir():   # (Path("") would silently mean "the app's folder")
                    self._say(f"Pick {page['name']} at the top and choose its Videos folder once, then Load again.",
                              theme.DANGER)
                    return
                plan.append((page, where, rows))
        self._jobs = []
        counts = []
        videos = []
        for page, where, rows in plan:
            page_videos = facebook.video_files(where)
            if auto and not page_videos:
                self._say(f"No videos found for {page['name']} in {where}. Pick {page['name']} at the top, choose "
                          "its Videos folder, then Load again.", theme.DANGER)
                return
            videos += page_videos
            counts.append(f"{page['name']}: {len(page_videos)} videos / {len(rows)} links")
            for i, video in enumerate(page_videos):
                link, sub_id = rows[i] if i < len(rows) else ("", "")
                slug = slug_from_subid(sub_id)
                name = by_slug.get(slug) or (by_file.get(video.name.lower(), "") if not sub_id else "")
                self._jobs.append(Job(video, link, sub_id, caption_name(sub_id, name), page_id=page["id"],
                                      token=page.get("token", ""), page_name=page.get("name", "")))
        self._routing = "  ·  ".join(counts) if auto else ""
        template = self._template.get("1.0", "end").strip()
        self._settings.fb_template = template
        self._settings.save()
        for row in self._rows:
            row.destroy()
        self._rows = []
        for header in getattr(self, "_headers", []):
            header.destroy()
        self._headers = []
        grid_row, last_page = 0, None
        for i, job in enumerate(self._jobs):
            if self._routing and job.page_id != last_page:
                last_page = job.page_id
                code = excel.code_of(job.sub_id) or "?"
                count = sum(1 for j in self._jobs if j.page_id == job.page_id)
                header = ctk.CTkLabel(self._list, text=f"  {code} rows → {job.page_name}   ({count} videos from "
                                      f"{job.video.parent.name})", anchor="w", height=30, corner_radius=8,
                                      fg_color=theme.ACCENT, text_color="#FFFFFF", font=theme.font(13, "bold"))
                header.grid(row=grid_row, column=0, sticky="ew", padx=6, pady=(10, 3))
                self._headers.append(header)
                grid_row += 1
            row = JobRow(self._list, i + 1, job, facebook.caption(template, job.link, job.product),
                         on_edit=self.refresh_progress)
            row.grid(row=grid_row, column=0, sticky="ew", padx=6, pady=2)
            grid_row += 1
            self._rows.append(row)
        matched, wrong, unknown = self._check_order(folder)
        note = "" if len(videos) == len(pairs) else f"  ⚠ {len(videos)} videos but {len(pairs)} links: check the order."
        if self._routing:
            note = f"  Auto Pages → {self._routing}." + note
        if wrong:
            note += f"  ⚠ {wrong} video(s) don't match their Excel row (red)."
        elif matched and not unknown:
            note += f"  ✓ All {matched} videos match their Excel rows."
        elif matched:
            note += f"  ✓ {matched} match, {unknown} couldn't be checked (no saved sub ID)."
        missing = sum(1 for j in self._jobs if not j.product)
        hint = f"  {missing} without a product name: type it in the caption." if missing else ""
        self._say(f"{len(self._jobs)} videos loaded. Check the captions, then Start posting.{note}{hint}",
                  theme.DANGER if "⚠" in note else (theme.SUCCESS if "✓" in note else theme.TEXT_MUTED))
        self._restore_posted()
        self._refresh_buttons()
        self.refresh_progress()
        self._name_missing(template)

    def _check_order(self, folder: Path) -> tuple[int, int, int]:
        """Does each video belong to its Excel row? Compares what the scan saw with the row's sub ID.

        Names often differ ("dog leash" vs "petleash", "cleaning cloth" vs "cleaningwool"), so it looks at
        the scan's full product name ("anti bite steel wire dog leash") for any word of the row's sub ID.
        A row that doesn't match but sits between matching rows of the same product is marked "≈ probably"."""
        import re
        from ..products.scan_memory import _read_note
        from ..products.shorten import name_fits
        from ..products.subid import slug_from_subid
        notes: dict[Path, dict] = {}
        info = []   # (row slug, scan name, scan slug, verdict)
        for job in self._jobs:
            saved = notes.setdefault(job.video.parent, _read_note(job.video.parent))
            cols = saved.get(job.video.name.lower())
            slug = slug_from_subid(job.sub_id)
            if not cols or not slug:
                info.append((slug, "", "", "?"))
                continue
            name, scan_slug = cols[1], slug_from_subid(cols[5])
            words = [w for w in re.findall(r"[a-z]+", f"{name} {cols[2]}".lower()) if len(w) >= 4]
            fits = (name_fits(slug, name) or name_fits(slug, scan_slug) or name_fits(scan_slug, slug)
                    or any(w in slug for w in words))
            info.append((slug, name, scan_slug, "ok" if fits else "no"))
        matched = wrong = unknown = 0
        for i, (job, row) in enumerate(zip(self._jobs, self._rows)):
            slug, name, _scan_slug, verdict = info[i]
            where = f"→ {job.page_name}  " if self._routing else ""
            if verdict == "?":
                unknown += 1
                row.set_match(f"{where}? can't check", theme.TEXT_FAINT)
            elif verdict == "ok":
                matched += 1
                row.set_match(f"{where}✓ {job.sub_id}", theme.SUCCESS)
            else:
                same_group = [info[j][3] for j in (i - 1, i + 1)
                              if 0 <= j < len(info) and info[j][0] == slug and info[j][3] != "?"]
                if same_group and all(v == "ok" for v in same_group):
                    matched += 1
                    row.set_match(f"{where}≈ probably {job.sub_id} (scan saw “{name[:40]}”)", theme.WARNING)
                else:
                    wrong += 1
                    row.set_match(f"{where}✕ video looks like “{name[:40]}”, row is {slug}: check it", theme.DANGER)
        return matched, wrong, unknown

    def _restore_posted(self) -> None:
        """Videos posted before (even before the app was closed) show as posted, never post twice."""
        log = facebook.load_log()
        earlier = 0
        for job, row in zip(self._jobs, self._rows):
            entry = facebook.posted_entry(log, job.video)
            if not entry:
                continue
            earlier += 1
            job.state, job.video_id, job.post_id = "done", entry.get("video_id", ""), entry.get("post_id", "")
            if job.post_id:
                number = facebook.split_id(job.post_id)[1]
                row.enable_check(facebook.post_url(entry.get("page_id") or self._settings.fb_page_id, number))
                row.show(f"✓ Posted earlier · {number}", theme.SUCCESS)
            else:
                row.enable_check(f"https://www.facebook.com/reel/{job.video_id}")
                row.show("✓ Posted earlier · post ID pending (press Fix post IDs)", theme.WARNING)
        if earlier:
            self._say(f"{earlier} of these were already posted (they won't be posted again).", theme.TEXT_MUTED)

    def _name_missing(self, template: str) -> None:
        """Ask Gemini for proper names ("spicesstorage" -> "Spices Storage") the scan doesn't know."""
        missing = {slug_from_subid(j.sub_id) for j in self._jobs if not j.product and j.sub_id}
        missing.discard("")
        if not missing:
            return
        key = self._settings.gemini_api_key
        self._say(f"Making product names for {len(missing)} sub ID(s)…")

        def work() -> None:
            # Offline first (no Gemini quota used); Gemini only for words the app doesn't know.
            names = {slug: split_known(slug) for slug in missing}
            unknown = sorted(slug for slug, name in names.items() if not name)
            if unknown and key:
                try:
                    names.update({k: v for k, v in nice_names(key, unknown).items() if v})
                except Exception as exc:
                    log_line("gemini names failed", str(exc)[:300])
            for slug in missing:                     # still nothing: best offline guess
                names[slug] = names.get(slug) or split_words(slug)

            def apply() -> None:
                fixed = 0
                for job, row in zip(self._jobs, self._rows):
                    name = caption_name(job.sub_id, names.get(slug_from_subid(job.sub_id), ""))
                    if not job.product and name:
                        job.product = name
                        row.set_caption(facebook.caption(template, job.link, name))
                        fixed += 1
                self.refresh_progress()
                left = sum(1 for j in self._jobs if not j.product)
                self._say(f"{len(self._jobs)} videos loaded, {fixed} product names filled in."
                          + (f" {left} still without a name: type it in the caption." if left else
                             " Check the captions, then Start posting."),
                          theme.DANGER if left else theme.TEXT_MUTED)
            self._schedule(apply)

        threading.Thread(target=work, daemon=True).start()

    def start(self) -> None:
        token = self._token.get().strip() or self._settings.fb_token
        if not token:
            self._say("Connect your Page first.", theme.DANGER)
            return
        try:
            delay = max(0, min(int(self._delay.get()), 3600))
        except ValueError:
            delay = 30
        self._settings.fb_delay = delay
        self._settings.save()
        captions = [row.caption() for row in self._rows]
        if "{product}" in self._template.get("1.0", "end"):
            short = [i + 1 for i, (job, text) in enumerate(zip(self._jobs, captions))
                     if job.state != "done" and len(text.splitlines()) < 2]
            if short and not getattr(self, "_warned", False):
                self._warned = True
                self._say(f"⚠ Video {', '.join(map(str, short[:8]))} has no product name in its caption. "
                          "Type it in, or press Start posting again to post anyway.", theme.DANGER)
                return
        self._warned = False
        comment = self._comment.get()
        todo = [i for i, job in enumerate(self._jobs)
                if job.state != "done" and job.link.lower().startswith("http")]   # never post without a converted link
        skipped = sum(1 for job in self._jobs if job.state != "done" and not job.link.lower().startswith("http"))
        if skipped:
            self._say(f"⚠ {skipped} video(s) have no converted link and will NOT be posted.", theme.WARNING)
        self._running = True
        self._posting_page = None
        self.refresh_progress()
        self._stop.clear()
        self._refresh_buttons()

        def work() -> None:
            clients: dict[str, facebook.FacebookClient] = {}

            def client_for(job: Job) -> facebook.FacebookClient:
                page_id = job.page_id or self._settings.fb_page_id
                if page_id not in clients:
                    clients[page_id] = facebook.FacebookClient(job.token or token, page_id)
                return clients[page_id]

            for n, i in enumerate(todo):
                if self._stop.is_set():
                    break
                job, row = self._jobs[i], self._rows[i]
                if job.page_id and job.page_id != getattr(self, "_posting_page", None):
                    self._posting_page = job.page_id
                    self._schedule(lambda j=job: (self.on_posting_page(j.page_id),
                                                  self._say(f"Now posting {excel.code_of(j.sub_id) or ''} rows to "
                                                            f"{j.page_name}…", theme.ACCENT_TEXT)))
                job.state = "working"
                self._schedule(lambda r=row: r.show("Starting…", theme.ACCENT_TEXT))
                try:
                    client = client_for(job)
                    result = client.post_reel(job.video, captions[i], captions[i] if comment else "",
                                              on_stage=lambda s, r=row: self._schedule(
                                                  lambda: r.show(s, theme.ACCENT_TEXT)))
                    job.post_id, job.state, job.video_id = result.post_id, "done", result.video_id
                    page_id = job.page_id or self._settings.fb_page_id
                    facebook.save_to_log(job.video, result.video_id, result.post_id, page_id)
                    post_number = facebook.split_id(result.post_id)[1] if result.post_id else ""
                    if post_number:
                        url = facebook.post_url(page_id, post_number) if page_id else \
                            f"https://www.facebook.com/{post_number}"
                    else:
                        url = f"https://www.facebook.com/reel/{result.video_id}"
                    self._schedule(lambda r=row, u=url: r.enable_check(u))
                    text = f"✓ Posted · {post_number}" if post_number else "✓ Posted · post ID pending"
                    color = theme.SUCCESS
                    if result.note:
                        text, color = f"{text}\n⚠ {result.note}", theme.WARNING
                    self._schedule(lambda r=row, t=text, c=color: (r.show(t, c), self._refresh_buttons()))
                except facebook.FacebookError as exc:
                    job.state = "failed"
                    message = str(exc)
                    self._schedule(lambda r=row, m=message: r.show(f"✕ {m}", theme.DANGER))
                    if "token" in message.lower() or "permission" in message.lower():
                        break   # every next post would fail the same way
                except Exception as exc:
                    job.state = "failed"
                    message = str(exc) or "unexpected error"
                    self._schedule(lambda r=row, m=message: r.show(f"✕ {m}", theme.DANGER))
                done = sum(1 for j in self._jobs if j.state == "done")
                self._schedule(lambda d=done: (self._say(f"Posted {d} of {len(self._jobs)}.", theme.TEXT_MUTED),
                                               self.refresh_progress()))
                if n < len(todo) - 1 and not self._stop.is_set():
                    self._schedule(lambda: self._say(
                        f"Waiting {delay}s before the next post (keeps your Page safe from spam limits)…"))
                    self._stop.wait(delay)
            for client in clients.values():      # one more try for any post ID Facebook was slow to give
                self._fix_missing_ids(client)
            self._schedule(self._finished)

        threading.Thread(target=work, daemon=True).start()

    def _fix_missing_ids(self, client: "facebook.FacebookClient") -> int:
        """Runs in a worker thread. Fills in post IDs that were still pending. Returns how many it fixed."""
        fixed = 0
        for job, row in zip(self._jobs, self._rows):
            if job.state != "done" or job.post_id or not job.video_id:
                continue
            if job.page_id and client.page_id and job.page_id != client.page_id:
                continue   # another Page's post: its own client handles it
            try:
                post_id = client.find_post_id(job.video_id)
            except facebook.FacebookError:
                post_id = ""
            if post_id:
                job.post_id, fixed = post_id, fixed + 1
                page_id = job.page_id or self._settings.fb_page_id
                facebook.save_to_log(job.video, job.video_id, post_id, page_id)
                post_number = facebook.split_id(post_id)[1]
                url = facebook.post_url(page_id, post_number)
                self._schedule(lambda r=row, u=url, n=post_number: (
                    r.enable_check(u), r.show(f"✓ Posted · {n}", theme.SUCCESS), self._refresh_buttons()))
        return fixed

    def update_links(self) -> None:
        """Already posted with the wrong links? Load the RIGHT Excel, then this edits each posted Reel's caption
        and the Page's own link comment to the caption shown in its row (no re-upload, views and likes stay)."""
        if self._running:
            return
        jobs = [(i, j) for i, j in enumerate(self._jobs) if j.state == "done" and j.video_id and j.link]
        token = self._token.get().strip() or self._settings.fb_token
        if jobs:
            captions = {i: self._rows[i].caption() for i, _j in jobs}
            rows = {i: self._rows[i] for i, _j in jobs}
        else:
            # the videos aren't in the folder anymore: use the posting log of a day + the correct Excel, in order
            plan = self._plan_from_log()
            if not plan:
                return
            jobs, captions, rows = plan
        self._running = True
        self._refresh_buttons()

        def work() -> None:
            clients: dict[str, facebook.FacebookClient] = {}
            done = partial = 0
            for n, (i, job) in enumerate(jobs, 1):
                row = rows.get(i)
                self._schedule(lambda n=n: self._say(f"Updating links {n}/{len(jobs)}…", theme.ACCENT_TEXT))
                page_id = job.page_id or self._settings.fb_page_id
                if page_id not in clients:
                    clients[page_id] = facebook.FacebookClient(job.token or token, page_id)
                try:
                    caption_ok, comments = clients[page_id].update_links(job.video_id, job.post_id, captions[i])
                except Exception as exc:
                    caption_ok, comments = False, 0
                    log_line("update links failed", f"{job.video.name}: {exc}")
                if caption_ok and comments:
                    done += 1
                    if row is not None:
                        self._schedule(lambda r=row: r.show("✓ Links updated (caption + comment)", theme.SUCCESS))
                else:
                    partial += 1
                    what = ("caption ✓" if caption_ok else "caption ✕") + (" · comment ✓" if comments else " · comment ✕")
                    log_line("update links partial", f"{job.video.name}: {what}")
                    if row is not None:
                        self._schedule(lambda r=row, w=what: r.show(f"⚠ {w}: fix it on Facebook", theme.WARNING))
                time.sleep(2)

            def finished() -> None:
                self._running = False
                self._refresh_buttons()
                self._say(f"Links updated on {done} post(s)." + (f" {partial} need a manual check."
                          if partial else " ✓"), theme.WARNING if partial else theme.SUCCESS)
            self._schedule(finished)

        threading.Thread(target=work, daemon=True).start()

    def show_counts(self) -> None:
        """How many posts each Page has per day, read from Facebook itself (so posts made by hand or on
        another PC count too). Falls back to this PC's posting log if Facebook can't be reached."""
        from tkinter import simpledialog
        import datetime as dt
        today = dt.date.today()
        sunday = today - dt.timedelta(days=(today.weekday() + 1) % 7)    # this week, Sunday to Saturday
        text = simpledialog.askstring("Posted count", "From which day to which day? (YYYY-MM-DD to YYYY-MM-DD)",
                                      initialvalue=f"{sunday} to {sunday + dt.timedelta(days=6)}", parent=self)
        if not text:
            return
        parts = [x.strip() for x in text.split("to")]
        try:
            start, end = dt.date.fromisoformat(parts[0]), dt.date.fromisoformat(parts[-1])
        except ValueError:
            self._say("Write it like 2026-11-30 to 2026-12-05.", theme.DANGER)
            return
        if (end - start).days > 62 or end < start:
            self._say("Pick a range of up to 2 months.", theme.DANGER)
            return
        pages = [p for p in self._settings.fb_pages if p.get("token")] or \
            [{"id": self._settings.fb_page_id, "name": self._settings.fb_page_name, "token": self._settings.fb_token}]
        days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
        self._say("Counting posts on Facebook…", theme.ACCENT_TEXT)

        def work() -> None:
            counts: dict[str, dict[str, int]] = {}
            source = "Facebook (every post on the Page, by hand or by the app)"
            try:
                for page in pages:
                    client = facebook.FacebookClient(page["token"], page["id"])
                    for day in days:
                        self._schedule(lambda d=day, n=page["name"]: self._say(f"Counting {n}: {d}…",
                                                                                theme.ACCENT_TEXT))
                        counts.setdefault(str(day), {})[page["name"]] = len(client.posts_on_day(page["id"], day))
            except Exception as exc:
                log_line("posted count from Facebook failed", str(exc)[:200])
                source = "this PC's posting log only (Facebook couldn't be reached)"
                names = {p["id"]: p["name"] for p in pages}
                counts = {}
                for entry in facebook.load_log().values():
                    day = entry.get("posted_at", "")[:10]
                    if str(start) <= day <= str(end):
                        name = names.get(entry.get("page_id", ""), "?")
                        counts.setdefault(day, {}).setdefault(name, 0)
                        counts[day][name] += 1
            self._schedule(lambda: show(counts, source))

        def show(counts: dict[str, dict[str, int]], source: str) -> None:
            names = [p["name"] for p in pages]
            lines = [f"{'Day':<12}" + "".join(f"{n[:16]:>18}" for n in names) + f"{'Total':>8}"]
            totals = {n: 0 for n in names}
            for day in days:
                row = counts.get(str(day), {})
                for n in names:
                    totals[n] += row.get(n, 0)
                lines.append(f"{day.strftime('%a %b %d'):<12}" + "".join(f"{row.get(n, 0):>18}" for n in names)
                             + f"{sum(row.get(n, 0) for n in names):>8}")
            lines.append(f"{'TOTAL':<12}" + "".join(f"{totals[n]:>18}" for n in names) + f"{sum(totals.values()):>8}")
            win = ctk.CTkToplevel(self)
            win.title("Posted count")
            win.configure(fg_color=theme.BACKGROUND)
            win.transient(self.winfo_toplevel())
            box = ctk.CTkTextbox(win, width=120 + 150 * max(1, len(names)), height=60 + 22 * len(lines),
                                 font=theme.mono(13), fg_color=theme.SURFACE, text_color=theme.TEXT)
            box.pack(padx=16, pady=(16, 6), fill="both", expand=True)
            box.insert("1.0", "\n".join(lines))
            ctk.CTkLabel(win, text=f"Counted from {source}.", font=theme.font(11),
                         text_color=theme.TEXT_MUTED).pack(padx=16, pady=(0, 8))

            # copyable pay summary: OCT26 - 20 … Total: 94 x 30 = 2820 (both Pages together)
            bar = ctk.CTkFrame(win, fg_color="transparent")
            bar.pack(fill="x", padx=16)
            ctk.CTkLabel(bar, text="₱ per post", font=theme.font(12), text_color=theme.TEXT).pack(side="left")
            rate = ctk.StringVar(value=str(self._settings.pay_rate or 30))
            ctk.CTkEntry(bar, textvariable=rate, width=60, height=28, font=theme.mono(12)).pack(side="left", padx=8)
            summary = ctk.CTkTextbox(win, height=40 + 20 * len(days), font=theme.mono(13), fg_color=theme.SURFACE,
                                     text_color=theme.TEXT)
            summary.pack(fill="x", padx=16, pady=8)

            def build_summary(*_a) -> str:
                try:
                    each = int(rate.get().strip() or 0)
                except ValueError:
                    each = 0
                per_day = [(day, sum(counts.get(str(day), {}).get(n, 0) for n in names)) for day in days]
                total = sum(n for _d, n in per_day)
                text = "\n".join(f"{day.strftime('%b%d').upper()} - {n}" for day, n in per_day)
                text += f"\n\nTotal: {total} x {each} = {total * each:,}"
                summary.delete("1.0", "end")
                summary.insert("1.0", text)
                return text

            def copy_summary() -> None:
                text = build_summary()
                try:
                    self._settings.pay_rate = int(rate.get().strip())
                    self._settings.save()
                except ValueError:
                    pass
                self.clipboard_clear()
                self.clipboard_append(text)
                copy_btn.configure(text="Copied ✓")

            rate.trace_add("write", build_summary)
            copy_btn = PrimaryButton(bar, "Copy summary", copy_summary, width=130, height=28)
            copy_btn.pack(side="right")
            build_summary()
            ctk.CTkLabel(win, text="", height=6).pack()
            self._say("Posted count ready.", theme.SUCCESS)

        threading.Thread(target=work, daemon=True).start()

    def delete_posts(self) -> None:
        """Delete the posts of a wrong batch: pick that Excel + the day; posts whose caption has one of its links
        are listed, and only deleted after you say yes. Deleted posts leave the posting log (so they can be re-posted)."""
        from tkinter import filedialog, messagebox, simpledialog
        import datetime as dt
        if self._running:
            return
        sheet = filedialog.askopenfilename(parent=self, title="The Excel of the WRONG posts (e.g. DEC02IC.xlsx)",
                                           initialdir=str(Path(self._excel.get()).parent) if self._excel.get() else None,
                                           filetypes=[("Excel file", "*.xlsx")])
        if not sheet:
            return
        day_text = simpledialog.askstring("Delete posts", "Which day were they posted? (YYYY-MM-DD)",
                                          initialvalue=time.strftime("%Y-%m-%d"), parent=self)
        if not day_text:
            return
        try:
            day = dt.date.fromisoformat(day_text.strip())
            h, entries = excel.read_table(Path(sheet))
        except Exception as exc:
            self._say(f"Couldn't use that: {exc}", theme.DANGER)
            return
        links = {v.strip().rstrip("/") for row in entries for v in row if v.lower().startswith("http")}
        page_id, token, name = self._settings.fb_page_id, self._settings.fb_token, self._settings.fb_page_name
        self._say(f"Looking for those posts on {name} on {day}…", theme.ACCENT_TEXT)

        def find() -> None:
            try:
                posts = facebook.FacebookClient(token, page_id).posts_on_day(page_id, day)
            except Exception as exc:
                message = str(exc)
                self._schedule(lambda: self._say(f"Couldn't read the Page's posts: {message}", theme.DANGER))
                return
            hits = [p for p in posts if any(link in p["message"] for link in links)]
            self._schedule(lambda: confirm(hits, len(posts)))

        def confirm(hits: list[dict], total: int) -> None:
            if not hits:
                self._say(f"None of the {total} posts on {name} on {day} have links from {Path(sheet).name}.",
                          theme.WARNING)
                return
            sample = "\n".join(f"{p['time']}  {p['message'].splitlines()[-1][:40]}" for p in hits[:12])
            more = f"\n… and {len(hits) - 12} more" if len(hits) > 12 else ""
            if not messagebox.askyesno(
                    "Delete posts", f"PERMANENTLY delete {len(hits)} of the {total} posts on {name} on {day}?\n"
                    f"(their captions have links from {Path(sheet).name})\n\n{sample}{more}\n\n"
                    "This can't be undone.", icon="warning", parent=self):
                self._say("Nothing deleted.", theme.TEXT_MUTED)
                return
            self._running = True
            self._refresh_buttons()
            threading.Thread(target=delete, args=(hits,), daemon=True).start()

        def delete(hits: list[dict]) -> None:
            client = facebook.FacebookClient(token, page_id)
            gone, failed = set(), 0
            for n, post in enumerate(hits, 1):
                self._schedule(lambda n=n: self._say(f"Deleting {n}/{len(hits)}…", theme.ACCENT_TEXT))
                try:
                    client.delete_post(post["id"])
                    gone.add(facebook.split_id(post["id"])[1])
                except Exception as exc:
                    failed += 1
                    log_line("delete post failed", f"{post['id']}: {str(exc)[:200]}")
                time.sleep(1.5)
            facebook.forget_posts(gone)

            def finished() -> None:
                self._running = False
                self._refresh_buttons()
                self._say(f"Deleted {len(gone)} post(s)." + (f" {failed} couldn't be deleted (see error log)."
                          if failed else " ✓ Those videos can be posted again."),
                          theme.WARNING if failed else theme.SUCCESS)
            self._schedule(finished)

        threading.Thread(target=find, daemon=True).start()

    def _plan_from_log(self):
        """Posts of one day on the Page picked at the top, oldest first, paired with the Excel rows in order."""
        from tkinter import messagebox, simpledialog
        sheet = Path(self._excel.get())
        if not sheet.is_file():
            self._say("Choose the CORRECT converted Excel in Links file first, then press Update links.", theme.DANGER)
            return None
        day = simpledialog.askstring("Update links", "Which day were they posted? (YYYY-MM-DD)",
                                     initialvalue=time.strftime("%Y-%m-%d"), parent=self)
        if not day:
            return None
        page_id = self._settings.fb_page_id
        log = facebook.load_log()
        posts = sorted(((v.get("posted_at", ""), k, v) for k, v in log.items()
                        if v.get("page_id") == page_id and v.get("posted_at", "").startswith(day.strip())
                        and v.get("video_id")), key=lambda t: t[0])
        try:
            pairs = [(l, sid) for l, sid in excel.read_rows(sheet) if l]
        except Exception as exc:
            self._say(f"Couldn't read the Excel file: {exc}", theme.DANGER)
            return None
        code = (self._active_page() or {}).get("code", "").upper()
        mine = [p for p in pairs if excel.code_of(p[1]) == code] or pairs
        if not posts or not mine:
            self._say(f"No posts on {self._settings.fb_page_name} on {day}, or no rows in the Excel.", theme.DANGER)
            return None
        n = min(len(posts), len(mine))
        if not messagebox.askyesno("Update links", f"{len(posts)} posts on {self._settings.fb_page_name} on {day}, "
                                   f"{len(mine)} rows in the Excel.\n\nUpdate the first {n} posts, in posting order, "
                                   f"with rows 1–{n}?\n(First: {Path(posts[0][1]).name} → {mine[0][1]})", parent=self):
            return None
        template = self._template.get("1.0", "end").strip()
        jobs, captions = [], {}
        for i in range(n):
            _when, path, entry = posts[i]
            link, sub_id = mine[i]
            job = Job(Path(path), link, sub_id, caption_name(sub_id, ""), post_id=entry.get("post_id", ""),
                      state="done", video_id=entry.get("video_id", ""), page_id=page_id,
                      token=self._settings.fb_token, page_name=self._settings.fb_page_name)
            jobs.append((i, job))
            captions[i] = facebook.caption(template, link, job.product)
        return jobs, captions, {}

    def fix_post_ids(self) -> None:
        """Button: fetch post IDs that are still pending (e.g. Facebook was slow)."""
        token = self._token.get().strip() or self._settings.fb_token
        pending = [j for j in self._jobs if j.state == "done" and not j.post_id and j.video_id]
        if not pending:
            self._say("Every posted video already has its post ID ✓", theme.ACCENT_TEXT)
            return
        self._say(f"Getting {len(pending)} missing post ID(s) from Facebook…")

        def work() -> None:
            pages = {(j.page_id or self._settings.fb_page_id): (j.token or token) for j in pending}
            fixed = sum(self._fix_missing_ids(facebook.FacebookClient(t, pid)) for pid, t in pages.items())
            left = len(pending) - fixed
            self._schedule(lambda: self._say(
                f"Fixed {fixed} post ID(s)." + (f" {left} still pending: try again in a few minutes." if left else " ✓"),
                theme.WARNING if left else theme.ACCENT_TEXT))

        threading.Thread(target=work, daemon=True).start()

    def _finished(self) -> None:
        self._running = False
        self.on_posting_page(self._settings.fb_page_id)   # top switcher back to the Page you picked
        self.refresh_progress()
        done = sum(1 for j in self._jobs if j.state == "done")
        failed = sum(1 for j in self._jobs if j.state == "failed")
        self._say(f"Done: {done} posted" + (f", {failed} failed (press Start posting to retry them)" if failed else "")
                  + ". Copy post IDs copies them in video order.", theme.ACCENT_TEXT if not failed else theme.DANGER)
        self._refresh_buttons()

    def stop(self) -> None:
        self._stop.set()
        self._say("Stopping after the current video…")

    def posted_ids(self) -> list[str]:
        return [facebook.split_id(j.post_id)[1] for j in self._jobs if j.post_id]

    def _copy_ads_rows(self) -> None:
        """Rows for the ads sheet, ready to paste into column A: ad account | Page | sub ID | pageid_postid.
        Every posted video in order (both Pages when the file had IC and DT)."""
        from tkinter import simpledialog
        posted = [j for j in self._jobs if j.state == "done"]
        if not posted:
            self._say("Nothing posted in this list yet. Load the videos + links you posted first.", theme.DANGER)
            return
        account = simpledialog.askstring("Copy for ads sheet", "Ad account label:",
                                         initialvalue=self._settings.ad_account or "ad account 4", parent=self)
        if account is None:
            return
        self._settings.ad_account = account.strip()
        self._settings.save()
        lines, missing = [], 0
        for job in posted:
            page_id = job.page_id or self._settings.fb_page_id
            page_name = job.page_name or self._settings.fb_page_name
            post = facebook.split_id(job.post_id)[1] if job.post_id else ""
            if not post:
                missing += 1
            lines.append("\t".join([account.strip(), page_name, job.sub_id, f"{page_id}_{post}" if post else ""]))
        self.clipboard_clear()
        self.clipboard_append("\n".join(lines))
        self._say(f"Copied {len(lines)} rows (ad account · Page · sub ID · post ID). Click cell A of the first empty "
                  "row in the ads sheet and paste." + (f"  ⚠ {missing} post ID(s) still missing: press Fix post IDs "
                  "first." if missing else ""), theme.WARNING if missing else theme.SUCCESS)

    def _copy_post_ids(self) -> None:
        """Full IDs for your boss: 584817111379300_122219645510763039, one per line in video order."""
        ids = []
        for job in self._jobs:
            if not job.post_id:
                ids.append("")          # blank line keeps the order for videos that didn't post
                continue
            page_id = job.page_id or "".join(ch for ch in self._page_id.get() if ch.isdigit()) \
                or self._settings.fb_page_id
            _, post = facebook.split_id(job.post_id)
            ids.append(f"{page_id}_{post}" if page_id else post)
        self.clipboard_clear()
        self.clipboard_append("\n".join(ids))
        pending = sum(1 for j in self._jobs if j.state == "done" and not j.post_id)
        self._say(f"Copied {sum(1 for i in ids if i)} post IDs (pageid_postid), one per line in video order."
                  + (f" ⚠ {pending} still pending (blank lines): press Fix post IDs." if pending else ""),
                  theme.WARNING if pending else theme.ACCENT_TEXT)


class JobRow(ctk.CTkFrame):
    def __init__(self, master, number: int, job: Job, text: str, on_edit=None):
        super().__init__(master, fg_color=theme.SURFACE_RAISED, corner_radius=10)
        self.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(self, text=f"{number:02d}", width=28, font=theme.mono(12),
                     text_color=theme.TEXT_FAINT).grid(row=0, column=0, rowspan=2, padx=(10, 6), pady=4)
        top = ctk.CTkFrame(self, fg_color="transparent", height=20)
        top.grid(row=0, column=1, sticky="ew", pady=(4, 0))
        name = job.video.name if len(job.video.name) <= 44 else job.video.name[:41] + "…"
        ctk.CTkLabel(top, text=name, anchor="w", height=18, font=theme.font(11, "bold"),
                     text_color=theme.TEXT).pack(side="left")
        self._match = ctk.CTkLabel(top, text="", anchor="w", height=18, font=theme.font(11, "bold"))
        self._match.pack(side="left", padx=10)
        self._caption = ctk.CTkTextbox(self, height=40, fg_color=theme.BACKGROUND, border_width=0,
                                       corner_radius=6, font=theme.font(11), text_color=theme.TEXT_MUTED,
                                       activate_scrollbars=False)
        self._caption.grid(row=1, column=1, sticky="ew", pady=(0, 4))
        self._caption.insert("1.0", text)
        if on_edit:
            self._caption.bind("<KeyRelease>", lambda _e: on_edit())
        self._state = ctk.CTkLabel(self, text="Waiting", width=230, anchor="e", font=theme.font(11),
                                   text_color=theme.TEXT_FAINT, wraplength=230)
        self._state.grid(row=0, column=2, rowspan=2, padx=12)
        self._check = GhostButton(self, "Check ↗", lambda: webbrowser.open(self._url), width=86, height=30)
        self._url = ""
        if not job.link:
            self.show("⚠ no converted link for this video", theme.DANGER)

    def set_match(self, text: str, color: str) -> None:
        self._match.configure(text=text, text_color=color)

    def enable_check(self, url: str) -> None:
        """Show the [Check ↗] button that opens the post on Facebook."""
        self._url = url
        self._check.grid(row=0, column=3, rowspan=2, padx=(0, 12))

    def set_caption(self, text: str) -> None:
        self._caption.delete("1.0", "end")
        self._caption.insert("1.0", text)

    def caption(self) -> str:
        return self._caption.get("1.0", "end").strip()

    def show(self, text: str, color: str) -> None:
        self._state.configure(text=text, text_color=color)
