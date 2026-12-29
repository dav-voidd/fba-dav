"""Check what the boss found in the POST ID sheet.

Paste his message: for every sub ID, Reel link or Shopee link in it this finds the real post (from this app's own
records of which file was posted where), reads the caption that is live on Facebook now, and says what to fix.
Nothing is guessed: a post is only matched by its Reel/post ID, by the sub ID its video was given, or by the exact
link in its caption. Reading never changes anything; ``put_link`` changes one caption after the user confirms.
"""
from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import PureWindowsPath

from ..errors import log_line
from . import facebook, scan_memory
from .photo_posts import is_image

SID = re.compile(r"\b([A-Z]{3}\d{1,2})([A-Z]+)([a-z][a-z0-9]*?)(\d*)((?:/\d+)*)([A-Z0-9]*)(?![A-Za-z0-9])")
SHOPEE = re.compile(r"https://s\.shopee\.ph/[A-Za-z0-9]+")
REEL = re.compile(r"facebook\.com/(?:reel/|watch/?\?v=|[\w.]+/videos/)(\d+)")
POST = re.compile(r"facebook\.com/[\w.]+/posts/(\d+)|\b\d{9,}_(\d+)\b")
LOOK_BACK = 21          # days searched when the message only gives a Shopee link


def sub_ids(text: str) -> list[str]:
    """Every sub ID in the text. "honeyturmeric2/3SUNNYMUNCH" is two."""
    out = []
    for day, code, word, number, more, shop in SID.findall(re.sub(r"https?://\S+", " ", text)):
        for n in [number, *[m for m in more.split("/") if m]]:
            out.append(f"{day}{code}{word}{n}{shop}")
    return list(dict.fromkeys(out))


def _parts(sub_id: str) -> tuple[str, str, str]:
    m = SID.fullmatch(sub_id or "")
    return (m.group(1), m.group(2), m.group(3)) if m else ("", "", "")


def product_word(sub_id: str) -> str:
    return _parts(sub_id)[2]


def _same(sub_id: str) -> str:
    """A sub ID without its Page code: DT videos are sometimes saved while IC is picked."""
    day, code, _word = _parts(sub_id)
    return (day + sub_id[len(day) + len(code):]).lower() if day else (sub_id or "").lower()


def blocks(text: str) -> list[str]:
    """One piece of text per finding: his bullets or paragraphs, or single lines when he sends a plain list."""
    out = []
    for part in re.split(r"\n\s*\n|\n?\s*[•●▪◦]\s*|\n\s*[-*]\s+", (text or "").replace("\r", "")):
        lines = [l for l in part.split("\n") if l.strip()]
        full = [l for l in lines if (sub_ids(l) or REEL.search(l)) and SHOPEE.search(l)]
        out += full if len(full) > 1 else [part]
    return [b for b in out if sub_ids(b) or SHOPEE.search(b) or REEL.search(b) or POST.search(b)]


# ---------------------------------------------------------------- what this app remembers

def _records(pages: list[dict]) -> list[dict]:
    """Every post made from this PC, with the sub ID and product its video had."""
    codes = {p.get("id"): (p.get("code") or "").upper() for p in pages}
    exact, by_size = {}, {}
    for key, e in scan_memory._load().items():
        bits = key.split("|")
        if bits[0] == "v2" and len(bits) == 4 and e.get("sub_id"):
            exact[(bits[1], bits[2])] = e
            by_size.setdefault(bits[2], []).append(e)
    out = []
    for path, p in facebook.all_posts():
        if not (p.get("post_id") or p.get("video_id")):
            continue
        name, size = PureWindowsPath(path).name.lower(), str(p.get("size") or "")
        e = exact.get((name, size))
        if not e:                                    # renamed later: only when that size means one video
            same = {x["sub_id"]: x for x in by_size.get(size, [])}
            e = next(iter(same.values())) if len(same) == 1 else {}
        page, post = facebook.split_id(p.get("post_id", ""), p.get("page_id", ""))
        page = p.get("page_id") or page
        sub_id = e.get("sub_id", "")
        day, code, _word = _parts(sub_id)
        if day and codes.get(page) and code != codes[page]:   # a DT video scanned while IC was picked
            sub_id = day + codes[page] + sub_id[len(day) + len(code):]
        out.append({"video_id": str(p.get("video_id") or ""), "page_id": page, "post": post,
                    "file": name, "size": int(p.get("size") or 0), "photo": is_image(name), "posted_at": p.get("posted_at", ""),
                    "sub_id": sub_id, "product": e.get("name", "")})
    return out


def _newer(record: dict) -> bool:
    """The same video was scanned again for a new post: its new sub ID isn't the one the old post had."""
    try:
        posted = dt.datetime.fromisoformat(record["posted_at"][:10]).date()
        day = _parts(record["sub_id"])[0]
        made = min((dt.datetime.strptime(f"{day} {y}", "%b%d %Y").date() for y in range(posted.year - 1, posted.year + 2)),
                   key=lambda d: abs((d - posted).days))
    except (ValueError, KeyError, TypeError):
        return False
    return (made - posted).days > 3              # tomorrow's videos posted tonight still count


def used_before(subs: list[str], pages: list[dict]) -> list[str]:
    """Sub IDs from ``subs`` that already belong to a post."""
    done = {_same(r["sub_id"]) + _parts(r["sub_id"])[1] for r in _records(pages) if r["sub_id"] and not _newer(r)}
    return [s for s in dict.fromkeys(subs) if _same(s) + _parts(s)[1] in done]


def excel_warnings(subs: list[str], videos: dict[str, list[str]], pages: list[dict]) -> list[str]:
    """What looks wrong before an Excel goes to the boss. ``videos`` = {Page code: sub IDs of its videos}."""
    out = []
    twice = [s for s, n in Counter(subs).items() if n > 1]
    if twice:
        out.append("Same sub ID more than once: " + ", ".join(twice[:5]))
    used = [s for s in used_before(subs, pages) if s not in twice]
    if used:
        out.append("Already used on a post: " + ", ".join(used[:5]) + (f" and {len(used) - 5} more" if len(used) > 5 else ""))
    for code, mine in videos.items():
        rows = [s for s in subs if _parts(s)[1] == code]
        if not rows or not mine or {_parts(s)[0] for s in rows} != {_parts(s)[0] for s in mine}:
            continue
        have, need = Counter(map(product_word, rows)), Counter(map(product_word, mine))
        for word in dict.fromkeys([*need, *have]):
            if have[word] != need[word]:
                out.append(f"{code} {word}: {have[word]} in the Excel, {need[word]} video{'' if need[word] == 1 else 's'}")
    return out


# ---------------------------------------------------------------- Facebook

class Checker:
    def __init__(self, pages: list[dict]) -> None:
        self.pages = {p["id"]: p for p in pages if p.get("id") and p.get("token")}
        self.clients = {i: facebook.FacebookClient(p["token"], i) for i, p in self.pages.items()}
        self.records = _records(pages)
        self._recent: list[dict] | None = None

    def recent(self) -> list[dict]:
        """The Pages' posts of the last weeks (only fetched when a finding has nothing but a Shopee link)."""
        if self._recent is None:
            first = dt.date.today() - dt.timedelta(days=LOOK_BACK - 1)
            with ThreadPoolExecutor(2) as pool:
                jobs = [pool.submit(c.posts_on_day, i, first, LOOK_BACK) for i, c in self.clients.items()]
            self._recent = [{**p, "page_id": i} for i, j in zip(self.clients, jobs) for p in j.result()]
        return self._recent

    def by_number(self, number: str) -> dict | None:
        """The post with this Reel or post number."""
        r = next((r for r in self.records if number in (r["video_id"], r["post"])), None)
        if r:
            return dict(r)
        for page_id, client in self.clients.items():       # posted by hand or from another PC
            for fields, make in (("post_id", lambda d: facebook.split_id(d.get("post_id", ""))[1]), ):
                try:
                    post = make(client._call("GET", f"{facebook.GRAPH}/{number}", {"fields": fields}))
                except facebook.FacebookError:
                    continue
                if post:
                    return {"video_id": number, "page_id": page_id, "post": post, "file": "", "photo": False,
                            "posted_at": "", "sub_id": "", "product": ""}
        return None

    def by_sub_id(self, sub_id: str) -> list[dict]:
        hits = [dict(r) for r in self.records if r["sub_id"] and _same(r["sub_id"]) == _same(sub_id)]
        code = _parts(sub_id)[1]
        page = next((i for i, p in self.pages.items() if (p.get("code") or "").upper() == code), "")
        return [r for r in hits if r["page_id"] == page] or hits

    def by_link(self, link: str) -> list[dict]:
        out = []
        for p in self.recent():
            if link in SHOPEE.findall(p["message"]):
                post = facebook.split_id(p["id"])[1]
                known = next((r for r in self.records if r["post"] == post), None)
                reel = REEL.search(p.get("link", ""))
                out.append(dict(known) if known else {
                    "video_id": reel.group(1) if reel else "", "page_id": p["page_id"], "post": post, "file": "",
                    "photo": not reel, "posted_at": "", "sub_id": "", "product": ""})
        return out

    def read(self, r: dict) -> dict:
        """Add the live caption. ``live``: yes | gone | unknown (Facebook didn't answer: says nothing about the post)."""
        r.update(live="unknown", message="", links=[], error="", page=self.pages.get(r["page_id"], {}).get("name", ""),
                 url=(f"https://www.facebook.com/reel/{r['video_id']}" if r["video_id"] and not r["photo"]
                      else facebook.post_url(r["page_id"], r["post"])), full=f"{r['page_id']}_{r['post']}" if r["post"] else "")
        client = self.clients.get(r["page_id"])
        if not client:
            return {**r, "error": "That Page isn't connected in Settings."}
        try:
            d = client._call("GET", f"{facebook.GRAPH}/{r['full']}", {"fields": "message"}) if r["full"] else \
                client._call("GET", f"{facebook.GRAPH}/{r['video_id']}", {"fields": "description"})
            r["message"] = (d.get("message") or d.get("description") or "").strip()
            r["links"], r["live"] = list(dict.fromkeys(SHOPEE.findall(r["message"]))), "yes"
        except facebook.FacebookError as exc:
            text = str(exc)
            gone = "does not exist" in text or "Unsupported get request" in text
            r.update(live="gone" if gone else "unknown", error="" if gone else text[:160])
        return r


def check(text: str, pages: list[dict]) -> list[dict]:
    """One item per finding: {"title", "posts": [...], "notes": [...]}"""
    c = Checker(pages)
    if not c.clients:
        raise facebook.FacebookError("Connect your Pages first (Settings).")
    plan = []
    for block in blocks(text):
        sids, links = sub_ids(block), list(dict.fromkeys(SHOPEE.findall(block)))
        numbers = list(dict.fromkeys(REEL.findall(block) + [a or b for a, b in POST.findall(block)]))
        posts, notes = [], []

        def add(r: dict, **more) -> None:
            old = next((p for p in posts if p["page_id"] == r["page_id"] and
                        (p["post"] == r["post"] if r["post"] else p["video_id"] == r["video_id"])), None)
            if old:
                old.update({k: v for k, v in more.items() if v})
            else:
                posts.append({"asked": "", "named": False, **r, **more})
        for number in numbers:
            r = c.by_number(number)
            if r:
                add(r, named=True)
            else:
                notes.append(f"Couldn't find post {number} on your Pages.")
        for sid in sids:
            hits = c.by_sub_id(sid)
            for r in hits:
                add(r, asked=sid)
            named = [p for p in posts if p["named"]]
            if not hits and len(named) == 1 and len(sids) == 1 and \
                    product_word(sid) == (product_word(named[0]["sub_id"]) or product_word(sid)):
                named[0]["asked"] = sid                # a new sub ID he gave to the post he linked
            elif not hits:
                notes.append(f"No post from this app has the sub ID {sid}.")
        if not sids and not numbers:
            for link in links:
                hits = c.by_link(link)
                for r in hits:
                    add(r, asked=r["sub_id"])
                if not hits:
                    notes.append(f"No post in the last {LOOK_BACK} days has {link}.")
        plan.append({"title": ", ".join(sids) or "Shopee links", "links": links, "posts": posts, "notes": notes})

    everything = [p for item in plan for p in item["posts"]]
    with ThreadPoolExecutor(6) as pool:
        for p, live in zip(everything, pool.map(c.read, everything)):
            p.update(live)
    for item in plan:
        for p in item["posts"]:
            _judge(item, p, c.records)
    return plan


def _judge(item: dict, p: dict, records: list[dict]) -> None:
    """state: ok | fix | wrong | choose | look | gone | unknown, and the words shown for it."""
    sids = sub_ids(item["title"])
    wrong = bool(p["sub_id"] and sids and product_word(p["sub_id"]) not in {product_word(s) for s in sids})
    p["options"] = []
    others = [r for r in records if p["sub_id"] and r["sub_id"] == p["sub_id"] and r["post"] != p["post"]
              and r["page_id"] == p["page_id"]]
    p["twice"] = f"{p['sub_id']} is also on another post ({others[0]['file']}). Give one of them a new sub ID." \
        if others and p["asked"] in ("", p["sub_id"]) else ""
    if p["live"] == "unknown":
        p["state"], p["say"] = "unknown", f"Couldn't read this post: {p['error']}"
    elif p["live"] == "gone":
        p["state"], p["say"] = "gone", "This post isn't on Facebook any more."
    elif wrong:
        p["state"], p["say"] = "wrong", f"This video is {product_word(p['sub_id'])}, not {product_word(sids[0])}. " \
                                        f"Its sub ID in the app is {p['sub_id']}."
    elif not item["links"]:
        p["state"], p["say"] = "look", "Sir gave no link to compare."
    elif any(l in item["links"] for l in p["links"]):
        p["state"], p["say"] = "ok", "The caption has sir's link."
    else:
        # links that are already on another post of this finding belong to that post
        taken = {l for q in item["posts"] if q is not p for l in q["links"]}
        p["options"] = [l for l in item["links"] if l not in taken]
        if not p["links"]:
            p["options"], p["state"], p["say"] = [], "look", "The caption has no Shopee link. Add it on Facebook."
        elif len(p["options"]) == 1 and len([s for s in sids if s]) <= 1:
            p["state"], p["say"] = "fix", "The caption has a different link."
        elif p["options"]:
            p["state"], p["say"] = "choose", "The caption has a different link. Pick the one for this video."
        else:
            p["state"], p["say"] = "look", "The caption has a different link."


def reply(items: list[dict]) -> str:
    """The facts for the boss, ready to paste. Only things that were read from Facebook just now."""
    out = []
    for item in items:
        words = (item.get("ai") or {}).get("reply", "")          # the AI's sentence; every link and ID below is the app's
        lines = [item["title"]] if item["title"] != "Shopee links" else []
        if any(p["state"] in ("fix", "choose", "doubt") for p in item["posts"]):
            words = ""
        for p in item["posts"]:
            if p["live"] != "yes" or p["state"] in ("fix", "choose", "doubt"):      # not settled yet: don't send him something wrong
                continue
            if p["state"] == "wrong":
                lines.append(f"{p['url']} is {product_word(p['sub_id'])}, not {product_word(sub_ids(item['title'])[0])}. "
                             f"Correct sub ID: {p['sub_id']}")
                continue
            if p["asked"] and p["asked"] != item["title"]:
                lines.append(p["asked"])
            lines += [f"Post: {p['url']}", f"Post ID: {p['full']}"] + [f"Caption link: {l}" for l in p["links"]]
            if p["twice"]:
                lines.append("This sub ID is on two posts. One needs a new sub ID and link.")
        if words:
            lines.insert(1 if item["title"] != "Shopee links" else 0, words)
        if len(lines) > (item["title"] != "Shopee links"):
            out.append("\n".join(lines))
    text = "\n\n".join(out)
    return f"Hi sir, here are my answers:\n\n{text}\n\nThank you, sir." if text and any(i.get("ai") for i in items) else text


def put_link(pages: list[dict], page_id: str, post: str, video_id: str, photo: bool, old: str, new: str) -> dict:
    """Swap one Shopee link for another in a live caption and in the Page's own link comment, then read it back."""
    if not SHOPEE.fullmatch(new or "") or not SHOPEE.fullmatch(old or ""):
        return {"ok": False, "msg": "That isn't a Shopee short link."}
    page = next((p for p in pages if p.get("id") == page_id and p.get("token")), None)
    if not page or not (post if photo else video_id):
        return {"ok": False, "msg": "That Page isn't connected in Settings."}
    client = facebook.FacebookClient(page["token"], page_id)
    full = f"{page_id}_{post}" if post else ""
    read = (lambda: client._call("GET", f"{facebook.GRAPH}/{full}", {"fields": "message"}).get("message") or "") if full else \
        (lambda: client._call("GET", f"{facebook.GRAPH}/{video_id}", {"fields": "description"}).get("description") or "")
    try:
        now = read()
        if old not in SHOPEE.findall(now):
            return {"ok": False, "msg": "The caption changed since the check. Check again."}
        text = re.sub(re.escape(old) + r"(?![A-Za-z0-9])", new, now)
        if photo:
            client._call("POST", f"{facebook.GRAPH}/{full}", {"message": text})
        else:
            client._call("POST", f"{facebook.GRAPH}/{video_id}", {"description": text})
        after = read()
    except facebook.FacebookError as exc:
        log_line("put link", f"{full or video_id}: {str(exc)[:200]}")
        return {"ok": False, "msg": f"Facebook didn't change it: {str(exc)[:160]}"}
    comments = client.fix_comments(video_id, post, text)
    if new not in SHOPEE.findall(after):
        return {"ok": False, "msg": "Facebook accepted it but still shows the old caption. Check again in a minute."}
    return {"ok": True, "msg": "Link changed" + (" in the caption and comment." if comments else
                                                 " in the caption. Check the comment on Facebook.")}


MISMATCH = ("wrong", "fix", "choose", "doubt")       # only these can be deleted from this screen


def delete(pages: list[dict], post: dict) -> dict:
    """Delete one post that doesn't match, after the user said yes. Reads it again first: if the caption isn't what
    was on screen when he decided, nothing is deleted."""
    page = next((p for p in pages if p.get("id") == post["page_id"] and p.get("token")), None)
    if post.get("state") not in MISMATCH or not page or not post.get("full"):
        return {"ok": False, "msg": "This post can't be deleted from here."}
    client = facebook.FacebookClient(page["token"], post["page_id"])
    try:
        now = (client._call("GET", f"{facebook.GRAPH}/{post['full']}", {"fields": "message"}).get("message") or "").strip()
        if now != post["message"]:
            return {"ok": False, "msg": "The caption changed since the check, so nothing was deleted. Check again."}
        client.delete_post(post["full"])
    except facebook.FacebookError as exc:
        log_line("sir delete", f"{post['full']}: {str(exc)[:200]}")
        return {"ok": False, "msg": f"Facebook didn't delete it: {str(exc)[:160]}"}
    log_line("deleted by user", f"{post['full']} {post['file']} {post['sub_id']}")
    facebook.forget_posts({post["post"]})
    return {"ok": True, "msg": "Post deleted."}
