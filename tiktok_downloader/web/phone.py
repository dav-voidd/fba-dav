"""fba-dav on your phone: load sir's converted file, check it, post, and copy the pay summary while this PC is at home.

Private by design:
- It only listens on this PC's Tailscale address (100.x), which only your own devices can reach.
- The first visit needs the secret link (the QR code); after that the phone keeps a cookie.
- Notifications go through ntfy.sh to a random topic name and only hold counts ("21/21 posted").
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import os
import secrets
import socket
import sys
import threading
import time
import zipfile
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import Request, urlopen

from ..config import _config_dir
from ..errors import log_line

PORT = 48233
MAX_UPLOAD = 10 * 1024 * 1024
TAILNET = ipaddress.ip_network("100.64.0.0/10")
NTFY = "https://ntfy.sh"


def tailscale_ip() -> str:
    """This PC's Tailscale address, or "" when Tailscale is off. (UDP connect only picks the route: nothing is sent.)"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("100.100.100.100", 53))
        ip = s.getsockname()[0]
        return ip if ipaddress.ip_address(ip) in TAILNET else ""
    except OSError:
        return ""
    finally:
        s.close()


def tailscale_installed() -> bool:
    base = os.environ.get("PROGRAMFILES")
    return bool(base) and (Path(base) / "Tailscale" / "tailscale.exe").is_file()


def problems(state: dict) -> list[str]:
    """Reasons the phone won't post this list. Empty = every check passed."""
    out = []
    waiting = [r for r in state["rows"] if r["state"] != "done"]
    no_link = [r["i"] + 1 for r in waiting if not str(r["link"]).lower().startswith("http")]
    wrong = [r["i"] + 1 for r in waiting if r["match_cls"] == "bad"]
    nums = lambda rows: ", ".join(map(str, rows[:8])) + ("…" if len(rows) > 8 else "")
    if no_link:
        out.append(f"No converted link: row {nums(no_link)}")
    if wrong:
        out.append(f"Doesn't match the file: row {nums(wrong)}")
    return out + list(state.get("uneven") or [])


def save_upload(name: str, data: bytes) -> Path:
    """Keep the file in Downloads (the app already looks there for converted files), never over another file."""
    name = Path(name.replace("\\", "/")).name
    stem = "".join(c for c in Path(name).stem if c.isalnum() or c in " ._-()").strip(" .")[:80] or "converted"
    folder = Path.home() / "Downloads"
    if not folder.is_dir():
        folder = _config_dir() / "phone_uploads"
        folder.mkdir(parents=True, exist_ok=True)
    path, n = folder / f"{stem}.xlsx", 2
    while path.exists():
        path, n = folder / f"{stem} ({n}).xlsx", n + 1
    path.write_bytes(data)
    return path


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"     # on Windows it would let two apps share the port


class Phone:
    def __init__(self, api) -> None:
        self.api = api
        self.server: _Server | None = None
        self.ip, self.error, self.note = "", "", ""
        self.seen = 0.0                               # when the phone last asked for something
        self._start_lock = threading.Lock()
        data = self._read()
        self.on = bool(data.get("on"))
        self.key = data.get("key") or secrets.token_urlsafe(24)
        self.topic = data.get("topic") or "fba-dav-" + secrets.token_hex(12)
        self._runs = None
        self._failed = 0
        threading.Thread(target=self._loop, daemon=True).start()

    # ------------------------------------------------------------ settings
    @staticmethod
    def _path() -> Path:
        return _config_dir() / "phone_access.json"

    def _read(self) -> dict:
        try:
            return json.loads(self._path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"on": self.on, "key": self.key, "topic": self.topic}), encoding="utf-8")
        tmp.replace(path)

    def set_on(self, on: bool) -> None:
        self.on = bool(on)
        self._save()
        self._sync()

    def new_key(self) -> None:
        """A lost phone: the old link and every signed-in phone stop working."""
        self.key = secrets.token_urlsafe(24)
        self._save()

    def info(self) -> dict:
        url = f"http://{self.ip}:{PORT}/?k={self.key}" if self.server else ""
        return {"on": self.on, "running": bool(self.server), "installed": tailscale_installed(), "error": self.error,
                "note": self.note, "url": url, "qr": _qr(url), "seen": int(time.time() - self.seen) if self.seen else -1}

    # ------------------------------------------------------------ background: server, keep awake, notifications
    def _loop(self) -> None:
        while True:
            try:
                self._sync()
                if self.on:
                    _keep_awake()
                self._watch()
            except Exception as exc:                  # noqa: BLE001 — this thread must never die
                log_line("phone", str(exc)[:300])
            time.sleep(2)

    def _sync(self) -> None:
        with self._start_lock:
            ip = tailscale_ip() if self.on else ""
            if self.server and ip != self.ip:
                self.server.shutdown()
                self.server.server_close()
                self.server = None
            if not self.on:
                self.error = ""
            elif not ip:
                self.error = "Tailscale is not connected."
            elif not self.server:
                try:
                    server = _Server((ip, PORT), _handler(self))
                except OSError:
                    self.error = "Another fba-dav is still open. Close it, then open the app again."
                    return
                self.server, self.ip, self.error = server, ip, ""
                threading.Thread(target=server.serve_forever, daemon=True).start()

    def _watch(self) -> None:
        """Tell the phone when posting ends or something fails."""
        p = self.api.poster
        runs = getattr(p, "runs", 0)
        failed = sum(1 for j in p.jobs if j.state == "failed")
        if self._runs is None or self._runs[0] is not p:            # app just opened, or another profile
            self._runs, self._failed = (p, runs if not p.running else runs - 1), failed
            return
        if runs == self._runs[1]:
            return
        done, total = sum(1 for j in p.jobs if j.state == "done"), len(p.jobs)
        if p.running:
            if failed > self._failed:
                self._failed = failed
                self.notify("A post failed", f"{failed} failed so far. {done}/{total} posted. Posting continues.", 4)
            elif failed < self._failed:
                self._failed = failed                             # a retry is running
            return
        self._runs, self._failed = (p, runs), failed
        if done == total:
            self.notify("Posting done", f"{done}/{total} posted.")
        else:
            why = f"{failed} failed. " if failed else ""
            self.notify("Posting stopped", f"{done}/{total} posted. {why}Open fba-dav to finish the rest.", 5)

    def notify(self, title: str, message: str, priority: int = 3) -> bool:
        if not self.on:
            return False
        body = json.dumps({"topic": self.topic, "title": title, "message": message, "priority": priority}).encode()
        for wait in (0, 3, 10):
            time.sleep(wait)
            try:
                with urlopen(Request(NTFY, data=body, method="POST"), timeout=10) as r:
                    if r.status == 200:
                        self.note = ""
                        return True
            except OSError as exc:
                self.note = "Couldn't send a notification. Check the internet."
                log_line("ntfy", str(exc)[:200])
        return False

    # ------------------------------------------------------------ what the phone can do
    def state(self) -> dict:
        s = self.api.poster.state()
        s["uneven"] = getattr(self.api.poster, "uneven", [])
        rows = [{k: r[k] for k in ("i", "video", "code", "sub_id", "link", "caption", "match", "match_cls", "text",
                                   "cls", "url", "state")} for r in s["rows"]]
        bad = problems(s)
        if s["total"] and not s["running"] and s["done"] < s["total"] and not s["failed"]:     # short, for a small screen
            left = [r for r in s["rows"] if r["state"] != "done"]
            good, unsure = sum(1 for r in left if r["match_cls"] == "ok"), sum(1 for r in left if r["match_cls"] != "ok")
            s["cls"] = "bad" if bad else "warn" if unsure else "ok"
            s["status"] = "" if bad else f"{good} of {len(left)} rows match." + (
                " Check the others below before you post." if unsure else "")
        return {"rows": rows, "running": s["running"], "total": s["total"], "done": s["done"], "failed": s["failed"],
                "status": s["status"], "cls": s["cls"], "sheet": Path(s["sheet"]).name if s["sheet"] else "",
                "problems": bad, "topic": self.topic}

    def upload(self, name: str, data: bytes) -> dict:
        import io
        from ..products import excel
        if self.api.poster.running:
            return {"error": "Posting is running. Wait until it finishes."}
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                ok = any(n.startswith("xl/worksheets/") for n in z.namelist())
        except zipfile.BadZipFile:
            ok = False
        if not ok:
            return {"error": "That isn't an Excel (.xlsx) file."}
        path = save_upload(name, data)
        try:
            converted = excel.has_converted_links(path)
        except Exception:                              # noqa: BLE001 — a broken sheet is the same answer
            converted = False
        if not converted:
            path.unlink(missing_ok=True)
            return {"error": "No Convert Link column with links in that file. Use sir's converted file."}
        self._load(str(path))
        return self.state()

    def _load(self, sheet: str) -> None:
        from ..config import Settings
        s = Settings.load()                            # videos come from the picked Page's own folder
        page = next((p for p in s.fb_pages if p["id"] == s.fb_page_id), {})
        self.api.poster.load(page.get("folder") or s.output_dir, sheet, self.api.poster.template)

    def start(self, anyway: bool) -> dict:
        with self._start_lock:                         # two taps never start two runs
            p = self.api.poster
            if p.running:
                return self.state()
            st = self.state()
            if not st["rows"]:
                return {**st, "error": "Upload sir's converted file first."}
            if st["problems"]:
                return {**st, "error": "Fix the red rows first. Nothing was posted."}
            r = p.start(int(p.settings.fb_delay or 0), True, bool(anyway))
            return {**self.state(), "ask": r["status"] if r.get("confirm_short") else ""}


def _keep_awake() -> None:
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x00000001)     # resets the sleep timer; the screen may turn off


def _qr(url: str) -> str:
    if not url:
        return ""
    try:
        import segno
        return segno.make(url, error="m").svg_data_uri(scale=5, border=2)
    except ImportError:
        return ""


def _page_file(name: str) -> Path:
    from . import ui_file
    return ui_file().with_name(name)


def _handler(phone: Phone):
    class Handler(BaseHTTPRequestHandler):
        timeout = 60

        def log_message(self, *args) -> None:          # the address holds the key: never print it
            pass

        def _send(self, code: int, body: bytes, kind: str, extra: dict | None = None) -> None:
            self.send_response(code)
            for k, v in {"Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                         "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                         **(extra or {})}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, code: int = 200) -> None:
            self._send(code, json.dumps(data).encode(), "application/json")

        def _allowed(self) -> bool:
            if ipaddress.ip_address(self.client_address[0]) not in TAILNET and not phone_test():
                return False
            if self.headers.get("Host") != f"{phone.ip}:{PORT}":
                return False
            try:
                got = SimpleCookie(self.headers.get("Cookie") or "").get("fba")
            except Exception:                          # noqa: BLE001 — a malformed cookie is no cookie
                got = None
            return bool(got) and hmac.compare_digest(got.value.encode(), phone.key.encode())

        def do_GET(self) -> None:
            url = urlparse(self.path)
            key = (parse_qs(url.query).get("k") or [""])[0]
            if url.path == "/" and key and hmac.compare_digest(key.encode(), phone.key.encode()):
                return self._send(303, b"", "text/plain", {"Location": "/", "Set-Cookie":
                                  f"fba={phone.key}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax"})
            if not self._allowed():
                return self._send(403, b"<meta name=viewport content='width=device-width'><p style='font:18px system-ui;"
                                       b"padding:24px'>Scan the QR code in fba-dav: Settings, Phone.</p>", "text/html")
            phone.seen = time.time()
            if url.path == "/":
                return self._send(200, _page_file("phone.html").read_bytes(), "text/html; charset=utf-8")
            if url.path == "/logo.png":
                from .api import _asset
                return self._send(200, _asset("logo.png").read_bytes(), "image/png")
            if url.path == "/api/state":
                return self._json(phone.state())
            if url.path == "/api/pay":
                w = phone.api.week(0)
                return self._json({k: w[k] for k in ("range", "total", "pay", "summary", "source")})
            self._json({"error": "Not found"}, 404)

        def do_POST(self) -> None:
            # the custom header can't be sent by another website, so only this page can press the buttons
            if not self._allowed() or self.headers.get("X-Fba") != "1":
                return self._json({"error": "Scan the QR code again."}, 403)
            phone.seen = time.time()
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = -1
            if not 0 <= size <= MAX_UPLOAD:
                return self._json({"error": "That file is too big."}, 413)
            body = self.rfile.read(size)
            try:
                if self.path == "/api/upload":
                    return self._json(phone.upload(unquote(self.headers.get("X-Name") or ""), body))
                if self.path == "/api/start":
                    return self._json(phone.start(bool(json.loads(body or b"{}").get("anyway"))))
                if self.path == "/api/stop":
                    phone.api.poster.stop()
                    return self._json(phone.state())
                if self.path == "/api/ads":
                    p = phone.api.poster
                    r = p.ads_rows(p.settings.ad_account or "ad account 4")
                    return self._json({"text": r["text"], "count": r["count"], "status": p.status})
            except Exception as exc:                   # noqa: BLE001 — show it on the phone instead of hanging
                log_line("phone " + self.path, str(exc)[:300])
                return self._json({"error": "Something went wrong on the laptop. Try again."}, 500)
            self._json({"error": "Not found"}, 404)

    return Handler


def phone_test() -> bool:
    return False
