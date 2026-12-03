"""Fetch and parse Entrackr RSS feed and optional article metadata."""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional

import httpx
from bs4 import BeautifulSoup

from entrackr_radar.models import RawArticle

ENTRACKR_RSS_URL = "https://entrackr.com/rss"
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml, text/html;q=0.9, */*;q=0.8",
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
    for tag in soup(["script", "style", "img", "figure", "iframe"]):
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


def fetch_rss_articles(
    rss_url: str = ENTRACKR_RSS_URL,
    timeout: float = 20.0,
) -> list[RawArticle]:
    """Fetch the latest articles from Entrackr's RSS feed."""
    with httpx.Client(headers=DEFAULT_HEADERS, timeout=timeout, follow_redirects=True) as client:
        resp = client.get(rss_url)
        resp.raise_for_status()
        xml_text = resp.text

    root = ET.fromstring(xml_text)
    dc_ns = "{http://purl.org/dc/elements/1.1/}"

    articles: list[RawArticle] = []
    for item in root.findall(".//item"):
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
        desc_html = item.findtext("description") or ""
        body_text = _html_to_clean_text(desc_html)

        articles.append(
            RawArticle(
                title=title,
                url=url,
                published_at=pub_date,
                categories=categories,
                author=author,
                description_html=desc_html,
                body_text=body_text,
            )
        )
    return articles


def fetch_article_metadata(url: str, timeout: float = 15.0) -> dict[str, list[str]]:
    """Fetch an Entrackr article page to extract JSON-LD keywords and outbound links."""
    result: dict[str, list[str]] = {"keywords": [], "outbound_links": []}
    try:
        with httpx.Client(headers=DEFAULT_HEADERS, timeout=timeout, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            page_html = resp.text
    except Exception:
        return result

    soup = BeautifulSoup(page_html, "html.parser")
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = (script.string or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        items = data if isinstance(data, list) else [data]
        for obj in items:
            if not isinstance(obj, dict):
                continue
            kws = obj.get("keywords")
            if isinstance(kws, list):
                for kw in kws:
                    if isinstance(kw, str) and kw.strip():
                        result["keywords"].append(kw.strip())
            elif isinstance(kws, str) and kws.strip():
                result["keywords"].extend(k.strip() for k in kws.split(",") if k.strip())

    # Collect non-Entrackr outbound links inside paragraphs
    blocked = (
        "entrackr.com",
        "publive.online",
        "twitter.com",
        "x.com",
        "facebook.com",
        "instagram.com",
        "youtube.com",
        "whatsapp.com",
        "t.me",
        "google.com",
    )
    for a in soup.select("article a[href], .story-content a[href], p a[href]"):
        href = (a.get("href") or "").strip()
        if href.startswith("http") and not any(b in href.lower() for b in blocked):
            if href not in result["outbound_links"]:
                result["outbound_links"].append(href)

    result["keywords"] = list(dict.fromkeys(result["keywords"]))
    return result


def extract_outbound_links_from_html(raw_html: str) -> list[str]:
    """Extract non-Entrackr outbound URLs embedded inside RSS description HTML."""
    if not raw_html:
        return []
    soup = BeautifulSoup(raw_html, "html.parser")
    blocked = (
        "entrackr.com",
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
