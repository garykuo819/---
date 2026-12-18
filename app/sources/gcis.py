"""經濟部商工登記公示資料 – official open-data API (same data as findbiz.nat.gov.tw).

findbiz.nat.gov.tw itself is an interactive site with captcha; the GCIS open-data API is
the ministry's machine interface. Each verified record keeps the exact API URL as source
and a findbiz link for manual re-check.
"""
from __future__ import annotations

import json
from datetime import date

from ..normalize import nfkc, normalize_address
from .http import PoliteClient, SourceUnavailable

BASE = "https://data.gcis.nat.gov.tw/od/data/api"
COMPANY_API = "5F64D864-61CB-4D0D-8AD9-492047CC1EA6"      # 公司登記基本資料(應用一) by 統編
BUSINESS_API = "426D5542-5F05-43EB-83F9-F1300F14E1F1"     # 商業登記基本資料 by 統編 (President_No)
# Both IDs verified live on 2026-12-18 (see docs/SOURCE_VALIDATION.md).
FINDBIZ_URL = "https://findbiz.nat.gov.tw/fts/query/QueryBar/queryInit.do"
SOURCE_NAME = "經濟部商工登記公示資料(開放資料API)"

ACTIVE_WORDS = ("核准設立", "核准登記", "營業中")
INACTIVE_WORDS = ("解散", "撤銷", "廢止", "歇業", "停業", "破產", "撤回", "清算")


def _status_ok(desc: str) -> bool | None:
    if not desc:
        return None
    if any(w in desc for w in INACTIVE_WORDS):
        return False
    if any(w in desc for w in ACTIVE_WORDS):
        return True
    return None


def roc_to_iso(s: str) -> str:
    s = nfkc(s)
    if len(s) == 7 and s.isdigit():
        return f"{int(s[:3]) + 1911}-{s[3:5]}-{s[5:]}"
    return s


class GcisClient:
    def __init__(self, http: PoliteClient, api_key: str = ""):
        self.http = http
        self.api_key = api_key

    def _query(self, api_id: str, ubn: str) -> tuple[list[dict], str]:
        key = "President_No" if api_id == BUSINESS_API else "Business_Accounting_NO"
        params = {"$format": "json", "$filter": f"{key} eq {ubn}",
                  "$skip": "0", "$top": "50"}
        if self.api_key:
            params["apikey"] = self.api_key
        resp = self.http.get(f"{BASE}/{api_id}", params=params)
        public_url = resp.url.split("&apikey=")[0]
        if resp.status != 200:
            raise SourceUnavailable(f"GCIS HTTP {resp.status}")
        text = resp.text.strip()
        if not text:
            return [], public_url  # API returns empty body when not found
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise SourceUnavailable(f"GCIS non-JSON response: {text[:80]!r}") from e
        return (data if isinstance(data, list) else [data]), public_url

    def lookup(self, ubn: str) -> dict | None:
        """Return normalised official facts, or None when not registered as company/business."""
        rows, url = self._query(COMPANY_API, ubn)
        kind = "公司"
        if not rows:
            rows, url = self._query(BUSINESS_API, ubn)
            kind = "商業"
        if not rows:
            return None
        r = rows[0]
        name = nfkc(r.get("Company_Name") or r.get("Business_Name") or "")
        status = nfkc(r.get("Company_Status_Desc") or r.get("Business_Current_Status_Desc") or "")
        addr = normalize_address(r.get("Company_Location") or r.get("Business_Address") or "")
        owner = nfkc(r.get("Responsible_Name") or r.get("Responsible_Name_") or "")
        capital = r.get("Capital_Stock_Amount") or r.get("Business_Register_Funds")
        return {
            "kind": kind,
            "official_name": name,
            "registered_address": addr,
            "responsible_person": owner,
            "status_desc": status,
            "status_ok": _status_ok(status),
            "capital": capital,
            "setup_date": roc_to_iso(str(r.get("Company_Setup_Date") or r.get("Business_Setup_Approve_Date") or "")),
            "source_url": url,
            "findbiz_url": FINDBIZ_URL,
            "checked_date": date.today().isoformat(),
        }
