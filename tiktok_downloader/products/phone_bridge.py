"""Phone → fba-dav: share a TikTok video on your Android phone and it lands in Batch on this PC.

A small web server on your Wi-Fi (port 48232). Every request needs the secret token, so nobody else on the
Wi-Fi can add videos. The phone sends the shared text (TikTok's share text has the link inside) with the
HTTP Shortcuts app, or from the simple page at http://<this PC>:48232/?t=<token>.
"""
from __future__ import annotations

import html
import json
import re
import secrets
import socket
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

PORT = 48232
TIKTOK = re.compile(r"https?://(?:[\w-]+\.)*tiktok\.com/[^\s\"'<>]+", re.I)


def lan_ip() -> str:
    """This PC's address on the Wi-Fi (no data is sent: a UDP 'connect' only picks the route)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class PhoneBridge:
    def __init__(self, store: Path, on_link: Callable[[str], str]) -> None:
        self.store = store
        self.on_link = on_link
        self._server: ThreadingHTTPServer | None = None
        self.error = ""
        data = self._load()
        self.token = data.get("token") or secrets.token_urlsafe(9)
        self.wanted_on = bool(data.get("on"))
        if not data.get("token"):
            self._save()

    # ------------------------------------------------------------ state
    def _load(self) -> dict:
        try:
            return json.loads(self.store.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        try:
            self.store.parent.mkdir(parents=True, exist_ok=True)
            self.store.write_text(json.dumps({"token": self.token, "on": self.wanted_on}), encoding="utf-8")
        except OSError:
            pass

    @property
    def running(self) -> bool:
        return self._server is not None

    def address(self) -> str:
        return f"http://{lan_ip()}:{PORT}/add?t={self.token}"

    def page(self) -> str:
        return f"http://{lan_ip()}:{PORT}/?t={self.token}"

    # ------------------------------------------------------------ on / off
    def start(self) -> bool:
        if self._server:
            return True
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep the console quiet
                pass

            def _reply(self, code: int, text: str, kind: str = "text/plain") -> None:
                body = text.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", f"{kind}; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _handle(self, body: str) -> None:
                url = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(url.query)
                if (q.get("t") or [""])[0] != bridge.token:
                    self._reply(403, "Wrong or missing token. Copy the address again from fba-dav.")
                    return
                text = " ".join([body] + q.get("u", []))
                if url.path == "/add":
                    links = TIKTOK.findall(text)
                    if not links:
                        self._reply(200, "No TikTok link in what was shared.")
                        return
                    self._reply(200, " · ".join(bridge.on_link(link) for link in links))
                elif url.path == "/":
                    self._reply(200, _PAGE.replace("{token}", html.escape(bridge.token)), "text/html")
                else:
                    self._reply(404, "Not found")

            def do_GET(self):
                self._handle("")

            def do_POST(self):
                n = min(int(self.headers.get("Content-Length") or 0), 20000)
                self._handle(self.rfile.read(n).decode("utf-8", "replace") if n else "")

        try:
            self._server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
        except OSError as exc:
            self.error = f"Couldn't open port {PORT}: {exc}"
            self._server = None
            return False
        self.error = ""
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return True

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def set_on(self, on: bool) -> bool:
        self.wanted_on = bool(on)
        self._save()
        if on:
            return self.start()
        self.stop()
        return True


_PAGE = """<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<title>fba-dav</title><style>body{font:16px system-ui;margin:20px;background:#f5f5f7}
textarea{width:100%;height:90px;font:14px monospace;border-radius:12px;border:1px solid #ccc;padding:10px;box-sizing:border-box}
button{width:100%;height:52px;margin-top:10px;border:0;border-radius:14px;background:#C8102E;color:#fff;font:600 17px system-ui}
#r{margin-top:14px;font-weight:600}</style></head><body><h2>fba-dav</h2>
<textarea id="t" placeholder="Paste a TikTok link"></textarea><button onclick="go()">Add to Batch</button><div id="r"></div>
<script>async function go(){const t=document.getElementById('t');const r=await fetch('/add?t={token}',{method:'POST',body:t.value});
document.getElementById('r').textContent=await r.text();t.value='';}</script></body></html>"""
