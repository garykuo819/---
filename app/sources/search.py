"""Optional website discovery through a free-tier search API. Disabled by default.

The platform does not add paid APIs. If Gary later supplies a free-quota key (e.g. Google
Programmable Search, 100 queries/day free) through environment variables, this adapter is
used only to find a company's OFFICIAL website URL; contacts are still read from that site.
"""
from __future__ import annotations

import json
from urllib.parse import urlsplit

from .http import PoliteClient, SourceUnavailable

DIRECTORY_HOSTS = {
    "findbiz.nat.gov.tw", "www.twincn.com", "twincn.com", "www.findcompany.com.tw",
    "www.104.com.tw", "www.facebook.com", "www.linkedin.com", "tw.linkedin.com",
    "www.iyp.com.tw", "www.google.com", "maps.google.com", "opengovtw.com",
    "www.cybersort.com.tw", "company.g0v.ronny.tw", "www.yellowpages.com.tw",
}


class SearchDisabled(SourceUnavailable):
    pass


class WebsiteFinder:
    def __init__(self, http: PoliteClient, provider: str, key: str = "", cx: str = ""):
        self.http, self.provider, self.key, self.cx = http, provider, key, cx
        self.queries = 0

    @property
    def enabled(self) -> bool:
        return self.provider == "google_cse" and bool(self.key and self.cx)

    def find(self, company_name: str, city: str | None = None) -> str | None:
        if not self.enabled:
            raise SearchDisabled("search provider not configured")
        q = f"{company_name} {city or ''} 官網".strip()
        resp = self.http.get("https://www.googleapis.com/customsearch/v1",
                             params={"key": self.key, "cx": self.cx, "q": q, "num": "5",
                                     "lr": "lang_zh-TW"})
        self.queries += 1
        if resp.status != 200:
            raise SourceUnavailable(f"search HTTP {resp.status}")
        items = json.loads(resp.text).get("items", [])
        short = company_name.replace("股份有限公司", "").replace("有限公司", "")[:4]
        for it in items:
            link = it.get("link", "")
            host = urlsplit(link).netloc.lower()
            if host in DIRECTORY_HOSTS or not host:
                continue
            title = it.get("title", "") + it.get("snippet", "")
            if short and short in title:
                return f"{urlsplit(link).scheme}://{host}/"
        return None
