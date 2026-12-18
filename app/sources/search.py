"""Optional website discovery through a search API. Disabled by default.

Used only to find a company's OFFICIAL website URL; contacts are then read from that site.
Providers (status checked 2026-12-18):
  * brave      – Brave Search API. No free plan since 2026-02; every account gets US$5 of
                 monthly credit (~1,000 queries) and needs a card. To stay free the platform
                 enforces SEARCH_MONTHLY_CAP (default 900) and stops searching at the cap.
  * google_cse – Google Custom Search JSON API. Closed to new customers, shuts down
                 2027-01-01. Kept only for existing keys.
"""
from __future__ import annotations

import json
from datetime import date
from urllib.parse import urlsplit

from .. import db

from .http import PoliteClient, SourceUnavailable

DIRECTORY_HOSTS = {
    "findbiz.nat.gov.tw", "www.twincn.com", "twincn.com", "www.findcompany.com.tw",
    "www.104.com.tw", "www.facebook.com", "www.linkedin.com", "tw.linkedin.com",
    "www.iyp.com.tw", "www.google.com", "maps.google.com", "opengovtw.com",
    "www.cybersort.com.tw", "company.g0v.ronny.tw", "www.yellowpages.com.tw",
}


class SearchDisabled(SourceUnavailable):
    pass


class SearchQuotaReached(SearchDisabled):
    pass


class WebsiteFinder:
    def __init__(self, http: PoliteClient, provider: str, key: str = "", cx: str = "",
                 monthly_cap: int = 900):
        self.http, self.provider, self.key, self.cx = http, provider, key, cx
        self.monthly_cap = monthly_cap
        self.queries = 0

    @property
    def enabled(self) -> bool:
        if self.provider == "brave":
            return bool(self.key)
        if self.provider == "google_cse":
            return bool(self.key and self.cx) and date.today() < date(2027, 1, 1)
        return False

    @staticmethod
    def usage_key() -> str:
        return f"search_usage:{date.today():%Y-%m}"

    def _take_quota(self) -> None:
        """Atomically count one query; refuse once this month's cap is reached."""
        with db.tx() as c:
            row = c.execute("SELECT value FROM settings_kv WHERE key=?", (self.usage_key(),)).fetchone()
            used = int(row["value"]) if row else 0
            if used >= self.monthly_cap:
                raise SearchQuotaReached(f"本月搜尋額度已用完（{used}/{self.monthly_cap}），不再查詢以免產生費用")
            c.execute("INSERT INTO settings_kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=?",
                      (self.usage_key(), str(used + 1), str(used + 1)))

    def _results(self, q: str) -> list[tuple[str, str]]:
        if self.provider == "brave":
            resp = self.http.get("https://api.search.brave.com/res/v1/web/search",
                                 params={"q": q, "count": "5", "country": "tw", "search_lang": "zh-hant"},
                                 headers={"X-Subscription-Token": self.key, "Accept": "application/json"},
                                 use_cache=True)
            if resp.status != 200:
                raise SourceUnavailable(f"search HTTP {resp.status}")
            items = json.loads(resp.text).get("web", {}).get("results", [])
            return [(it.get("url", ""), it.get("title", "") + it.get("description", "")) for it in items]
        resp = self.http.get("https://www.googleapis.com/customsearch/v1", use_cache=False,
                             params={"key": self.key, "cx": self.cx, "q": q, "num": "5", "lr": "lang_zh-TW"})
        if resp.status != 200:
            raise SourceUnavailable(f"search HTTP {resp.status}")
        return [(it.get("link", ""), it.get("title", "") + it.get("snippet", ""))
                for it in json.loads(resp.text).get("items", [])]

    def find(self, company_name: str, city: str | None = None) -> str | None:
        if not self.enabled:
            raise SearchDisabled("search provider not configured")
        q = f"{company_name} {city or ''} 官網".strip()
        self._take_quota()
        results = self._results(q)
        self.queries += 1
        short = company_name.replace("股份有限公司", "").replace("有限公司", "")[:4]
        for link, text in results:
            parts = urlsplit(link)
            host = parts.netloc.lower()
            if not host or host in DIRECTORY_HOSTS:
                continue
            if short and short in text:
                return f"{parts.scheme}://{host}/"
        return None
