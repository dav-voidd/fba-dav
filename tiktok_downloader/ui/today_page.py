"""Today: the batch at a glance and the one next step to do."""

from __future__ import annotations

import datetime as dt
from typing import Callable

import customtkinter as ctk

from ..models import QueueItem, Status
from . import theme
from .widgets import Card, Eyebrow, GhostButton, PrimaryButton, TextButton

Action = Callable[[], None]


class TodayPage(ctk.CTkFrame):
    def __init__(self, master, *, get_items: Callable[[], list[QueueItem]], get_batch: Callable[[], str],
                 get_page: Callable[[], dict | None], get_folder: Callable[[], str],
                 steps: dict[str, Action], on_count: Action, on_load_saved: Action, on_change_date: Action,
                 settings=None):
        super().__init__(master, fg_color="transparent")
        self._get_items = get_items
        self._get_batch = get_batch
        self._get_page = get_page
        self._get_folder = get_folder
        self._steps = steps          # "collect", "gdrive", "subids", "excel", "post", "report" -> open that page
        self._settings = settings
        self._week: dict = {}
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

        # --- each Page (left) + recent batches (right)
        lower = ctk.CTkFrame(self, fg_color="transparent")
        lower.grid(row=3, column=0, sticky="ew", pady=(14, 0))
        lower.grid_columnconfigure(0, weight=1)
        self._pages_box = ctk.CTkFrame(lower, fg_color="transparent")
        self._pages_box.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        recent = Card(lower, width=300)
        recent.grid(row=0, column=1, sticky="nsew")
        top = ctk.CTkFrame(recent, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(14, 4))
        Eyebrow(top, "RECENT PROGRESS").pack(side="left")
        TextButton(top, "Report ›", steps["report"]).pack(side="right")
        self._recent = ctk.CTkFrame(recent, fg_color="transparent")
        self._recent.pack(fill="x", padx=18, pady=(0, 14))

        # --- this week strip
        week = Card(self)
        week.grid(row=4, column=0, sticky="ew", pady=(14, 0))
        Eyebrow(week, "THIS WEEK").pack(side="left", padx=(theme.PAD, 18), pady=14)
        self._days = ctk.CTkFrame(week, fg_color="transparent")
        self._days.pack(side="left", fill="x", expand=True)
        money = ctk.CTkFrame(week, fg_color="transparent")
        money.pack(side="right", padx=theme.PAD, pady=10)
        self._week_pay = ctk.CTkLabel(money, text="…", font=theme.font(20, "bold"), text_color=theme.TEXT, height=26,
                                      anchor="e")
        self._week_pay.pack(anchor="e")
        self._week_posts = ctk.CTkLabel(money, text="", font=theme.font(11), text_color=theme.TEXT_MUTED, height=16,
                                        anchor="e")
        self._week_posts.pack(anchor="e")
        self._page_line = None
        self.refresh()

    def refresh(self) -> None:
        items = self._get_items()
        today = dt.date.today()
        page = self._get_page() or {}
        code = page.get("code", "")
        batch = self._get_batch()
        self._day.configure(text=today.strftime("%A, %b %d").replace(" 0", " "))
        self._title.configure(text=f"Batch {batch}{code}" if batch else "Today")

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

    # ------------------------------------------------------------ pages, recent, week

    def refresh_pages(self) -> None:
        """Per-Page numbers from each Page's folder + the posting log (reads files, so not on every tick)."""
        from pathlib import Path
        from ..products import facebook, scan_memory
        pages = list(getattr(self._settings, "fb_pages", []) or [])
        log = facebook.load_log()
        today = str(dt.date.today())
        for child in self._pages_box.winfo_children():
            child.destroy()
        for i, page in enumerate(pages):
            self._pages_box.grid_columnconfigure(i, weight=1, uniform="page")
            folder = Path(page.get("folder") or "")
            videos = len(facebook.video_files(folder)) if page.get("folder") and folder.is_dir() else 0
            notes = scan_memory._read_note(folder) if page.get("folder") and folder.is_dir() else {}
            with_id = sum(1 for cols in notes.values() if cols[5])
            with_shop = sum(1 for cols in notes.values() if cols[5] and cols[3])
            posted = sum(1 for e in log.values() if e.get("page_id") == page.get("id")
                         and e.get("posted_at", "")[:10] == today)
            card = Card(self._pages_box)
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 7, 0))
            head = ctk.CTkFrame(card, fg_color="transparent")
            head.pack(fill="x", padx=18, pady=(14, 8))
            names = ctk.CTkFrame(head, fg_color="transparent")
            names.pack(side="left")
            ctk.CTkLabel(names, text=page.get("name", "?"), font=theme.font(14, "bold"), text_color=theme.TEXT,
                         height=18, anchor="w").pack(anchor="w")
            ctk.CTkLabel(names, text=f"{page.get('code') or '—'} · {folder.name or 'no folder'}", font=theme.font(11),
                         text_color=theme.TEXT_MUTED, height=16, anchor="w").pack(anchor="w")
            ctk.CTkLabel(head, text=str(videos), font=theme.font(24, "bold"), text_color=theme.ACCENT).pack(side="right")
            for label, value, of in (("Videos in folder", videos, videos), ("Sub IDs saved", with_id, videos),
                                     ("With shop", with_shop, videos), ("Posted today", posted, videos)):
                row = ctk.CTkFrame(card, fg_color="transparent")
                row.pack(fill="x", padx=18, pady=2)
                ctk.CTkLabel(row, text=label, font=theme.font(12), text_color=theme.TEXT_MUTED, width=110,
                             anchor="w").pack(side="left")
                bar = ctk.CTkProgressBar(row, height=8, corner_radius=4, fg_color=theme.SURFACE_RAISED,
                                         progress_color=theme.SUCCESS if of and value >= of else theme.ACCENT)
                bar.pack(side="left", fill="x", expand=True, padx=8)
                bar.set(value / of if of else 0)
                ctk.CTkLabel(row, text=f"{value}/{of}", font=theme.mono(11), text_color=theme.TEXT, width=56,
                             anchor="e").pack(side="left")
            ctk.CTkLabel(card, text="", height=8).pack()
        if not pages:
            ctk.CTkLabel(self._pages_box, text="Connect your Facebook Pages in Post to Pages → More → Page setup.",
                         font=theme.font(12), text_color=theme.TEXT_MUTED).grid(row=0, column=0, sticky="w")

        # recent progress: posts per day per Page from this PC's posting log, newest first
        for child in self._recent.winfo_children():
            child.destroy()
        code_of = {p.get("id"): (p.get("code") or p.get("name", "?")) for p in pages}
        per_day: dict[str, dict[str, int]] = {}
        for entry in log.values():
            day = entry.get("posted_at", "")[:10]
            if day:
                key = code_of.get(entry.get("page_id"), "?")
                per_day.setdefault(day, {}).setdefault(key, 0)
                per_day[day][key] += 1
        for day in sorted(per_day, reverse=True)[:6]:
            try:
                label = dt.date.fromisoformat(day).strftime("%b%d").upper()
            except ValueError:
                label = day
            parts = per_day[day]
            row = ctk.CTkFrame(self._recent, fg_color="transparent")
            row.pack(fill="x", pady=2)
            ctk.CTkLabel(row, text=label, font=theme.mono(12), text_color=theme.TEXT, width=60, anchor="w").pack(
                side="left")
            ctk.CTkLabel(row, text="  ·  ".join(f"{k} {n}" for k, n in sorted(parts.items())), font=theme.font(12),
                         text_color=theme.TEXT_MUTED, anchor="w").pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(row, text=str(sum(parts.values())), font=theme.font(12, "bold"), text_color=theme.TEXT,
                         width=36, anchor="e").pack(side="left")
        if not per_day:
            ctk.CTkLabel(self._recent, text="Nothing posted from this PC yet.", font=theme.font(12),
                         text_color=theme.TEXT_MUTED).pack(anchor="w")

    def set_week(self, week: dict) -> None:
        self._week = week
        for child in self._days.winfo_children():
            child.destroy()
        days = week.get("days") or []
        counts = week.get("counts") or {}
        loading = week.get("loading")
        for day in days:
            cell = ctk.CTkFrame(self._days, fg_color="transparent")
            cell.pack(side="left", expand=True)
            ctk.CTkLabel(cell, text=day.strftime("%a").upper(), font=theme.font(10), text_color=theme.TEXT_MUTED,
                         height=14).pack()
            n = sum(counts.get(str(day), {}).values())
            text = "…" if loading else ("–" if day > dt.date.today() else str(n))
            ctk.CTkLabel(cell, text=text, font=theme.font(14, "bold"),
                         text_color=theme.ACCENT if day == dt.date.today() else theme.TEXT, height=20).pack()
        total = sum(sum(v.values()) for v in counts.values()) if days else 0
        rate = int(getattr(self._settings, "pay_rate", 30) or 30)
        self._week_pay.configure(text="…" if loading or not days else f"₱{total * rate:,}")
        self._week_posts.configure(text="" if loading or not days else f"{total} posts")
