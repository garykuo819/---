"""中華郵政 3+3 郵遞區號 open data -> address to 6-digit zip (3-digit fallback flagged).

Rule file columns (header-detected): 郵遞區號/Zip, 縣市/City, 鄉鎮市區/Area, 原始路名/Road, 投遞範圍/Scope.
Scope examples: "單   1號至  29號", "雙  80號以上", "連  12號以下", "全", "   2號",
"單  51號至  89號含附號", "  7之 1號" , "1鄰全".
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

from .. import db
from ..normalize import CITIES, nfkc, normalize_address

SOURCE_NAME = "中華郵政3+3郵遞區號資料"
DATASET_PAGE = "https://data.gov.tw/dataset/5948"

HEADER_ALIASES = {
    "zip": ["郵遞區號", "Zip5", "Zip6", "zip", "3+3郵遞區號", "Zip33"],
    "city": ["縣市名稱", "縣市", "City"],
    "area": ["鄉鎮市區", "Area"],
    "road": ["原始路名", "路名", "Road"],
    "scope": ["投遞範圍", "Scope"],
}


def _idx(header, key):
    for a in HEADER_ALIASES[key]:
        if a in header:
            return header.index(a)
    return None


def import_csv(path: Path) -> int:
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        rows = list(csv.reader(f))
    hi = next(i for i, r in enumerate(rows[:5]) if any(nfkc(c) in HEADER_ALIASES["area"] for c in r))
    header = [nfkc(c) for c in rows[hi]]
    ix = {k: _idx(header, k) for k in HEADER_ALIASES}
    out = []
    for r in rows[hi + 1:]:
        try:
            z = re.sub(r"\D", "", nfkc(r[ix["zip"]]))
            city = normalize_address(nfkc(r[ix["city"]]))
            out.append((z, city, nfkc(r[ix["area"]]), normalize_address(r[ix["road"]]),
                        nfkc(r[ix["scope"]]) if ix["scope"] is not None else ""))
        except (IndexError, TypeError):
            continue
    with db.tx() as c:
        c.execute("DELETE FROM postal_rules")
        c.executemany("INSERT INTO postal_rules(zip,city,area,road,scope) VALUES(?,?,?,?,?)", out)
    db.kv_set("postal_rows", str(len(out)))
    return len(out)


ZIP3_URL = ("https://www.post.gov.tw/post/download/103.12.25-%E8%87%BA%E7%81%A3%E5%9C%B0%E5%8D%80"
            "%E9%83%B5%E9%81%9E%E5%8D%80%E8%99%9F%E5%89%8D3%E7%A2%BC%E4%B8%80%E8%A6%BD%E8%A1%A8.txt")
_SLOT_RE = re.compile(r"([\u4e00-\u9fff](?:[ \u3000]{0,2}[\u4e00-\u9fff])*)[ \u3000\t]*(\d{3})?")
NON_CITY_HEADERS = {"南海諸島", "列嶼"}  # 列嶼 is a stray label beside 釣魚臺 in the source file


def area_core(area: str) -> str:
    a = normalize_address(area)
    return a[:-1] if len(a) >= 2 and a[-1] in "區鄉鎮市" else a


def parse_zip3_text(text: str) -> list[tuple[str, str, str]]:
    """Parse the official 6-column 前3碼一覽表 (Big5 text). Returns (city, area_core|'*', zip).

    The table flows column-major (a county continues from the bottom of one column to the
    top of the next), so slots are collected per column and then read column by column.
    """
    columns: dict[int, list[tuple[str, str | None]]] = {}
    started = False
    for line in text.splitlines():
        slots = [(re.sub(r"[ \u3000]", "", m.group(1)), m.group(2)) for m in _SLOT_RE.finditer(line)]
        if not started:
            if slots and normalize_address(slots[0][0]) == "臺北市":
                started = True
            else:
                continue
        for i, slot in enumerate(slots):
            columns.setdefault(i, []).append(slot)
    out: list[tuple[str, str, str]] = []
    city: str | None = None
    for i in sorted(columns):
        for name, z in columns[i]:
            nm = normalize_address(name)
            if nm in CITIES:
                city = nm
                if z:                      # single-zip city (新竹市 300、嘉義市 600)
                    out.append((nm, "*", z))
            elif nm in NON_CITY_HEADERS:
                city = None if nm == "南海諸島" else city
            elif z and city:
                out.append((city, area_core(nm), z))
    return out


def import_zip3_text(text: str) -> int:
    rows = parse_zip3_text(text)
    with db.tx() as c:
        c.execute("DELETE FROM zip3")
        c.executemany("INSERT OR REPLACE INTO zip3(city, area_core, zip) VALUES(?,?,?)", rows)
    db.kv_set("zip3_rows", str(len(rows)))
    return len(rows)


def zip3_for(city: str, area: str | None) -> str | None:
    conn = db.connect()
    row = conn.execute("SELECT zip FROM zip3 WHERE city=? AND area_core='*'", (city,)).fetchone()
    if row:
        return row["zip"]
    if not area:
        return None
    row = conn.execute("SELECT zip FROM zip3 WHERE city=? AND area_core=?", (city, area_core(area))).fetchone()
    return row["zip"] if row else None


_NUM_RE = re.compile(r"(\d+)(?:之\s*(\d+))?\s*號")


def parse_address(addr: str) -> dict | None:
    a = normalize_address(addr)
    a = re.sub(r"^\d{3,6}", "", a)
    city = next((c for c in CITIES if a.startswith(c)), None)
    if not city:
        return None
    rest = a[len(city):]
    m = re.match(r"(.{1,4}?[區鄉鎮市])", rest)
    if not m:
        return {"city": city, "area": None, "road": None, "lane": None, "alley": None, "no": None}
    area = m.group(1)
    rest = rest[len(area):]
    rest = re.sub(r"^.{1,4}?[里村](?=.+[路街道巷段大])", "", rest)  # drop village 里/村
    rest = re.sub(r"^\d+鄰", "", rest)
    road_m = re.match(r"(.+?(?:路|街|大道|道)(?:[一二三四五六七八九十\d]+段)?)", rest)
    road = road_m.group(1) if road_m else None
    after = rest[len(road):] if road else rest
    if road is None:
        # e.g. "XX村XX123號" or lane-less village address: take text before number
        mm = re.match(r"([^\d]+?)(?=\d)", rest)
        road = mm.group(1) if mm else None
        after = rest[len(road):] if road else rest
    lane = re.search(r"(\d+)巷", after)
    alley = re.search(r"(\d+)弄", after)
    no = _NUM_RE.search(after)
    return {
        "city": city, "area": area, "road": road,
        "lane": int(lane.group(1)) if lane else None,
        "alley": int(alley.group(1)) if alley else None,
        "no": (int(no.group(1)), int(no.group(2) or 0)) if no else None,
    }


def _to_num(s: str) -> tuple[int, int]:
    m = re.match(r"(\d+)(?:之(\d+))?", s.replace(" ", ""))
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)


def scope_match(scope: str, p: dict) -> bool:
    s = nfkc(scope).replace(" ", "").replace("　", "")
    if s in ("", "全"):
        return True
    lane, no = p.get("lane"), p.get("no")
    # Lane-specific rules: "12巷全", "連12巷至20巷", "單12巷以上"
    if "巷" in s and "號" not in s:
        if lane is None:
            return False
        nums = [int(x) for x in re.findall(r"(\d+)巷", s)]
        target = lane
    else:
        if "巷" in s and lane is not None:
            lm = re.match(r"(\d+)巷", s)
            if lm and int(lm.group(1)) != lane:
                return False
            s = s[lm.end():] if lm else s
        if no is None:
            return False
        nums = None
        target = no
    parity = s[0] if s and s[0] in "單雙連" else "連"
    tval = target[0] if isinstance(target, tuple) else target
    if parity == "單" and tval % 2 == 0:
        return False
    if parity == "雙" and tval % 2 == 1:
        return False
    if nums is None:
        found = [_to_num(x) for x in re.findall(r"\d+(?:之\d+)?(?=號)", s)]
    else:
        found = [(n, 0) for n in nums]
    t = target if isinstance(target, tuple) else (target, 0)
    if "至" in s and len(found) >= 2:
        return found[0] <= t <= (found[1][0], 9999 if "含附號" in s else found[1][1])
    if "以上" in s and found:
        return t >= found[0]
    if "以下" in s and found:
        return t <= (found[0][0], 9999 if "含附號" in s else found[0][1])
    if found:
        return t == found[0] or ("附號" in s and t[0] == found[0][0])
    return s.endswith("全")


def lookup(addr: str) -> tuple[str | None, str]:
    """Return (zip, precision): precision in {'6碼','3碼','無'}."""
    p = parse_address(addr)
    if not p:
        return None, "無"
    if not p["area"]:
        z3 = zip3_for(p["city"], None)
        return (z3, "3碼") if z3 else (None, "無")
    conn = db.connect()
    rules = []
    if p["road"]:
        rules = conn.execute("SELECT zip, scope FROM postal_rules WHERE city=? AND area=? AND road=?",
                             (p["city"], p["area"], p["road"])).fetchall()
    for r in rules:
        if scope_match(r["scope"], p):
            z = r["zip"]
            return (z, "6碼") if len(z) == 6 else (z[:3], "3碼")
    row = conn.execute("SELECT zip FROM postal_rules WHERE city=? AND area=? LIMIT 1",
                       (p["city"], p["area"])).fetchone()
    if row:
        return row["zip"][:3], "3碼"
    z3 = zip3_for(p["city"], p["area"])
    return (z3, "3碼") if z3 else (None, "無")
