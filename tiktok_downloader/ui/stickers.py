"""Sidebar sticker slideshow: one sticker at a time, cross-fading every few seconds.

Stickers are the user's own PNGs in %APPDATA%\\TikTokDownloader\\stickers (not shipped in the repo).
Click the sticker to skip to the next one.
"""

from __future__ import annotations

import os
import random
from pathlib import Path

import customtkinter as ctk


HOLD_MS = 3500        # how long each sticker stays
FADE_STEPS = 10       # frames in the cross-fade
FADE_MS = 35          # ms per fade frame


def sticker_folder() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "TikTokDownloader" / "stickers"


class StickerShow(ctk.CTkFrame):
    def __init__(self, master, size: int = 150):
        super().__init__(master, fg_color="transparent")
        self._size = size
        self._files = sorted(p for p in sticker_folder().glob("*.png")) if sticker_folder().is_dir() else []
        random.shuffle(self._files)
        self._index = -1
        self._current = None          # PIL image on screen
        self._job = None
        self._label = ctk.CTkLabel(self, text="", width=size, height=size, cursor="hand2")
        self._label.pack()
        self._label.bind("<Button-1>", lambda _e: self.next(now=True))
        if self._files:
            self.next(now=True)

    @property
    def has_stickers(self) -> bool:
        return bool(self._files)

    def _load(self, path: Path):
        from PIL import Image
        picture = Image.open(path).convert("RGBA")
        canvas = Image.new("RGBA", picture.size, (255, 255, 255, 255))     # sidebar is white
        canvas.alpha_composite(picture)
        return canvas.convert("RGB").resize((self._size * 2, self._size * 2), Image.LANCZOS)

    def _show(self, picture) -> None:
        self._photo = ctk.CTkImage(light_image=picture, dark_image=picture, size=(self._size, self._size))
        self._label.configure(image=self._photo)

    def next(self, now: bool = False) -> None:
        if self._job:
            self.after_cancel(self._job)
            self._job = None
        if not self._files:
            return
        self._index = (self._index + 1) % len(self._files)
        try:
            target = self._load(self._files[self._index])
        except Exception:
            self._files.pop(self._index)
            self._index -= 1
            self._job = self.after(10, self.next)
            return
        if self._current is None or now:
            self._current = target
            self._show(target)
            self._job = self.after(HOLD_MS, self.next)
        else:
            self._fade(self._current, target, 1)

    def _fade(self, start, end, step: int) -> None:
        from PIL import Image
        self._show(Image.blend(start, end, step / FADE_STEPS))
        if step < FADE_STEPS:
            self._job = self.after(FADE_MS, self._fade, start, end, step + 1)
        else:
            self._current = end
            self._job = self.after(HOLD_MS, self.next)
