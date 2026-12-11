"""Sub IDs preview: a still from the selected video, what Gemini named it, and Play / Prev / Next."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from io import BytesIO
from pathlib import Path
from typing import Callable

import customtkinter as ctk

from ..models import QueueItem
from . import theme
from .widgets import Card, Eyebrow, GhostButton

W, H = 144, 256          # 9:16


def _still(path: str) -> bytes | None:
    """One PNG frame ~1 s in (first frame for very short clips)."""
    try:
        from ..products.cover import ffmpeg
        flags = 0x08000000 if sys.platform == "win32" else 0      # CREATE_NO_WINDOW: no console flash
        for seek in ("1", "0"):
            out = subprocess.run([ffmpeg(), "-v", "error", "-ss", seek, "-i", path, "-frames:v", "1",
                                  "-vf", f"scale={W * 2}:-2", "-f", "image2pipe", "-vcodec", "png", "-"],
                                 capture_output=True, timeout=20, creationflags=flags)
            if out.stdout:
                return out.stdout
    except Exception:
        pass
    return None


class VideoPreview(Card):
    def __init__(self, master, *, get_items: Callable[[], list[QueueItem]]):
        super().__init__(master)
        self._get_items = get_items
        self._item: QueueItem | None = None
        self._cache: dict[str, ctk.CTkImage] = {}
        self._pending: dict[str, bytes | None] = {}
        self._lock = threading.Lock()
        self._loading: set[str] = set()
        self._failed: set[str] = set()

        Eyebrow(self, "PREVIEW").pack(anchor="w", padx=14, pady=(12, 6))
        self._screen = ctk.CTkLabel(self, text="Click a video", width=W, height=H, corner_radius=10,
                                    fg_color=theme.TEXT, text_color="#FFFFFF", font=theme.font(11))
        self._screen.pack(padx=14)
        self._screen.bind("<Button-1>", lambda _e: self._play())
        self._screen.configure(cursor="hand2")

        self._file = ctk.CTkLabel(self, text="", font=theme.mono(11), text_color=theme.TEXT_MUTED, height=16)
        self._file.pack(pady=(4, 6))
        self._name = ctk.CTkLabel(self, text="", font=theme.font(13, "bold"), text_color=theme.TEXT, anchor="w",
                                  justify="left", wraplength=W + 40)
        self._name.pack(fill="x", padx=14)
        self._shop = ctk.CTkLabel(self, text="", font=theme.font(11), text_color=theme.TEXT_MUTED, anchor="w")
        self._shop.pack(fill="x", padx=14)
        self._sub = ctk.CTkLabel(self, text="", font=theme.mono(11), text_color=theme.ACCENT_TEXT, anchor="w",
                                 justify="left", wraplength=W + 40)
        self._sub.pack(fill="x", padx=14, pady=(2, 8))

        GhostButton(self, "▶  Play video", self._play, height=32).pack(fill="x", padx=14)
        nav = ctk.CTkFrame(self, fg_color="transparent")
        nav.pack(fill="x", padx=14, pady=(6, 14))
        GhostButton(nav, "↑ Prev", lambda: self.step(-1), height=32, width=10).pack(side="left", fill="x", expand=True)
        GhostButton(nav, "Next ↓", lambda: self.step(1), height=32, width=10).pack(side="left", fill="x",
                                                                                    expand=True, padx=(6, 0))

    @property
    def item(self) -> QueueItem | None:
        return self._item

    def step(self, delta: int) -> None:
        items = self._get_items()
        if not items:
            return
        indexes = [i.index for i in items]
        here = indexes.index(self._item.index) if self._item and self._item.index in indexes else -delta
        self.show(items[max(0, min(len(items) - 1, here + delta))])

    def show(self, item: QueueItem | None) -> None:
        self._item = item
        if item is None:
            self._screen.configure(image=None, text="Click a video")
            for label in (self._file, self._name, self._shop, self._sub):
                label.configure(text="")
            return
        product = item.product
        path = item.saved_path or ""
        self._file.configure(text=Path(path).name if path else f"#{item.index:02d}")
        self._name.configure(text=product.name if product else "Not scanned yet")
        self._shop.configure(text=f"Shop: {product.shop}" if product and product.shop else "No shop yet")
        self._sub.configure(text=product.display_sub_id if product and product.display_sub_id else "")
        if not path or not os.path.isfile(path):
            self._screen.configure(image=None, text="Not downloaded yet" if not path else "File not found")
            return
        if path in self._cache:
            self._screen.configure(image=self._cache[path], text="")
            return
        if path in self._failed:
            self._screen.configure(image=None, text="No preview")
            return
        self._screen.configure(image=None, text="Loading…")
        if path in self._loading:
            return
        self._loading.add(path)
        threading.Thread(target=self._load, args=(path,), daemon=True).start()
        self.after(150, self._collect, path)

    def _load(self, path: str) -> None:
        data = _still(path)
        with self._lock:
            self._pending[path] = data

    def _collect(self, path: str) -> None:
        with self._lock:
            ready = path in self._pending
            data = self._pending.pop(path, None)
        if ready:
            self._loading.discard(path)
        if not ready:
            self.after(150, self._collect, path)
            return
        if data:
            try:
                from PIL import Image
                picture = Image.open(BytesIO(data)).convert("RGB")
                picture.thumbnail((W * 2, H * 2))
                self._cache[path] = ctk.CTkImage(light_image=picture, dark_image=picture,
                                                 size=(W, min(H, int(W * picture.height / picture.width))))
            except Exception:
                data = None
        if not data:
            self._failed.add(path)
        if self._item and self._item.saved_path == path:
            if data and path in self._cache:
                self._screen.configure(image=self._cache[path], text="")
            else:
                self._screen.configure(image=None, text="No preview")

    def _play(self) -> None:
        if self._item and self._item.saved_path and os.path.exists(self._item.saved_path):
            from .preview import open_path
            open_path(self._item.saved_path)
