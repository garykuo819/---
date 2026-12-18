"""Field normalisation and validation. Never invents data: invalid -> None."""
from __future__ import annotations

import re
import unicodedata

CITIES = [
    "臺北市", "新北市", "基隆市", "桃園市", "新竹市", "新竹縣", "苗栗縣", "臺中市",
    "彰化縣", "南投縣", "雲林縣", "嘉義市", "嘉義縣", "臺南市", "高雄市", "屏東縣",
    "宜蘭縣", "花蓮縣", "臺東縣", "澎湖縣", "金門縣", "連江縣",
]
assert len(CITIES) == 22

# Pre-2010 county names that still appear in registry addresses.
LEGACY_CITY = {
    "臺北縣": "新北市", "桃園縣": "桃園市", "臺中縣": "臺中市",
    "臺南縣": "臺南市", "高雄縣": "高雄市",
}


def nfkc(s: str | None) -> str:
    if s is None:
        return ""
    return unicodedata.normalize("NFKC", str(s)).strip()


def norm_tai(s: str) -> str:
    return s.replace("台", "臺")


def normalize_address(addr: str | None) -> str:
    a = norm_tai(nfkc(addr))
    a = re.sub(r"\s+", "", a)
    a = re.sub(r"(\d)[―－\-–—‐](\d)", r"\1之\2", a)   # 43―1號 -> 43之1號
    a = re.sub(r"(?<!\d)0+(\d+鄰)", r"\1", a)               # 007鄰 -> 7鄰
    for old, new in LEGACY_CITY.items():
        if a.startswith(old):
            a = new + a[len(old):]
    return a


def city_of(addr: str | None) -> str | None:
    a = normalize_address(addr)
    # strip leading postal code if any
    a = re.sub(r"^\d{3,6}", "", a)
    for c in CITIES:
        if a.startswith(c):
            return c
    # Science-park style prefixes, e.g. "新竹科學園區新竹市力行六路8號": take the
    # earliest city name within the first 12 characters.
    hits = [(a.find(c), c) for c in CITIES if 0 <= a.find(c) <= 12]
    return min(hits)[1] if hits else None


def valid_ubn(ubn: str | None) -> bool:
    """Taiwan 統一編號 checksum (MOF rule, divisor 5 since 2023, backward compatible)."""
    if ubn is None:
        return False
    s = nfkc(ubn)
    if not re.fullmatch(r"\d{8}", s):
        return False
    weights = [1, 2, 1, 2, 1, 2, 4, 1]
    total = 0
    for d, w in zip(s, weights):
        p = int(d) * w
        total += p // 10 + p % 10
    if total % 5 == 0:
        return True
    return s[6] == "7" and (total + 1) % 5 == 0


def normalize_ubn(ubn) -> str | None:
    if ubn is None:
        return None
    s = nfkc(str(ubn))
    s = re.sub(r"\.0$", "", s)  # spreadsheet float artefact
    s = re.sub(r"\D", "", s)
    if 0 < len(s) < 8:
        s = s.zfill(8)  # leading zeros lost by spreadsheets
    return s if valid_ubn(s) else None


# Internal placeholders (建檔備用值) – never accepted as customer contact data.
PLACEHOLDER_EMAILS: set[str] = set()
PLACEHOLDER_PHONES: set[str] = set()

_PHONE_RE = re.compile(r"(?:\+?886[\s\-]?|\()?0?\d{1,2}\)?[\s\-]?\d{3,4}[\s\-]?\d{3,4}")


def normalize_phone(phone: str | None) -> str | None:
    """Digits only, keep leading zero; accepts +886 form. Returns None if implausible."""
    if not phone:
        return None
    s = nfkc(phone)
    s = re.split(r"(?:#|分機|ext\.?|轉)", s, flags=re.I)[0]
    digits = re.sub(r"\D", "", s)
    if digits.startswith("886"):
        digits = "0" + digits[3:]
    if not digits.startswith("0"):
        return None
    if digits in PLACEHOLDER_PHONES:
        return None
    if digits.startswith("09"):
        return digits if len(digits) == 10 else None
    if digits.startswith("0800") or digits.startswith("0809"):
        return digits if len(digits) == 10 else None
    return digits if 9 <= len(digits) <= 10 else None


_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_EMAIL_BAD_TLD = {"png", "jpg", "jpeg", "gif", "svg", "webp", "css", "js"}
_EMAIL_BLOCK_DOMAINS = {
    "example.com", "example.org", "domain.com", "email.com", "sentry.io",
    "wixpress.com", "sentry-next.wixpress.com", "yourdomain.com",
}


def normalize_email(email: str | None) -> str | None:
    if not email:
        return None
    e = nfkc(email).strip().strip(".,;:()<>[]'\"").lower()
    e = re.sub(r"^mailto:", "", e)
    e = e.split("?")[0]
    if not re.fullmatch(r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}", e):
        return None
    domain = e.split("@", 1)[1]
    if domain.rsplit(".", 1)[-1] in _EMAIL_BAD_TLD:
        return None
    if domain in _EMAIL_BLOCK_DOMAINS or e in PLACEHOLDER_EMAILS:
        return None
    return e


def extract_emails(text: str) -> list[str]:
    out: list[str] = []
    for m in _EMAIL_RE.findall(text or ""):
        e = normalize_email(m)
        if e and e not in out:
            out.append(e)
    return out


_TEL_CONTEXT = re.compile(
    r"(?:電話|Tel|TEL|Phone|phone|聯絡電話|服務專線|客服專線|總機)\s*[:：]?\s*"
    r"((?:\+?886[\s\-]?)?\(?0?\d{1,2}\)?[\s\-]?\d{3,4}[\s\-]?\d{3,4})")


def extract_phones(text: str) -> list[str]:
    """Only phones that are explicitly labelled (avoid picking fax / random numbers)."""
    out: list[str] = []
    for m in _TEL_CONTEXT.findall(text or ""):
        p = normalize_phone(m)
        if p and p not in out and p not in PLACEHOLDER_PHONES:
            out.append(p)
    return out


def configure_placeholders(emails: list[str], phones: list[str]) -> None:
    """Internal placeholders (e.g. 建檔備用值) are rejected as customer data."""
    PLACEHOLDER_EMAILS.update(e.lower() for e in emails if e)
    PLACEHOLDER_PHONES.update(re.sub(r"\D", "", p) for p in phones if p)


def keywords(text: str) -> list[str]:
    parts = re.split(r"[\s,，、;；/|]+", nfkc(text))
    return [norm_tai(p) for p in parts if p]
