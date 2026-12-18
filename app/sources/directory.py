"""Public directory imports (產業公會、展覽名錄、政府公開名錄) with mandatory source URL.

Accepts CSV/XLSX with header aliases. A row without a source URL is rejected so every
contact remains traceable.
"""
from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

from .. import db
from ..normalize import nfkc, normalize_address, normalize_email, normalize_phone, normalize_ubn

ALIASES = {
    "ubn": ["統一編號", "統編", "ubn"],
    "name": ["公司名稱", "廠商名稱", "營業人名稱", "名稱", "name"],
    "phone": ["電話", "聯絡電話", "phone", "tel"],
    "email": ["email", "e-mail", "電子郵件", "電子信箱", "信箱"],
    "website": ["網址", "官網", "網站", "website", "url"],
    "address": ["地址", "公司地址", "營業地址", "address"],
    "source_url": ["來源網址", "來源", "source_url", "source"],
    "checked_date": ["查核日期", "checked_date"],
}


def _read_rows(path: Path) -> list[list[str]]:
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        ws = load_workbook(path, read_only=True, data_only=True).active
        return [["" if c is None else str(c) for c in row] for row in ws.iter_rows(values_only=True)]
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        return list(csv.reader(f))


def import_directory(path: Path, source_name: str, default_source_url: str = "") -> dict:
    rows = _read_rows(Path(path))
    if not rows:
        return {"imported": 0, "rejected": 0}
    header = [nfkc(h).lower() for h in rows[0]]
    ix = {}
    for k, al in ALIASES.items():
        ix[k] = next((header.index(a.lower()) for a in al if a.lower() in header), None)
    good, rejected = [], 0
    for r in rows[1:]:
        def g(k):
            i = ix[k]
            return nfkc(r[i]) if i is not None and i < len(r) else ""
        src = g("source_url") or default_source_url
        name = g("name")
        ubn = normalize_ubn(g("ubn")) if g("ubn") else None
        if not src.startswith("http") or not (ubn or name):
            rejected += 1
            continue
        good.append((ubn, name, normalize_phone(g("phone")), normalize_email(g("email")),
                     g("website") or None, normalize_address(g("address")) or None,
                     source_name, src, g("checked_date") or date.today().isoformat()))
    with db.tx() as c:
        c.executemany("INSERT INTO directory_contacts(ubn,name,phone,email,website,address,"
                      "source_name,source_url,checked_date) VALUES(?,?,?,?,?,?,?,?,?)", good)
    return {"imported": len(good), "rejected": rejected}


def contacts_for(ubn: str, official_name: str) -> list[dict]:
    rows = db.connect().execute(
        "SELECT * FROM directory_contacts WHERE ubn=? OR (ubn IS NULL AND name=?)",
        (ubn, official_name)).fetchall()
    return [dict(r) for r in rows]
