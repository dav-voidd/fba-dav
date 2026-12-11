"""Left sidebar: logo, the Facebook Page switch, the daily flow (numbered steps) and the tools."""

from __future__ import annotations

from typing import Callable

import customtkinter as ctk

from .. import __app_name__, __version__
from . import theme

Action = Callable[[], None]


class Sidebar(ctk.CTkFrame):
    """Same API the old TopBar had (set_tab, add_page_switch, set_pages, show_update, set_stats)."""

    WIDTH = 214

    def __init__(self, master):
        super().__init__(master, width=self.WIDTH, fg_color=theme.SURFACE, corner_radius=0,
                         border_width=0)
        self.grid_propagate(False)
        self.pack_propagate(False)
        self._buttons: dict[str, ctk.CTkButton] = {}
        self._labels: dict[str, str] = {}
        self._on_change: Callable[[str], None] | None = None
        self._page_menu: ctk.CTkSegmentedButton | None = None
        self._page_labels: list[str] = []
        self.short_names: dict[str, str] = {}
        self._update: ctk.CTkButton | None = None

        self._head_frame = head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(side="top", fill="x", padx=14, pady=(18, 12))
        try:
            from PIL import Image
            picture = Image.open(theme.asset("logo.png"))
            self._logo_image = ctk.CTkImage(light_image=picture, dark_image=picture, size=(36, 36))
            ctk.CTkLabel(head, text="", image=self._logo_image).pack(side="left")
        except Exception:
            logo = ctk.CTkFrame(head, width=36, height=36, corner_radius=9, fg_color=theme.ACCENT)
            logo.pack(side="left")
            logo.pack_propagate(False)
            ctk.CTkLabel(logo, text="F", font=theme.font(16, "bold"), text_color="#FFFFFF").pack(expand=True)
        names = ctk.CTkFrame(head, fg_color="transparent")
        names.pack(side="left", padx=(10, 0))
        ctk.CTkLabel(names, text=__app_name__, font=theme.font(17, "bold"), text_color=theme.ACCENT,
                     height=20).pack(anchor="w")
        ctk.CTkLabel(names, text=f"v{__version__}", font=theme.font(11), text_color=theme.TEXT_MUTED,
                     height=16).pack(anchor="w")

        self._update_slot = ctk.CTkFrame(self, fg_color="transparent", height=1)
        self._update_slot.pack(side="top", fill="x", padx=14)

        self._page_box = ctk.CTkFrame(self, fg_color=theme.SURFACE_RAISED, corner_radius=12,
                                      border_width=1, border_color=theme.BORDER)
        self._nav = ctk.CTkScrollableFrame(self, fg_color="transparent", scrollbar_button_color=theme.SURFACE,
                                           scrollbar_button_hover_color=theme.BORDER)
        self._stats = ctk.CTkLabel(self, font=theme.font(11), text_color=theme.TEXT_MUTED, anchor="w",
                                   justify="left", wraplength=self.WIDTH - 28)
        self._stats.pack(side="bottom", fill="x", padx=16, pady=(6, 14))
        self.set_stats(0, 0, 0)
        from .stickers import StickerShow
        self._stickers = StickerShow(self, size=130)
        self._sticker_shown = False
        if self._stickers.has_stickers:
            self.bind("<Configure>", lambda _e: self.after_idle(self._fit_sticker), add="+")

    # ------------------------------------------------------------------ nav

    def add_nav(self, sections: list[tuple[str, list[str]]], on_change: Callable[[str], None]) -> None:
        """sections = [("", ["Today"]), ("DAILY FLOW", [...]), ("TOOLS", [...])]."""
        self._on_change = on_change
        self._nav.pack(side="top", fill="both", expand=True, padx=(8, 4), pady=(4, 0))
        for title, names in sections:
            if title:
                ctk.CTkLabel(self._nav, text=title, font=theme.font(10, "bold"), text_color=theme.TEXT_FAINT,
                             anchor="w", height=18).pack(fill="x", padx=10, pady=(12, 2))
            for name in names:
                button = ctk.CTkButton(
                    self._nav, text=name, anchor="w", height=32, corner_radius=8, border_width=0,
                    fg_color="transparent", hover_color=theme.SURFACE_HOVER, text_color=theme.TEXT,
                    font=theme.font(13), command=lambda n=name: self._click(n))
                button.pack(fill="x", pady=1)
                self._buttons[name] = button
                self._labels[name] = name
        first = sections[0][1][0]
        self.set_tab(first)

    def _click(self, name: str) -> None:
        if self._on_change:
            self._on_change(name)

    def set_tab(self, name: str) -> None:
        for tab, button in self._buttons.items():
            active = tab == name
            button.configure(fg_color=theme.ACCENT_SOFT if active else "transparent",
                             text_color=theme.ACCENT_TEXT if active else theme.TEXT,
                             font=theme.font(13, "bold" if active else "normal"))

    def mark(self, name: str, done: bool) -> None:
        """A ✓ after a finished step."""
        button = self._buttons.get(name)
        if button:
            button.configure(text=self._labels[name] + ("   ✓" if done else ""))

    # ------------------------------------------------------------- page switch

    def add_page_switch(self, on_pick: Callable[[str], None]) -> None:
        # the nav list is a scrollable frame (can't be used with before=), so re-pack it under the Page box
        self._nav.pack_forget()
        self._page_box.pack(side="top", fill="x", padx=12, pady=(4, 4))
        self._nav.pack(side="top", fill="both", expand=True, padx=(8, 4), pady=(4, 0))
        ctk.CTkLabel(self._page_box, text="FACEBOOK PAGE", font=theme.font(10, "bold"),
                     text_color=theme.TEXT_MUTED, anchor="w", height=16).pack(fill="x", padx=10, pady=(8, 2))
        self._on_pick = on_pick
        self._page_menu = ctk.CTkSegmentedButton(
            self._page_box, values=["No Page yet"], command=self._picked, height=34, corner_radius=8,
            fg_color=theme.SURFACE, selected_color=theme.ACCENT, selected_hover_color=theme.ACCENT_HOVER,
            unselected_color=theme.SURFACE, unselected_hover_color=theme.SURFACE_HOVER,
            text_color=theme.TEXT, font=theme.font(12, "bold"), dynamic_resizing=False)
        self._page_menu.pack(fill="x", padx=10)
        self._page_note = ctk.CTkLabel(self._page_box, text="", font=theme.font(10), text_color=theme.TEXT_MUTED,
                                       anchor="w", justify="left", wraplength=self.WIDTH - 48)
        self._page_note.pack(fill="x", padx=10, pady=(3, 8))

    def _short(self, label: str) -> str:
        return self.short_names.get(label) or label[:10]

    def _picked(self, short: str) -> None:
        label = next((l for l in self._page_labels if self._short(l) == short), None)
        if label:
            self._on_pick(label)

    def set_pages(self, labels: list[str], active: str) -> None:
        """IC / DT buttons (one per Page); the full Page name is in the note under them."""
        if not self._page_menu:
            return
        self._page_labels = list(labels)
        shorts = [self._short(l) for l in labels] or ["No Page yet"]
        self._page_menu.configure(values=shorts)
        chosen = active if active in labels else (labels[0] if labels else "")
        self._page_menu.set(self._short(chosen) if chosen else "No Page yet")
        self._active_label = chosen

    def set_page_note(self, text: str) -> None:
        if self._page_menu:
            name = getattr(self, "_active_label", "")
            self._page_note.configure(text=(name + "\n" if name else "") + text)

    def _fit_sticker(self) -> None:
        """Only show the sticker when there is free space under the menu (never covers Tools)."""
        used = sum(w.winfo_reqheight() for w in (self._head_frame, self._update_slot, self._page_box, self._stats)
                   if w.winfo_manager())
        used += self._nav.winfo_reqheight() + 110          # menu content + paddings
        fits = self.winfo_height() >= used + 150
        if fits and not self._sticker_shown:
            self._stickers.pack(side="bottom", pady=(8, 0))
            self._sticker_shown = True
        elif not fits and self._sticker_shown:
            self._stickers.pack_forget()
            self._sticker_shown = False

    def add_footer_button(self, text: str, command: Action) -> None:
        ctk.CTkButton(self, text=text, command=command, height=30, corner_radius=8, border_width=1,
                      border_color=theme.BORDER_STRONG, fg_color=theme.SURFACE, hover_color=theme.SURFACE_HOVER,
                      text_color=theme.ACCENT_TEXT, font=theme.font(12, "bold")).pack(
            side="bottom", fill="x", padx=12, pady=(4, 0), before=self._stats)

    # ------------------------------------------------------------------ misc

    def show_update(self, text: str, on_click: Action | None = None) -> None:
        if self._update is None:
            self._update = ctk.CTkButton(
                self._update_slot, text=text, command=on_click, height=30, corner_radius=15,
                fg_color=theme.ACCENT, hover_color=theme.ACCENT_HOVER, text_color="#FFFFFF",
                text_color_disabled="#FFFFFF", font=theme.font(11, "bold"))
            self._update.pack(fill="x", pady=(0, 8))
        self._update.configure(text=text, state="normal" if on_click else "disabled")
        if on_click:
            self._update.configure(command=on_click)

    def set_stats(self, total: int, done: int, failed: int) -> None:
        parts = [f"{total} queued", f"{done} saved"] + ([f"{failed} failed"] if failed else [])
        self._stats.configure(text="  ·  ".join(parts))
