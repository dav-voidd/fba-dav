"""The new-look window: the same app, drawn as web screens (pywebview, Edge WebView2 on Windows)."""

from __future__ import annotations

import sys
from pathlib import Path


def ui_file() -> Path:
    base = Path(getattr(sys, "_MEIPASS", "")) / "tiktok_downloader" if getattr(sys, "frozen", False) \
        else Path(__file__).resolve().parent.parent
    return base / "web" / "ui" / "index.html"


def _own_taskbar_icon() -> None:
    """Run from source, Windows groups the window under python.exe (Python logo). Its own ID fixes that."""
    if sys.platform == "win32" and not getattr(sys, "frozen", False):   # the .exe groups by itself (pins match)
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("dav-voidd.fba-dav")
        except Exception:
            pass


def _use_logo(window) -> None:
    """Title bar + taskbar icon = the fba-dav logo (the .exe has it already; this covers python main.py)."""
    if sys.platform != "win32":
        return
    from .api import _asset
    ico = _asset("logo.ico")

    def apply() -> None:
        try:
            from System import Action
            from System.Drawing import Icon
            form = window.native
            form.Invoke(Action(lambda: setattr(form, "Icon", Icon(str(ico)))))
        except Exception as exc:
            from ..errors import log_line
            log_line("window icon", str(exc)[:200])

    window.events.shown += apply


def run() -> None:
    import webview
    from .. import __app_name__
    from .api import Api

    _own_taskbar_icon()
    api = Api()
    window = webview.create_window(__app_name__, url=ui_file().as_uri(), js_api=api, width=1320, height=880,
                                   min_size=(1000, 640), background_color="#FBF7F8",
                                   maximized=True)
    api.attach(window)
    _use_logo(window)
    api.first_run_shortcut()
    webview.start()
