"""📊 Excel tab: paste links + sub IDs, get the ready-made affiliate sheet."""

from __future__ import annotations

from pathlib import Path
from tkinter import filedialog
from typing import Callable

import customtkinter as ctk

from ..products import excel
from . import theme
from .preview import open_path
from .widgets import Card, Eyebrow, GhostButton, PrimaryButton, TextButton


class ExcelPage(ctk.CTkFrame):
    def __init__(self, master, *, get_sub_ids: Callable[[], list[str]],
                 default_name: Callable[[], str], output_dir: Callable[[], str]):
        super().__init__(master, fg_color="transparent")
        self._get_sub_ids = get_sub_ids
        self._default_name = default_name
        self._output_dir = output_dir
        self._saved: Path | None = None
        self.grid_columnconfigure((0, 1), weight=1, uniform="col")
        self.grid_rowconfigure(1, weight=1)

        # --- header
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(head, text="Excel sheet", font=theme.font(18, "bold"), text_color=theme.TEXT).pack(side="left")
        self._save = PrimaryButton(head, "Create Excel file", self.create, width=180, height=36)
        self._save.pack(side="right")
        self._open = GhostButton(head, "Open file", self._open_file, width=100)
        self._open.pack(side="right", padx=(0, 8))
        self._open.configure(state="disabled")
        self._name = ctk.CTkEntry(head, width=170, height=32, fg_color=theme.SURFACE,
                                  border_color=theme.BORDER_STRONG, text_color=theme.TEXT, font=theme.mono(12))
        self._name.pack(side="right", padx=(0, 8))
        Eyebrow(head, "File name").pack(side="right", padx=(0, 8))

        # --- two boxes
        self._links = self._box(0, "Links", "One link per line (s.shopee.ph/...)", self._paste_links)
        self._subs = self._box(1, "Sub IDs", "One sub ID per line, same order as the links", self._paste_subs,
                               extra=("Use my sub IDs", self._fill_sub_ids))

        # --- status
        self._status = ctk.CTkLabel(self, text="", font=theme.font(12), text_color=theme.TEXT_MUTED, anchor="w")
        self._status.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 4))

        # --- fuse / split (one file for the boss, back into IC / DT after he converts it)
        tools = Card(self)
        tools.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(4, 12))
        row = ctk.CTkFrame(tools, fg_color="transparent")
        row.pack(fill="x", padx=theme.PAD, pady=12)
        Eyebrow(row, "For the boss").pack(side="left", padx=(0, 10))
        PrimaryButton(row, "🔗 Fuse files", self.fuse, width=130, height=32).pack(side="left")
        GhostButton(row, "✂ Split file", self.split, width=110).pack(side="left", padx=8)
        self._tool_result = ctk.CTkLabel(row, text="Fuse IC + DT into one file · Split his converted file back",
                                         font=theme.font(12), text_color=theme.TEXT_MUTED, anchor="w")
        self._tool_result.pack(side="left", padx=8)
        self._tool_open = TextButton(row, "Open folder", lambda: None)
        self.refresh()

    def _box(self, column: int, title: str, hint: str, on_paste, extra=None):
        card = Card(self)
        card.grid(row=1, column=column, sticky="nsew", padx=(0, 8) if column == 0 else (8, 0))
        card.grid_columnconfigure(0, weight=1)
        card.grid_rowconfigure(1, weight=1)
        top = ctk.CTkFrame(card, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=theme.PAD, pady=(14, 6))
        ctk.CTkLabel(top, text=title, font=theme.font(14, "bold"), text_color=theme.TEXT).pack(side="left")
        count = ctk.CTkLabel(top, text="0", font=theme.mono(12), text_color=theme.TEXT_FAINT)
        count.pack(side="left", padx=8)
        TextButton(top, "Clear", lambda: (box.delete("1.0", "end"), self.refresh())).pack(side="right")
        TextButton(top, "Paste", on_paste).pack(side="right")
        if extra:
            TextButton(top, extra[0], extra[1]).pack(side="right")
        box = ctk.CTkTextbox(card, fg_color=theme.BACKGROUND, border_color=theme.BORDER, border_width=1,
                             corner_radius=10, font=theme.mono(12), text_color=theme.TEXT, wrap="none")
        box.grid(row=1, column=0, sticky="nsew", padx=theme.PAD)
        box.bind("<KeyRelease>", lambda _e: self.refresh())
        ctk.CTkLabel(card, text=hint, font=theme.font(11), text_color=theme.TEXT_FAINT,
                     anchor="w").grid(row=2, column=0, sticky="ew", padx=theme.PAD, pady=(6, 12))
        box.count_label = count
        return box

    # ---------------------------------------------------------------- actions

    def refresh(self) -> None:
        if not self._name.get().strip():
            self._name.insert(0, self._default_name())
        links, subs = excel.lines(self._links.get("1.0", "end")), excel.lines(self._subs.get("1.0", "end"))
        self._links.count_label.configure(text=str(len(links)))
        codes: dict[str, int] = {}
        for sub in subs:
            code = excel.code_of(sub)
            if code:
                codes[code] = codes.get(code, 0) + 1
        self._subs.count_label.configure(
            text=f"{len(subs)}  ({' · '.join(f'{c} {n}' for c, n in codes.items())})" if len(codes) > 1 else str(len(subs)))
        if links and subs and len(links) != len(subs):
            self._say(f"⚠ {len(links)} links but {len(subs)} sub IDs. Row 1 pairs with row 1, and so on.", theme.DANGER)
        elif links or subs:
            self._say(f"{max(len(links), len(subs))} rows ready.", theme.TEXT_MUTED)
        else:
            self._say("Paste your links on the left and sub IDs on the right.", theme.TEXT_MUTED)

    def _say(self, text: str, color: str) -> None:
        self._status.configure(text=text, text_color=color)

    def _paste_into(self, box) -> None:
        try:
            text = self.clipboard_get()
        except Exception:
            return
        box.delete("1.0", "end")
        box.insert("1.0", text.strip() + "\n")
        self.refresh()

    def _paste_links(self) -> None:
        self._paste_into(self._links)

    def _paste_subs(self) -> None:
        self._paste_into(self._subs)

    def _fill_sub_ids(self) -> None:
        ids = self._get_sub_ids()
        if not ids:
            self._say("No sub IDs yet. Scan on the Sub IDs tab first.", theme.DANGER)
            return
        self._subs.delete("1.0", "end")
        self._subs.insert("1.0", "\n".join(ids) + "\n")
        self.refresh()

    def create(self) -> None:
        links, subs = excel.lines(self._links.get("1.0", "end")), excel.lines(self._subs.get("1.0", "end"))
        if not links and not subs:
            self._say("Nothing to save yet: paste links and sub IDs first.", theme.DANGER)
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="Save Excel file", defaultextension=".xlsx",
            initialdir=self._output_dir(), initialfile=excel.safe_filename(self._name.get()),
            filetypes=[("Excel file", "*.xlsx")])
        if not path:
            return
        try:
            rows = excel.build(links, subs, Path(path))
        except PermissionError:
            self._say("Can't save: that file is open in Excel. Close it and try again.", theme.DANGER)
            return
        except Exception as exc:
            self._say(f"Couldn't save: {exc}", theme.DANGER)
            return
        self._saved = Path(path)
        self._open.configure(state="normal")
        self._say(f"Saved {rows} rows to {self._saved.name} ✓", theme.ACCENT_TEXT)

    @staticmethod
    def _counts(parts: dict[str, int]) -> str:
        return "  ·  ".join(f"{code} {n}" for code, n in parts.items()) + f"  ·  total {sum(parts.values())}"

    def _show_result(self, text: str, color: str, folder: Path | None) -> None:
        self._tool_result.configure(text=text, text_color=color)
        if folder:
            self._tool_open.configure(command=lambda: open_path(str(folder)))
            self._tool_open.pack(side="right")

    def fuse(self) -> None:
        files = filedialog.askopenfilenames(parent=self, title="Pick the IC and DT files (in the order you want)",
                                            initialdir=self._output_dir() or None,
                                            filetypes=[("Excel", "*.xlsx")])
        if not files:
            return
        paths = sorted((Path(f) for f in files), key=lambda p: p.name.upper())
        try:
            out, total = excel.fuse(paths, paths[0].parent)
            header, entries = excel.read_table(out)
            parts: dict[str, int] = {}
            for code in excel._codes(entries):
                parts[code or "?"] = parts.get(code or "?", 0) + 1
            self._show_result(f"Saved {out.name}:  {self._counts(parts)} links", theme.SUCCESS, out.parent)
        except Exception as exc:
            self._show_result(f"Couldn't fuse: {exc}", theme.DANGER, None)

    def split(self) -> None:
        file = filedialog.askopenfilename(parent=self, title="Pick the fused file (your boss's converted one)",
                                          initialdir=self._output_dir() or None, filetypes=[("Excel", "*.xlsx")])
        if not file:
            return
        path = Path(file)
        try:
            result = excel.split(path, path.parent)
            names = ", ".join(out.name for out, _n in result.values())
            parts = {code: n for code, (_out, n) in result.items()}
            self._show_result(f"Saved {names}:  {self._counts(parts)} links", theme.SUCCESS, path.parent)
        except Exception as exc:
            self._show_result(f"Couldn't split: {exc}", theme.DANGER, None)

    def _open_file(self) -> None:
        if self._saved and self._saved.exists():
            open_path(str(self._saved))
