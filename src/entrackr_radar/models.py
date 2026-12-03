"""Domain models and constants for Entrackr Radar."""

from __future__ import annotations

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

EARLY_STAGES = ("pre-seed", "seed", "pre-series-a", "series-a")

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


@dataclass
class RawArticle:
    title: str
    url: str
    published_at: str
    categories: list[str]
    author: str
    description_html: str
    body_text: str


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
