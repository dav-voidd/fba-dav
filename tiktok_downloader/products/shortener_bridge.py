"""App <-> Chrome extension bridge for shortening links on Shopee's Custom Link page.

The app keeps one job (raw links, in order). A tiny server on 127.0.0.1 (this PC only) hands the job to the
"fba-dav shortener" extension running in your logged-in Chrome, and takes back progress and the short links.
The extension only works on affiliate.shopee.ph/offer/custom_link, and only when the app has a job waiting."""

from __future__ import annotations

import json
import secrets
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..config import CONFIG_PATH

PORT = 48231
EXT_DIR = CONFIG_PATH.parent / "chrome-extension"


class _State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.job: dict | None = None     # {"token", "links", "taken", "done", "total", "msg", "captcha", "result"}
        self.server: ThreadingHTTPServer | None = None
        self.pages: dict | None = None   # products to look at: {"token", "items": [{"item","shop","url"}], "saved", "skipped"}


S = _State()
on_product = None       # set by the app: (item, shop, name, shop name, photo address) -> None
on_favs = None          # set by the app: list of TikTok links -> {"added", "skipped"}
TOKEN_FILE = CONFIG_PATH.parent / "extension_token.txt"


def _ext_token() -> str:
    try:
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if t:
            return t
    except OSError:
        pass
    t = secrets.token_hex(12)
    try:
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(t, encoding="utf-8")
    except OSError:
        pass
    return t


class _Server(ThreadingHTTPServer):
    # On Windows "reuse address" lets a second fba-dav share the port, and Chrome may then talk to the wrong one.
    allow_reuse_address = sys.platform != "win32"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:   # quiet
        pass

    def _send(self, code: int, data) -> None:
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.startswith("/job"):
            with S.lock:
                j = S.job
                if j and j.get("result") is None:
                    j["taken"], j["login"] = True, False
                    j["msg"] = j.get("msg") or "Chrome is shortening…"
                    return self._send(200, {"token": j["token"], "links": j["links"]})
            return self._send(204, {})
        if self.path.startswith("/pjob"):              # a Shopee page asks: is this one of the products to look at?
            with S.lock:
                p = S.pages
                return self._send(200, {"token": p["token"], "items": p["items"], "left": _left(p)}) if p and _left(p) \
                    else self._send(204, {})
        if self.path.startswith("/ping"):
            return self._send(200, {"ok": True})
        self._send(404, {})

    def do_POST(self) -> None:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(min(n, 2_000_000)) or b"{}")
        except (ValueError, OSError):
            return self._send(400, {})
        if self.path.startswith("/favs"):              # TikTok Favorites from the extension
            if data.get("token") != _ext_token() or on_favs is None:
                return self._send(403, {})
            links = [str(x) for x in (data.get("links") or []) if "tiktok.com/" in str(x)][:500]
            try:
                return self._send(200, on_favs(links))
            except Exception as exc:                     # noqa: BLE001 — tell the extension instead of hanging
                return self._send(500, {"error": str(exc)})
        if self.path.startswith("/product"):           # you pressed Save or Skip on a product page
            with S.lock:
                p = S.pages
                if not p or data.get("token") != p["token"]:
                    return self._send(409, {})
                it = next((x for x in p["items"] if x["item"] == str(data.get("item"))), None)
                name, shop = str(data.get("name") or "").strip(), str(data.get("shop") or "").strip()
                if not it or (not data.get("skip") and not (name and shop)):
                    return self._send(400, {})
            if data.get("skip"):
                p["skipped"].add(it["item"])
            else:
                try:
                    on_product(it["item"], it["shop"], name, shop, str(data.get("image") or ""))
                except Exception as exc:                 # noqa: BLE001 — tell the panel instead of hanging
                    return self._send(500, {"error": str(exc)})
                p["saved"].add(it["item"])
            left = _left(p)
            return self._send(200, {"next": next(x["url"] for x in p["items"] if x["item"] == left[0]) if left else "",
                                    "done": len(p["items"]) - len(left), "total": len(p["items"])})
        if self.path.startswith("/login"):             # Shopee sent the Custom Link page to its login page
            with S.lock:
                waiting = bool(S.job and not S.job["taken"] and S.job.get("result") is None)
                if waiting:
                    S.job["login"] = True
            return self._send(200, {"waiting": waiting})
        with S.lock:
            j = S.job
            if not j or data.get("token") != j["token"]:
                return self._send(409, {})
            if self.path.startswith("/progress"):
                j.update(done=int(data.get("done") or 0), total=int(data.get("total") or len(j["links"])),
                         msg=str(data.get("msg") or ""), captcha=bool(data.get("captcha")))
            elif self.path.startswith("/result"):
                links = [str(x) for x in (data.get("links") or [])]
                mixed: list[str] = []
                try:
                    from . import link_book
                    mixed = link_book.record(j["links"], links)      # which product each short link came from
                except Exception as exc:                             # noqa: BLE001 — never lose the short links
                    from ..errors import log_line
                    log_line("link book", repr(exc)[:300])
                if mixed:                # one short link for two products: leave those rows as they were
                    links = [f"FAILED {raw}" if s in mixed else s for raw, s in zip(j["links"], links)]
                j.update(result=links, done=len(links), captcha=False,
                         msg=f"Shortened {sum(1 for x in links if not x.startswith('FAILED'))} of {len(links)}."
                         + (" Shopee gave the same short link for different products, so those weren't used." if mixed else ""))
            else:
                return self._send(404, {})
        self._send(200, {"ok": True})


def _left(p: dict) -> list[str]:
    return [x["item"] for x in p["items"] if x["item"] not in p["saved"] and x["item"] not in p["skipped"]]


def look_at(items: list[dict]) -> None:
    """Products to open, one by one, by the user."""
    with S.lock:
        S.pages = {"token": secrets.token_hex(8), "items": items, "saved": set(), "skipped": set()} if items else None


def pages_state() -> dict:
    with S.lock:
        p = S.pages
        if not p:
            return {"total": 0, "left": 0, "saved": 0, "skipped": 0}
        return {"total": len(p["items"]), "left": len(_left(p)), "saved": len(p["saved"]), "skipped": len(p["skipped"])}


def start() -> str:
    """Start the local server once. Returns "" or an error."""
    if S.server:
        return ""
    try:
        S.server = _Server(("127.0.0.1", PORT), _Handler)
    except OSError:
        return "Another fba-dav is still open. Close every fba-dav window, then open it again."
    threading.Thread(target=S.server.serve_forever, daemon=True).start()
    return ""


def new_job(links: list[str]) -> dict:
    with S.lock:
        S.job = {"token": secrets.token_hex(8), "links": links, "taken": False, "login": False, "at": time.monotonic(), "done": 0, "total": len(links),
                 "msg": "Opening Chrome…", "captcha": False, "result": None}
    return state()


def cancel() -> None:
    with S.lock:
        S.job = None


def state() -> dict:
    with S.lock:
        j = S.job
        if not j:
            return {"active": False}
        return {"active": True, "taken": j["taken"], "done": j["done"], "total": j["total"], "msg": j["msg"],
                "captcha": j["captcha"], "result": j["result"], "links": j["links"], "login": j["login"],
                "waited": 0 if j["taken"] else int(time.monotonic() - j["at"])}


# --------------------------------------------------------------------------- the extension files

MANIFEST = {
    "manifest_version": 3,
    "name": "fba-dav",
    "version": "1.4",
    "description": "Shortens Shopee links, reads the product pages you open for a check, and sends TikTok Favorites to the fba-dav app on this PC.",
    "host_permissions": [f"http://127.0.0.1:{PORT}/*"],
    "background": {"service_worker": "bg.js"},
    "content_scripts": [{"matches": ["https://affiliate.shopee.ph/offer/custom_link*"],
                         "js": ["content.js"], "run_at": "document_idle"},
                        {"matches": ["https://shopee.ph/buyer/login*"], "js": ["login.js"], "run_at": "document_idle"},
                        {"matches": ["https://shopee.ph/*"], "js": ["product.js"], "run_at": "document_idle"},
                        {"matches": ["https://www.tiktok.com/*"], "js": ["fav.js"], "run_at": "document_idle"}],
}

BG_JS = """const BASE = 'http://127.0.0.1:%d';
chrome.runtime.onMessage.addListener((m, sender, reply) => {
  if (m.t === 'job' || m.t === 'pjob') {
    fetch(BASE + '/' + m.t).then((r) => r.status === 200 ? r.json() : null).then(reply).catch(() => reply(null));
  } else {
    fetch(BASE + '/' + m.t, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(m.body) })
      .then((r) => r.json().catch(() => ({})).then((j) => { reply(r.ok ? (j || true) : false); if (m.t === 'result' && sender.tab) setTimeout(() => chrome.tabs.remove(sender.tab.id), 1500); }))
      .catch(() => reply(false));
  }
  return true;
});
""" % PORT

FAV_JS = r"""(() => {
// TikTok Favorites -> fba-dav: click the FIRST video you favorited for this batch; every favorite from it up to
// the newest gets a number (click one to skip it), then Send adds them in that order (bottom to top = the order you favorited = sir's product order).
if (window.__fbaFav) return; window.__fbaFav = true;
const TOKEN = '__TOKEN__';
const css = document.createElement('style');
css.textContent = `#fba-fav{position:fixed;right:22px;bottom:22px;z-index:2147483647;font:600 14px system-ui;
  background:#C8102E;color:#fff;border:0;border-radius:14px;padding:12px 16px;box-shadow:0 8px 24px rgba(0,0,0,.25);cursor:pointer}
  #fba-tip{position:fixed;left:50%;top:18px;transform:translateX(-50%);z-index:2147483647;font:600 14px system-ui;
  background:#111;color:#fff;border-radius:12px;padding:10px 16px;box-shadow:0 8px 24px rgba(0,0,0,.3)}
  .fba-pick a[href*="/video/"],.fba-pick a[href*="/photo/"]{outline:3px solid #C8102E;outline-offset:-3px;cursor:crosshair}
  #fba-fav:disabled{opacity:.5;cursor:default}
  #fba-no{position:fixed;right:22px;bottom:76px;z-index:2147483647;font:600 14px system-ui;background:#111;color:#fff;border:0;border-radius:14px;padding:10px 16px;cursor:pointer}
  #fba-layer{position:absolute;left:0;top:0;width:0;height:0;z-index:2147483000}
  .fba-n{position:absolute;box-sizing:border-box;border:4px solid #C8102E;border-radius:8px;background:rgba(200,16,46,.18);color:#fff;font:800 34px system-ui;text-shadow:0 1px 6px #000;cursor:pointer;padding:0}
  .fba-n.off{border-color:#888;background:rgba(0,0,0,.65);font-size:18px}`;
document.documentElement.appendChild(css);
const btn = document.createElement('button'); btn.id = 'fba-fav'; btn.textContent = 'fba-dav: grab favorites';
const tip = (t, ms) => { let el = document.getElementById('fba-tip'); if (!el) { el = document.createElement('div'); el.id = 'fba-tip'; document.body.appendChild(el); }
  el.textContent = t; clearTimeout(tip.t); if (ms) tip.t = setTimeout(() => el.remove(), ms); };
const show = () => { const on = /^\/@[^/]+\/?$/.test(location.pathname); if (on && !btn.isConnected) document.body.appendChild(btn); if (!on) btn.remove(); };
setInterval(show, 1000); show();
const LINK = 'a[href*="/video/"],a[href*="/photo/"]';
const idOf = (a) => (a.href.match(/\/(?:video|photo)\/(\d+)/) || [])[1];
const box = (el) => el.getBoundingClientRect();
// Only the tiles you can see in the same grid as the one you clicked. TikTok keeps other video links in the page too
// (hidden tabs, the side menu, a small player): those have no size, another size, or float above the page.
const floats = (el) => { for (; el && el !== document.body; el = el.parentElement) if (/fixed|sticky/.test(getComputedStyle(el).position)) return true; return false; };
const biggest = (root) => { const m = new Map();
  root.querySelectorAll(LINK).forEach((a) => { const id = idOf(a), b = box(a); if (!id || b.width < 40 || b.height < 40 || getComputedStyle(a).visibility === 'hidden') return;
    const old = m.get(id); if (!old || b.width * b.height > old.b.width * old.b.height) m.set(id, { id, a, b, u: a.href.split('?')[0] }); });
  return m; };
const tiles = (clicked) => { const root = clicked.closest('[data-e2e="favorites-item-list"]') || document, all = biggest(root), me = all.get(idOf(clicked));
  if (!me) return [];
  const near = (x, y) => Math.abs(x - y) <= y * 0.15;
  const grid = [...all.values()].filter((t) => near(t.b.width, me.b.width) && near(t.b.height, me.b.height) && !floats(t.a));
  return grid.sort((p, q) => (Math.abs(p.b.top - q.b.top) > me.b.height / 2 ? p.b.top - q.b.top : p.b.left - q.b.left)); };   // as you see it: newest first
let picking = false, picked = [];
const off = new Set();
const layer = document.createElement('div'); layer.id = 'fba-layer';
const chosen = () => picked.filter((t) => !off.has(t.id));
const paint = () => { layer.textContent = ''; const on = chosen();
  picked.forEach((t) => { const b = box(t.a), n = on.indexOf(t), el = document.createElement('button'); el.className = 'fba-n' + (n < 0 ? ' off' : ''); el.textContent = n < 0 ? 'Skipped' : n + 1;
    el.title = n < 0 ? 'Click to add it back' : 'Click to skip this video'; el.style.cssText = `left:${b.left + scrollX}px;top:${b.top + scrollY}px;width:${b.width}px;height:${b.height}px`;
    el.onclick = () => { if (n < 0) off.delete(t.id); else off.add(t.id); paint(); }; layer.appendChild(el); });
  btn.textContent = on.length ? `Send ${on.length} video${on.length > 1 ? 's' : ''} to fba-dav` : 'Nothing picked'; btn.disabled = !on.length; };
const stop = () => { picking = false; picked = []; off.clear(); layer.remove(); no.remove(); btn.disabled = false; document.documentElement.classList.remove('fba-pick'); btn.textContent = 'fba-dav: grab favorites'; };
const no = document.createElement('button'); no.id = 'fba-no'; no.textContent = 'Cancel'; no.onclick = () => { stop(); tip('Nothing sent', 1500); };
let later = 0; const again = () => { if (picked.length && !later) later = requestAnimationFrame(() => { later = 0; if (picked.length) paint(); }); };
addEventListener('resize', again); addEventListener('scroll', again, true);       // TikTok scrolls a box inside the page
btn.onclick = () => {
  if (picking) { stop(); tip('Cancelled', 1500); return; }
  if (picked.length) {
    const links = chosen().map((t) => t.u); btn.disabled = true; tip('Sending…');
    chrome.runtime.sendMessage({ t: 'favs', body: { token: TOKEN, links } }, (r) => {
      if (!r) { btn.disabled = false; tip('fba-dav is not open on this PC. Open it, then press Send again.', 5000); return; }
      stop(); tip(`Sent to fba-dav: ${r.added} added` + (r.skipped ? `, ${r.skipped} already in the list` : '') + '. Press Download in the app.', 6000);
    });
    return;
  }
  picking = true; document.documentElement.classList.add('fba-pick'); btn.textContent = 'Cancel';
  tip('Click the FIRST video you favorited for this batch');
};
document.addEventListener('click', (e) => {
  if (!picking) return;
  const a = e.target.closest(LINK); if (!a) return;
  e.preventDefault(); e.stopPropagation();
  const all = tiles(a), i = all.findIndex((t) => t.id === idOf(a));
  if (i < 0) { tip('That video is not in the list. Try again.', 3000); return; }
  picking = false; document.documentElement.classList.remove('fba-pick');
  picked = all.slice(0, i + 1).reverse();                          // newest is first on the page: flip to oldest first
  document.body.append(layer, no); paint();
  tip('Check the numbers. Click a video to skip it, then press Send.');
}, true);
})();
"""

PRODUCT_JS = r"""(async () => {
// "Check products" in fba-dav: on a product page from your list this shows the product and shop name it reads, and saves
// them when YOU press the button. It never clicks, scrolls or opens anything by itself. On any other page it does nothing.
const ask = (t, body) => new Promise((res) => chrome.runtime.sendMessage({ t, body }, (r) => { void chrome.runtime.lastError; res(r); }));
const job = await ask('pjob');
if (!job || !job.items) return;
const here = () => { const p = decodeURIComponent(location.pathname), m = p.match(/i\.(\d+)\.(\d+)\/?$/) || p.match(/^\/[^/]+\/(\d+)\/(\d+)\/?$/); return m ? { shop: m[1], item: m[2] } : null; };
const mine = () => { const h = here(); return h && job.items.find((x) => x.item === h.item && x.shop === h.shop); };
const one = (s) => (s || '').replace(/\s+/g, ' ').trim();
const meta = (p) => one((document.querySelector(`meta[property="${p}"]`) || {}).content);
const ld = () => { for (const s of document.querySelectorAll('script[type="application/ld+json"]')) { try { const all = [].concat(JSON.parse(s.textContent)); const d = all.find((x) => x && x['@type'] === 'Product'); if (d) return d; } catch (e) { /* not ours */ } } return {}; };
const shopOnPage = () => { const v = [...document.querySelectorAll('a,button')].find((e) => !P.contains(e) && /^view shop$/i.test(one(e.innerText))); if (!v) return '';
  for (let el = v.parentElement, i = 0; el && i < 6; el = el.parentElement, i++) { const t = el.innerText.split('\n').map(one).filter((x) => one(x.replace(/view shop|chat now|\bactive\b.*|\b(online|offline|mall|follow|following)\b|preferred\+?|star\+?/gi, '')) && !/^(ratings?|products?|response.*|joined.*|followers?|[\d.,]+k?%?)$/i.test(x)); if (t.length) return t[0]; } return ''; };
const read = () => { const d = ld(), id = (here() || {}).item, okLd = !d.name || !(d.productID || d.url) || String(d.productID || '').includes(id) || String(d.url || '').includes(id), o = [].concat(d.offers || [])[0] || {};
  const h1 = one((document.querySelector('h1') || {}).innerText);
  return { name: h1 || (okLd && one(d.name)) || meta('og:title').replace(/\s*\|\s*Shopee.*$/i, ''), shop: (okLd && one((o.seller || {}).name)) || shopOnPage(), image: (okLd && String([].concat(d.image || [])[0] || '')) || meta('og:image') }; };
const P = document.createElement('div'); P.id = 'fba-product';
P.style.cssText = 'position:fixed;right:16px;top:80px;z-index:2147483647;background:#fff;color:#111;border:2px solid #C8102E;border-radius:14px;padding:14px;width:330px;font:14px/1.4 system-ui;box-shadow:0 10px 34px rgba(0,0,0,.28)';
P.innerHTML = '<b style="color:#C8102E">fba-dav: check this product</b><div id="fpN" style="font-size:12px;color:#666;margin:2px 0 8px"></div>'
  + '<div style="font-size:12px;color:#666">Product</div><div id="fpP" style="font-weight:600"></div><div style="font-size:12px;color:#666;margin-top:6px">Shop</div><div id="fpS" style="font-weight:600"></div>'
  + '<div id="fpM" style="font-size:12px;color:#92400E;margin-top:6px"></div>'
  + '<button id="fpGo" style="width:100%;margin-top:10px;border:0;border-radius:10px;padding:11px;background:#C8102E;color:#fff;font:600 14px system-ui;cursor:pointer">Save, next product</button>'
  + '<div style="display:flex;justify-content:space-between;margin-top:8px;font-size:12px"><a href="#" id="fpFP" style="color:#C8102E">Fix product</a><a href="#" id="fpFS" style="color:#C8102E">Fix shop</a><a href="#" id="fpSk" style="color:#666">Skip</a></div>';
const $ = (id) => P.querySelector('#' + id);
let got = { name: '', shop: '', image: '' }, fixed = {}, pick = '', busy = false, over = false, shown = '';
const draw = () => { const it = mine(); if (over) return; if (!it) { P.remove(); return; } if (!P.isConnected) document.body.appendChild(P);
  if (shown !== it.item) { shown = it.item; fixed = {}; got = { name: '', shop: '', image: '' }; }
  const r = read(); got = { name: fixed.name || r.name || got.name, shop: fixed.shop || r.shop || got.shop, image: r.image || got.image };
  $('fpN').textContent = `${job.items.length - job.left.length + 1} of ${job.items.length}`; $('fpP').textContent = got.name || 'Reading…'; $('fpS').textContent = got.shop || 'Reading…';
  if (!pick && !busy) $('fpM').textContent = got.name && got.shop ? '' : 'If a name stays empty, press Fix and click it on the page.';
  $('fpGo').disabled = busy || !(got.name && got.shop); $('fpGo').style.opacity = $('fpGo').disabled ? 0.45 : 1; };
const send = async (skip) => { const it = mine(); if (!it || busy) return; busy = true; $('fpM').textContent = skip ? 'Skipping…' : 'Saving…';
  const r = await ask('product', { token: job.token, item: it.item, name: got.name, shop: got.shop, image: got.image, skip: !!skip });
  busy = false;
  if (!r) { $('fpM').textContent = 'fba-dav did not answer. Keep it open, then press again.'; return; }
  if (r.next) { location.href = r.next; return; }
  over = true; P.innerHTML = '<b style="color:#C8102E">All products saved \u2713</b><div style="margin-top:4px">Go back to fba-dav.</div>'; };
$('fpGo').onclick = () => send(false);
$('fpSk').onclick = (e) => { e.preventDefault(); send(true); };
const fix = (what) => (e) => { e.preventDefault(); pick = what; $('fpM').textContent = `Click the ${what === 'name' ? 'product' : 'shop'} name on the page.`; };
$('fpFP').onclick = fix('name'); $('fpFS').onclick = fix('shop');
document.addEventListener('click', (e) => { if (!pick || P.contains(e.target)) return; e.preventDefault(); e.stopPropagation();
  const t = one(e.target.innerText).slice(0, 200); if (!t) return; fixed[pick] = t; pick = ''; draw(); }, true);
draw(); setInterval(draw, 700);
})();
"""

LOGIN_JS = r"""(async () => {
// Shopee sent the Custom Link page to its login page: tell the app, and say so here. After you log in, Shopee
// goes back to Custom Link by itself and shortening starts. Nothing on this page is read or typed.
if (!/custom_link/.test(decodeURIComponent(location.href))) return;
const ask = () => new Promise((res) => chrome.runtime.sendMessage({ t: 'login', body: {} }, (r) => { void chrome.runtime.lastError; res(r); }));
for (let i = 0; i < 300; i++) {
  const r = await ask();
  if (r && r.waiting && !document.getElementById('fbaL')) {
    const B = document.createElement('div'); B.id = 'fbaL';
    B.style.cssText = 'position:fixed;left:0;right:0;top:0;z-index:100000;background:#C8102E;color:#fff;font:bold 16px sans-serif;padding:12px;text-align:center';
    B.textContent = 'fba-dav: log in to Shopee here. Shortening starts by itself after.';
    document.body.appendChild(B);
  }
  await new Promise((r2) => setTimeout(r2, 2000));
}
})();
"""

CONTENT_JS = r"""(async () => {
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const ask = (t, body) => new Promise((res) => chrome.runtime.sendMessage({ t, body }, (r) => { void chrome.runtime.lastError; res(r); }));
let job = null;
for (let i = 0; i < 6 && !(job && job.links); i++) { job = await ask('job'); if (!job) await sleep(1000); }
if (!job || !job.links || !job.links.length) return;            // no job from the app: normal browsing
for (let i = 0; i < 80 && !document.querySelector('textarea.ant-input'); i++) await sleep(250);
const P = document.createElement('div');
P.style.cssText = 'position:fixed;right:16px;top:80px;z-index:99999;background:#fff;border:2px solid #C8102E;border-radius:12px;padding:12px 14px;width:340px;font:14px sans-serif;box-shadow:0 8px 30px #0003';
P.innerHTML = '<b style="color:#C8102E">fba-dav shortener</b><div id="fbaS" style="margin-top:6px;color:#444"></div>';
document.body.appendChild(P);
const st = (t) => { document.getElementById('fbaS').textContent = t; };
const setVal = (el, v) => { const p = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(p, 'value').set.call(el, v);
  el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true })); };
const vis = (e) => { const r = e.getBoundingClientRect(); const c = getComputedStyle(e);
  return r.width > 40 && r.height > 40 && c.visibility !== 'hidden' && c.display !== 'none' && c.opacity !== '0'; };
const captchaUp = () => [...document.querySelectorAll('iframe,div,section,img,canvas')].filter((e) => !P.contains(e)).some((e) => {
    const t = ((e.id || '') + ' ' + (typeof e.className === 'string' ? e.className : '') + ' ' + (e.src || '')).toLowerCase();
    return /captcha|anti-?bot|anti-?crawler|slider-?verify/.test(t) && vis(e); })
  || /verify (you are|that you're) (a )?human|drag the slider|slide to verify|security check|i'?m not a robot/i.test(document.body.innerText.slice(0, 20000));
let actx = null;
const beep = () => { try { actx = actx || new AudioContext(); [0, 0.25, 0.5].forEach((t) => { const o = actx.createOscillator(), g = actx.createGain();
  o.frequency.value = 1200; o.connect(g); g.connect(actx.destination); g.gain.setValueAtTime(0.3, actx.currentTime + t);
  o.start(actx.currentTime + t); o.stop(actx.currentTime + t + 0.15); }); } catch (e) {} };
let done = 0;
const progress = (msg, captcha) => ask('progress', { token: job.token, done, total: job.links.length, msg, captcha: !!captcha });
const waitCaptcha = async () => {
  if (!captchaUp()) return false;
  const T = document.title; let n = 0;
  const B = document.createElement('div');
  B.style.cssText = 'position:fixed;left:0;right:0;top:0;z-index:100000;background:#C8102E;color:#fff;font:bold 18px sans-serif;padding:14px;text-align:center';
  B.textContent = 'CAPTCHA: solve it below. fba-dav waits and continues by itself.'; document.body.appendChild(B);
  progress('Captcha! Solve it in Chrome.', true);
  while (captchaUp()) { if (n % 5 === 0) beep(); document.title = n % 2 ? 'CAPTCHA!' : T; st('paused: captcha'); n++; await sleep(1000); }
  B.remove(); document.title = T; progress('Captcha solved, going on…'); await sleep(1500); return true;
};
const cache = {}, out = [];
for (let i = 0; i < job.links.length; i++) {
  const link = job.links[i].split('#')[0].trim();
  st((i + 1) + ' / ' + job.links.length + '…');
  if (!cache[link]) {
    let s = '';
    for (let a = 0; a < 2 && !s; a++) {
      if (await waitCaptcha()) a = 0;
      document.querySelector('.ant-modal-close')?.click(); await sleep(400);
      const box = document.querySelector('textarea.ant-input:not([disabled])');
      if (!box) { await sleep(1000); continue; }
      setVal(box, a ? link.split('?')[0] : link);      // 2nd try: without the tracking part after "?"
      const sub = document.getElementById('customLink_sub_id1'); if (sub) setVal(sub, '');
      await sleep(300);
      const before = (document.querySelector('.success-modal-content textarea') || {}).value || '';
      [...document.querySelectorAll('button')].find((b) => b.innerText.trim() === 'Get Link')?.click();
      for (let k = 0; k < 60; k++) { await sleep(250); if (captchaUp()) break;
        const o = document.querySelector('.success-modal-content textarea');
        if (o && o.value.trim() && o.value !== before) { s = o.value.trim(); break; } }
      if (!s && await waitCaptcha()) { a = -1; continue; }
      document.querySelector('.ant-modal-close')?.click(); await sleep(1200);
    }
    cache[link] = s || ('FAILED ' + link);
  }
  out.push(cache[link]); done = out.length; progress('Shortening ' + done + ' / ' + job.links.length + '…');
}
st('Done. Sending back to fba-dav…');
await ask('result', { token: job.token, links: out });
st('Done. This tab closes now.');
})();
"""


def install_files() -> Path:
    """Write the extension into the app's data folder (Load unpacked → pick this folder)."""
    EXT_DIR.mkdir(parents=True, exist_ok=True)
    (EXT_DIR / "manifest.json").write_text(json.dumps(MANIFEST, indent=2), encoding="utf-8")
    (EXT_DIR / "bg.js").write_text(BG_JS, encoding="utf-8")
    (EXT_DIR / "content.js").write_text(CONTENT_JS, encoding="utf-8")
    (EXT_DIR / "login.js").write_text(LOGIN_JS, encoding="utf-8")
    (EXT_DIR / "product.js").write_text(PRODUCT_JS, encoding="utf-8")
    (EXT_DIR / "fav.js").write_text(FAV_JS.replace("__TOKEN__", _ext_token()), encoding="utf-8")
    return EXT_DIR
