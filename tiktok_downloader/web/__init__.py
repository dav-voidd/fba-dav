"""The new-look window: the same app, drawn as web screens (pywebview, Edge WebView2 on Windows)."""

from __future__ import annotations

import sys
from pathlib import Path


def ui_file() -> Path:
    base = Path(getattr(sys, "_MEIPASS", "")) / "tiktok_downloader" if getattr(sys, "frozen", False) \
        else Path(__file__).resolve().parent.parent
    return base / "web" / "ui" / "index.html"


def run() -> None:
    import webview
    from .. import __app_name__
    from .api import Api

    api = Api()
    window = webview.create_window(__app_name__, url=ui_file().as_uri(), js_api=api, width=1320, height=880,
                                   min_size=(1000, 640), background_color="#FBF7F8",
                                   maximized=True)
    api.attach(window)
    webview.start()
