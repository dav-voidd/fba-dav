"""🛒 Orders tab: paste the boss's Shopee list → names, pictures and shops in one place →
find the TikTok videos for each product → send them to the downloader in order, shop tags included."""

from __future__ import annotations

import io
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from typing import Callable
from urllib.request import Request, urlopen

import customtkinter as ctk

from ..links import extract_links
from ..products import orders
from . import theme
from .widgets import Card, Eyebrow, GhostButton, PrimaryButton, TextButton

Send = Callable[[list[tuple[str, str, str]]], None]   # [(tiktok link, shop tag, product name)]


class OrdersPage(ctk.CTkFrame):
    def __init__(self, master, *, schedule: Callable[[Callable[[], None]], None], on_send: Send):
        super().__init__(master, fg_color="transparent")
        self._schedule = schedule
        self._on_send = on_send
        self._rows: list[OrderRow] = []
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(head, text="Orders", font=theme.font(18, "bold"), text_color=theme.TEXT).pack(side="left")
        self._send = PrimaryButton(head, "Send to downloader", self.send, width=180, height=36)
        self._send.pack(side="right")
        self._count = ctk.CTkLabel(head, text="", font=theme.font(12, "bold"), text_color=theme.TEXT_MUTED)
        self._count.pack(side="right", padx=12)

        box = Card(self)
        box.grid(row=1, column=0, sticky="ew")
        box.grid_columnconfigure(0, weight=1)
        Eyebrow(box, "Paste the list from your boss (shop names, Shopee links, \"2 vids each\")").grid(
            row=0, column=0, sticky="w", padx=theme.PAD, pady=(12, 4))
        self._input = ctk.CTkTextbox(box, height=110, fg_color=theme.BACKGROUND, border_color=theme.BORDER,
                                     border_width=1, corner_radius=8, font=theme.mono(12), text_color=theme.TEXT)
        self._input.grid(row=1, column=0, sticky="ew", padx=theme.PAD)
        bar = ctk.CTkFrame(box, fg_color="transparent")
        bar.grid(row=2, column=0, sticky="ew", padx=theme.PAD, pady=(8, 12))
        PrimaryButton(bar, "Read list", self.read, width=120, height=30).pack(side="left")
        GhostButton(bar, "Clear", self.clear, width=70).pack(side="left", padx=8)
        self._status = ctk.CTkLabel(bar, text="", font=theme.font(12), text_color=theme.TEXT_MUTED)
        self._status.pack(side="left", padx=8)

        self._list = ctk.CTkScrollableFrame(self, fg_color=theme.SURFACE, corner_radius=theme.RADIUS_CARD,
                                            border_width=1, border_color=theme.BORDER,
                                            scrollbar_button_color=theme.BORDER)
        self._list.grid(row=2, column=0, sticky="nsew", pady=(12, 12))
        self._list.grid_columnconfigure(0, weight=1)

    def _say(self, text: str, color: str = theme.TEXT_MUTED) -> None:
        self._status.configure(text=text, text_color=color)

    def clear(self) -> None:
        self._input.delete("1.0", "end")
        for row in self._rows:
            row.destroy()
        self._rows = []
        self.update_count()
        self._say("")

    def read(self) -> None:
        items = orders.parse(self._input.get("1.0", "end"))
        if not items:
            self._say("No Shopee links found.", theme.DANGER)
            return
        for row in self._rows:
            row.destroy()
        self._rows = [OrderRow(self._list, n + 1, item, self.update_count) for n, item in enumerate(items)]
        for row in self._rows:
            row.grid(sticky="ew", padx=8, pady=4)
        dupes = sum(item.duplicate for item in items)
        self._say(f"{len(items)} products. Getting names and pictures…"
                  + (f"  {dupes} duplicate link(s) marked." if dupes else ""))
        self.update_count()
        threading.Thread(target=self._fetch_all, args=(list(self._rows),), daemon=True).start()

    def _fetch_all(self, rows: list["OrderRow"]) -> None:
        failed = []

        def one(row: OrderRow) -> None:
            try:
                orders.fetch(row.item)
                if not row.item.shop and row.item.shop_id:
                    row.item.shop = orders.shop_name(row.item.shop_id)
                picture = _picture(row.item.image) if row.item.image else None
            except Exception:
                failed.append(row)
                picture = None
            self._schedule(lambda: row.show(picture))

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(one, rows))
        missing = sum(1 for row in rows if not row.item.name)

        def done() -> None:
            if missing:
                self._say(f"{missing} product name(s) Shopee didn't give. Click Shopee ↗ and type them in.",
                          theme.WARNING)
            else:
                self._say("All names in. Find the videos, paste their links in each box, then Send.", theme.SUCCESS)
        self._schedule(done)

    def update_count(self) -> None:
        need = sum(row.item.videos for row in self._rows if not row.item.duplicate)
        have = sum(min(len(row.links()), row.item.videos) for row in self._rows if not row.item.duplicate)
        self._count.configure(text=f"{have}/{need} videos" if self._rows else "",
                              text_color=theme.SUCCESS if need and have >= need else theme.TEXT_MUTED)

    def send(self) -> None:
        picked = []
        for row in self._rows:
            for link in row.links():
                picked.append((link, row.shop(), row.name()))
        if not picked:
            self._say("Paste TikTok links into the product boxes first.", theme.DANGER)
            return
        self._on_send(picked)
        self._say(f"Sent {len(picked)} video(s) to the downloader, in this order.", theme.SUCCESS)


def _picture(url: str):
    from PIL import Image
    if not url.startswith("https://"):
        return None
    request = Request(url, headers={"User-Agent": orders.PREVIEW_AGENT})
    with urlopen(request, timeout=15) as response:
        image = Image.open(io.BytesIO(response.read(3_000_000))).convert("RGB")
    image.thumbnail((72, 72))
    return image


class OrderRow(ctk.CTkFrame):
    def __init__(self, master, number: int, item: orders.OrderItem, on_change: Callable[[], None]):
        super().__init__(master, fg_color=theme.SURFACE_RAISED if not item.duplicate else theme.ACCENT_SOFT,
                         corner_radius=10)
        self.item = item
        self._on_change = on_change
        self.grid_columnconfigure(2, weight=1)

        ctk.CTkLabel(self, text=f"{number:02d}", width=30, font=theme.mono(12),
                     text_color=theme.TEXT_FAINT).grid(row=0, column=0, rowspan=2, padx=(10, 4))
        self._image = ctk.CTkLabel(self, text="…", width=72, height=72, fg_color=theme.SURFACE, corner_radius=8,
                                   text_color=theme.TEXT_FAINT)
        self._image.grid(row=0, column=1, rowspan=2, padx=6, pady=8)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=2, sticky="ew", padx=6, pady=(8, 2))
        self._name = ctk.CTkEntry(top, height=28, fg_color=theme.SURFACE, border_color=theme.BORDER,
                                  text_color=theme.TEXT, font=theme.font(13, "bold"),
                                  placeholder_text="getting the product name…")
        self._name.pack(side="left", fill="x", expand=True)
        self._shop = ctk.CTkEntry(top, width=130, height=28, fg_color=theme.SURFACE, border_color=theme.BORDER,
                                  text_color=theme.ACCENT_TEXT, font=theme.mono(12), placeholder_text="SHOP")
        self._shop.pack(side="left", padx=6)
        if item.shop:
            self._shop.insert(0, item.shop)
        need = "duplicate link" if item.duplicate else f"need {item.videos}"
        ctk.CTkLabel(top, text=need, font=theme.font(12, "bold"),
                     text_color=theme.DANGER if item.duplicate else theme.TEXT_MUTED).pack(side="left", padx=6)
        TextButton(top, "Shopee ↗", lambda: webbrowser.open(item.link)).pack(side="left")
        TextButton(top, "Find on TikTok ↗", self._find).pack(side="left", padx=(6, 0))

        self._links = ctk.CTkTextbox(self, height=46 if item.videos < 3 else 64, fg_color=theme.BACKGROUND,
                                     border_color=theme.BORDER, border_width=1, corner_radius=8,
                                     font=theme.mono(11), text_color=theme.TEXT)
        self._links.grid(row=1, column=2, sticky="ew", padx=6, pady=(2, 8))
        self._links.bind("<KeyRelease>", lambda _e: self.after(50, self._on_change))
        self._links.bind("<<Paste>>", lambda _e: self.after(50, self._on_change))
        self._picture = None

    def show(self, picture) -> None:
        if self.item.name and not self._name.get().strip():
            self._name.insert(0, self.item.name)
        if self.item.shop and not self._shop.get().strip():
            self._shop.insert(0, self.item.shop)
        if picture is not None:
            self._picture = ctk.CTkImage(light_image=picture, dark_image=picture, size=picture.size)
            self._image.configure(image=self._picture, text="")
        else:
            self._image.configure(text="no pic")

    def _find(self) -> None:
        webbrowser.open(orders.tiktok_search(self.name() or self.item.link))

    def name(self) -> str:
        return self._name.get().strip()

    def shop(self) -> str:
        return orders.shop_tag(self._shop.get())

    def links(self) -> list[str]:
        return extract_links(self._links.get("1.0", "end"))
