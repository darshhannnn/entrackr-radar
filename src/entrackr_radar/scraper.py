"""Multi-source RSS scraper (Entrackr, Inc42, YourStory, ET Tech) using PoliteHTTPClient."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Iterable, Optional

from bs4 import BeautifulSoup

from entrackr_radar.http_client import PoliteHTTPClient
from entrackr_radar.logging_config import get_logger
from entrackr_radar.models import RawArticle

logger = get_logger("entrackr_radar.scraper")

SOURCE_FEEDS: dict[str, str] = {
    "entrackr": "https://entrackr.com/rss",
    "inc42": "https://inc42.com/feed/",
    "yourstory": "https://yourstory.com/feed",
    "ettech": "https://economictimes.indiatimes.com/tech/rssfeeds/13357270.cms",
}


def _parse_pubdate(raw: str) -> str:
    if not raw:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        dt = parsedate_to_datetime(raw.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    except Exception:
        return raw.strip()


def _html_to_clean_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "img", "figure", "iframe", "noscript"]):
        tag.decompose()
    paragraphs = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
    if paragraphs:
        text = "\n\n".join(p for p in paragraphs if p)
    else:
        text = soup.get_text(" ", strip=True)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def parse_rss_xml(xml_text: str, source: str) -> list[RawArticle]:
    """Parse an RSS 2.0 XML feed into RawArticle records."""
    root = ET.fromstring(xml_text)
    dc_ns = "{http://purl.org/dc/elements/1.1/}"
    content_ns = "{http://purl.org/rss/1.0/modules/content/}"

    articles: list[RawArticle] = []
    for item in root.findall(".//item"):
        try:
            title = html.unescape((item.findtext("title") or "").strip())
            url = (item.findtext("link") or "").strip()
            if not title or not url:
                continue
            pub_date = _parse_pubdate(item.findtext("pubDate") or "")
            author = (item.findtext(f"{dc_ns}creator") or "").strip()
            categories = [
                html.unescape((c.text or "").strip())
                for c in item.findall("category")
                if c.text and c.text.strip()
            ]
            # Prefer full <content:encoded> (Inc42, YourStory) over shorter <description>
            encoded_html = item.findtext(f"{content_ns}encoded") or ""
            desc_html = item.findtext("description") or ""
            best_html = encoded_html if len(encoded_html) > len(desc_html) else desc_html
            body_text = _html_to_clean_text(best_html)

            articles.append(
                RawArticle(
                    title=title,
                    url=url,
                    published_at=pub_date,
                    categories=categories,
                    author=author,
                    description_html=best_html,
                    body_text=body_text,
                    source=source,
                )
            )
        except Exception as exc:
            logger.warning("Skipping malformed RSS item in %s: %s", source, exc)
            continue
    return articles


def fetch_source_articles(
    source: str,
    http_client: Optional[PoliteHTTPClient] = None,
    use_cache: bool = True,
    cache_ttl: int = 1800,
) -> list[RawArticle]:
    """Fetch articles for one configured source with error isolation."""
    feed_url = SOURCE_FEEDS.get(source)
    if not feed_url:
        logger.error("Unknown source: %s", source)
        return []

    own_client = http_client is None
    client = http_client or PoliteHTTPClient()
    try:
        resp = client.get(feed_url, cache_ttl=cache_ttl, use_cache=use_cache)
        if resp is None or resp.status_code != 200:
            code = resp.status_code if resp else "blocked/failed"
            logger.warning("Failed fetching RSS for %s (%s): status=%s", source, feed_url, code)
            return []
        articles = parse_rss_xml(resp.text, source=source)
        logger.info(
            "Fetched %d articles from %s (cached=%s)", len(articles), source, resp.from_cache
        )
        return articles
    except Exception as exc:
        logger.exception("Error parsing RSS feed for %s (%s): %s", source, feed_url, exc)
        return []
    finally:
        if own_client:
            client.close()


def fetch_all_sources(
    sources: Iterable[str],
    http_client: Optional[PoliteHTTPClient] = None,
    use_cache: bool = True,
    cache_ttl: int = 1800,
) -> tuple[list[RawArticle], dict[str, int]]:
    """Fetch articles from all requested sources; one failing source never stops the rest."""
    own_client = http_client is None
    client = http_client or PoliteHTTPClient()
    all_articles: list[RawArticle] = []
    counts: dict[str, int] = {}
    try:
        for src in sources:
            items = fetch_source_articles(
                src, http_client=client, use_cache=use_cache, cache_ttl=cache_ttl
            )
            counts[src] = len(items)
            all_articles.extend(items)
    finally:
        if own_client:
            client.close()
    return all_articles, counts


def extract_outbound_links_from_html(raw_html: str) -> list[str]:
    """Extract non-news outbound URLs embedded inside RSS HTML."""
    if not raw_html:
        return []
    soup = BeautifulSoup(raw_html, "html.parser")
    blocked = (
        "entrackr.com",
        "inc42.com",
        "yourstory.com",
        "indiatimes.com",
        "publive.online",
        "twitter.com",
        "x.com",
        "facebook.com",
        "instagram.com",
        "youtube.com",
        "google.com",
    )
    links: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith("http") and not any(b in href.lower() for b in blocked):
            if href not in links:
                links.append(href)
    return links
