"""Report & pay: counts from Facebook, the ads-sheet rows and the post ID tools, in one place."""

from __future__ import annotations

from typing import Callable

import customtkinter as ctk

from . import theme
from .widgets import Card, Eyebrow, GhostButton, PrimaryButton

Action = Callable[[], None]


class ReportPage(ctk.CTkFrame):
    def __init__(self, master, *, facebook_page, open_tool: Callable[[str], None], tools: dict[str, str]):
        super().__init__(master, fg_color="transparent")
        self._fb = facebook_page
        self.grid_columnconfigure((0, 1), weight=1, uniform="col")

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 14))
        ctk.CTkLabel(head, text="Report & pay", font=theme.font(24, "bold"), text_color=theme.TEXT).pack(side="left")
        ctk.CTkLabel(head, text="Counts come from Facebook itself, both Pages", font=theme.font(12),
                     text_color=theme.TEXT_MUTED).pack(side="left", padx=12, pady=(8, 0))

        pay = self._card(0, 0, "WEEKLY COUNT & PAY",
                         "Posts per Page per day, Sunday to Saturday by default. Shows the money total "
                         "and a summary you can copy.")
        PrimaryButton(pay, "📈 Count posts & pay", self._fb.show_counts, height=44).pack(fill="x", padx=theme.PAD,
                                                                                    pady=(0, theme.PAD))

        ads = self._card(0, 1, "ADS SHEET",
                         "Rows for the list you posted: ad account · Page · sub ID · pageid_postid. "
                         "Paste into cell A of the first empty row.")
        PrimaryButton(ads, "📋 Copy rows for ads sheet", self._fb._copy_ads_rows, height=44).pack(
            fill="x", padx=theme.PAD, pady=(0, theme.PAD))

        ids = self._card(1, 0, "POST IDS", "For the list loaded in Post to Pages.")
        row = ctk.CTkFrame(ids, fg_color="transparent")
        row.pack(fill="x", padx=theme.PAD, pady=(0, theme.PAD))
        GhostButton(row, "Copy post IDs only", self._fb._copy_post_ids, height=38).pack(side="left", fill="x",
                                                                                         expand=True)
        GhostButton(row, "Fix missing post IDs", self._fb.fix_post_ids, height=38).pack(side="left", fill="x",
                                                                                         expand=True, padx=(8, 0))

        more = self._card(1, 1, "BY DATE", "Find posts and reel links for any day, or check that posts are live.")
        row = ctk.CTkFrame(more, fg_color="transparent")
        row.pack(fill="x", padx=theme.PAD, pady=(0, theme.PAD))
        for i, (label, page) in enumerate(tools.items()):
            GhostButton(row, label, lambda p=page: open_tool(p), height=38).pack(
                side="left", fill="x", expand=True, padx=(0 if i == 0 else 8, 0))

        self._status = ctk.CTkLabel(self, text="", anchor="w", justify="left", font=theme.font(12),
                                    text_color=theme.TEXT_MUTED, wraplength=760)
        self._status.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        facebook_page.on_say = self._mirror

    def _card(self, row: int, col: int, title: str, text: str) -> Card:
        card = Card(self)
        card.grid(row=row + 1, column=col, sticky="nsew", padx=(0 if col == 0 else 7, 7 if col == 0 else 0),
                  pady=(0, 14))
        Eyebrow(card, title).pack(anchor="w", padx=theme.PAD, pady=(theme.PAD - 2, 4))
        ctk.CTkLabel(card, text=text, anchor="w", justify="left", font=theme.font(12), text_color=theme.TEXT_MUTED,
                     wraplength=360).pack(fill="x", padx=theme.PAD, pady=(0, 12))
        return card

    def _mirror(self, text: str, color: str) -> None:
        self._status.configure(text=text, text_color=color)
