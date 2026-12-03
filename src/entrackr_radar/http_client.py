"""Polite HTTP client with clear User-Agent, robots.txt enforcement, per-host throttling, and response caching."""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from entrackr_radar.logging_config import get_logger

logger = get_logger("entrackr_radar.http")

USER_AGENT = "EntrackrRadar/0.2 (+https://github.com/darshhannnn/entrackr-radar)"
DEFAULT_CACHE_DIR = Path("data/cache")
ROBOTS_TTL_SECONDS = 86400  # 24 hours


@dataclass
class CachedResponse:
    url: str
    status_code: int
    content_type: str
    text: str
    from_cache: bool = False


class PoliteHTTPClient:
    """HTTP client enforcing robots.txt, per-host rate limiting, and disk response caching."""

    def __init__(
        self,
        cache_dir: Optional[Path] = None,
        min_delay_sec: Optional[float] = None,
        timeout: float = 15.0,
        respect_robots: bool = True,
        user_agent: str = USER_AGENT,
    ) -> None:
        self.cache_dir = cache_dir or DEFAULT_CACHE_DIR
        self.http_cache_dir = self.cache_dir / "http"
        self.robots_cache_dir = self.cache_dir / "robots"
        self.http_cache_dir.mkdir(parents=True, exist_ok=True)
        self.robots_cache_dir.mkdir(parents=True, exist_ok=True)

        if min_delay_sec is None:
            try:
                min_delay_sec = float(os.getenv("ENTRACKR_REQUEST_DELAY", "1.0"))
            except ValueError:
                min_delay_sec = 1.0
        self.min_delay_sec = max(0.0, min_delay_sec)
        self.timeout = timeout
        self.respect_robots = respect_robots
        self.user_agent = user_agent

        self._last_request_by_host: dict[str, float] = {}
        self._robots_parsers: dict[str, Optional[RobotFileParser]] = {}
        self._client = httpx.Client(
            headers={
                "User-Agent": self.user_agent,
                "Accept": "application/rss+xml, application/xml, text/xml, text/html;q=0.9, */*;q=0.8",
            },
            timeout=self.timeout,
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "PoliteHTTPClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _throttle(self, host: str) -> None:
        if self.min_delay_sec <= 0:
            return
        last = self._last_request_by_host.get(host)
        if last is not None:
            elapsed = time.monotonic() - last
            wait = self.min_delay_sec - elapsed
            if wait > 0:
                time.sleep(wait)
        self._last_request_by_host[host] = time.monotonic()

    def _cache_key(self, url: str) -> str:
        return hashlib.sha256(url.encode("utf-8")).hexdigest()

    def _read_http_cache(self, url: str, ttl_seconds: int) -> Optional[CachedResponse]:
        if ttl_seconds <= 0:
            return None
        path = self.http_cache_dir / f"{self._cache_key(url)}.json"
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            age = time.time() - float(payload.get("ts", 0))
            if age > ttl_seconds:
                return None
            return CachedResponse(
                url=url,
                status_code=int(payload["status_code"]),
                content_type=str(payload.get("content_type", "")),
                text=str(payload.get("text", "")),
                from_cache=True,
            )
        except Exception:
            return None

    def _write_http_cache(self, resp: CachedResponse) -> None:
        path = self.http_cache_dir / f"{self._cache_key(resp.url)}.json"
        try:
            payload = {
                "ts": time.time(),
                "url": resp.url,
                "status_code": resp.status_code,
                "content_type": resp.content_type,
                "text": resp.text,
            }
            path.write_text(json.dumps(payload), encoding="utf-8")
        except Exception as exc:
            logger.debug("Failed writing HTTP cache for %s: %s", resp.url, exc)

    def _load_robots(self, scheme: str, host: str) -> Optional[RobotFileParser]:
        origin = f"{scheme}://{host}"
        if origin in self._robots_parsers:
            return self._robots_parsers[origin]

        robots_url = f"{origin}/robots.txt"
        cache_file = self.robots_cache_dir / f"{self._cache_key(robots_url)}.txt"
        robots_text: Optional[str] = None

        if cache_file.exists():
            try:
                if (time.time() - cache_file.stat().st_mtime) <= ROBOTS_TTL_SECONDS:
                    robots_text = cache_file.read_text(encoding="utf-8")
            except Exception:
                robots_text = None

        if robots_text is None:
            try:
                self._throttle(host)
                r = self._client.get(robots_url, timeout=min(self.timeout, 6.0))
                if r.status_code == 200:
                    robots_text = r.text
                else:
                    # 404/410/etc. -> treat as empty robots.txt (allow)
                    robots_text = ""
                cache_file.write_text(robots_text, encoding="utf-8")
            except Exception as exc:
                logger.debug("robots.txt fetch failed for %s: %s", origin, exc)
                self._robots_parsers[origin] = None
                return None

        parser = RobotFileParser()
        parser.set_url(robots_url)
        # Strip UTF-8 BOM if present (e.g. Economic Times robots.txt)
        clean_lines = robots_text.lstrip("\ufeff").splitlines()
        parser.parse(clean_lines)
        self._robots_parsers[origin] = parser
        return parser

    def is_allowed(self, url: str) -> bool:
        """Check whether robots.txt permits fetching this URL."""
        if not self.respect_robots:
            return True
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return False
        parser = self._load_robots(parsed.scheme, parsed.netloc)
        if parser is None:
            return True
        try:
            allowed = parser.can_fetch(self.user_agent, url)
        except Exception:
            return True
        if not allowed:
            logger.warning("Blocked by robots.txt: %s", url)
        return allowed

    def get(
        self,
        url: str,
        cache_ttl: int = 1800,
        use_cache: bool = True,
        timeout: Optional[float] = None,
    ) -> Optional[CachedResponse]:
        """Fetch a URL politely (with robots.txt check, delay, and caching). Returns None if disallowed or failed."""
        if use_cache:
            cached = self._read_http_cache(url, ttl_seconds=cache_ttl)
            if cached is not None:
                logger.debug("Cache hit: %s", url)
                return cached

        if not self.is_allowed(url):
            return None

        host = urlparse(url).netloc
        self._throttle(host)
        try:
            resp = self._client.get(url, timeout=timeout or self.timeout)
            result = CachedResponse(
                url=url,
                status_code=resp.status_code,
                content_type=resp.headers.get("content-type", ""),
                text=resp.text,
                from_cache=False,
            )
            if resp.status_code == 200 and use_cache and cache_ttl > 0:
                self._write_http_cache(result)
            return result
        except Exception as exc:
            logger.warning("HTTP GET failed for %s: %s", url, exc)
            return None
