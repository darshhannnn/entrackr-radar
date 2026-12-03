"""Domain models and constants for Entrackr Radar."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

VALID_STAGES = (
    "pre-seed",
    "seed",
    "pre-series-a",
    "series-a",
    "series-b",
    "series-c",
    "series-d+",
    "debt",
    "undisclosed",
)

# Default to pre-seed and seed only — founders still hire directly at these stages.
DEFAULT_STAGES = ("pre-seed", "seed")
EARLY_STAGES = ("pre-seed", "seed", "pre-series-a", "series-a")

VALID_SOURCES = ("entrackr", "inc42", "yourstory", "ettech")

DEAL_STATUSES = (
    "new",
    "shortlisted",
    "emailed",
    "replied",
    "interviewing",
    "skipped",
)

CONTACT_STATUSES = (
    "pending",
    "sent",
    "bounced",
    "replied",
)

OUTCOMES = (
    "none",
    "replied",
    "call",
    "rejected",
    "skip",
)

COMPANY_SUFFIXES = (
    "private limited",
    "pvt ltd",
    "pvt. ltd.",
    "limited",
    "ltd",
    "inc",
    "llc",
    "corp",
    "technologies",
    "technology",
    "tech",
    "labs",
    "solutions",
    "india",
)


def normalize_company_name(name: str) -> str:
    """Normalize a startup name for cross-source deduplication."""
    s = (name or "").lower().strip()
    # Strip trailing legal/generic suffixes repeatedly
    changed = True
    while changed:
        changed = False
        for suf in COMPANY_SUFFIXES:
            pattern = rf"(?:\s+|,|\.)+{re.escape(suf)}\.?$"
            new_s = re.sub(pattern, "", s).strip()
            if new_s and new_s != s:
                s = new_s
                changed = True
    # Remove punctuation and spaces
    return re.sub(r"[^a-z0-9]", "", s)


@dataclass
class RawArticle:
    title: str
    url: str
    published_at: str
    categories: list[str]
    author: str
    description_html: str
    body_text: str
    source: str = "entrackr"


@dataclass
class ExtractedContact:
    name: str
    role: str = "Founder"
    linkedin_url: Optional[str] = None
    email: Optional[str] = None
    candidate_emails: list[str] = field(default_factory=list)
    email_status: str = "missing"  # verified, scraped, inferred_mx_ok, inferred_no_mx, missing
    source: str = "article"


@dataclass
class ExtractedDeal:
    article_url: str
    title: str
    published_at: str
    company_name: str
    funding_stage: str
    source: str = "entrackr"
    normalized_company: str = ""
    sector: str = "General"
    product_live: bool = False
    fit_score: int = 0
    why_it_fits: str = ""
    amount_raw: Optional[str] = None
    amount_usd_m: Optional[float] = None
    valuation_raw: Optional[str] = None
    investors: list[str] = field(default_factory=list)
    city: Optional[str] = None
    summary: str = ""
    hiring_signal: Optional[str] = None
    raw_body: str = ""
    website: Optional[str] = None
    domain: Optional[str] = None
    mx_provider: Optional[str] = None
    company_linkedin: Optional[str] = None
    contacts: list[ExtractedContact] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.normalized_company:
            self.normalized_company = normalize_company_name(self.company_name)
