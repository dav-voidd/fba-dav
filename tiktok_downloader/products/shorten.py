"""🔗 Shorten: turn shopee.ph links into s.shopee.ph affiliate links with YOUR Shopee Affiliate account.

It opens your own Chrome (or Edge) in a separate window with its own profile. The first time you log into
Shopee there yourself; the login is remembered for next time. Then, for each link, it fills in
affiliate.shopee.ph → Custom Link (and Sub_id1 if you want), clicks Get Link and reads the short link.
One link at a time, with a short pause, so each link gets its own sub ID and the order never mixes up.
"""

from __future__ import annotations

import time
from pathlib import Path
from dataclasses import dataclass
from typing import Callable
import re

from ..config import CONFIG_PATH

PAGE = "https://affiliate.shopee.ph/offer/custom_link"
PROFILE = CONFIG_PATH.parent / "shopee-browser"
PAUSE = 1.2            # seconds between links (gentle on Shopee)
LOGIN_WAIT = 5 * 60    # how long to wait for you to log in


def alert(words: str = "David! Captcha check!") -> None:
    """Ring and say it out loud on the PC, so you hear it even when you're not looking."""
    import subprocess
    import sys
    if sys.platform == "win32":
        try:
            import winsound
            for _ in range(3):
                winsound.Beep(1200, 180)
        except Exception:
            pass
        script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  f"$s.Volume = 100; $s.Rate = 1; $s.Speak('{words}')")
        try:
            subprocess.Popen(["powershell", "-NoProfile", "-Command", script], creationflags=0x08000000)
        except Exception:
            pass
    elif sys.platform == "darwin":
        try:
            subprocess.Popen(["say", words])
        except Exception:
            pass


class ShortenError(Exception):
    pass


@dataclass
class Result:
    short: str = ""      # s.shopee.ph link ("" when it failed)
    title: str = ""      # the product name on Shopee's page
    check: str = ""      # "ok" (sub ID fits the product), "bad", or "" (not checked)


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def name_fits(slug: str, title: str) -> bool:
    """Does "collagendrink" fit "NutriVibe Collagen Drink 30 sachets"? Plain text match, no AI.

    Counts how much of the sub ID's product part is found (in pieces of 4+ letters) in the title."""
    slug, title = _compact(slug), _compact(title)
    if not slug or not title:
        return False
    covered, i = 0, 0
    while i < len(slug):
        best = 0
        for j in range(len(slug), i + 3, -1):
            if slug[i:j] in title:
                best = j - i
                break
        if best:
            covered += best
            i += best
        else:
            i += 1
    return covered / len(slug) >= 0.6


_TITLE = r"""() => {
  const h = document.querySelector('h1, [class*="product-name"], [class*="ProductName"]');
  const og = document.querySelector('meta[property="og:title"]');
  let t = (h && h.innerText) || (og && og.content) || document.title || '';
  return t.replace(/\s*\|\s*Shopee.*$/i, '').trim();
}"""


def _product_title(page, link: str, on_status: Callable[[str], None] = lambda _t: None) -> str:
    try:
        page.goto(link, wait_until="domcontentloaded", timeout=45_000)
        if "verify" in page.url:
            # Shopee's "are you a person?" check: you do it in the window, the app waits (never solves it itself)
            page.bring_to_front()
            on_status("Shopee wants a quick check in the browser window: complete it and the app continues…")
            for second in range(120):
                if "verify" not in page.url:
                    break
                if second % 30 == 0:
                    alert("David! Captcha check!")   # again every 30 s until it's done
                page.wait_for_timeout(1000)
            else:
                return ""
        for _ in range(20):
            title = page.evaluate(_TITLE)
            if title and not title.lower().startswith(("shopee", "login")):
                return title
            page.wait_for_timeout(500)
    except Exception:
        pass
    return ""


_SET_VALUE = """([selector, value]) => {
  const el = document.querySelector(selector);
  if (!el) return false;
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
  return true;
}"""


def _launch(playwright):
    PROFILE.mkdir(parents=True, exist_ok=True)
    last = None
    for channel in ("chrome", "msedge", None):
        try:
            kwargs = {"headless": False, "viewport": None, "args": ["--start-maximized"],
                      "ignore_default_args": ["--no-sandbox"]}   # keep Chrome's safety sandbox on
            if channel:
                kwargs["channel"] = channel
            return playwright.chromium.launch_persistent_context(str(PROFILE), **kwargs)
        except Exception as exc:   # that browser isn't installed: try the next one
            last = exc
    raise ShortenError(f"Couldn't open Chrome or Edge: {last}")


def shorten(items: list[tuple[str, str]], on_progress: Callable[[int, int, str], None] = lambda *_: None,
            on_status: Callable[[str], None] = lambda _t: None,
            should_stop: Callable[[], bool] = lambda: False, verify: bool = True) -> list[Result]:
    """items = [(link, sub_id or "")]. Returns one Result per item, in the same order.

    The same link with the same sub ID is only converted once. With ``verify`` each product page is opened
    in a second tab and its name is compared with the sub ID ("collagendrink" vs "Collagen Drink ...")."""
    from .subid import slug_from_subid
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ShortenError("Playwright is missing. Restart the app so it can install it.") from exc

    results: dict[tuple[str, str], str] = {}
    titles: dict[str, str] = {}
    todo = list(dict.fromkeys((link.strip(), sub.strip()) for link, sub in items if link.strip()))
    with sync_playwright() as playwright:
        context = _launch(playwright)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(PAGE, wait_until="domcontentloaded", timeout=60_000)
            if "affiliate.shopee.ph/offer/custom_link" not in page.url:
                on_status("Log into Shopee in the window that opened (first time only)…")
                alert("David! Log in to Shopee!")
                deadline = time.time() + LOGIN_WAIT
                while "affiliate.shopee.ph" not in page.url or "login" in page.url:
                    if should_stop() or time.time() > deadline:
                        raise ShortenError("Not logged into Shopee Affiliate.")
                    page.wait_for_timeout(1000)   # (keeps the browser connection alive while waiting)
                page.goto(PAGE, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_selector("textarea.ant-input:not([disabled])", timeout=60_000)

            if verify:
                checker = context.new_page()
                links = list(dict.fromkeys(link for link, _sub in todo))
                for n, link in enumerate(links, 1):
                    if should_stop():
                        break
                    on_status(f"Checking product names {n}/{len(links)}…")
                    titles[link] = _product_title(checker, link, on_status)
                    checker.wait_for_timeout(1500)   # gentle: a product page every few seconds
                checker.close()
                page.bring_to_front()

            for n, (link, sub) in enumerate(todo, 1):
                if should_stop():
                    break
                on_progress(n, len(todo), link)
                short = ""
                for _attempt in range(2):
                    if page.locator(".ant-modal-close").count():
                        page.locator(".ant-modal-close").first.click()
                        page.wait_for_timeout(500)
                    page.evaluate(_SET_VALUE, ["textarea.ant-input:not([disabled])", link])
                    page.evaluate(_SET_VALUE, ["#customLink_sub_id1", sub])
                    page.wait_for_timeout(300)
                    if "verify" in page.url:
                        on_status("Shopee wants a quick check in the browser window…")
                        for second in range(120):
                            if "verify" not in page.url:
                                break
                            if second % 30 == 0:
                                alert("David! Captcha check!")
                            page.wait_for_timeout(1000)
                        page.goto(PAGE, wait_until="domcontentloaded", timeout=60_000)
                        page.wait_for_selector("textarea.ant-input:not([disabled])", timeout=60_000)
                        page.evaluate(_SET_VALUE, ["textarea.ant-input:not([disabled])", link])
                        page.evaluate(_SET_VALUE, ["#customLink_sub_id1", sub])
                    page.get_by_role("button", name="Get Link").click()
                    try:
                        page.wait_for_function(
                            "() => { const o = document.querySelector('.success-modal-content textarea');"
                            " return o && o.value.trim(); }", timeout=15_000)
                        short = page.locator(".success-modal-content textarea").input_value().strip()
                    except Exception:
                        short = ""
                    if page.locator(".ant-modal-close").count():
                        page.locator(".ant-modal-close").first.click()
                    if short.startswith("http"):
                        break
                    page.wait_for_timeout(1500)
                results[(link, sub)] = short if short.startswith("http") else ""
                page.wait_for_timeout(int(PAUSE * 1000))
        finally:
            try:
                context.close()
            except Exception:
                pass
    out = []
    for link, sub in items:
        key = (link.strip(), sub.strip())
        title = titles.get(key[0], "")
        slug = slug_from_subid(key[1])
        check = "" if not (verify and slug and title) else ("ok" if name_fits(slug, title) else "bad")
        out.append(Result(results.get(key, ""), title, check))
    return out
