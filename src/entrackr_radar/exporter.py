"""CSV export for outreach tracking and spreadsheet workflows."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Optional

from entrackr_radar.db import TrackerDB

CSV_COLUMNS = [
    "deal_id",
    "published_date",
    "company_name",
    "funding_stage",
    "amount",
    "amount_usd_m",
    "valuation",
    "city",
    "investors",
    "website",
    "domain",
    "mx_provider",
    "company_linkedin",
    "hiring_signal",
    "summary",
    "deal_status",
    "contact_id",
    "contact_name",
    "contact_role",
    "contact_linkedin",
    "primary_email",
    "email_status",
    "fallback_emails",
    "contact_status",
    "emailed_at",
    "article_url",
    "notes",
]


def default_export_path() -> Path:
    stamp = datetime.now().strftime("%Y-%m-%d")
    return Path("exports") / f"entrackr_leads_{stamp}.csv"


def export_leads_csv(
    db: TrackerDB,
    out_path: Optional[Path] = None,
    stages: Optional[list[str]] = None,
    status: Optional[str] = None,
    days: Optional[int] = None,
) -> tuple[Path, int, int]:
    """Export filtered deals + contacts to an outreach-ready CSV.

    Returns (path, deal_count, row_count).
    """
    target = out_path or default_export_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    deals = db.list_deals(stages=stages, status=status, days=days, limit=5000)
    row_count = 0

    with target.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()

        for d in deals:
            contacts = db.get_contacts_for_deal(d["id"])
            base = {
                "deal_id": d["id"],
                "published_date": (d["published_at"] or "")[:10],
                "company_name": d["company_name"],
                "funding_stage": d["funding_stage"],
                "amount": d["amount_raw"] or "",
                "amount_usd_m": d["amount_usd_m"] if d["amount_usd_m"] is not None else "",
                "valuation": d["valuation_raw"] or "",
                "city": d["city"] or "",
                "investors": "; ".join(d["investors"]),
                "website": d["website"] or "",
                "domain": d["domain"] or "",
                "mx_provider": d["mx_provider"] or "",
                "company_linkedin": d["company_linkedin"] or "",
                "hiring_signal": d["hiring_signal"] or "",
                "summary": d["summary"] or "",
                "deal_status": d["outreach_status"],
                "article_url": d["article_url"],
                "notes": d["notes"] or "",
            }
            if not contacts:
                writer.writerow(
                    {
                        **base,
                        "contact_id": "",
                        "contact_name": "",
                        "contact_role": "",
                        "contact_linkedin": "",
                        "primary_email": "",
                        "email_status": "",
                        "fallback_emails": "",
                        "contact_status": "",
                        "emailed_at": "",
                    }
                )
                row_count += 1
                continue

            for c in contacts:
                fallbacks = [e for e in c["candidate_emails"] if e != c["email"]]
                writer.writerow(
                    {
                        **base,
                        "contact_id": c["id"],
                        "contact_name": c["name"],
                        "contact_role": c["role"],
                        "contact_linkedin": c["linkedin_url"] or "",
                        "primary_email": c["email"] or "",
                        "email_status": c["email_status"],
                        "fallback_emails": "; ".join(fallbacks),
                        "contact_status": c["outreach_status"],
                        "emailed_at": c["emailed_at"] or "",
                    }
                )
                row_count += 1

    return target, len(deals), row_count
