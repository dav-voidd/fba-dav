"""☁ GDrive tab: paste a shared Drive folder link, download every video numbered in order."""

from __future__ import annotations

import threading
from pathlib import Path
from tkinter import filedialog
from typing import Callable

import customtkinter as ctk

from ..products import gdrive
from . import theme
from .preview import open_path
from .widgets import Card, Eyebrow, GhostButton, PrimaryButton, Segmented

ORDERS = {"Name A–Z": "name", "Drive's order": "drive"}


class GDrivePage(ctk.CTkFrame):
    def __init__(self, master, *, output_dir: Callable[[], str], schedule: Callable[[Callable[[], None]], None],
                 on_done: Callable[[Path], None] = lambda _folder: None):
        super().__init__(master, fg_color="transparent")
        self._on_done = on_done
        self._output_dir = output_dir
        self._schedule = schedule
        self._drive_name = ""
        self._files: list[gdrive.DriveFile] = []
        self._groups: list[tuple[str, list[gdrive.DriveFile]]] = []   # (folder name, its files), in link order
        self._rows: list[DriveRow] = []
        self._running = False
        self._stop = threading.Event()
        self._order = ctk.StringVar(value="Name A–Z")
        self._save_to = ctk.StringVar(value="")
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # --- header
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(head, text="Google Drive", font=theme.font(18, "bold"), text_color=theme.TEXT).pack(side="left")
        self._start = PrimaryButton(head, "Download all", self.start, width=150, height=36)
        self._start.pack(side="right")
        self._stop_btn = GhostButton(head, "Stop", self.stop, width=70)
        self._stop_btn.pack(side="right", padx=(0, 8))
        self._open = GhostButton(head, "Open folder", self._open_folder, width=110)
        self._open.pack(side="right", padx=(0, 8))

        # --- inputs
        card = Card(self)
        card.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        card.grid_columnconfigure(1, weight=1)
        Eyebrow(card, "Folder links").grid(row=0, column=0, sticky="nw", padx=(theme.PAD, 8), pady=(16, 0))
        self._link = ctk.CTkTextbox(card, height=70, fg_color=theme.BACKGROUND, border_color=theme.BORDER_STRONG,
                                    border_width=1, corner_radius=8, text_color=theme.TEXT, font=theme.mono(11))
        self._link.grid(row=0, column=1, sticky="ew", pady=(14, 0))
        self._link.bind("<KeyRelease>", lambda _e: self._count_links())
        self._link.bind("<<Paste>>", lambda _e: self.after(50, self._count_links))
        side = ctk.CTkFrame(card, fg_color="transparent")
        side.grid(row=0, column=2, sticky="n", padx=(8, theme.PAD), pady=(14, 0))
        PrimaryButton(side, "Load all", self.load, width=100, height=32).pack()
        self._link_count = ctk.CTkLabel(side, text="", font=theme.font(11), text_color=theme.TEXT_FAINT)
        self._link_count.pack(pady=(4, 0))
        Eyebrow(card, "Save to").grid(row=1, column=0, sticky="w", padx=(theme.PAD, 8), pady=8)
        ctk.CTkEntry(card, textvariable=self._save_to, height=30, fg_color=theme.BACKGROUND, border_color=theme.BORDER,
                     text_color=theme.TEXT_MUTED, font=theme.font(12)).grid(row=1, column=1, sticky="ew", pady=8)
        GhostButton(card, "Choose", self._pick_folder, width=90, height=30).grid(row=1, column=2, padx=(8, theme.PAD), pady=8)
        order_row = ctk.CTkFrame(card, fg_color="transparent")
        order_row.grid(row=2, column=0, columnspan=3, sticky="ew", padx=theme.PAD, pady=(0, 14))
        Eyebrow(order_row, "Order").pack(side="left", padx=(0, 8))
        Segmented(order_row, list(ORDERS), self._order, lambda _v: self._show()).pack(side="left")
        ctk.CTkLabel(order_row, text="Files are saved as 001_name.mp4, 002_… so the Facebook tab keeps this order.",
                     font=theme.font(11), text_color=theme.TEXT_FAINT).pack(side="left", padx=12)

        # --- list + progress
        self._list = ctk.CTkScrollableFrame(self, fg_color=theme.SURFACE, corner_radius=theme.RADIUS_CARD,
                                            border_width=1, border_color=theme.BORDER,
                                            scrollbar_button_color=theme.BORDER)
        self._list.grid(row=2, column=0, sticky="nsew")
        self._list.grid_columnconfigure(0, weight=1)
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        bar.grid_columnconfigure(1, weight=1)
        self._progress_label = ctk.CTkLabel(bar, text="Nothing loaded", width=200, anchor="w",
                                            font=theme.font(12, "bold"), text_color=theme.TEXT_MUTED)
        self._progress_label.grid(row=0, column=0, sticky="w")
        self._progress = ctk.CTkProgressBar(bar, height=10, corner_radius=5, fg_color=theme.SURFACE_RAISED,
                                            progress_color=theme.ACCENT)
        self._progress.grid(row=0, column=1, sticky="ew", padx=(8, 0))
        self._progress.set(0)
        self._status = ctk.CTkLabel(self, text="Paste one or many shared Drive folder links (one per line) and press "
                                    "Load all. They download in that order, numbered as one list.",
                                    font=theme.font(12), text_color=theme.TEXT_MUTED, anchor="w")
        self._status.grid(row=4, column=0, sticky="ew", pady=(6, 12))
        self._buttons()

    # ---------------------------------------------------------------- helpers

    def _say(self, text: str, color: str = theme.TEXT_MUTED) -> None:
        self._status.configure(text=text, text_color=color)

    def _buttons(self) -> None:
        self._start.configure(state="normal" if self._files and not self._running else "disabled",
                              text="Downloading…" if self._running else "Download all")
        self._stop_btn.configure(state="normal" if self._running else "disabled")
        self._open.configure(state="normal" if self._save_to.get() else "disabled")

    def _ordered(self) -> list[gdrive.DriveFile]:
        """Folder 1's videos, then folder 2's… (each folder sorted by the chosen order)."""
        if not self._groups:
            return gdrive.sort_files(self._files, ORDERS[self._order.get()])
        return [f for _name, files in self._groups for f in gdrive.sort_files(files, ORDERS[self._order.get()])]

    def _folder_of(self, file: gdrive.DriveFile) -> tuple[int, str]:
        for n, (name, files) in enumerate(self._groups, 1):
            if any(f.id == file.id for f in files):
                return n, name
        return 0, ""

    def _pick_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self, initialdir=self._save_to.get() or self._output_dir())
        if folder:
            self._save_to.set(folder)
            self._buttons()
            if self._files:
                self._show()          # numbers may continue after files already in that folder

    def _open_folder(self) -> None:
        if self._save_to.get():
            Path(self._save_to.get()).mkdir(parents=True, exist_ok=True)
            open_path(self._save_to.get())

    # ---------------------------------------------------------------- actions

    def _count_links(self) -> None:
        n = len(gdrive.folder_links(self._link.get("1.0", "end")))
        self._link_count.configure(text=f"{n} folder link{'s' if n != 1 else ''}" if n else "")

    def load(self) -> None:
        links = gdrive.folder_links(self._link.get("1.0", "end"))
        if not links:
            self._say("Paste at least one Drive folder link first.", theme.DANGER)
            return
        if self._running:
            return
        self._say(f"Reading {len(links)} folder(s)…")

        def work() -> None:
            groups, errors = [], []
            for n, link in enumerate(links, 1):
                self._schedule(lambda n=n: self._say(f"Reading folder {n}/{len(links)}…", theme.ACCENT_TEXT))
                try:
                    name, files = gdrive.list_folder(link)
                    groups.append((name or f"Folder {n}", files))
                except gdrive.DriveError as exc:
                    errors.append(f"#{n}: {exc}")

            def done() -> None:
                if not groups:
                    self._say("Couldn't read any folder. " + (errors[0] if errors else ""), theme.DANGER)
                    return
                self._groups = groups
                self._files = [f for _name, files in groups for f in files]
                self._drive_name = groups[0][0] if len(groups) == 1 else f"{len(groups)} folders"
                if not self._save_to.get():
                    # one folder: its own subfolder (as before); many: straight into the Page's videos folder
                    self._save_to.set(str(Path(self._output_dir()) / gdrive.default_folder_name(groups[0][0]))
                                      if len(groups) == 1 else self._output_dir())
                self._show()
                if errors:
                    self._say(f"{len(errors)} folder(s) couldn't be read (not shared?): " + "; ".join(errors[:3]),
                              theme.WARNING)
            self._schedule(done)

        threading.Thread(target=work, daemon=True).start()

    def _show(self) -> None:
        for row in self._rows:
            row.destroy()
        for header in getattr(self, "_headers", []):
            header.destroy()
        self._rows, self._headers = [], []
        videos = self._ordered()
        self._first = gdrive.start_number(Path(self._save_to.get()), videos) if self._save_to.get() else 1
        folder = Path(self._save_to.get()) if self._save_to.get() else None
        self._numbers = []
        number = self._first
        grid_row, last_folder = 0, None
        for file in videos:
            have = gdrive.already_have(folder, file) if folder else None
            shown = int(have.name.split("_", 1)[0]) if have and have.name.split("_", 1)[0].isdigit() else number
            if len(self._groups) > 1:
                n, name = self._folder_of(file)
                if n != last_folder:
                    last_folder = n
                    count = sum(1 for f in videos if self._folder_of(f)[0] == n)
                    header = ctk.CTkLabel(self._list, text=f"  Folder {n} · {name}  ({count} videos)", anchor="w",
                                          height=26, corner_radius=8, fg_color=theme.SURFACE_HOVER,
                                          text_color=theme.ACCENT_TEXT, font=theme.font(12, "bold"))
                    header.grid(row=grid_row, column=0, sticky="ew", padx=6, pady=(8, 2))
                    self._headers.append(header)
                    grid_row += 1
            row = DriveRow(self._list, shown, file)
            row.grid(row=grid_row, column=0, sticky="ew", padx=6, pady=2)
            grid_row += 1
            self._rows.append(row)
            self._numbers.append(shown)
            if have:
                row.show("✓ Already downloaded", theme.SUCCESS)
            else:
                number += 1
        others = len(self._files) - len(videos)
        if self._files:
            self._say(f"{len(videos)} videos from {self._drive_name or 'the folder'}, in {self._order.get()} order"
                      + (" inside each folder, folders in the order you pasted." if len(self._groups) > 1 else ".")
                      + (f" {others} other file(s)/folder(s) skipped." if others else ""))
        self._update_progress()
        self._buttons()

    def _update_progress(self, current: float = 0.0) -> None:
        total = len(self._rows)
        done = sum(1 for r in self._rows if r.done)
        self._progress.set(((done + current) / total) if total else 0)
        self._progress_label.configure(
            text=(f"All {total} downloaded ✓" if total and done == total else f"Downloaded {done} / {total}")
            if total else "Nothing loaded",
            text_color=theme.SUCCESS if total and done == total else theme.TEXT)

    def start(self) -> None:
        folder = Path(self._save_to.get() or self._output_dir())
        jobs = [(n, f, row) for n, f, row in zip(getattr(self, "_numbers", []), self._ordered(), self._rows)
                if not row.done]
        if not jobs:
            self._say("Everything is already downloaded ✓", theme.ACCENT_TEXT)
            return
        self._running = True
        self._stop.clear()
        self._buttons()

        def work() -> None:
            failed = 0
            for number, file, row in jobs:
                if self._stop.is_set():
                    break
                self._schedule(lambda r=row: r.show("Downloading…", theme.ACCENT_TEXT))
                try:
                    gdrive.download(file, folder / gdrive.numbered_name(number, file.name),
                                    lambda f, r=row: self._schedule(lambda: (r.show(f"Downloading… {int(f * 100)}%",
                                                                                    theme.ACCENT_TEXT),
                                                                             self._update_progress(f))))
                    self._schedule(lambda r=row: (r.show("✓ Saved", theme.SUCCESS), self._update_progress()))
                except gdrive.DriveError as exc:
                    failed += 1
                    message = str(exc)
                    self._schedule(lambda r=row, m=message: r.show(f"✕ {m}", theme.DANGER))

            def finished() -> None:
                self._running = False
                self._buttons()
                self._update_progress()
                self._say("Done." + (f" {failed} failed: press Download all to retry them." if failed
                                     else " Files are numbered in order in the Save to folder."),
                          theme.DANGER if failed else theme.ACCENT_TEXT)
                if not self._stop.is_set():
                    self._on_done(folder)   # the app scans the new videos for sub IDs
            self._schedule(finished)

        threading.Thread(target=work, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self._say("Stopping after the current video…")


class DriveRow(ctk.CTkFrame):
    def __init__(self, master, number: int, file: gdrive.DriveFile):
        super().__init__(master, fg_color=theme.SURFACE_RAISED, corner_radius=10)
        self.done = False
        self.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(self, text=f"{number:03d}", width=36, font=theme.mono(12),
                     text_color=theme.TEXT_FAINT).grid(row=0, column=0, padx=(12, 8), pady=5)
        ctk.CTkLabel(self, text=file.name + (f"   ·  {file.modified}" if file.modified else ""), anchor="w",
                     font=theme.font(12), text_color=theme.TEXT).grid(row=0, column=1, sticky="ew")
        self._state = ctk.CTkLabel(self, text="Waiting", width=230, anchor="e", font=theme.font(11),
                                   text_color=theme.TEXT_FAINT)
        self._state.grid(row=0, column=2, padx=12)

    def show(self, text: str, color: str) -> None:
        self.done = text.startswith("✓")
        self._state.configure(text=text, text_color=color)
