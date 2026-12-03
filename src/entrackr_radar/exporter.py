"""CSV export for outreach tracking — excludes inferred_no_mx emails by default."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Optional

from entrackr_radar.db import TrackerDB

CSV_COLUMNS = [
    "deal_id",
    "fit_score",
    "why_it_fits",
    "published_date",
    "company_name",
    "sector",
    "funding_stage",
    "amount",
    "amount_usd_m",
    "valuation",
    "city",
    "sources",
    "investors",
    "website",
    "domain",
    "mx_provider",
    "company_linkedin",
    "product_live",
    "hiring_signal",
    "personalization_hook",
    "summary",
    "deal_status",
    "outcome",
    "sent_at",
    "followup_due",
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
    sources: Optional[list[str]] = None,
    status: Optional[str] = None,
    days: Optional[int] = None,
    top: Optional[int] = None,
    include_no_mx: bool = False,
) -> tuple[Path, int, int, int]:
    """Export filtered deals + contacts to an outreach-ready CSV.

    By default, excludes contacts whose email_status == 'inferred_no_mx' so you
    never accidentally send to dead domains and hurt your sender reputation.

    Returns (path, deal_count, row_count, excluded_no_mx_count).
    """
    target = out_path or default_export_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    limit = top if top is not None else 5000
    deals = db.list_deals(
        stages=stages,
        sources=sources,
        status=status,
        days=days,
        order_by="score",
        limit=limit,
    )
    row_count = 0
    excluded_no_mx = 0

    with target.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()

        for d in deals:
            contacts = db.get_contacts_for_deal(d["id"])
            base = {
                "deal_id": d["id"],
                "fit_score": d["fit_score"],
                "why_it_fits": d["why_it_fits"],
                "published_date": (d["published_at"] or "")[:10],
                "company_name": d["company_name"],
                "sector": d["sector"],
                "funding_stage": d["funding_stage"],
                "amount": d["amount_raw"] or "",
                "amount_usd_m": d["amount_usd_m"] if d["amount_usd_m"] is not None else "",
                "valuation": d["valuation_raw"] or "",
                "city": d["city"] or "",
                "sources": ", ".join(d["sources"]),
                "investors": "; ".join(d["investors"]),
                "website": d["website"] or "",
                "domain": d["domain"] or "",
                "mx_provider": d["mx_provider"] or "",
                "company_linkedin": d["company_linkedin"] or "",
                "product_live": "yes" if d["product_live"] else "no",
                "hiring_signal": d["hiring_signal"] or "",
                "personalization_hook": d["personalization_hook"] or "",
                "summary": d["summary"] or "",
                "deal_status": d["outreach_status"],
                "outcome": d["outcome"],
                "sent_at": (d["sent_at"] or "")[:10],
                "followup_due": (d["followup_due"] or "")[:10],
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

            written_for_deal = 0
            for c in contacts:
                if c["email_status"] == "inferred_no_mx" and not include_no_mx:
                    excluded_no_mx += 1
                    continue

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
                        "emailed_at": (c["emailed_at"] or "")[:10],
                    }
                )
                row_count += 1
                written_for_deal += 1

            # If all contacts for this deal were excluded due to no MX, still keep one deal row
            # without an unsafe email so the user can review/enrich it manually or via LinkedIn.
            if written_for_deal == 0:
                first_li = next((c["linkedin_url"] for c in contacts if c["linkedin_url"]), "")
                writer.writerow(
                    {
                        **base,
                        "contact_id": contacts[0]["id"],
                        "contact_name": contacts[0]["name"],
                        "contact_role": contacts[0]["role"],
                        "contact_linkedin": first_li or "",
                        "primary_email": "",
                        "email_status": "excluded_no_mx",
                        "fallback_emails": "",
                        "contact_status": contacts[0]["outreach_status"],
                        "emailed_at": "",
                    }
                )
                row_count += 1

    return target, len(deals), row_count, excluded_no_mx
