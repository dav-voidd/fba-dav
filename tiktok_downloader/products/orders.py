"""🛒 Orders: read the boss's list of Shopee links, shop names and "N videos each".

Example input:

    APPLIANCEFAMILY
    https://shopee.ph/product/1781020829/44660236192/

    Jack (HOMENEST)
    https://s.shopee.ph/AKcQFkMUmQ
    For IC 3 videos each

A line without a link is a shop header (the name in brackets wins: "Jack (HOMENEST)" -> HOMENEST).
"N vid(s)/video(s) each" applies to every product since the previous count line.
Product name and picture come from the page's link preview (the same data Messenger shows).
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit
from urllib.request import Request, urlopen

LINK = re.compile(r"https?://(?:s\.)?shopee\.ph/\S+", re.I)
COUNT = re.compile(r"(\d+)\s*(?:vids?|videos?)\b(?:\s*each)?", re.I)
SLUG = re.compile(r"/([^/?#]+)-i\.(\d+)\.(\d+)")
IDS = re.compile(r"/product/(\d+)/(\d+)")
PREVIEW_AGENT = "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)"
ALLOWED = ("shopee.ph", "s.shopee.ph", "cf.shopee.ph", "down-ph.img.susercontent.com")


@dataclass
class OrderItem:
    link: str
    shop: str = ""          # tag for the sub ID, e.g. HOMENEST ("" when the list didn't say)
    videos: int = 1         # how many TikTok videos to find for this product
    name: str = ""          # filled in by fetch()
    image: str = ""
    shop_id: str = ""
    duplicate: bool = False  # the same link appeared earlier in the list


def shop_tag(header: str) -> str:
    inside = re.findall(r"\(([^)]*)\)", header)
    text = inside[-1] if inside else header
    return "".join(ch for ch in text if ch.isascii() and ch.isalnum()).upper()


def parse(text: str) -> list[OrderItem]:
    items: list[OrderItem] = []
    pending: list[OrderItem] = []   # waiting for their "N videos each" line
    shop, shop_owner, seen = "", "", set()   # shop_owner: Shopee shop ID of the header's first link
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        links = LINK.findall(line)
        if links:
            for link in links:
                link = link.rstrip(").,")
                item = OrderItem(link=link, shop=shop, duplicate=link in seen)
                match = IDS.search(link)
                if match:
                    item.shop_id = match.group(1)
                    shop_owner = shop_owner or item.shop_id
                    if shop and item.shop_id != shop_owner:
                        item.shop = ""   # another shop's product listed without its own header
                seen.add(link)
                items.append(item)
                pending.append(item)
            continue
        count = COUNT.search(line)
        if count:
            for item in pending:
                item.videos = max(1, int(count.group(1)))
            pending = []
            shop, shop_owner = "", ""
            continue
        shop, shop_owner = shop_tag(line), ""
    return items


def _get(url: str, timeout: float = 15) -> tuple[str, str]:
    """(final URL, body) — only Shopee hosts, as a link-preview bot so the page has its title."""
    if (urlsplit(url).hostname or "") not in ALLOWED:
        raise ValueError("not a Shopee link")
    request = Request(url, headers={"User-Agent": PREVIEW_AGENT, "Accept-Language": "en-PH,en"})
    with urlopen(request, timeout=timeout) as response:
        final = response.geturl()
        if (urlsplit(final).hostname or "") not in ALLOWED:
            raise ValueError("redirected away from Shopee")
        return final, response.read(600_000).decode("utf-8", "replace")


def _meta(body: str, prop: str) -> str:
    for pattern in (rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']*)',
                    rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']{prop}["\']'):
        match = re.search(pattern, body, re.I)
        if match:
            return html.unescape(match.group(1)).strip()
    return ""


def clean_title(title: str) -> str:
    title = re.sub(r"\s*\|\s*Shopee.*$", "", title, flags=re.I)
    return re.sub(r"^Buy\s+", "", title).strip()


def fetch(item: OrderItem) -> OrderItem:
    """Fill in name and picture. Leaves them empty when Shopee doesn't answer."""
    final, body = _get(item.link)
    slug = SLUG.search(unquote(final))
    ids = IDS.search(final)
    if slug:
        item.shop_id = item.shop_id or slug.group(2)
    elif ids:
        item.shop_id = item.shop_id or ids.group(1)
    item.name = clean_title(_meta(body, "og:title") or _meta(body, "twitter:title"))
    if not item.name and slug:
        item.name = slug.group(1).replace("-", " ").strip()
    item.image = _meta(body, "og:image")
    return item


def shop_name(shop_id: str) -> str:
    """Best try at the shop's username from Shopee (often refused: then "")."""
    if not shop_id.isdigit():
        return ""
    try:
        _final, body = _get(f"https://shopee.ph/api/v4/shop/get_shop_base?shopid={shop_id}", 10)
        data = json.loads(body).get("data") or {}
        return shop_tag(str(data.get("account", {}).get("username") or data.get("name") or ""))
    except Exception:
        return ""


def tiktok_search(name: str) -> str:
    return "https://www.tiktok.com/search/video?q=" + quote(" ".join(name.split()[:6]))
