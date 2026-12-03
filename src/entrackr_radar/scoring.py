"""Deal scoring (0-100), sector detection, live-product detection, and 'why it fits' generator."""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Optional

SECTOR_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "AI/SaaS",
        re.compile(
            r"\b(?:artificial\s+intelligence|generative\s+ai|agentic\s+ai|ai[\s-]powered|"
            r"ai\s+(?:startup|platform|infra|infrastructure|agents?|models?)|llm|saas|"
            r"developer\s+tools?|devtools|cloud\s+infrastructure|enterprise\s+software|"
            r"enterprise\s+technology|enterprise\s+platform)\b",
            re.I,
        ),
    ),
    (
        "Deep-tech",
        re.compile(
            r"\b(?:deep[\s-]?tech|nuclear\s+fusion|semiconductor|robotics|aerospace|"
            r"quantum|spacetech|space\s+tech|defence|defense|drone|hardware|biotech|"
            r"material\s+science|autonomous)\b",
            re.I,
        ),
    ),
    (
        "Fintech",
        re.compile(
            r"\b(?:fintech|payments?|lending|neobank|wealthtech|insurtech|credit|"
            r"home\s+loan|nb[fc]|upi|banking|financial\s+services|treasury)\b",
            re.I,
        ),
    ),
    (
        "HealthTech",
        re.compile(
            r"\b(?:healthtech|healthcare|medtech|diagnostics|clinics?|telemedicine|"
            r"pharma|hospital|wellness|physiotherapy|rehabilitation|ayurveda)\b",
            re.I,
        ),
    ),
    (
        "Mobility/EV",
        re.compile(
            r"\b(?:mobility|electric\s+vehicle|ev\s+|ride[\s-]hailing|fleet|charging\s+infra|"
            r"battery\s+swap|logistics|supply\s+chain)\b",
            re.I,
        ),
    ),
    (
        "AgriTech",
        re.compile(r"\b(?:agritech|agrifood|agriculture|farming|farmers?|food\s+supply)\b", re.I),
    ),
    (
        "ClimateTech",
        re.compile(r"\b(?:climate[\s-]?tech|clean[\s-]?tech|solar|renewable|carbon|sustainability|energy\s+storage)\b", re.I),
    ),
    (
        "Gaming",
        re.compile(r"\b(?:gaming|esports|game\s+studio|mobile\s+games?)\b", re.I),
    ),
    (
        "EdTech",
        re.compile(r"\b(?:edtech|upskilling|online\s+learning|student\s+housing|higher\s+education)\b", re.I),
    ),
    (
        "Consumer/D2C",
        re.compile(
            r"\b(?:d2c|direct[\s-]to[\s-]consumer|apparel|fashion|jewellery|jewelry|"
            r"beauty|skincare|fragrance|perfume|consumer\s+brand|retail|food\s+and\s+beverage|"
            r"home\s+decor|lifestyle|clothing|wearables?)\b",
            re.I,
        ),
    ),
]

DEFAULT_HIGH_FIT_SECTORS = {"AI/SaaS", "Deep-tech", "Fintech", "HealthTech", "Mobility/EV", "ClimateTech"}

PRODUCT_LIVE_PATTERNS = re.compile(
    r"\b(?:gone\s+live|live\s+with\s+\d+|currently\s+(?:serves?|manages?|operates?)|"
    r"active\s+(?:users?|customers?|clients?)|enterprise\s+(?:customers?|clients?)|"
    r"paying\s+customers?|opened\s+its\s+first|flagship\s+(?:clinic|store)|"
    r"annual\s+revenue|arr\b|revenue\s+of|stores?\s+across|launched\s+(?:its|the|in)\b|"
    r"deployed\s+across|customers?\s+including)\b",
    re.I,
)


def detect_sector(title: str, body: str) -> str:
    """Classify the startup's primary sector from title + opening paragraphs."""
    scope = f"{title}. {' '.join(body.split()[:180])}"
    for label, pattern in SECTOR_RULES:
        if pattern.search(scope):
            return label
    return "General"


def detect_product_live(
    body: str,
    domain: Optional[str] = None,
    mx_provider: Optional[str] = None,
) -> bool:
    """Return True if the startup has a live product/customers or verified active domain."""
    if body and PRODUCT_LIVE_PATTERNS.search(body[:2500]):
        return True
    if domain and mx_provider:
        return True
    return False


def _age_days(published_at: str, now: Optional[datetime] = None) -> Optional[float]:
    if not published_at:
        return None
    try:
        dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ref = now or datetime.now(timezone.utc)
        delta = (ref - dt.astimezone(timezone.utc)).total_seconds() / 86400.0
        return max(0.0, delta)
    except Exception:
        return None


def _age_label(days: Optional[float]) -> str:
    if days is None:
        return "recent"
    if days < 1.0:
        return "today"
    d = int(round(days))
    return "1 day ago" if d == 1 else f"{d} days ago"


def get_target_keywords(extra_keywords: Optional[list[str]] = None) -> list[str]:
    if extra_keywords:
        return [k.strip().lower() for k in extra_keywords if k.strip()]
    env_val = os.getenv("ENTRACKR_TARGET_SECTORS", "").strip()
    if env_val:
        return [k.strip().lower() for k in env_val.split(",") if k.strip()]
    return []


def score_deal(
    *,
    title: str,
    body: str,
    published_at: str,
    funding_stage: str,
    amount_raw: Optional[str],
    amount_usd_m: Optional[float],
    sector: str,
    hiring_signal: Optional[str],
    product_live: bool,
    target_keywords: Optional[list[str]] = None,
    now: Optional[datetime] = None,
) -> tuple[int, str]:
    """Score a startup deal from 0-100 and build a concise 'why it fits' line.

    Scoring breakdown (max 100):
    - Recency: up to 30 pts
    - Stage & round size: up to 25 pts
    - Stack / sector match: up to 20 pts
    - Hiring signal: up to 15 pts
    - Product live: up to 10 pts
    """
    score = 0

    # 1. Recency (0-30)
    days = _age_days(published_at, now=now)
    if days is None:
        score += 10
    elif days <= 1.0:
        score += 30
    elif days <= 2.5:
        score += 24
    elif days <= 5.0:
        score += 18
    elif days <= 10.0:
        score += 10
    else:
        score += 3

    # 2. Stage & round size (0-25)
    stage_pts = {
        "pre-seed": 15,
        "seed": 15,
        "pre-series-a": 11,
        "series-a": 7,
        "undisclosed": 8,
        "series-b": 3,
        "series-c": 1,
        "series-d+": 0,
        "debt": 0,
    }
    score += stage_pts.get(funding_stage, 4)

    if amount_usd_m is not None:
        if 0.2 <= amount_usd_m <= 8.0:
            score += 10  # Sweet spot: funded enough to pay well, early enough founders still hire
        elif 8.0 < amount_usd_m <= 18.0:
            score += 6
        elif 0.05 <= amount_usd_m < 0.2:
            score += 5
        else:
            score += 2
    else:
        score += 4

    # 3. Sector / stack match (0-20)
    keywords = get_target_keywords(target_keywords)
    haystack = f"{title} {sector} {body[:1500]}".lower()
    if keywords:
        matches = sum(1 for kw in keywords if kw in haystack)
        if matches >= 2:
            score += 20
        elif matches == 1:
            score += 14
        elif sector in DEFAULT_HIGH_FIT_SECTORS:
            score += 8
    else:
        if sector == "AI/SaaS":
            score += 20
        elif sector in ("Deep-tech", "Fintech"):
            score += 17
        elif sector in ("HealthTech", "Mobility/EV", "ClimateTech"):
            score += 14
        elif sector != "General":
            score += 10
        else:
            score += 6

    # 4. Hiring signal (0-15)
    if hiring_signal:
        score += 15

    # 5. Product live (0-10)
    if product_live:
        score += 10

    score = max(0, min(100, score))

    # Build concise "why it fits" summary line
    parts: list[str] = [sector]
    round_bits = " ".join(
        x for x in (amount_raw, funding_stage if funding_stage != "undisclosed" else "funding") if x
    )
    if round_bits:
        parts.append(round_bits)
    parts.append(_age_label(days))
    if hiring_signal:
        parts.append("hiring")
    if product_live:
        parts.append("product live")

    return score, ", ".join(parts)
