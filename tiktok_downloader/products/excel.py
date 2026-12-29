"""Build the affiliate sheet in the exact layout of NOV11IC.xlsx, with no extra packages.

Row 1: Original Link * | Sub_id1 .. Sub_id5   (Arial 10)
Row 3, 6, 9, ...: clickable link (Arial 11) | sub ID (Arial 10), two empty rows between entries.

An .xlsx file is a zip of a few XML files, so we write them directly (works in the .exe too).
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

HEADERS = ["Original Link *", "Sub_id1", "Sub_id2", "Sub_id3", "Sub_id4", "Sub_id5"]
WIDTHS = {"A": 35.73, "B": 41.64, "C": 20.14}
FIRST_ROW, STEP = 3, 3   # data starts on row 3, then every 3rd row (2 blank rows between)

# style ids in styles.xml: 0 = Arial 10, 1 = Arial 11, 2 = Arial 11 blue underlined (link)
SMALL, LARGE, LINK = 0, 1, 2


_INVISIBLE = dict.fromkeys(map(ord, "\ufeff\u200b\u200c\u200d\u2060\u00ad"), None)


_SHOPEE = re.compile(r"^(?:http://)?(?=(?:[\w-]+\.)*shopee\.ph/)", re.IGNORECASE)


def tidy(text: str) -> str:
    """Trim, and drop invisible characters that copy-paste leaves behind (they break the IC/DT code).
    Shopee links always start with https:// (http:// or a link with nothing in front is fixed)."""
    return _SHOPEE.sub("https://", (text or "").translate(_INVISIBLE).strip(), count=1)


def lines(text: str) -> list[str]:
    """Non-empty lines, trimmed, in order."""
    return [tidy(line) for line in (text or "").splitlines() if tidy(line)]


def safe_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*]+', "", (name or "").strip()) or "subids"
    return name if name.lower().endswith(".xlsx") else name + ".xlsx"


def _clean(text: str) -> str:
    """Drop characters XML can't hold (stray control characters from copy-paste)."""
    return "".join(ch for ch in text if ch in "\t\n\r" or ord(ch) >= 32)


def _cell(ref: str, text: str, style: int) -> str:
    value = escape(_clean(text))
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{value}</t></is></c>'


def _col(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


def build(links: list[str], sub_ids: list[str], path: Path) -> int:
    """Write the sheet; returns how many rows were written (the longer list wins)."""
    count = max(len(links), len(sub_ids))
    table = [[links[i] if i < len(links) else "", sub_ids[i] if i < len(sub_ids) else ""] for i in range(count)]
    build_table(HEADERS, table, path)
    return count


def build_table(header: list[str], table: list[list[str]], path: Path) -> int:
    """Same layout with any columns: header on row 1, entries on rows 3, 6, 9… Links stay clickable."""
    rows = ['<row r="1">' + "".join(_cell(f"{_col(i)}1", h, SMALL) for i, h in enumerate(header) if h)
            + "</row>"]
    hyperlinks, relations = [], []
    for i, values in enumerate(table):
        r = FIRST_ROW + i * STEP
        cells = []
        for c, text in enumerate(values):
            if not text:
                continue
            ref = f"{_col(c)}{r}"
            is_url = text.lower().startswith(("http://", "https://"))
            cells.append(_cell(ref, text, LINK if is_url else (LARGE if c == 0 else SMALL)))
            if is_url:
                rid = f"rId{len(relations) + 1}"
                hyperlinks.append(f'<hyperlink ref="{ref}" r:id="{rid}"/>')
                target = escape(_clean(text), {'"': "&quot;"})
                relations.append(f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/'
                                 f'2006/relationships/hyperlink" Target="{target}" TargetMode="External"/>')
        rows.append(f'<row r="{r}">' + "".join(cells) + "</row>")
    count = len(table)

    cols = "".join(f'<col min="{ord(c) - 64}" max="{ord(c) - 64}" width="{w}" customWidth="1"/>'
                   for c, w in WIDTHS.items())
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheetFormatPr defaultRowHeight="15.75"/>'
        f"<cols>{cols}</cols><sheetData>{''.join(rows)}</sheetData>"
        + (f"<hyperlinks>{''.join(hyperlinks)}</hyperlinks>" if hyperlinks else "")
        + "</worksheet>"
    )
    files = {
        "[Content_Types].xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            "</Types>",
        "_rels/.rels":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        "xl/workbook.xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            "</Relationships>",
        "xl/styles.xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="3">'
            '<font><sz val="10"/><name val="Arial"/></font>'
            '<font><sz val="11"/><name val="Arial"/></font>'
            '<font><u/><sz val="11"/><color rgb="FF0563C1"/><name val="Arial"/></font>'
            "</fonts>"
            '<fills count="2"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="3">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
            '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
            "</cellXfs>"
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            "</styleSheet>",
        "xl/worksheets/sheet1.xml": sheet,
    }
    if relations:
        files["xl/worksheets/_rels/sheet1.xml.rels"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(relations) + "</Relationships>")

    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    temp.replace(path)
    return count


# ------------------------------------------------------------------ reading

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def has_converted_links(path: Path) -> bool:
    """True only for the boss's converted file (it has a "Convert Link" column with s.shopee.ph links)."""
    cells = _cells(path)
    for number in sorted(cells)[:5]:
        for col, text in cells[number].items():
            if text.strip().lower() == "convert link":
                return any(row.get(col, "").lower().startswith("http") for n, row in cells.items() if n > number)
    return False


def read_rows(path: Path) -> list[tuple[str, str]]:
    """(link, sub ID) pairs from a sheet in this layout: column A links, column B sub IDs.

    Works for files made here and for Excel/Google Sheets files (shared strings)."""
    import xml.etree.ElementTree as ET

    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.iter(f"{_NS}t")) for si in root.iter(f"{_NS}si")]
        sheet = "xl/worksheets/sheet1.xml" if "xl/worksheets/sheet1.xml" in names else \
            sorted(n for n in names if n.startswith("xl/worksheets/sheet"))[0]
        root = ET.fromstring(archive.read(sheet))

    rows: dict[int, dict[str, str]] = {}
    for cell in root.iter(f"{_NS}c"):
        ref = cell.get("r", "")
        match = re.match(r"([A-Z]+)(\d+)", ref)
        if not match:
            continue
        kind, value = cell.get("t"), ""
        if kind == "s":
            v = cell.find(f"{_NS}v")
            value = shared[int(v.text)] if v is not None and v.text and v.text.isdigit() else ""
        elif kind == "inlineStr":
            value = "".join(t.text or "" for t in cell.iter(f"{_NS}t"))
        else:
            v = cell.find(f"{_NS}v")
            value = v.text if v is not None and v.text else ""
        rows.setdefault(int(match.group(2)), {})[match.group(1)] = tidy(value)

    # Boss's converted file has a header row with "Convert Link": use only those links.
    link_col, sub_col = "A", "B"
    for number in sorted(rows)[:5]:
        for col, text in rows[number].items():
            if text.strip().lower() == "convert link":
                link_col = col

    pairs = []
    for number in sorted(rows):
        original = rows[number].get("A", "")
        if not original.lower().startswith(("http://", "https://")):
            continue   # header, title or blank spacer row
        link = rows[number].get(link_col, "")
        pairs.append((link if link.lower().startswith(("http://", "https://")) else "",
                      rows[number].get(sub_col, "")))
    return pairs


# ------------------------------------------------------------- fuse / split

CODE = re.compile(r"^[A-Za-z]{3}\d{1,2}([A-Z]+)(?=[a-z0-9])")


def code_of(sub_id: str) -> str:
    """NOV27ICmosquitoincense1SORASHOP -> "IC" ("" when it isn't a sub ID)."""
    match = CODE.match(tidy(sub_id))
    return match.group(1) if match else ""


def _cells(path: Path) -> dict[int, dict[int, str]]:
    """Every non-empty cell: {row: {column index: text}}."""
    import xml.etree.ElementTree as ET

    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.iter(f"{_NS}t")) for si in root.iter(f"{_NS}si")]
        sheet = "xl/worksheets/sheet1.xml" if "xl/worksheets/sheet1.xml" in names else \
            sorted(n for n in names if n.startswith("xl/worksheets/sheet"))[0]
        root = ET.fromstring(archive.read(sheet))
    out: dict[int, dict[int, str]] = {}
    for cell in root.iter(f"{_NS}c"):
        match = re.match(r"([A-Z]+)(\d+)", cell.get("r", ""))
        if not match:
            continue
        kind = cell.get("t")
        if kind == "s":
            v = cell.find(f"{_NS}v")
            value = shared[int(v.text)] if v is not None and v.text and v.text.isdigit() else ""
        elif kind == "inlineStr":
            value = "".join(t.text or "" for t in cell.iter(f"{_NS}t"))
        else:
            v = cell.find(f"{_NS}v")
            value = v.text if v is not None and v.text else ""
        value = tidy(value)
        if value:
            col = 0
            for ch in match.group(1):
                col = col * 26 + ord(ch) - 64
            out.setdefault(int(match.group(2)), {})[col - 1] = value
    return out


def read_table(path: Path) -> tuple[list[str], list[list[str]]]:
    """(header, entries) of a sheet in this layout, all columns kept (the boss's Convert Link too)."""
    cells = _cells(path)
    if not cells:
        return [], []
    numbers = sorted(cells)
    width = max(max(row) for row in cells.values()) + 1
    first = numbers[0]
    header_is_title = not any(v.lower().startswith(("http://", "https://")) or code_of(v)
                              for v in cells[first].values())
    header = [cells[first].get(c, "") for c in range(width)] if header_is_title else []
    entries = [[cells[n].get(c, "") for c in range(width)] for n in numbers[1 if header_is_title else 0:]]
    return header, entries


def _codes(entries: list[list[str]]) -> list[str]:
    return [next((code_of(v) for v in row if code_of(v)), "") for row in entries]


def _date(entries: list[list[str]]) -> str:
    for row in entries:
        for value in row:
            if code_of(value):
                return re.match(r"[A-Za-z]{3}\d{1,2}", value).group().upper()
    return ""


def fuse(paths: list[Path], out_folder: Path) -> tuple[Path, int]:
    """Put several sheets (IC, DT…) into one, in the order given. Returns (file, entries)."""
    header, entries = [], []
    for path in paths:
        h, e = read_table(path)
        if len(h) > len(header):
            header = h
        entries += e
    if not entries:
        raise ValueError("Those files have no rows.")
    width = max(len(header), max(len(r) for r in entries))
    header = header + [""] * (width - len(header))
    entries = [row + [""] * (width - len(row)) for row in entries]
    codes = list(dict.fromkeys(c for c in _codes(entries) if c))
    name = safe_filename(_date(entries) + "+".join(codes or ["fused"]))
    out = out_folder / name
    build_table(header or HEADERS, entries, out)
    return out, len(entries)


def split(path: Path, out_folder: Path) -> dict[str, tuple[Path, int]]:
    """One file per code (IC, DT…) from a fused/converted sheet. Returns {code: (file, entries)}."""
    header, entries = read_table(path)
    groups: dict[str, list[list[str]]] = {}
    for code, row in zip(_codes(entries), entries):
        groups.setdefault(code or "OTHER", []).append(row)
    if not groups:
        raise ValueError("No rows with sub IDs in that file.")
    converted = any(h.strip().lower() == "convert link" for h in header)
    date = _date(entries)
    result = {}
    for code, rows in groups.items():
        out = out_folder / safe_filename(f"{date}{code}" + ("_converted" if converted else "_split"))
        build_table(header or HEADERS, rows, out)
        result[code] = (out, len(rows))
    return result
