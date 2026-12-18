"""Integration with the existing CRM Google Sheet (建檔用).

Rules (Gary, 2026-12-18):
  1. Column A 統一編號 is the historical dedup key – only column A is ever read/stored.
  2. New companies map to A..G only.
  3. H..T (existing 建檔/開發 records) are never read into team views and never written.
  4. 郵遞區號 and source/verification data stay in this platform's own DB/Excel.
  5. No duplicate formal CRM is created.
  6. Read-only first.  7. Writing needs CRM_WRITE_ENABLED=true AND an admin approval record.
  8. Team members never get CRM rows – they only see an aggregate "excluded" count.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path

from . import db
from .config import get_settings
from .normalize import nfkc, normalize_ubn

CRM_COLUMNS_A_TO_G = ["統一編號", "公司名稱", "縣市", "地址", "電話", "聯絡人", "Email"]


class CrmWriteBlocked(PermissionError):
    pass


def replace_crm_ubns(ubns: list[str], source: str) -> dict:
    """Replace the read-only mirror of column A."""
    now = datetime.now().isoformat(timespec="seconds")
    valid, invalid = set(), 0
    for u in ubns:
        n = normalize_ubn(u)
        if n:
            valid.add(n)
        elif nfkc(u) and nfkc(u) != "統一編號":
            invalid += 1
    with db.tx() as c:
        c.execute("DELETE FROM crm_ubns")
        c.executemany("INSERT INTO crm_ubns(ubn, synced_at) VALUES(?,?)", [(u, now) for u in valid])
    db.kv_set("crm_sync", json.dumps({"at": now, "source": source, "count": len(valid),
                                      "invalid": invalid}, ensure_ascii=False))
    return {"count": len(valid), "invalid": invalid, "at": now}


def import_column_a_csv(path: Path) -> dict:
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        col = [row[0] for row in csv.reader(f) if row]
    return replace_crm_ubns(col, f"csv:{Path(path).name}")


def sync_from_google(read_values=None) -> dict:
    """Read 建檔用!A:A via Google Sheets API (service account, read-only scope).

    `read_values` can be injected for tests. Requires the optional `google-auth` package
    and GOOGLE_SERVICE_ACCOUNT_FILE; the sheet must be shared (viewer) with the account.
    """
    s = get_settings()
    rng = f"{s.crm_sheet_name}!A:A"
    if read_values is None:
        from google.oauth2 import service_account  # optional dependency
        from google.auth.transport.requests import AuthorizedSession
        creds = service_account.Credentials.from_service_account_file(
            s.google_sa_file, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
        sess = AuthorizedSession(creds)

        def read_values(spreadsheet_id, a1):
            r = sess.get(f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{a1}",
                         params={"majorDimension": "COLUMNS", "valueRenderOption": "FORMATTED_VALUE"})
            r.raise_for_status()
            vals = r.json().get("values", [[]])
            return vals[0] if vals else []
    col = read_values(s.crm_spreadsheet_id, rng)
    return replace_crm_ubns(col, f"google:{s.crm_sheet_name}!A:A")


def crm_status() -> dict:
    raw = db.kv_get("crm_sync")
    st = json.loads(raw) if raw else {"at": None, "count": 0, "source": None}
    st["write_enabled"] = get_settings().crm_write_enabled
    st["write_approved"] = db.kv_get("crm_write_approval") is not None
    return st


def rows_a_to_g(records: list[dict]) -> list[list[str]]:
    """Map platform records to CRM A..G. Contact person (F) is left blank unless verified."""
    out = []
    for r in records:
        out.append([r.get("ubn") or "", r.get("name") or "", r.get("city") or "",
                    r.get("address") or "", r.get("phone") or "", r.get("contact_person") or "",
                    r.get("email") or ""])
    return out


def append_to_crm(records: list[dict], user_role: str, existing_ubns: set[str] | None = None,
                  append_values=None) -> dict:
    """Append new rows to A..G. Blocked unless explicitly enabled + approved by Gary."""
    s = get_settings()
    if not s.crm_write_enabled:
        raise CrmWriteBlocked("CRM 寫入未啟用（CRM_WRITE_ENABLED=false，需 Gary 同意）")
    if db.kv_get("crm_write_approval") is None:
        raise CrmWriteBlocked("尚無管理者核准紀錄")
    if user_role != "admin":
        raise CrmWriteBlocked("僅管理者可寫入 CRM")
    if existing_ubns is None:
        existing_ubns = {r["ubn"] for r in db.connect().execute("SELECT ubn FROM crm_ubns")}
    fresh, seen = [], set(existing_ubns)
    for r in records:
        if r.get("ubn") and r["ubn"] not in seen:
            fresh.append(r)
            seen.add(r["ubn"])
    rows = rows_a_to_g(fresh)
    if not rows:
        return {"appended": 0}
    if append_values is None:
        raise CrmWriteBlocked("未設定寫入通道")
    # A..G only; INSERT_ROWS never overwrites existing rows or H..T.
    append_values(s.crm_spreadsheet_id, f"{s.crm_sheet_name}!A:G", rows)
    db.audit(None, "crm_append", json.dumps([r[0] for r in rows]))
    return {"appended": len(rows)}
