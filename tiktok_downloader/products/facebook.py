"""Post Reels to your own Facebook Page with the official Graph API.

Per video: start upload -> send the file -> publish with the caption -> wait until
Facebook gives the post ID -> comment the caption (with the Shopee link) on it.
Only these Meta hosts are ever contacted: graph.facebook.com and rupload.facebook.com.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from ..errors import log_line

GRAPH = "https://graph.facebook.com/v27.0"
ALLOWED_HOSTS = {"graph.facebook.com", "rupload.facebook.com"}
PUBLISH_WAIT = 10 * 60   # seconds to wait for Facebook to finish processing a Reel
DEFAULT_TEMPLATE = "Dito mabibili: {link}\n{product}"


class FacebookError(Exception):
    def __init__(self, message: str = "", status: int = 0):
        super().__init__(message)
        self.status = status        # HTTP status (429 = Facebook says "slow down")


def _transient(error: Exception) -> bool:
    """Facebook's temporary "try again" errors (codes 1, 2, unknown error)."""
    text = str(error).lower()
    return any(k in text for k in ("an error has occurred", "unknown error", "temporarily", "try again",
                                   "unexpected error", "service unavailable", "couldn't reach"))


@dataclass
class Page:
    id: str
    name: str


@dataclass
class Posted:
    video_id: str
    post_id: str           # "" when Facebook didn't give it yet (use Fix post IDs later)
    commented: bool
    note: str = ""   # what went wrong after publishing (the Reel is live anyway)


def caption(template: str, link: str, product: str) -> str:
    text = (template or DEFAULT_TEMPLATE).replace("{link}", link or "").replace("{product}", product or "")
    return "\n".join(line.rstrip() for line in text.strip().splitlines()).strip()


# ---------------------------------------------------------------- posting log

def _log_path() -> Path:
    from ..config import CONFIG_PATH
    return CONFIG_PATH.parent / "facebook_posts.json"


def load_log() -> dict[str, dict]:
    """{video file path (lowercase): {"video_id", "post_id", "page_id", "posted_at"}} for everything posted."""
    try:
        return json.loads(_log_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


_LOG_LOCK = threading.Lock()


def save_to_log(video: Path, video_id: str, post_id: str, page_id: str) -> None:
    with _LOG_LOCK:
        _save_to_log(video, video_id, post_id, page_id)


def _save_to_log(video: Path, video_id: str, post_id: str, page_id: str) -> None:
    log = load_log()
    try:
        size = video.stat().st_size
    except OSError:
        size = 0
    key = str(video.resolve()).lower()
    earlier = log.get(key) or {}
    if earlier.get("video_id") and earlier.get("video_id") != video_id:
        # the same file name was used again (01.mp4 every day): keep the older post in the history
        hist = _history()
        hist.append({"path": key, **earlier})
        _write_json(_log_path().with_name("facebook_posts_history.json"), hist)
    posted_at = earlier.get("posted_at") if earlier.get("video_id") == video_id else None
    log[key] = {"video_id": video_id, "post_id": post_id, "page_id": page_id,
                "posted_at": posted_at or time.strftime("%Y-%m-%d %H:%M"), "size": size}
    path = _log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(log, indent=1), encoding="utf-8")
    temp.replace(path)


def _history() -> list[dict]:
    try:
        data = json.loads(_log_path().with_name("facebook_posts_history.json").read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write_json(path: Path, data) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    temp.replace(path)


def all_posts() -> list[tuple[str, dict]]:
    """Every post ever made from this PC, also the older ones whose file name was used again later."""
    return [(h.get("path", ""), h) for h in _history()] + list(load_log().items())


def forget_posts(post_numbers: set[str]) -> int:
    """Remove deleted posts from the posting log, so those videos can be posted again."""
    log = load_log()
    keep = {k: v for k, v in log.items() if split_id(v.get("post_id", ""))[1] not in post_numbers}
    removed = len(log) - len(keep)
    if removed:
        path = _log_path()
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(keep, indent=1), encoding="utf-8")
        temp.replace(path)
    return removed


def posted_entry(log: dict, video: Path) -> dict | None:
    """The log entry for THIS video file, or None. Same file name isn't enough: a new video saved later
    under an old name (01.mp4 again) must not count as already posted."""
    entry = log.get(str(video.resolve()).lower())
    if not entry:
        return None
    try:
        stat = video.stat()
    except OSError:
        return None
    if entry.get("size") and int(entry["size"]) != stat.st_size:
        return None
    try:
        posted = time.mktime(time.strptime(entry.get("posted_at", ""), "%Y-%m-%d %H:%M"))
        if stat.st_mtime > posted + 120:      # file is newer than the post: it's a different video
            return None
    except (ValueError, OverflowError):
        pass
    return entry


def split_id(full: str, page_id: str = "") -> tuple[str, str]:
    """"584817111379300_122219645510763039" -> (page, post). A bare post ID keeps ``page_id``."""
    full = re.sub(r"[^0-9_]", "", full or "")
    if "_" in full:
        page, _, post = full.partition("_")
        return page, post
    return page_id, full


def post_url(page_id: str, post_id: str) -> str:
    return f"https://www.facebook.com/{page_id}/posts/{post_id}"


def facebook_link(full_id: str) -> str:
    page, post = split_id(full_id)
    return post_url(page, post)


def video_files(folder: Path) -> list[Path]:
    """Videos in the folder, in number order (001_..., 002_... or 1.mp4, 2.mp4)."""
    def order(path: Path):
        match = re.match(r"\d+", path.name)
        return (0, int(match.group()), path.name.lower()) if match else (1, 0, path.name.lower())
    return sorted((p for p in folder.glob("*.mp4") if p.is_file()), key=order)


def post_files(folder: Path) -> list[Path]:
    """Everything to post from a folder, in number order: videos (Reels) and photos (photo posts)."""
    from .photo_posts import IMAGES
    def order(path: Path):
        match = re.match(r"\d+", path.name)
        return (0, int(match.group()), path.name.lower()) if match else (1, 0, path.name.lower())
    return sorted((p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in (".mp4",) + IMAGES),
                  key=order) if folder.is_dir() else []


class FacebookClient:
    def __init__(self, token: str, page_id: str = ""):
        if not token.strip():
            raise FacebookError("Paste your Page access token first.")
        self._token = token.strip()
        self.page_id = page_id

    # ----------------------------------------------------------------- http

    def _call(self, method: str, url: str, params: dict | None = None,
              data: bytes | None = None, headers: dict | None = None, timeout: float = 60) -> dict:
        if (urlsplit(url).hostname or "") not in ALLOWED_HOSTS or not url.startswith("https://"):
            raise FacebookError("Refused to contact an unexpected address.")
        params = dict(params or {})
        if data is None:
            params["access_token"] = self._token
        if method in ("GET", "DELETE"):
            url, body = f"{url}?{urlencode(params)}", None
        else:
            body = data if data is not None else urlencode(params).encode()
        request = Request(url, data=body, method=method, headers=headers or {})
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.loads(response.read() or b"{}")
        except HTTPError as error:
            try:
                info = json.loads(error.read() or b"{}").get("error", {})
            except ValueError:
                info = {}
            message = info.get("error_user_msg") or info.get("message") or f"HTTP {error.code}"
            log_line(f"facebook HTTP {error.code}", message[:500])
            if info.get("code") == 190:
                raise FacebookError("Your token expired or is wrong. Connect again with an extended user token (see How to get it).") from error
            if info.get("code") in (10, 200) or "permission" in message.lower():
                raise FacebookError(f"Missing permission: {message}") from error
            raise FacebookError(message, error.code) from error
        except (URLError, TimeoutError) as error:
            raise FacebookError("Couldn't reach Facebook. Check your internet.") from error

    # ------------------------------------------------------------------ api

    def connect(self) -> Page:
        """Check the token and find which Page it belongs to."""
        me = self._call("GET", f"{GRAPH}/me", {"fields": "id,name"})
        if not me.get("id"):
            raise FacebookError("That token didn't return a Page.")
        self.page_id = me["id"]
        return Page(me["id"], me.get("name", "your Page"))

    def pages(self) -> list[tuple[str, str, str]]:
        """With a user token: every Page you manage as (id, name, Page token). [] for a Page token.

        Page tokens taken from a long-lived user token don't expire."""
        try:
            data = self._call("GET", f"{GRAPH}/me/accounts", {"fields": "id,name,access_token", "limit": "100"})
        except FacebookError:
            return []
        return [(str(p["id"]), str(p.get("name") or p["id"]), str(p["access_token"]))
                for p in data.get("data", []) if p.get("id") and p.get("access_token")]

    def token_pages(self) -> tuple[str, list[tuple[str, str, str]]]:
        """What a pasted token is: ("user", its Pages as (id, name, Page token; "" = no posting access)) or
        ("page", []) when it belongs to one Page only. Real errors (expired, no internet) are raised."""
        try:
            data = self._call("GET", f"{GRAPH}/me/accounts", {"fields": "id,name,access_token", "limit": "100"})
        except FacebookError as exc:
            if "accounts" in str(exc) and "nonexisting field" in str(exc):
                return "page", []
            raise
        return "user", [(str(p["id"]), str(p.get("name") or p["id"]), str(p.get("access_token") or ""))
                        for p in data.get("data", []) if p.get("id")]

    def hours_left(self) -> float | None:
        """Hours until this token stops working. None = never, or Facebook doesn't say."""
        try:
            data = self._call("GET", f"{GRAPH}/debug_token", {"input_token": self._token}).get("data") or {}
        except FacebookError:
            return None
        end = int(data.get("expires_at") or 0)
        return (end - time.time()) / 3600 if end else None

    def post_reel(self, video: Path, text: str, comment: str,
                  on_stage: Callable[[str], None] = lambda _s: None) -> Posted:
        if not self.page_id:
            self.connect()
        reels = f"{GRAPH}/{self.page_id}/video_reels"

        on_stage("Starting upload…")
        start = self._call("POST", reels, {"upload_phase": "start"})
        video_id, upload_url = start.get("video_id"), start.get("upload_url")
        if not video_id or not upload_url:
            raise FacebookError("Facebook didn't accept the upload.")

        on_stage(f"Uploading {video.stat().st_size / 1_048_576:.1f} MB…")
        data = video.read_bytes()
        self._call("POST", upload_url, data=data, timeout=600, headers={
            "Authorization": f"OAuth {self._token}", "offset": "0", "file_size": str(len(data))})

        on_stage("Publishing…")
        self._call("POST", reels, {"upload_phase": "finish", "video_id": video_id,
                                   "video_state": "PUBLISHED", "description": text})
        return self.after_publish(video_id, comment, on_stage)

    def publish_photo(self, photo: Path, text: str) -> tuple[str, str]:
        """A photo post with its caption. Returns (photo ID, post ID)."""
        from .photo_posts import mime
        if not self.page_id:
            self.connect()
        boundary = "----fbadav" + os.urandom(8).hex()
        parts = []
        for name, value in (("message", text), ("published", "true"), ("access_token", self._token)):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="source"; filename="{photo.name}"\r\n'
                     f'Content-Type: {mime(photo)}\r\n\r\n'.encode() + photo.read_bytes() + b"\r\n")
        body = b"".join(parts) + f"--{boundary}--\r\n".encode()
        res = self._call("POST", f"{GRAPH}/{self.page_id}/photos", data=body, timeout=300,
                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        photo_id, post_id = str(res.get("id") or ""), str(res.get("post_id") or "")
        if not photo_id and not post_id:
            raise FacebookError("Facebook didn't accept the photo.")
        return photo_id, post_id

    def publish_reel(self, video: Path, text: str, on_stage: Callable[[str], None] = lambda _s: None) -> str:
        """Upload + publish only. Returns the video ID; run ``after_publish`` for the post ID and comment."""
        if not self.page_id:
            self.connect()
        reels = f"{GRAPH}/{self.page_id}/video_reels"
        on_stage("Starting upload…")
        start = self._call("POST", reels, {"upload_phase": "start"})
        video_id, upload_url = start.get("video_id"), start.get("upload_url")
        if not video_id or not upload_url:
            raise FacebookError("Facebook didn't accept the upload.")
        on_stage(f"Uploading {video.stat().st_size / 1_048_576:.1f} MB…")
        data = video.read_bytes()
        self._call("POST", upload_url, data=data, timeout=600, headers={
            "Authorization": f"OAuth {self._token}", "offset": "0", "file_size": str(len(data))})
        on_stage("Publishing…")
        self._call("POST", reels, {"upload_phase": "finish", "video_id": video_id,
                                   "video_state": "PUBLISHED", "description": text})
        return video_id

    def after_publish(self, video_id: str, comment: str,
                      on_stage: Callable[[str], None] = lambda _s: None) -> "Posted":
        # From here on the Reel is published: problems below must NOT mark it failed,
        # or pressing Start again would post it twice.
        note = ""
        on_stage("Facebook is processing the video…")
        try:
            post_id = self._wait_for_post(video_id)
        except FacebookError as exc:
            post_id, note = "", f"post ID not ready yet ({exc})"

        if not post_id and not note:
            note = "post ID not ready yet"

        commented, last = False, ""
        if comment.strip():
            on_stage("Commenting the link…")
            full_post = post_id if "_" in post_id else (f"{self.page_id}_{post_id}" if post_id else "")
            targets = [t for t in dict.fromkeys([video_id, full_post]) if t]
            for target in targets:
                try:
                    self._call("POST", f"{GRAPH}/{target}/comments", {"message": comment})
                    commented = True
                    break
                except FacebookError as exc:
                    last = str(exc)
                    log_line("facebook comment target failed", f"{target}: {last[:200]}")
            if not commented:
                note = (note + "; " if note else "") + f"the comment failed ({last})"
        return Posted(video_id, post_id, commented, note)

    def posts_on_day(self, page_id: str, day: "date", days: int = 1) -> list[dict]:
        """Every post on the Page published on ``day`` (or ``days`` days from it, this PC's time zone), oldest first.

        Each item: {"id": "pageid_postid", "time": "21:04", "message": "..."}."""
        import datetime as dt
        start = dt.datetime.combine(day, dt.time.min)
        since, until = int(start.timestamp()), int((start + dt.timedelta(days=days)).timestamp())
        params = {"fields": "id,created_time,message,permalink_url", "since": since, "until": until, "limit": 100}
        posts, seen = [], set()
        for _ in range(20):                                   # up to 2,000 posts in a day
            data = self._call("GET", f"{GRAPH}/{page_id}/posts", params)
            for post in data.get("data", []):
                if post.get("id") in seen:
                    continue
                seen.add(post["id"])
                created = dt.datetime.strptime(post["created_time"], "%Y-%m-%dT%H:%M:%S%z").astimezone()
                link = post.get("permalink_url") or ""
                if link.startswith("/"):
                    link = "https://www.facebook.com" + link
                posts.append({"id": post["id"], "created": created, "time": created.strftime("%I:%M %p"),
                              "link": link or facebook_link(post["id"]),
                              "message": (post.get("message") or "").strip()})
            after = ((data.get("paging") or {}).get("cursors") or {}).get("after")
            if not after or not (data.get("paging") or {}).get("next"):
                break
            params = {**params, "after": after}
        posts.sort(key=lambda p: p["created"])
        return posts

    def delete_post(self, full_post_id: str) -> None:
        """Permanently delete one of the Page's posts (pageid_postid). Raises FacebookError if Facebook refuses."""
        result = self._call("DELETE", f"{GRAPH}/{full_post_id}")
        if result and result.get("success") is False:
            raise FacebookError("Facebook didn't delete it.")

    def check_post(self, page_id: str, post_id: str) -> str:
        """Returns the post's link if it exists on Facebook; raises FacebookError if not."""
        info = self._call("GET", f"{GRAPH}/{page_id}_{post_id}", {"fields": "id,permalink_url"})
        return info.get("permalink_url") or post_url(page_id, post_id)

    def _wait_for_post(self, video_id: str) -> str:
        """Wait until Facebook finishes the Reel, then read its post ID. Short Facebook hiccups are retried."""
        deadline = time.time() + PUBLISH_WAIT
        hiccups = 0
        while time.time() < deadline:
            try:
                info = self._call("GET", f"{GRAPH}/{video_id}", {"fields": "status"})
            except FacebookError as exc:
                if not _transient(exc) or hiccups >= 12:
                    break                       # give up on the status, still try the post ID below
                hiccups += 1
                time.sleep(30 if exc.status == 429 else 10)
                continue
            status = info.get("status") or {}
            if status.get("video_status") == "error":
                detail = (status.get("processing_phase") or {}).get("error", {}).get("message", "")
                raise FacebookError(f"Facebook couldn't process this video. {detail}".strip())
            publishing = (status.get("publishing_phase") or {}).get("status")
            if status.get("video_status") == "ready" or publishing == "complete":
                break
            time.sleep(10)          # checking more often only earns "429 too many calls"
        return self.find_post_id(video_id)

    def update_links(self, video_id: str, post_id: str, text: str) -> tuple[bool, int]:
        """Fix an already posted Reel: new caption + the Page's own comment(s) changed to ``text``.

        Returns (caption updated, comments updated). Nothing is deleted or re-uploaded."""
        caption_ok = False
        try:
            self._call("POST", f"{GRAPH}/{video_id}", {"description": text})
            caption_ok = True
        except FacebookError as exc:
            log_line("facebook caption edit failed", f"{video_id}: {str(exc)[:200]}")
        return caption_ok, self.fix_comments(video_id, post_id, text)

    def fix_comments(self, video_id: str, post_id: str, text: str) -> int:
        """Change the Page's own Shopee comment(s) on a post to ``text``. Returns how many were changed."""
        full_post = post_id if "_" in post_id else (f"{self.page_id}_{post_id}" if post_id else "")
        fixed = 0
        for target in [t for t in dict.fromkeys([video_id, full_post]) if t]:
            try:
                data = self._call("GET", f"{GRAPH}/{target}/comments",
                                  {"fields": "id,message,from", "filter": "stream", "limit": "50"})
            except FacebookError as exc:
                log_line("facebook comment list failed", f"{target}: {str(exc)[:200]}")
                continue
            for c in data.get("data", []):
                author = (c.get("from") or {}).get("id", "")
                if author and self.page_id and author != self.page_id:
                    continue           # only the Page's own comments, never other people's
                if "shopee" not in (c.get("message") or "").lower() or c.get("message") == text:
                    continue
                try:
                    self._call("POST", f"{GRAPH}/{c['id']}", {"message": text})
                    fixed += 1
                except FacebookError as exc:
                    log_line("facebook comment edit failed", f"{c.get('id')}: {str(exc)[:200]}")
            if fixed:
                break
        return fixed

    def find_post_id(self, video_id: str, attempts: int = 6) -> str:
        """The Page post ID for a Reel (what Business Suite shows). "" if Facebook won't say yet."""
        last: Exception | None = None
        for attempt in range(attempts):
            try:
                value = self._call("GET", f"{GRAPH}/{video_id}", {"fields": "post_id"}).get("post_id")
                if value:
                    return str(value)
            except FacebookError as exc:
                last = exc
                if not _transient(exc):
                    break
            time.sleep(30 if getattr(last, "status", 0) == 429 else min(5 * (attempt + 1), 20))
        if last:
            raise last
        return ""
