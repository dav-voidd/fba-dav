"""fba-dav on your phone, in the browser: load sir's converted file, check it, post, and copy the pay summary while
this PC is at home. Nothing to install on the phone.

How it reaches the phone: this server only listens on this PC (127.0.0.1). Tailscale Funnel gives it an https address
(https://<pc>.<name>.ts.net) that works on mobile data. That address is public, so everything needs the password:
- the password is kept as a scrypt hash, wrong tries are limited per address and in total
- each signed-in phone gets its own random session (only a hash is stored); "Log out all phones" ends them
- buttons only work from this page (Origin + custom header checks)
- notifications are browser push messages with no content; the phone then asks this PC what happened
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import zipfile
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import unquote, urlparse
from urllib.request import Request, urlopen

from ..config import _config_dir
from ..errors import log_line

PORT = 48233
MAX_UPLOAD = 10 * 1024 * 1024
MIN_PASSWORD = 10
SESSION_DAYS = 90
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
# browser push services: a phone can only register one of these, never any other address
PUSH_HOSTS = re.compile(r"^(fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com|[\w-]+\.notify\.windows\.com"
                        r"|web\.push\.apple\.com)$")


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
    _slots = threading.BoundedSemaphore(32)           # the address is public: never more than 32 requests at once

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address):  # dropped connections are normal on mobile data
        pass


class Tunnel:
    """Tailscale Funnel, driven through its own command line tool."""

    def __init__(self) -> None:
        self.step, self.url, self.approve = "", "", ""   # step: install | login | approve | connecting | ready | error
        self._proc: subprocess.Popen | None = None
        self._checked = 0.0

    @staticmethod
    def exe() -> str:
        path = Path(os.environ.get("PROGRAMFILES") or "C:/Program Files") / "Tailscale" / "tailscale.exe"
        return str(path) if path.is_file() else ""

    def _run(self, *args: str) -> tuple[int, str]:
        try:
            r = subprocess.run([self.exe(), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=20, creationflags=NO_WINDOW)
            return r.returncode, r.stdout
        except (OSError, subprocess.TimeoutExpired):
            return 1, ""

    def check(self, every: float = 8) -> None:
        if time.monotonic() - self._checked < (60 if self.step == "ready" else every):
            return
        self._checked = time.monotonic()
        if not self.exe():
            self.step, self.url = "install", ""
            return
        code, out = self._run("status", "--json")
        try:
            status = json.loads(out)
        except ValueError:
            status = {}
        name = str((status.get("Self") or {}).get("DNSName") or "").rstrip(".").lower()
        if status.get("BackendState") != "Running" or not name:
            self.step, self.url = "login", ""
            return
        if self._is_open(name):
            self.step, self.url, self.approve = "ready", f"https://{name}", ""
            return
        self.url = ""
        if self._proc is None or self._proc.poll() is not None:
            self.approve = ""
            self._open()
        self.step = "approve" if self.approve else "connecting"

    def _is_open(self, name: str) -> bool:
        code, out = self._run("funnel", "status", "--json")
        try:
            conf = json.loads(out)
        except ValueError:
            return False
        site = f"{name}:443"
        handlers = ((conf.get("Web") or {}).get(site) or {}).get("Handlers") or {}
        return bool((conf.get("AllowFunnel") or {}).get(site)) and \
            str((handlers.get("/") or {}).get("Proxy", "")).rstrip("/").endswith(f":{PORT}")

    def _open(self) -> None:
        """Turn the link on. The first time ever, Tailscale prints a page where the owner has to allow it, and waits."""
        try:
            self._proc = proc = subprocess.Popen(
                [self.exe(), "funnel", "--bg", "--yes", f"http://127.0.0.1:{PORT}"], stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        except OSError as exc:
            log_line("tailscale funnel", str(exc)[:200])
            return

        def read() -> None:
            for line in proc.stdout:
                found = re.search(r"https://login\.tailscale\.com/\S+", line)
                if found:
                    self.approve, self.step = found.group(0), "approve"
            self._checked = 0.0
        threading.Thread(target=read, daemon=True).start()

    def close(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.kill()
        self._proc = None
        if self.exe() and self.step in ("ready", "connecting", "approve"):
            self._run("funnel", "--https=443", "off")
        self.step, self.url, self.approve, self._checked = "", "", "", 0.0


class Logins:
    """Slows down password guessing: 5 wrong tries per address, 25 in total, per 15 minutes."""
    EACH, ALL, WINDOW = 5, 25, 15 * 60

    def __init__(self) -> None:
        self._fails: list[tuple[float, str]] = []
        self.lock = threading.Lock()

    def blocked(self, who: str) -> bool:
        now = time.monotonic()
        self._fails = [f for f in self._fails if now - f[0] < self.WINDOW]
        return len(self._fails) >= self.ALL or sum(1 for _t, w in self._fails if w == who) >= self.EACH

    def failed(self, who: str) -> None:
        self._fails.append((time.monotonic(), who))


def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32).hex()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class Phone:
    def __init__(self, api) -> None:
        self.api = api
        self.tunnel, self.logins = Tunnel(), Logins()
        self.server: _Server | None = None
        self.error = ""
        self.seen = 0.0                               # when the phone last asked for something
        self.last_note = {"title": "fba-dav", "message": "Open fba-dav to see your posts."}
        self._start_lock, self._sync_lock, self._save_lock = threading.Lock(), threading.Lock(), threading.Lock()
        self._sync_key = threading.Lock()
        data = self._read()
        self.on = bool(data.get("on"))
        self.password = data.get("password") or {}    # {"salt", "hash"}
        self.sessions: dict[str, float] = data.get("sessions") or {}
        self.push: list[str] = data.get("push") or []
        self.vapid = data.get("vapid") or ""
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
        with self._save_lock:
            path = self._path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"on": self.on, "password": self.password, "sessions": self.sessions,
                                       "push": self.push, "vapid": self.vapid}), encoding="utf-8")
            tmp.replace(path)

    def set_on(self, on: bool) -> None:
        self.on = bool(on)
        self._save()
        if not on:                                    # close the public link before anything else
            threading.Thread(target=self._sync, daemon=True).start()

    def set_password(self, password: str) -> str:
        """Returns "" or what's wrong. A new password logs every phone out."""
        password = str(password or "")
        if len(password) < MIN_PASSWORD:
            return f"Use at least {MIN_PASSWORD} characters."
        if len(set(password)) < 5:
            return "That password is too easy to guess."
        salt = secrets.token_bytes(16)
        self.password = {"salt": salt.hex(), "hash": _hash(password, salt)}
        self.logout_all()
        return ""

    def logout_all(self) -> None:
        self.sessions, self.push = {}, []
        self._save()

    def info(self) -> dict:
        t = self.tunnel
        step = "" if not self.on else "password" if not self.password else "error" if self.error else t.step or "connecting"
        return {"on": self.on, "step": step, "error": self.error, "url": t.url if step == "ready" else "",
                "approve": t.approve, "qr": _qr(t.url) if step == "ready" else "", "phones": len(self.sessions),
                "push": len(self.push), "seen": int(time.time() - self.seen) if self.seen else -1}

    # ------------------------------------------------------------ signing in
    def login(self, password: str, who: str) -> tuple[str, str]:
        """(session token, "") or ("", what to show)."""
        with self.logins.lock:                        # one at a time: hashing is slow on purpose
            if not self.password or self.logins.blocked(who):
                return "", "Too many wrong tries. Wait 15 minutes."
            good = _hash(password[:200], bytes.fromhex(self.password["salt"]))
            if not hmac.compare_digest(good, self.password["hash"]):
                self.logins.failed(who)
                return "", "Wrong password."
        token, now = secrets.token_urlsafe(32), time.time()
        self.sessions = {k: v for k, v in self.sessions.items() if v > now}
        self.sessions[hashlib.sha256(token.encode()).hexdigest()] = now + SESSION_DAYS * 86400
        self._save()
        return token, ""

    def signed_in(self, token: str) -> bool:
        return bool(token) and self.sessions.get(hashlib.sha256(token.encode()).hexdigest(), 0) > time.time()

    def logout(self, token: str) -> None:
        self.sessions.pop(hashlib.sha256(token.encode()).hexdigest(), None)
        self._save()

    # ------------------------------------------------------------ background: server, link, keep awake, notifications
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
        with self._sync_lock:
            if not (self.on and self.password):       # no password = no link, ever
                if self.server:
                    self.tunnel.close()
                    self.server.shutdown()
                    self.server.server_close()
                    self.server = None
                self.error = ""
                return
            if not self.server:
                try:
                    self.server = _Server(("127.0.0.1", PORT), _handler(self))
                except OSError:
                    self.error = "Another fba-dav is still open. Close it, then open the app again."
                    return
                self.error = ""
                threading.Thread(target=self.server.serve_forever, daemon=True).start()
            self.tunnel.check()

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
                self.notify("A post failed", f"{failed} failed so far. {done}/{total} posted. Posting continues.")
            elif failed < self._failed:
                self._failed = failed                             # a retry is running
            return
        self._runs, self._failed = (p, runs), failed
        if done == total:
            self.notify("Posting done", f"{done}/{total} posted.")
        else:
            why = f"{failed} failed. " if failed else ""
            self.notify("Posting stopped", f"{done}/{total} posted. {why}Open fba-dav to finish the rest.")

    # ------------------------------------------------------------ browser notifications (Web Push, no content inside)
    def _key(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        with self._sync_key:                          # two taps at once must not make two keys
            return self._make_key(ec, serialization)

    def _make_key(self, ec, serialization):
        if not self.vapid:
            key = ec.generate_private_key(ec.SECP256R1())
            self.vapid = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()).decode()
            self._save()
        return serialization.load_pem_private_key(self.vapid.encode(), None)

    def push_key(self) -> str:
        from cryptography.hazmat.primitives import serialization
        return _b64(self._key().public_key().public_bytes(serialization.Encoding.X962,
                                                          serialization.PublicFormat.UncompressedPoint))

    def _push_headers(self, endpoint: str) -> dict:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
        u = urlparse(endpoint)
        claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600,
                  "sub": "https://github.com/dav-voidd/fba-dav"}
        body = _b64(b'{"typ":"JWT","alg":"ES256"}') + "." + _b64(json.dumps(claims).encode())
        r, s = decode_dss_signature(self._key().sign(body.encode(), ec.ECDSA(hashes.SHA256())))
        sig = _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
        return {"Authorization": f"vapid t={body}.{sig}, k={self.push_key()}", "TTL": "3600", "Urgency": "high",
                "Content-Length": "0"}

    def add_push(self, endpoint: str, old: str = "") -> bool:
        u = urlparse(str(endpoint))
        if u.scheme != "https" or u.port or not PUSH_HOSTS.match(u.hostname or "") or len(endpoint) > 1000:
            return False
        self.push = [e for e in self.push if e not in (endpoint, old)][-4:] + [endpoint]
        self._save()
        return True

    def notify(self, title: str, message: str) -> int:
        """Ring every signed-in phone. Returns how many got it."""
        self.last_note = {"title": title, "message": message}
        sent = 0
        for endpoint in list(self.push) if self.on else []:
            for wait in (0, 3, 10):
                time.sleep(wait)
                try:
                    with urlopen(Request(endpoint, data=b"", method="POST", headers=self._push_headers(endpoint)),
                                 timeout=10):
                        sent += 1
                    break
                except HTTPError as exc:
                    if exc.code in (403, 404, 410):   # turned off, or an older sign-up of a phone that signed up again
                        log_line("push", f"HTTP {exc.code}, removed: {exc.read()[:200]!r}")
                        self.push = [e for e in self.push if e != endpoint]
                        self._save()
                        break
                    log_line("push", f"HTTP {exc.code}")
                except OSError as exc:
                    log_line("push", str(exc)[:200])
        return sent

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
                "problems": bad, "push": bool(self.push)}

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
        timeout = 30
        server_version, sys_version = "fba-dav", ""

        def log_message(self, *args) -> None:
            pass

        def _send(self, code: int, body: bytes, kind: str, extra: dict | None = None) -> None:
            self.send_response(code)
            for k, v in {"Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                         "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                         "X-Robots-Tag": "noindex, nofollow", "Strict-Transport-Security": "max-age=31536000",
                         "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'",
                         **(extra or {})}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, code: int = 200, extra: dict | None = None) -> None:
            self._send(code, json.dumps(data).encode(), "application/json", extra)

        def _token(self) -> str:
            try:
                got = SimpleCookie(self.headers.get("Cookie") or "").get("fba")
                return got.value if got else ""
            except Exception:                          # noqa: BLE001 — a malformed cookie is no cookie
                return ""

        def _cookie(self, value: str, age: int) -> dict:
            return {"Set-Cookie": f"fba={value}; Path=/; Max-Age={age}; Secure; HttpOnly; SameSite=Strict"}

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            public = {"/icon-192.png": "image/png", "/icon-512.png": "image/png", "/sw.js": "text/javascript",
                      "/manifest.webmanifest": "application/manifest+json"}
            if path in public:                         # what Chrome needs to install the icon; nothing private in them
                return self._send(200, _page_file("phone-sw.js" if path == "/sw.js" else path[1:]).read_bytes(), public[path])
            ok = phone.signed_in(self._token())
            if path == "/":
                return self._send(200, _page_file("phone.html" if ok else "phone-login.html").read_bytes(),
                                  "text/html; charset=utf-8")
            if not ok:
                return self._json({"error": "Log in again.", "login": True}, 401)
            phone.seen = time.time()
            if path == "/api/state":
                return self._json(phone.state())
            if path == "/api/note":
                return self._json(phone.last_note)
            if path == "/api/pay":
                try:
                    w = phone.api.week(0)
                except Exception as exc:               # noqa: BLE001
                    log_line("phone pay", str(exc)[:300])
                    return self._json({"error": "Couldn't count the posts. Try again."}, 500)
                return self._json({k: w[k] for k in ("range", "total", "pay", "summary", "source")})
            self._json({"error": "Not found"}, 404)

        def do_POST(self) -> None:
            # another website can't send the custom header or this Origin, so only this page can press the buttons
            if self.headers.get("X-Fba") != "1" or self.headers.get("Origin") != phone.tunnel.url or not phone.tunnel.url:
                return self._json({"error": "Open fba-dav from its own link."}, 403)
            token = self._token()
            ok = phone.signed_in(token)
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = -1
            if not 0 <= size <= (MAX_UPLOAD if ok and self.path == "/api/upload" else 4096):
                self.close_connection = True
                return self._json({"error": "That file is too big."}, 413)
            body = self.rfile.read(size)
            try:
                if self.path == "/login":
                    who = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[-1].strip()
                    new, wrong = phone.login(str(json.loads(body).get("password") or ""), who)
                    if wrong:
                        return self._json({"error": wrong}, 401)
                    return self._json({"ok": True}, 200, self._cookie(new, SESSION_DAYS * 86400))
                if not ok:
                    return self._json({"error": "Log in again.", "login": True}, 401)
                phone.seen = time.time()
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
                if self.path == "/api/pushkey":
                    return self._json({"key": phone.push_key()})
                if self.path == "/api/push":
                    if not phone.add_push(str(json.loads(body).get("endpoint") or ""), str(json.loads(body).get("old") or "")):
                        return self._json({"error": "This browser's notifications aren't supported. Use Chrome."}, 400)
                    threading.Thread(target=phone.notify, args=("Notifications are on", "You'll hear when posting is done."),
                                     daemon=True).start()
                    return self._json({"ok": True})
                if self.path == "/logout":
                    phone.logout(token)
                    return self._json({"ok": True}, 200, self._cookie("", 0))
            except Exception as exc:                   # noqa: BLE001 — show it on the phone instead of hanging
                log_line("phone " + self.path[:40], str(exc)[:300])
                return self._json({"error": "Something went wrong on the laptop. Try again."}, 500)
            self._json({"error": "Not found"}, 404)

    return Handler
