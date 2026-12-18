"""Polite shared HTTP client: per-host rate limit, cache, robots.txt, retries."""
from __future__ import annotations

import threading
import time
import urllib.robotparser
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .. import db


class SourceUnavailable(Exception):
    """Source blocked, down, or refused. Callers must report it, never fake data."""


@dataclass
class Response:
    url: str
    status: int
    text: str
    from_cache: bool = False


class PoliteClient:
    def __init__(self, user_agent: str, min_interval: float = 1.0,
                 transport: httpx.BaseTransport | None = None,
                 cache_ttl: float = 7 * 86400, timeout: float = 20.0,
                 host_intervals: dict[str, float] | None = None):
        self.user_agent = user_agent
        self.min_interval = min_interval
        self.host_intervals = host_intervals or {}
        self.cache_ttl = cache_ttl
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.5"},
            timeout=timeout, follow_redirects=True, transport=transport)
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self.stats = {"requests": 0, "cache_hits": 0, "errors": 0, "robots_blocked": 0}

    def _wait(self, host: str) -> None:
        interval = self.host_intervals.get(host, self.min_interval)
        with self._lock:
            now = time.monotonic()
            nxt = self._last.get(host, 0) + interval
            delay = max(0.0, nxt - now)
            self._last[host] = max(now, nxt)
        if delay:
            time.sleep(delay)

    def robots_allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                self._wait(parts.netloc)
                r = self._client.get(base + "/robots.txt")
                if r.status_code >= 400:
                    rp = None  # no robots.txt -> allowed
                else:
                    rp.parse(r.text.splitlines())
            except httpx.HTTPError:
                rp = None
            self._robots[base] = rp
        rp = self._robots[base]
        return True if rp is None else rp.can_fetch(self.user_agent, url)

    def get(self, url: str, *, use_cache: bool = True, check_robots: bool = False,
            retries: int = 2, params: dict | None = None, headers: dict | None = None) -> Response:
        full = str(httpx.URL(url, params=params)) if params else url
        if use_cache:
            row = db.connect().execute(
                "SELECT status, body, fetched_at FROM http_cache WHERE url=?", (full,)).fetchone()
            if row and time.time() - row["fetched_at"] < self.cache_ttl:
                self.stats["cache_hits"] += 1
                return Response(full, row["status"], row["body"], True)
        if check_robots and not self.robots_allowed(full):
            self.stats["robots_blocked"] += 1
            raise SourceUnavailable(f"robots.txt disallows {full}")
        host = urlsplit(full).netloc
        last_err: Exception | None = None
        for attempt in range(retries + 1):
            self._wait(host)
            try:
                self.stats["requests"] += 1
                r = self._client.get(full, headers=headers)
                if r.status_code in (429, 502, 503, 504) and attempt < retries:
                    time.sleep(2 ** attempt * 2)
                    continue
                text = r.text
                if use_cache and r.status_code < 500:
                    with db.tx() as c:
                        c.execute("INSERT OR REPLACE INTO http_cache(url,status,body,fetched_at) "
                                  "VALUES(?,?,?,?)", (full, r.status_code, text, time.time()))
                return Response(str(r.url), r.status_code, text)
            except httpx.HTTPError as e:
                last_err = e
                self.stats["errors"] += 1
                if attempt < retries:
                    time.sleep(2 ** attempt)
        raise SourceUnavailable(f"{host}: {last_err}")

    def stream_to_file(self, url: str, dest, chunk: int = 1 << 20) -> int:
        host = urlsplit(url).netloc
        self._wait(host)
        try:
            with self._client.stream("GET", url) as r:
                r.raise_for_status()
                n = 0
                with open(dest, "wb") as f:
                    for part in r.iter_bytes(chunk):
                        f.write(part)
                        n += len(part)
                return n
        except httpx.HTTPError as e:
            raise SourceUnavailable(f"{host}: {e}") from e

    def close(self) -> None:
        self._client.close()
