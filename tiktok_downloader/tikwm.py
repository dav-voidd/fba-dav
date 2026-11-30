"""Client for the tikwm.com API: resolves a TikTok link to direct, watermark-free media URLs.

This is the same approach "ssstik"-style websites use: a server that talks to TikTok
for us and hands back clean video/image links. Only the standard library is used.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from .models import Post

API_URL = "https://www.tikwm.com/api/"
SITE = "https://www.tikwm.com"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
_CHUNK = 256 * 1024


class ApiError(Exception):
    """tikwm could not resolve the link (private, deleted, region-locked, rate-limited…)."""


class TikwmClient:
    # The free API allows about one request per second.
    MIN_INTERVAL = 1.1
    MAX_ATTEMPTS = 4

    DOWN_AFTER = 2          # videos in a row where the service never answered
    DOWN_FOR = 10 * 60      # then skip it (straight to yt-dlp) for this many seconds

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_call = 0.0
        self._dead_streak = 0
        self._down_until = 0.0

    def get_post(self, url: str) -> Post:
        if time.monotonic() < self._down_until:
            raise ApiError("Download service isn't answering right now; using the backup downloader.")
        last: Exception | None = None
        timeouts = 0
        for attempt in range(self.MAX_ATTEMPTS):
            self._throttle()
            try:
                payload = get_json(f"{API_URL}?{urlencode({'url': url, 'hd': 1})}", timeout=10)
            except Exception as exc:          # a slow moment on the service: retry quickly
                last = exc
                if "timed out" in str(exc).lower() or isinstance(exc, TimeoutError):
                    timeouts += 1
                    if timeouts >= 2:         # not a blip: the service is down, don't wait minutes
                        break
                time.sleep(1 + attempt)
                continue
            self._dead_streak = 0
            if payload.get("code") == 0 and payload.get("data"):
                return parse_post(payload["data"])
            message = str(payload.get("msg") or "Unknown API error")
            if "limit" not in message.lower():
                raise ApiError(message)
            time.sleep(1.5)  # rate-limited: back off and retry
        if last is not None:
            self._dead_streak += 1
            if self._dead_streak >= self.DOWN_AFTER:
                self._down_until = time.monotonic() + self.DOWN_FOR
            raise last
        raise ApiError("Download service is busy. Try again in a moment.")

    def _throttle(self) -> None:
        with self._lock:
            wait = self.MIN_INTERVAL - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()


def parse_post(data: dict) -> Post:
    author = data.get("author") or {}
    return Post(
        id=str(data.get("id", "")),
        author=author.get("unique_id") or author.get("nickname") or "unknown",
        caption=(data.get("title") or "").strip(),
        duration=int(data.get("duration") or 0),
        cover_url=_absolute(data.get("cover") or data.get("origin_cover")),
        preview_url=_absolute(data.get("ai_dynamic_cover") or data.get("cover")),
        # "play" is the standard-quality H.264 copy (plays everywhere, ~4-5 MB).
        # "hdplay" is often HEVC/H.265, which Windows can't play without a paid codec.
        video_url=_absolute(data.get("play") or data.get("hdplay")),
        hd_video_url=_absolute(data.get("hdplay") or data.get("play")),
        image_urls=[_absolute(u) for u in (data.get("images") or [])],
    )


def _absolute(url: str | None) -> str | None:
    if not url:
        return None
    return SITE + url if url.startswith("/") else url


# ------------------------------------------------------------------ HTTP helpers

MAX_DOWNLOAD_BYTES = 1024 * 1024 * 1024  # 1 GB: no TikTok is near this


def _request(url: str) -> Request:
    # Only web links. urllib can also open file:// and ftp:// URLs, and a bad answer
    # from the download service must never make us read files from this PC.
    if urlsplit(url).scheme not in ("https", "http"):
        raise ApiError("Refused a link that isn't a web address.")
    return Request(url, headers={"User-Agent": USER_AGENT})


def get_bytes(url: str, timeout: float = 12) -> bytes:
    """GET ``url``. Uses curl_cffi (looks like real Chrome) when installed; if that stalls, plain urllib."""
    try:
        from curl_cffi import requests as browser
    except ImportError:
        browser = None
    _request(url)  # validates the scheme
    if browser is not None:
        try:
            response = browser.get(url, impersonate="chrome", timeout=timeout)
            response.raise_for_status()
            return response.content
        except Exception:
            pass   # stalled or blocked: try the plain route once before giving up
    with urlopen(_request(url), timeout=timeout) as response:
        return response.read()


def get_json(url: str, timeout: float = 20) -> dict:
    return json.loads(get_bytes(url, timeout).decode("utf-8"))


def download_file(url: str, destination: Path,
                  on_progress: Callable[[float], None] | None = None,
                  expect: str | None = None) -> Path:
    """Stream ``url`` to ``destination`` (via a .part file, so failures leave no junk)."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".part")
    try:
        with urlopen(_request(url), timeout=30) as response, open(partial, "wb") as out:
            content_type = response.headers.get("Content-Type", "")
            if expect and expect not in content_type and "octet-stream" not in content_type:
                raise ApiError(f"Expected {expect}, got '{content_type or 'unknown'}'")
            total = int(response.headers.get("Content-Length") or 0)
            received = 0
            if total > MAX_DOWNLOAD_BYTES:
                raise ApiError("This file is too large to be a TikTok video.")
            while chunk := response.read(_CHUNK):
                out.write(chunk)
                received += len(chunk)
                if received > MAX_DOWNLOAD_BYTES:
                    raise ApiError("This file is too large to be a TikTok video.")
                if total and on_progress:
                    on_progress(received / total)
        partial.replace(destination)
        return destination
    finally:
        partial.unlink(missing_ok=True)
