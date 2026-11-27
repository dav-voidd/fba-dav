"""✂ Cover tab: draw boxes over a shop name / logo, then blur, pixelate or block it in one or all videos."""

from __future__ import annotations

import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog
from typing import Callable

import customtkinter as ctk

from ..products import cover
from ..products.facebook import video_files
from . import theme
from .preview import open_path
from .widgets import Card, Eyebrow, GhostButton, PrimaryButton, Segmented, TextButton

VIEW_W, VIEW_H = 340, 600


class CoverPage(ctk.CTkFrame):
    def __init__(self, master, *, output_dir: Callable[[], str], schedule: Callable[[Callable[[], None]], None]):
        super().__init__(master, fg_color="transparent")
        self._output_dir = output_dir
        self._schedule = schedule
        self._folder = ctk.StringVar(value="")
        self._style = ctk.StringVar(value=cover.STYLES[0])
        self._videos: list[Path] = []
        self._current: Path | None = None
        self._boxes: list[cover.Box] = []
        self._drag: tuple[int, int] | None = None
        self._image_area = (0, 0, VIEW_W, VIEW_H)   # x, y, w, h of the picture on the canvas
        self._photo = None
        self._busy = False
        self._temp = Path(tempfile.mkdtemp(prefix="fba-cover-"))
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=1)

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(head, text="Cover", font=theme.font(18, "bold"), text_color=theme.TEXT).pack(side="left")
        ctk.CTkLabel(head, text="Hide a shop name or logo you're allowed to remove",
                     font=theme.font(12), text_color=theme.TEXT_MUTED).pack(side="left", padx=12)
        self._all = PrimaryButton(head, "Cover all videos", self.cover_all, width=160, height=36)
        self._all.pack(side="right")
        self._one = GhostButton(head, "Cover this video", self.cover_one, width=140)
        self._one.pack(side="right", padx=(0, 8))

        bar = Card(self)
        bar.grid(row=1, column=0, columnspan=2, sticky="ew")
        row = ctk.CTkFrame(bar, fg_color="transparent")
        row.pack(fill="x", padx=theme.PAD, pady=12)
        Eyebrow(row, "Folder").pack(side="left", padx=(0, 8))
        ctk.CTkEntry(row, textvariable=self._folder, width=380, height=30, fg_color=theme.BACKGROUND,
                     border_color=theme.BORDER_STRONG, text_color=theme.TEXT, font=theme.mono(12)).pack(side="left")
        GhostButton(row, "Choose", self._pick_folder, width=80, height=30).pack(side="left", padx=8)
        GhostButton(row, "Load", self.load, width=70, height=30).pack(side="left")
        Eyebrow(row, "Style").pack(side="left", padx=(18, 8))
        Segmented(row, list(cover.STYLES), self._style).pack(side="left")
        TextButton(row, "Clear boxes", self._clear_boxes).pack(side="left", padx=(12, 0))

        # left: video list
        self._list = ctk.CTkScrollableFrame(self, width=300, fg_color=theme.SURFACE, corner_radius=theme.RADIUS_CARD,
                                            border_width=1, border_color=theme.BORDER,
                                            scrollbar_button_color=theme.BORDER)
        self._list.grid(row=2, column=0, sticky="nsw", pady=12)
        self._buttons: dict[Path, ctk.CTkButton] = {}

        # right: the picture to draw on
        view = Card(self)
        view.grid(row=2, column=1, sticky="nsew", padx=(12, 0), pady=12)
        self._canvas = tk.Canvas(view, width=VIEW_W, height=VIEW_H, bg=theme.SURFACE_RAISED, highlightthickness=0,
                                 cursor="crosshair")
        self._canvas.pack(side="left", padx=theme.PAD, pady=12)
        self._canvas.bind("<ButtonPress-1>", self._press)
        self._canvas.bind("<B1-Motion>", self._move)
        self._canvas.bind("<ButtonRelease-1>", self._release)
        side = ctk.CTkFrame(view, fg_color="transparent")
        side.pack(side="left", fill="both", expand=True, padx=(0, theme.PAD), pady=12)
        ctk.CTkLabel(side, text="1. Pick a video on the left\n2. Drag a box over the name or logo\n"
                                "   (more boxes are fine)\n3. Cover this video, or all of them\n\n"
                                "The same boxes are used for every video,\nso it works when the mark is in the "
                                "same place.\nOriginals are kept in the \"originals\" folder.",
                     justify="left", anchor="nw", font=theme.font(12), text_color=theme.TEXT_MUTED).pack(anchor="nw")
        TextButton(side, "Undo this video (put the original back)", self.undo_one).pack(anchor="w", pady=(14, 0))
        TextButton(side, "Open folder", lambda: self._folder.get() and open_path(self._folder.get())).pack(anchor="w")

        self._status = ctk.CTkLabel(self, text="Choose the videos folder and press Load.", anchor="w",
                                    font=theme.font(12), text_color=theme.TEXT_MUTED)
        self._status.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 12))

    # ------------------------------------------------------------- loading

    def _say(self, text: str, color: str = theme.TEXT_MUTED) -> None:
        self._status.configure(text=text, text_color=color)

    def _pick_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self, initialdir=self._folder.get() or self._output_dir() or None)
        if folder:
            self._folder.set(folder)
            self.load()

    def load(self) -> None:
        if not self._folder.get():
            self._folder.set(self._output_dir())
        folder = Path(self._folder.get())
        self._videos = video_files(folder) if folder.is_dir() else []
        for button in self._buttons.values():
            button.destroy()
        self._buttons = {}
        for video in self._videos:
            covered = (folder / cover.ORIGINALS / video.name).exists()
            button = ctk.CTkButton(self._list, text=("✓ " if covered else "") + video.name, anchor="w", height=30,
                                   fg_color="transparent", hover_color=theme.SURFACE_HOVER, text_color=theme.TEXT,
                                   font=theme.font(12), command=lambda v=video: self.show(v))
            button.pack(fill="x", padx=4, pady=1)
            self._buttons[video] = button
        if not self._videos:
            self._say("No .mp4 videos in that folder.", theme.DANGER)
            return
        self._say(f"{len(self._videos)} videos. Pick one and drag a box over the mark.")
        self.show(self._videos[0])

    def show(self, video: Path) -> None:
        self._current = video
        for path, button in self._buttons.items():
            button.configure(fg_color=theme.ACCENT_SOFT if path == video else "transparent")
        self._canvas.delete("all")
        self._canvas.create_text(VIEW_W // 2, VIEW_H // 2, text="Loading…", fill=theme.TEXT_FAINT)

        def work() -> None:
            try:
                picture = cover.frame(video, self._temp / f"{video.stem}.png")
                self._schedule(lambda: self._draw_picture(picture))
            except Exception as exc:
                message = str(exc)
                self._schedule(lambda: self._say(message, theme.DANGER))
        threading.Thread(target=work, daemon=True).start()

    def _draw_picture(self, picture: Path) -> None:
        from PIL import Image, ImageTk
        image = Image.open(picture)
        image.thumbnail((VIEW_W, VIEW_H))
        self._photo = ImageTk.PhotoImage(image)
        x, y = (VIEW_W - image.width) // 2, (VIEW_H - image.height) // 2
        self._image_area = (x, y, image.width, image.height)
        self._canvas.delete("all")
        self._canvas.create_image(x, y, image=self._photo, anchor="nw")
        self._draw_boxes()

    # ------------------------------------------------------------- boxes

    def _to_fraction(self, cx: int, cy: int) -> tuple[float, float]:
        x, y, w, h = self._image_area
        return min(max((cx - x) / w, 0), 1), min(max((cy - y) / h, 0), 1)

    def _press(self, event) -> None:
        self._drag = (event.x, event.y)

    def _move(self, event) -> None:
        if self._drag:
            self._canvas.delete("drag")
            self._canvas.create_rectangle(*self._drag, event.x, event.y, outline=theme.ACCENT, width=2, tags="drag")

    def _release(self, event) -> None:
        if not self._drag:
            return
        (x1, y1), (x2, y2) = self._to_fraction(*self._drag), self._to_fraction(event.x, event.y)
        self._drag = None
        self._canvas.delete("drag")
        box = cover.Box(min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))
        if box.w > 0.01 and box.h > 0.01:
            self._boxes.append(box)
        self._draw_boxes()

    def _draw_boxes(self) -> None:
        self._canvas.delete("box")
        x, y, w, h = self._image_area
        for box in self._boxes:
            self._canvas.create_rectangle(x + box.x * w, y + box.y * h, x + (box.x + box.w) * w,
                                          y + (box.y + box.h) * h, outline=theme.ACCENT, width=3, dash=(6, 3),
                                          tags="box")

    def _clear_boxes(self) -> None:
        self._boxes = []
        self._draw_boxes()

    # ------------------------------------------------------------- covering

    def cover_one(self) -> None:
        if self._current:
            self._run([self._current])

    def cover_all(self) -> None:
        self._run(list(self._videos))

    def _run(self, videos: list[Path]) -> None:
        if self._busy:
            return
        if not videos:
            self._say("Load a folder first.", theme.DANGER)
            return
        if not self._boxes:
            self._say("Drag a box over the mark first.", theme.DANGER)
            return
        boxes, style = list(self._boxes), self._style.get()
        self._busy = True
        self._one.configure(state="disabled")
        self._all.configure(state="disabled")

        def work() -> None:
            failed = 0
            for n, video in enumerate(videos, 1):
                self._schedule(lambda n=n, v=video: self._say(f"Covering {n}/{len(videos)}: {v.name}…",
                                                              theme.ACCENT_TEXT))
                try:
                    cover.cover(video, boxes, style)
                    self._schedule(lambda v=video: self._mark(v, True))
                except Exception as exc:
                    failed += 1
                    message = str(exc)
                    self._schedule(lambda v=video, m=message: self._say(f"{v.name}: {m}", theme.DANGER))

            def done() -> None:
                self._busy = False
                self._one.configure(state="normal")
                self._all.configure(state="normal")
                self._say(f"Covered {len(videos) - failed} video(s)." + (f" {failed} failed." if failed else
                          " Originals are in the \"originals\" folder."),
                          theme.DANGER if failed else theme.SUCCESS)
                if self._current:
                    self.show(self._current)
            self._schedule(done)
        threading.Thread(target=work, daemon=True).start()

    def _mark(self, video: Path, covered: bool) -> None:
        button = self._buttons.get(video)
        if button:
            button.configure(text=("✓ " if covered else "") + video.name)

    def undo_one(self) -> None:
        if self._current and not self._busy and cover.restore(self._current):
            self._mark(self._current, False)
            self._say(f"Put back the original {self._current.name}.", theme.SUCCESS)
            self.show(self._current)
