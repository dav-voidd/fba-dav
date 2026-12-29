"""Check the Excel before it goes to the boss: every row's link, sub ID, shop and video must belong together.

Only compares what the app already knows (the videos in each Page's folder, their scanned names and shops). It never
opens the Shopee links, because every open counts as a click. ``bad`` = wrong, ``look`` = open the video and decide."""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from pathlib import Path

from . import product_book
from .sir_check import _parts, product_word, used_before
from .subid import _FILLER, _words, shop_from_subid


def _content(name: str) -> set[str]:
    return {w for w in _words(name) if len(w) > 2 and w not in _FILLER}


def _shared(name: str, title: str) -> set[str]:
    """The video's product words that are in the Shopee title ("eyeshadow" is in "eye shadow", and the other way)."""
    other, flat = _content(title), "".join(_words(title))
    return {w for w in _content(name) if w in other or (len(w) > 3 and w in flat) or any(len(o) > 3 and o in w for o in other)}


def _wrong_link(product: str, link: str, links, book: dict) -> tuple[str, str] | None:
    """(level, link that fits better) when the product doesn't fit the Shopee title of its link. Never says "bad"
    without a clearly better link in the same Excel."""
    own_title = book[link]["name"]
    own = _shared(product, own_title)
    best, better = set(), ""
    for other in links:
        b = book.get(other, {})
        if not b.get("name") or b["item"] == book[link]["item"]:
            continue
        x, y = _content(b["name"]), _content(own_title)
        if x and y and len(x & y) / len(x | y) >= 0.5:      # the same kind of product from another shop
            continue
        hit = _shared(product, b["name"])
        if len(hit) > len(best):
            best, better = hit, other
    if not own:
        return ("bad", better) if len(best) > 1 else ("look", "")
    if own < best and len(best) - len(own) >= 2:            # only brand words fit its own link, the rest fits another
        return "bad", better
    return None


def _plain(shop: str) -> str:
    return "".join(ch for ch in (shop or "") if ch.isalnum()).upper()


def _fingerprint(path: str) -> str:
    h = hashlib.md5()
    try:
        with open(path, "rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def _same_files(videos: list[dict]) -> list[list[dict]]:
    """Videos that are the exact same file. Only files of the same size are read."""
    sizes = defaultdict(list)
    for v in videos:
        try:
            sizes[Path(v["path"]).stat().st_size].append(v)
        except OSError:
            pass
    out = []
    for group in sizes.values():
        if len(group) < 2:
            continue
        prints = defaultdict(list)
        for v in group:
            prints[_fingerprint(v["path"])].append(v)
        out += [g for k, g in prints.items() if k and len(g) > 1]
    return out


def _odd_ones(rows: list[dict]) -> list[dict]:
    """Rows of one link whose product has no word in common with any other row of that link."""
    known = [r for r in rows if r["words"]]
    if len(known) < 2:
        return []
    return [r for r in known if not any(r["words"] & o["words"] for o in known if o is not r)]


def check(pairs: list[tuple[str, str]], videos: dict[str, list[dict]], pages: list[dict]) -> dict:
    """``pairs`` = (link, sub ID) per row. ``videos`` = {Page code: [{path, sub_id, name, shop}]}, in folder order."""
    rows = []
    book = product_book.info(link for link, _sub in pairs)      # what is known about the Shopee product of each link
    verdicts, folders = product_book.verdicts(), product_book.folders()
    by_sub = {v["sub_id"]: v for vs in videos.values() for v in vs if v["sub_id"]}
    for n, (link, sub) in enumerate(pairs, 1):
        v = by_sub.get(sub)
        rows.append({"n": n, "link": link, "sub_id": sub, "shop": shop_from_subid(sub), "code": _parts(sub)[1],
                     "product": v["name"] if v else "", "title": book.get(link, {}).get("name", ""), "real": bool(book.get(link, {}).get("real")),
                     "shopee_shop": book.get(link, {}).get("shop_name", ""), "key": book.get(link, {}).get("item", ""), "fix_shop": False,
                     "match": "", "saw": "", "fix": None, "path": v["path"] if v else "",
                     "file": Path(v["path"]).name if v else "", "level": "", "notes": [],
                     "words": _content(v["name"]) if v else set()})
    general: list[dict] = []

    def note(row: dict, level: str, text: str) -> None:
        row["notes"].append(text)
        if row["level"] != "bad":
            row["level"] = level

    repeated = {s: c for s, c in Counter(r["sub_id"] for r in rows if r["sub_id"]).items() if c > 1}
    used = set(used_before([r["sub_id"] for r in rows if r["sub_id"]], pages))
    has_shops = any(r["shop"] for r in rows)
    for r in rows:
        if not r["link"]:
            note(r, "bad", "No link.")
        elif not r["link"].lower().startswith(("http://", "https://")):
            note(r, "bad", "This isn't a link.")
        if not r["sub_id"]:
            note(r, "bad", "No sub ID.")
            continue
        if not r["code"]:
            note(r, "bad", "The sub ID is written wrong.")
            continue
        if r["sub_id"] in repeated:
            note(r, "bad", "Same sub ID on rows " + ", ".join(str(o["n"]) for o in rows if o["sub_id"] == r["sub_id"]) + ".")
        if r["sub_id"] in used:
            note(r, "bad", "This sub ID was already used on a post.")
        if r["code"] not in videos:
            note(r, "bad", f"No Page has the code {r['code']}.")
        elif videos[r["code"]] and not r["path"]:
            bare = r["sub_id"][:-len(r["shop"])] if r["shop"] else r["sub_id"]
            near = next((v for v in videos[r["code"]] if v["sub_id"] and v["sub_id"][:len(v["sub_id"]) - len(v["shop"])] == bare), None)
            if near:
                r.update(path=near["path"], file=Path(near["path"]).name, product=near["name"], words=_content(near["name"]))
                note(r, "bad", f"Shop doesn't match its video. The video has {near['shop'] or 'no shop'}, "
                               f"the sub ID has {r['shop'] or 'no shop'}.")
            else:
                note(r, "bad", f"No video in the {r['code']} folder has this sub ID.")
        elif has_shops and not r["shop"]:
            note(r, "look", "No shop name, but other rows have one.")

    # Pages whose videos aren't there (already posted and moved): said once, not on every row
    for code, vs in videos.items():
        mine = [r for r in rows if r["code"] == code]
        if mine and not vs:
            general.append({"level": "look", "text": f"{code}: its folder has no videos, so {len(mine)} rows couldn't be matched to a video."})
        if mine and vs:
            inside = {r["path"] for r in mine if r["path"]}
            missing = [v for v in vs if v["path"] not in inside]
            if len(missing) > 4:
                names = ", ".join(Path(v["path"]).name for v in missing[:3])
                general.append({"level": "bad", "text": f"{code}: {len(missing)} videos aren't in the Excel ({names} and {len(missing) - 3} more)."})
            for v in missing:
                if len(missing) <= 4:
                    general.append({"level": "bad", "text": f"{code}: video {Path(v['path']).name} isn't in the Excel"
                                    + (f" ({v['sub_id']})." if v["sub_id"] else ". It has no sub ID yet, scan it first.")})
    days = Counter(_parts(r["sub_id"])[0] for r in rows if r["code"])
    if len(days) > 1:
        usual = days.most_common(1)[0][0]
        for r in rows:
            if r["code"] and _parts(r["sub_id"])[0] != usual:
                note(r, "look", f"Dated {_parts(r['sub_id'])[0]}, but most rows are {usual}.")

    links = defaultdict(list)
    for r in rows:
        if r["link"]:
            links[r["link"]].append(r)
    of_product = defaultdict(Counter)            # product word -> how many rows use each link
    for r in rows:
        if r["link"] and product_word(r["sub_id"]):
            of_product[(r["code"], product_word(r["sub_id"]))][r["link"]] += 1
    for link, group in links.items():
        shops = Counter(r["shop"] for r in group if r["shop"])
        if len(shops) > 1:
            usual, count = shops.most_common(1)[0]
            tie = list(shops.values()).count(count) > 1
            for r in group:
                if r["shop"] and (tie or r["shop"] != usual):
                    note(r, "bad", "One link, two shops: " + " and ".join(shops) + ".")
        title = book.get(link, {}).get("name", "")
        if title:                                # the link's own product name is known: compare with that instead
            odd = []
            for r in group:
                seen = verdicts.get(f"{product_book.video_key(r['path'])}@{r['key']}", {}) if r["path"] and r["real"] else {}
                r["match"], r["saw"] = seen.get("match", ""), seen.get("saw", "")
                if r["match"] == "yes":          # Gemini compared the video with Shopee's own photo
                    continue
                if r["match"] in ("no", "unsure"):
                    same_words = bool(r["product"] and _shared(r["product"], title))
                    wrong = _wrong_link(r["product"], link, links, book) if r["product"] else None
                    better = f" It fits {wrong[1]} better." if wrong and wrong[1] else ""
                    r["fix"] = wrong[1] if wrong and wrong[1] else None
                    if r["match"] == "no":
                        note(r, "look" if same_words and not better else "bad",
                             f"Wrong product? The link is \u201c{title}\u201d, but the video shows \u201c{r['saw'] or r['product']}\u201d.{better}")
                    else:
                        note(r, "look", f"Gemini isn't sure this video is \u201c{title}\u201d. Look at the pictures.{better}")
                    odd.append(r)
                    continue
                wrong = _wrong_link(r["product"], link, links, book) if r["product"] else None
                if not wrong:
                    continue
                level, better = wrong
                r["fix"] = better or None
                note(r, level, f"This video is \u201c{r['product']}\u201d, but its link is \u201c{title}\u201d."
                     + (f" It fits {better} better." if better else ""))
                odd.append(r)
        else:
            odd = _odd_ones(group)
        clash = book.get(link, {}).get("clash")
        if clash:
            for r in group:
                note(r, "bad", "Shopee gave this same short link for two different products. Shorten it again.")
        for r in odd if not title else []:
            others = [o for o in group if o is not r]
            text = f"This video is \u201c{r['product']}\u201d, but its link is also on \u201c{others[0]['product'] or others[0]['sub_id']}\u201d."
            uses = of_product[(r["code"], product_word(r["sub_id"]))]
            best = next((l for l, c in uses.most_common() if l != link and c > uses[link]), "")
            if best:
                text += f" The other {product_word(r['sub_id'])} rows use {best}"
                r["fix"] = best
            note(r, "bad" if best else "look", text)
        if len(group) == 1 and group[0] not in odd:  # one video of a product with a link of its own
            r = group[0]
            best, count = (of_product[(r["code"], product_word(r["sub_id"]))].most_common(1) or [("", 0)])[0]
            if count >= 3 and best != link:
                note(r, "look", f"The other {count} {product_word(r['sub_id'])} rows use a different link: {best}")

    # shop numbers: the same shop can't have two names in the Excel
    names_of, numbers_of = defaultdict(set), defaultdict(set)
    for r in rows:
        number = book.get(r["link"], {}).get("shop")
        if number and r["shop"]:
            names_of[number].add(r["shop"])
            numbers_of[r["shop"]].add(number)
    for r in rows:
        number = book.get(r["link"], {}).get("shop")
        if number and r["shop"] and len(names_of[number]) > 1:
            note(r, "bad", "These links are from one Shopee shop, but the sub IDs say " + " and ".join(sorted(names_of[number])) + ".")
        elif number and r["shop"] and len(numbers_of[r["shop"]]) > 1:
            usual, count = Counter(book[o["link"]]["shop"] for o in rows if o["shop"] == r["shop"]
                                   and book.get(o["link"], {}).get("shop")).most_common(1)[0]
            if number != usual or count * 2 <= sum(o["shop"] == r["shop"] and o["link"] in book for o in rows):
                note(r, "look", f"{r['shop']} rows here have links from {len(numbers_of[r['shop']])} different Shopee shops.")

    # the real shop name from Shopee's page against the shop name in the sub ID
    tags = {_plain(r["shop"]) for r in rows if r["shop"]}
    for r in rows:
        real = _plain(r["shopee_shop"])
        if not real or not r["shop"]:
            continue
        mine = _plain(r["shop"])
        r["shop_ok"] = mine == real or min(len(mine), len(real)) >= 5 and (mine in real or real in mine) \
            or r["shop"] in book[r["link"]]["tags"]
        if not r["shop_ok"]:
            r["fix_shop"] = True
            note(r, "bad" if real in tags else "look", f"Shopee says the shop is \u201c{r['shopee_shop']}\u201d, but the sub ID says {r['shop']}.")

    # one Drive folder is usually one product: a single video that looks like nothing else in it
    together = defaultdict(list)
    for r in rows:
        f = folders.get(product_book.video_key(r["path"])) if r["path"] else None
        if f:
            together[(f["id"], r["code"])].append(r)
    for (_id, _code), group in together.items():
        odd = _odd_ones(group)
        if len(odd) == 1 and len(group) > 2 and odd[0]["match"] != "yes":
            rest = [r for r in group if r is not odd[0]]
            note(odd[0], "look", f"Different from the other {len(rest)} videos in its Drive folder (\u201c{rest[0]['product']}\u201d). Sir may have put it in the wrong folder.")

    row_of = {r["path"]: r for r in rows if r["path"]}
    for group in _same_files([v for vs in videos.values() for v in vs if v["path"] in row_of]):
        same = [row_of[v["path"]] for v in group]
        for r in same:
            note(r, "look", "Exact same video as row " + ", ".join(str(o["n"]) for o in same if o is not r) + ".")

    # what the Fix button would change: the link, and the shop that goes with that link
    taken = {r["sub_id"] for r in rows}
    for r in rows:
        if not r["fix"]:
            continue
        shops = {o["shop"] for o in rows if o["link"] == r["fix"] and o["shop"]}
        shop = next(iter(shops)) if len(shops) == 1 else r["shop"]
        sub = r["sub_id"][:-len(r["shop"])] + shop if r["shop"] else r["sub_id"]
        if sub != r["sub_id"] and sub in taken:
            r["fix"] = None                      # that sub ID is already on another row
            continue
        r["fix"] = {"link": r["fix"], "sub_id": sub, "shop": shop if r["shop"] else ""}
    for r in rows:
        del r["words"]
        r["sure"] = not r["level"] and r["match"] == "yes" and bool(r.pop("shop_ok", False) or not has_shops)
    bad = sum(r["level"] == "bad" for r in rows) + sum(g["level"] == "bad" for g in general)
    look = sum(r["level"] == "look" for r in rows) + sum(g["level"] == "look" for g in general)
    return {"rows": rows, "general": general, "bad": bad, "look": look, "links": len(links), "known": sum(l in book for l in links), "real": sum(bool(book.get(l, {}).get("real")) for l in links),
            "sure": sum(r["sure"] for r in rows), "compared": sum(bool(r["match"]) for r in rows),
            "named": sum(bool(book.get(l, {}).get("name")) for l in links),
            "matched": sum(bool(r["path"]) for r in rows),
            "pages": dict(Counter(r["code"] or "?" for r in rows))}


def summary(result: dict, limit: int = 8) -> list[str]:
    """Short lines for the question asked before saving."""
    out = [g["text"] for g in result["general"]] + \
          [f"Row {r['n']} ({r['sub_id'] or 'no sub ID'}): {' '.join(r['notes'])}" for r in result["rows"] if r["notes"]]
    return out[:limit] + ([f"and {len(out) - limit} more. Press Check to see them all."] if len(out) > limit else [])
