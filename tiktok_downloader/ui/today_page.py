"""Today: the batch at a glance and the one next step to do."""

from __future__ import annotations

import datetime as dt
from typing import Callable

import customtkinter as ctk

from ..models import QueueItem, Status
from . import theme
from .widgets import Card, Eyebrow, GhostButton, PrimaryButton

Action = Callable[[], None]


class TodayPage(ctk.CTkFrame):
    def __init__(self, master, *, get_items: Callable[[], list[QueueItem]], get_batch: Callable[[], str],
                 get_page: Callable[[], dict | None], get_folder: Callable[[], str],
                 steps: dict[str, Action], on_count: Action, on_load_saved: Action, on_change_date: Action):
        super().__init__(master, fg_color="transparent")
        self._get_items = get_items
        self._get_batch = get_batch
        self._get_page = get_page
        self._get_folder = get_folder
        self._steps = steps          # "collect", "gdrive", "subids", "excel", "post", "report" -> open that page
        self.grid_columnconfigure(0, weight=1)

        # --- header
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        left = ctk.CTkFrame(head, fg_color="transparent")
        left.pack(side="left")
        self._day = ctk.CTkLabel(left, font=theme.font(12), text_color=theme.TEXT_MUTED, height=18)
        self._day.pack(anchor="w")
        self._title = ctk.CTkLabel(left, font=theme.font(26, "bold"), text_color=theme.TEXT, height=34)
        self._title.pack(anchor="w")
        GhostButton(head, "📈 Weekly count & pay", on_count, width=180).pack(side="right")
        GhostButton(head, "🗂 Load saved list", on_load_saved, width=150).pack(side="right", padx=(0, 8))
        GhostButton(head, "📅 Change date", on_change_date, width=130).pack(side="right", padx=(0, 8))

        # --- next step
        self._next = Card(self)
        self._next.grid(row=1, column=0, sticky="ew")
        self._next.grid_columnconfigure(1, weight=1)
        self._badge = ctk.CTkLabel(self._next, text="1", width=48, height=48, corner_radius=12,
                                   fg_color=theme.ACCENT_SOFT, text_color=theme.ACCENT, font=theme.font(20, "bold"))
        self._badge.grid(row=0, column=0, rowspan=3, padx=(theme.PAD, 16), pady=theme.PAD)
        Eyebrow(self._next, "NEXT STEP", color=theme.ACCENT_TEXT).grid(row=0, column=1, sticky="sw", pady=(theme.PAD, 0))
        self._next_title = ctk.CTkLabel(self._next, anchor="w", font=theme.font(17, "bold"), text_color=theme.TEXT)
        self._next_title.grid(row=1, column=1, sticky="ew")
        self._next_detail = ctk.CTkLabel(self._next, anchor="w", justify="left", font=theme.font(12),
                                         text_color=theme.TEXT_MUTED, wraplength=520)
        self._next_detail.grid(row=2, column=1, sticky="new", pady=(0, theme.PAD))
        self._second = GhostButton(self._next, "", lambda: None, width=150, height=40)
        self._second.grid(row=0, column=2, rowspan=3, padx=(8, 8))
        self._go = PrimaryButton(self._next, "", lambda: None, width=190, height=44)
        self._go.grid(row=0, column=3, rowspan=3, padx=(0, theme.PAD))

        # --- numbers
        grid = ctk.CTkFrame(self, fg_color="transparent")
        grid.grid(row=2, column=0, sticky="ew", pady=(14, 0))
        self._tiles: dict[str, tuple[ctk.CTkLabel, ctk.CTkLabel, ctk.CTkProgressBar]] = {}
        for i, (key, title) in enumerate((("videos", "VIDEOS"), ("named", "SCANNED"),
                                          ("shops", "WITH SHOP"), ("subids", "SUB IDS READY"))):
            grid.grid_columnconfigure(i, weight=1, uniform="tile")
            tile = Card(grid)
            tile.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 6, 0 if i == 3 else 6))
            Eyebrow(tile, title).pack(anchor="w", padx=16, pady=(14, 0))
            value = ctk.CTkLabel(tile, text="0", font=theme.font(26, "bold"), text_color=theme.TEXT, height=34)
            value.pack(anchor="w", padx=16)
            bar = ctk.CTkProgressBar(tile, height=6, corner_radius=3, fg_color=theme.SURFACE_RAISED,
                                     progress_color=theme.ACCENT)
            bar.pack(fill="x", padx=16, pady=(4, 6))
            bar.set(0)
            note = ctk.CTkLabel(tile, text="", font=theme.font(11), text_color=theme.TEXT_MUTED, height=16, anchor="w")
            note.pack(fill="x", padx=16, pady=(0, 14))
            self._tiles[key] = (value, note, bar)

        # --- page + flow
        flow = Card(self)
        flow.grid(row=3, column=0, sticky="ew", pady=(14, 0))
        Eyebrow(flow, "THE DAILY FLOW").pack(anchor="w", padx=theme.PAD, pady=(14, 6))
        row = ctk.CTkFrame(flow, fg_color="transparent")
        row.pack(fill="x", padx=theme.PAD, pady=(0, 14))
        for i, (key, label) in enumerate((("collect", "1  Collect videos"), ("subids", "2  Sub IDs & shops"),
                                          ("excel", "3  Boss file"), ("post", "4  Post to Pages"),
                                          ("report", "5  Report & pay"))):
            row.grid_columnconfigure(i, weight=1, uniform="flow")
            GhostButton(row, label, steps[key], height=40).grid(row=0, column=i, sticky="ew",
                                                                 padx=(0 if i == 0 else 4, 0 if i == 4 else 4))
        self._page_line = ctk.CTkLabel(flow, anchor="w", font=theme.font(12), text_color=theme.TEXT_MUTED)
        self._page_line.pack(fill="x", padx=theme.PAD, pady=(0, 14))
        self.refresh()

    def refresh(self) -> None:
        items = self._get_items()
        today = dt.date.today()
        page = self._get_page() or {}
        code = page.get("code", "")
        batch = self._get_batch()
        self._day.configure(text=today.strftime("%A, %b %d").replace(" 0", " "))
        self._title.configure(text=f"Batch {batch}{code}" if batch else "Today")
        self._page_line.configure(
            text=f"Page: {page.get('name', 'not connected yet')}   ·   code {code or '—'}   ·   "
                 f"videos folder: {self._get_folder() or '—'}")

        total = len(items)
        saved = sum(1 for i in items if i.status == Status.DONE)
        busy = sum(1 for i in items if i.status in (Status.WAITING, Status.DOWNLOADING))
        failed = sum(1 for i in items if i.status == Status.FAILED)
        named = sum(1 for i in items if i.product)
        shops = sum(1 for i in items if i.product and i.product.shop)
        subids = sum(1 for i in items if i.product and i.product.display_sub_id)

        def tile(key: str, value: int, of: int, note: str) -> None:
            label, small, bar = self._tiles[key]
            label.configure(text=str(value) if key == "videos" else f"{value}/{of}" if of else "0")
            small.configure(text=note)
            bar.set(1.0 if key == "videos" and value else (value / of if of else 0))
            bar.configure(progress_color=theme.SUCCESS if of and value >= of else theme.ACCENT)
        tile("videos", total, total, f"{saved} saved" + (f" · {busy} downloading" if busy else "")
             + (f" · {failed} failed" if failed else ""))
        tile("named", named, total, "Gemini product names")
        tile("shops", shops, named, "from your shop list")
        tile("subids", subids, total, f"date {batch}" if batch else "")

        if not total:
            step = ("1", "Get today's videos", "Paste TikTok links, or Google Drive folder links. "
                    "Or load the list you scanned before.", ("Paste TikTok links", self._steps["collect"]),
                    ("Google Drive", self._steps["gdrive"]))
        elif busy:
            step = ("1", f"Downloading… {saved}/{total}", "You can keep working. Scanning starts by itself when on.",
                    ("Open downloads", self._steps["collect"]), None)
        elif named < total:
            step = ("2", f"Scan {total - named} video(s) with Gemini", "Products get named, then every sub ID is made "
                    "at once.", ("Open Sub IDs", self._steps["subids"]), None)
        elif shops < named:
            step = ("2", f"Add shop names ({named - shops} missing)", "Use 📝 Shops from list, or select rows and add "
                    "a shop.", ("Open Sub IDs", self._steps["subids"]), None)
        else:
            step = ("3", "Make the boss file, then post", f"{subids} sub IDs ready. Send the Excel to your boss, then "
                    "load his converted file in Post to Pages.", ("Make the Excel", self._steps["excel"]),
                    ("Post to Pages", self._steps["post"]))
        badge, title, detail, main, second = step
        self._badge.configure(text=badge)
        self._next_title.configure(text=title)
        self._next_detail.configure(text=detail)
        self._go.configure(text=main[0], command=main[1])
        if second:
            self._second.configure(text=second[0], command=second[1])
            self._second.grid()
        else:
            self._second.grid_remove()
