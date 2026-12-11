"""Report & pay: this week's posts per Page per day (from Facebook), the pay, and the ads-sheet / post ID tools."""

from __future__ import annotations

import datetime as dt
from typing import Callable

import customtkinter as ctk

from . import theme
from .widgets import Card, Eyebrow, GhostButton, PrimaryButton, TextButton

Action = Callable[[], None]
PAGE_COLORS = ["#C8102E", "#2563EB", "#16803C", "#B45309"]
BAR_W = 300


def peso(n: int) -> str:
    return f"₱{n:,}"


class ReportPage(ctk.CTkFrame):
    def __init__(self, master, *, facebook_page, settings, open_tool: Callable[[str], None], tools: dict[str, str],
                 on_week: Callable[[int], None]):
        super().__init__(master, fg_color="transparent")
        self._fb = facebook_page
        self._settings = settings
        self._on_week = on_week          # load week (offset from this week)
        self._offset = 0
        self._week: dict = {}
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # --- header with week arrows
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        left = ctk.CTkFrame(head, fg_color="transparent")
        left.pack(side="left")
        self._source = ctk.CTkLabel(left, text="Counted live from Facebook", font=theme.font(12),
                                    text_color=theme.TEXT_MUTED, height=18)
        self._source.pack(anchor="w")
        ctk.CTkLabel(left, text="Report & pay", font=theme.font(26, "bold"), text_color=theme.TEXT,
                     height=34).pack(anchor="w")
        GhostButton(head, "↻", lambda: self._load(self._offset), width=40).pack(side="right", padx=(8, 0))
        GhostButton(head, "›", lambda: self._load(self._offset + 1), width=40).pack(side="right")
        self._range = ctk.CTkLabel(head, text="", font=theme.font(13, "bold"), text_color=theme.TEXT, width=200)
        self._range.pack(side="right", padx=8)
        GhostButton(head, "‹", lambda: self._load(self._offset - 1), width=40).pack(side="right")

        # --- three cards
        cards = ctk.CTkFrame(self, fg_color="transparent")
        cards.grid(row=1, column=0, sticky="ew")
        for i in range(3):
            cards.grid_columnconfigure(i, weight=1, uniform="card")
        posts = Card(cards)
        posts.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        Eyebrow(posts, "POSTS THIS WEEK").pack(anchor="w", padx=20, pady=(16, 0))
        self._total = ctk.CTkLabel(posts, text="—", font=theme.font(32, "bold"), text_color=theme.TEXT, height=42)
        self._total.pack(anchor="w", padx=20)
        self._split = ctk.CTkLabel(posts, text="", font=theme.font(12), text_color=theme.TEXT_MUTED, height=18)
        self._split.pack(anchor="w", padx=20, pady=(0, 16))

        rate = Card(cards)
        rate.grid(row=0, column=1, sticky="nsew", padx=8)
        Eyebrow(rate, "RATE").pack(anchor="w", padx=20, pady=(16, 0))
        self._rate = ctk.CTkLabel(rate, text="", font=theme.font(32, "bold"), text_color=theme.TEXT, height=42)
        self._rate.pack(anchor="w", padx=20)
        TextButton(rate, "per post · change", self._change_rate).pack(anchor="w", padx=14, pady=(0, 12))

        pay = ctk.CTkFrame(cards, fg_color=theme.ACCENT, corner_radius=theme.RADIUS_CARD)
        pay.grid(row=0, column=2, sticky="nsew", padx=(8, 0))
        Eyebrow(pay, "WEEKLY PAY", color=theme.ACCENT_SOFT).pack(anchor="w", padx=20, pady=(16, 0))
        self._pay = ctk.CTkLabel(pay, text="—", font=theme.font(32, "bold"), text_color="#FFFFFF", height=42)
        self._pay.pack(anchor="w", padx=20)
        self._pay_posts = ctk.CTkLabel(pay, text="", font=theme.font(12), text_color=theme.ACCENT_SOFT, height=18)
        self._pay_posts.pack(anchor="w", padx=20, pady=(0, 16))

        # --- per day (left) + tools (right)
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=2, column=0, sticky="nsew", pady=(14, 0))
        body.grid_columnconfigure(0, weight=1)
        days = Card(body)
        days.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        top = ctk.CTkFrame(days, fg_color="transparent")
        top.pack(fill="x", padx=20, pady=(14, 6))
        ctk.CTkLabel(top, text="Per day", font=theme.font(14, "bold"), text_color=theme.TEXT).pack(side="left")
        self._copy = GhostButton(top, "Copy summary", self._copy_summary, width=130, height=32)
        self._copy.pack(side="right")
        self._rows = ctk.CTkFrame(days, fg_color="transparent")
        self._rows.pack(fill="x", padx=20)
        self._legend = ctk.CTkFrame(days, fg_color="transparent")
        self._legend.pack(fill="x", padx=20, pady=(8, 16))

        side = ctk.CTkFrame(body, fg_color="transparent", width=300)
        side.grid(row=0, column=1, sticky="nsew")
        ads = Card(side)
        ads.pack(fill="x")
        ctk.CTkLabel(ads, text="Ads sheet", font=theme.font(14, "bold"), text_color=theme.TEXT).pack(
            anchor="w", padx=18, pady=(14, 2))
        ctk.CTkLabel(ads, text="ad account · Page · sub ID · post ID,\nfor the list loaded in Post to Pages",
                     font=theme.font(11), text_color=theme.TEXT_MUTED, justify="left").pack(anchor="w", padx=18)
        PrimaryButton(ads, "📋 Copy rows for ads sheet", self._fb._copy_ads_rows, height=42, width=260).pack(
            padx=18, pady=(10, 16))
        also = Card(side)
        also.pack(fill="x", pady=(12, 0))
        ctk.CTkLabel(also, text="Also here", font=theme.font(14, "bold"), text_color=theme.TEXT).pack(
            anchor="w", padx=18, pady=(14, 6))
        for label, action in [("Copy post IDs only", self._fb._copy_post_ids),
                              ("Fix missing post IDs", self._fb.fix_post_ids),
                              ("Posted count (any dates)", self._fb.show_counts)] + \
                [(name, (lambda p=page: open_tool(p))) for name, page in tools.items()]:
            GhostButton(also, label, action, height=32, width=260).pack(padx=18, pady=2)
        ctk.CTkLabel(also, text="", height=8).pack()

        self._status = ctk.CTkLabel(self, text="", anchor="w", justify="left", font=theme.font(12),
                                    text_color=theme.TEXT_MUTED, wraplength=760)
        self._status.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        facebook_page.on_say = self._mirror
        self._render()

    # ------------------------------------------------------------------ data

    def _load(self, offset: int) -> None:
        self._offset = min(0, offset)
        self._on_week(self._offset)

    def set_week(self, week: dict) -> None:
        """week = {"offset", "days", "counts", "names", "codes", "source", "loading"}"""
        self._week = week
        self._offset = week.get("offset", 0)
        self._render()

    @property
    def _rate_value(self) -> int:
        return int(self._settings.pay_rate or 30)

    def _change_rate(self) -> None:
        dialog = ctk.CTkInputDialog(text="₱ per post:", title="Rate")
        value = dialog.get_input()
        if value and value.strip().isdigit():
            self._settings.pay_rate = int(value.strip())
            self._settings.save()
            self._render()

    def _copy_summary(self) -> None:
        if not self._week.get("days"):
            return
        from ..products.weekly import summary
        text = summary(self._week["counts"], self._week["days"], self._week["names"], self._rate_value)
        self.clipboard_clear()
        self.clipboard_append(text)
        self._copy.configure(text="Copied ✓")
        self.after(1500, lambda: self._copy.configure(text="Copy summary"))

    def _render(self) -> None:
        week = self._week
        days: list[dt.date] = week.get("days") or []
        names: list[str] = week.get("names") or []
        codes: dict[str, str] = week.get("codes") or {}
        counts = week.get("counts") or {}
        rate = self._rate_value
        self._rate.configure(text=peso(rate))
        if days:
            self._range.configure(text=f"{days[0].strftime('%a %b %d')} – {days[-1].strftime('%a %b %d')}")
        if week.get("loading"):
            self._source.configure(text="Counting posts on Facebook…", text_color=theme.ACCENT_TEXT)
        else:
            self._source.configure(text=f"Counted from {week.get('source', 'Facebook')}" if days else
                                   "Press ↻ to count this week", text_color=theme.TEXT_MUTED)
        per_page = {n: sum(counts.get(str(d), {}).get(n, 0) for d in days) for n in names}
        total = sum(per_page.values())
        ready = bool(days) and not week.get("loading")
        self._total.configure(text=str(total) if ready else "…")
        self._split.configure(text="  ·  ".join(f"{codes.get(n) or n} {c}" for n, c in per_page.items()))
        self._pay.configure(text=peso(total * rate) if ready else "…")
        self._pay_posts.configure(text=f"{total} posts" if ready else "")

        for child in self._rows.winfo_children():
            child.destroy()
        top = max([sum(counts.get(str(d), {}).values()) for d in days] + [1])
        for day in days:
            row = ctk.CTkFrame(self._rows, fg_color="transparent")
            row.pack(fill="x", pady=3)
            ctk.CTkLabel(row, text=day.strftime("%b%d").upper(), font=theme.mono(12), text_color=theme.TEXT,
                         width=64, anchor="w").pack(side="left")
            canvas = ctk.CTkCanvas(row, width=BAR_W, height=14, highlightthickness=0, bg=theme.SURFACE)
            canvas.pack(side="left", padx=(4, 10))
            canvas.create_rectangle(0, 0, BAR_W, 14, fill=theme.SURFACE_RAISED, width=0)
            x = 0
            day_counts = counts.get(str(day), {})
            for i, name in enumerate(names):
                w = BAR_W * day_counts.get(name, 0) / top
                if w:
                    canvas.create_rectangle(x, 0, x + w, 14, fill=PAGE_COLORS[i % len(PAGE_COLORS)], width=0)
                x += w
            n = sum(day_counts.values())
            future = day > dt.date.today()
            ctk.CTkLabel(row, text="–" if future else str(n), font=theme.font(12, "bold"), text_color=theme.TEXT,
                         width=40, anchor="e").pack(side="left")
        for child in self._legend.winfo_children():
            child.destroy()
        for i, name in enumerate(names):
            ctk.CTkLabel(self._legend, text="■", text_color=PAGE_COLORS[i % len(PAGE_COLORS)],
                         font=theme.font(13)).pack(side="left")
            ctk.CTkLabel(self._legend, text=f"{codes.get(name) or name}   ", font=theme.font(11),
                         text_color=theme.TEXT_MUTED).pack(side="left", padx=(3, 8))

    def _mirror(self, text: str, color: str) -> None:
        self._status.configure(text=text, text_color=color)
