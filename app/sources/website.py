"""Official-website contact extraction (homepage + contact/about pages, robots.txt honoured).

Only data literally published on the company's own pages is returned, with the page URL.
"""
from __future__ import annotations

import re
from html import unescape
from urllib.parse import urljoin, urlsplit

from ..normalize import extract_emails, extract_phones
from .http import PoliteClient, SourceUnavailable

CONTACT_HINTS = ("contact", "聯絡", "联系", "about", "關於", "公司簡介", "company", "info")
MAX_PAGES = 4

_A_RE = re.compile(r"<a\s[^>]*href\s*=\s*[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.I | re.S)
_CF_EMAIL_RE = re.compile(r'data-cfemail="([0-9a-fA-F]+)"')


def html_to_text(html: str) -> str:
    html = _SCRIPT_RE.sub(" ", html)
    return unescape(_TAG_RE.sub(" ", html))


def decode_cfemail(hexstr: str) -> str:
    key = int(hexstr[:2], 16)
    return "".join(chr(int(hexstr[i:i + 2], 16) ^ key) for i in range(2, len(hexstr), 2))


def _registrable(host: str) -> str:
    host = host.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    parts = host.split(".")
    if len(parts) >= 3 and parts[-1] == "tw" and parts[-2] in {"com", "org", "net", "gov", "edu", "idv"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def page_contacts(html: str) -> tuple[list[str], list[str]]:
    emails = extract_emails(" ".join(re.findall(r"mailto:([^\"'?\s>]+)", html, re.I)))
    for hx in _CF_EMAIL_RE.findall(html):
        try:
            emails += [e for e in extract_emails(decode_cfemail(hx)) if e not in emails]
        except ValueError:
            pass
    text = html_to_text(html)
    emails += [e for e in extract_emails(text) if e not in emails]
    tel_links = re.findall(r"href=[\"']tel:([^\"']+)", html, re.I)
    phones = extract_phones(text + " " + " ".join("電話:" + t for t in tel_links))
    return emails, phones


def rank_emails(emails: list[str], site_host: str) -> list[str]:
    """Same-domain first; role mailboxes useful for B2B (sales/service/info) before HR."""
    dom = _registrable(site_host)
    pref = ("purchase", "admin", "service", "sales", "info", "contact", "office", "cs")

    def key(e):
        local, d = e.split("@", 1)
        same = 0 if _registrable(d) == dom else 1
        role = next((i for i, p in enumerate(pref) if local.startswith(p)), len(pref))
        hr = 1 if local.startswith(("hr", "job", "recruit", "career", "ir")) else 0
        return (same, hr, role, e)

    return sorted(set(emails), key=key)


def fetch_contacts(http: PoliteClient, url: str) -> dict:
    """Returns {'emails': [(email, page_url)], 'phones': [(phone, page_url)], 'pages': [...]}."""
    if not url.startswith("http"):
        url = "http://" + url
    pages_done: list[str] = []
    emails: list[tuple[str, str]] = []
    phones: list[tuple[str, str]] = []
    queue = [url]
    host = urlsplit(url).netloc
    while queue and len(pages_done) < MAX_PAGES:
        u = queue.pop(0)
        if u in pages_done:
            continue
        try:
            resp = http.get(u, check_robots=True)
        except SourceUnavailable:
            pages_done.append(u)
            continue
        pages_done.append(u)
        if resp.status >= 400:
            continue
        html = resp.text
        es, ps = page_contacts(html)
        emails += [(e, resp.url) for e in es if e not in {x for x, _ in emails}]
        phones += [(p, resp.url) for p in ps if p not in {x for x, _ in phones}]
        if u == url:
            for href, label in _A_RE.findall(html):
                lab = html_to_text(label).lower()
                h = href.lower()
                if any(k in h or k in lab for k in CONTACT_HINTS):
                    full = urljoin(resp.url, href)
                    if _registrable(urlsplit(full).netloc) == _registrable(host) and full not in queue:
                        queue.append(full)
    ranked = rank_emails([e for e, _ in emails], host)
    src = dict(emails)
    return {"emails": [(e, src[e]) for e in ranked], "phones": phones, "pages": pages_done}
