"""財政部「全國營業(稅籍)登記資料集」(BGMOPEN1) – free open data, candidate discovery.

Only operating (營業中) businesses are published in this dataset. It has 統編, 名稱,
營業地址, 資本額, 設立日期, 組織別, 行業代號/名稱 – but NO phone or email.
"""
from __future__ import annotations

import csv
import io
import zipfile
from datetime import date
from pathlib import Path

from .. import db
from ..normalize import city_of, nfkc, normalize_address, normalize_ubn

DATASET_URL = "https://eip.fia.gov.tw/data/BGMOPEN1.zip"
SOURCE_NAME = "財政部全國營業(稅籍)登記資料集"

# Column aliases (the publisher has renamed columns over the years).
ALIASES = {
    "ubn": ["統一編號"],
    "name": ["營業人名稱"],
    "address": ["營業地址"],
    "capital": ["資本額"],
    "setup": ["設立日期"],
    "org": ["組織別名稱", "組織別"],
}


def _find_header(rows) -> tuple[list[str], int]:
    for i, row in enumerate(rows):
        cells = [nfkc(c) for c in row]
        if "統一編號" in cells and "營業人名稱" in cells:
            return cells, i
        if i > 10:
            break
    raise ValueError("BGMOPEN1 header not found")


def _col(header: list[str], key: str) -> int | None:
    for alias in ALIASES[key]:
        if alias in header:
            return header.index(alias)
    return None


def iter_records(text_stream):
    reader = csv.reader(text_stream)
    buffered = []
    for row in reader:
        buffered.append(row)
        if len(buffered) > 12 or any("營業人名稱" in c for c in row):
            break
    header, idx = _find_header(buffered)
    rest = buffered[idx + 1:]
    cols = {k: _col(header, k) for k in ALIASES}
    ind_cols = [(i, h) for i, h in enumerate(header) if h.startswith("行業代號")]
    name_cols = [i for i, h in enumerate(header) if h.startswith("名稱")]

    def convert(row):
        def g(k):
            i = cols.get(k)
            return nfkc(row[i]) if i is not None and i < len(row) else ""
        ubn = normalize_ubn(g("ubn"))
        if not ubn:
            return None
        codes = [nfkc(row[i]) for i, _ in ind_cols if i < len(row) and nfkc(row[i])]
        names = [nfkc(row[i]) for i in name_cols if i < len(row) and nfkc(row[i])]
        addr = normalize_address(g("address"))
        cap = g("capital").replace(",", "")
        return {
            "ubn": ubn, "name": g("name"), "address": addr, "city": city_of(addr),
            "capital": int(cap) if cap.isdigit() else None, "setup_date": g("setup"),
            "org_type": g("org"), "industry_codes": "|".join(codes),
            "industry_names": "|".join(names),
        }

    for row in rest:
        r = convert(row)
        if r:
            yield r
    for row in reader:
        r = convert(row)
        if r:
            yield r


def import_file(path: Path, snapshot: str | None = None, batch: int = 5000) -> int:
    """Import a BGMOPEN1 zip or csv into the local registry table (replaces snapshot)."""
    snapshot = snapshot or date.today().isoformat()
    path = Path(path)
    if path.suffix.lower() == ".zip":
        zf = zipfile.ZipFile(path)
        member = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        stream = io.TextIOWrapper(zf.open(member), encoding="utf-8-sig", errors="replace")
    else:
        stream = open(path, encoding="utf-8-sig", errors="replace", newline="")
    n = 0
    buf = []
    sql = ("INSERT OR REPLACE INTO registry(ubn,name,address,city,capital,setup_date,org_type,"
           "industry_codes,industry_names,snapshot) VALUES(?,?,?,?,?,?,?,?,?,?)")
    with stream:
        for r in iter_records(stream):
            buf.append((r["ubn"], r["name"], r["address"], r["city"], r["capital"],
                        r["setup_date"], r["org_type"], r["industry_codes"],
                        r["industry_names"], snapshot))
            if len(buf) >= batch:
                with db.tx() as c:
                    c.executemany(sql, buf)
                n += len(buf)
                buf.clear()
    if buf:
        with db.tx() as c:
            c.executemany(sql, buf)
        n += len(buf)
    db.kv_set("registry_snapshot", snapshot)
    db.kv_set("registry_rows", str(n))
    return n


def find_candidates(cities: list[str], industry_terms: list[str], limit: int = 5000):
    """Registry rows in the chosen cities whose industry name or company name matches.

    Ranking is done in SQL per city (companies before branches/sole traders, industry-code
    hits before name-only hits, larger capital first), then cities are interleaved
    round-robin so a multi-city search is not dominated by whichever city comes first.
    """
    if not cities or not industry_terms:
        return []
    conn = db.connect()
    match_sql = " OR ".join(["(industry_names LIKE ? OR name LIKE ?)"] * len(industry_terms))
    ind_sql = " OR ".join(["industry_names LIKE ?"] * len(industry_terms))
    likes = [x for t in industry_terms for x in (f"%{t}%", f"%{t}%")]
    ind_likes = [f"%{t}%" for t in industry_terms]
    org_rank = ("CASE WHEN org_type LIKE '%分公司%' THEN 5 WHEN org_type='股份有限公司' THEN 0 "
                "WHEN org_type='有限公司' THEN 1 WHEN org_type LIKE '%公司%' THEN 2 "
                "WHEN org_type IN ('獨資','合夥','有限合夥') THEN 3 ELSE 4 END")
    per_city = max(1, limit // len(cities))
    buckets = []
    for city in cities:
        sql = (f"SELECT * FROM registry WHERE city=? AND ({match_sql}) "
               f"ORDER BY {org_rank}, CASE WHEN ({ind_sql}) THEN 0 ELSE 1 END, "
               f"COALESCE(capital,0) DESC, ubn LIMIT ?")
        buckets.append([dict(r) for r in conn.execute(sql, [city, *likes, *ind_likes, per_city])])
    out = []
    for i in range(max((len(b) for b in buckets), default=0)):
        for b in buckets:
            if i < len(b):
                out.append(b[i])
    return out
