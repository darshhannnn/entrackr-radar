"""SQLite persistence layer with cross-source dedupe, follow-ups, hooks, and outcome analytics."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from entrackr_radar.models import (
    ExtractedContact,
    ExtractedDeal,
    normalize_company_name,
)

DEFAULT_DB_PATH = Path("data/entrackr.db")
DEDUPE_WINDOW_DAYS = 30


def get_db_path(custom_path: Optional[Path] = None) -> Path:
    if custom_path is not None:
        return custom_path
    env_path = os.getenv("ENTRACKR_DB_PATH")
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat(timespec="seconds")


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


class TrackerDB:
    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = get_db_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON;")
        self._init_schema()
        self._migrate_schema()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "TrackerDB":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS deals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                article_url TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                published_at TEXT NOT NULL,
                company_name TEXT NOT NULL,
                normalized_company TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'entrackr',
                sources_json TEXT NOT NULL DEFAULT '["entrackr"]',
                extra_urls_json TEXT NOT NULL DEFAULT '[]',
                funding_stage TEXT NOT NULL,
                sector TEXT NOT NULL DEFAULT 'General',
                product_live INTEGER NOT NULL DEFAULT 0,
                fit_score INTEGER NOT NULL DEFAULT 0,
                why_it_fits TEXT NOT NULL DEFAULT '',
                amount_raw TEXT,
                amount_usd_m REAL,
                valuation_raw TEXT,
                investors_json TEXT NOT NULL DEFAULT '[]',
                city TEXT,
                summary TEXT NOT NULL DEFAULT '',
                hiring_signal TEXT,
                raw_body TEXT NOT NULL DEFAULT '',
                website TEXT,
                domain TEXT,
                mx_provider TEXT,
                company_linkedin TEXT,
                enriched_at TEXT,
                outreach_status TEXT NOT NULL DEFAULT 'new',
                outcome TEXT NOT NULL DEFAULT 'none',
                sent_at TEXT,
                followup_due TEXT,
                personalization_hook TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                deal_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'Founder',
                linkedin_url TEXT,
                email TEXT,
                candidate_emails_json TEXT NOT NULL DEFAULT '[]',
                email_status TEXT NOT NULL DEFAULT 'missing',
                source TEXT NOT NULL DEFAULT 'article',
                outreach_status TEXT NOT NULL DEFAULT 'pending',
                outcome TEXT NOT NULL DEFAULT 'none',
                emailed_at TEXT,
                followup_due TEXT,
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(deal_id, name),
                FOREIGN KEY (deal_id) REFERENCES deals(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_deals_stage ON deals(funding_stage);
            CREATE INDEX IF NOT EXISTS idx_deals_published ON deals(published_at DESC);
            CREATE INDEX IF NOT EXISTS idx_deals_status ON deals(outreach_status);
            CREATE INDEX IF NOT EXISTS idx_contacts_deal ON contacts(deal_id);
            """
        )
        self.conn.commit()

    def _migrate_schema(self) -> None:
        """Safely add new columns when opening an older SQLite database."""
        deal_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(deals)").fetchall()}
        deal_migrations = {
            "normalized_company": "TEXT NOT NULL DEFAULT ''",
            "source": "TEXT NOT NULL DEFAULT 'entrackr'",
            "sources_json": "TEXT NOT NULL DEFAULT '[\"entrackr\"]'",
            "extra_urls_json": "TEXT NOT NULL DEFAULT '[]'",
            "sector": "TEXT NOT NULL DEFAULT 'General'",
            "product_live": "INTEGER NOT NULL DEFAULT 0",
            "fit_score": "INTEGER NOT NULL DEFAULT 0",
            "why_it_fits": "TEXT NOT NULL DEFAULT ''",
            "outcome": "TEXT NOT NULL DEFAULT 'none'",
            "sent_at": "TEXT",
            "followup_due": "TEXT",
            "personalization_hook": "TEXT NOT NULL DEFAULT ''",
        }
        for col, ddl in deal_migrations.items():
            if col not in deal_cols:
                self.conn.execute(f"ALTER TABLE deals ADD COLUMN {col} {ddl}")

        contact_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(contacts)").fetchall()}
        contact_migrations = {
            "outcome": "TEXT NOT NULL DEFAULT 'none'",
            "followup_due": "TEXT",
        }
        for col, ddl in contact_migrations.items():
            if col not in contact_cols:
                self.conn.execute(f"ALTER TABLE contacts ADD COLUMN {col} {ddl}")

        # Backfill normalized_company on legacy rows if blank
        rows = self.conn.execute(
            "SELECT id, company_name FROM deals WHERE normalized_company = ''"
        ).fetchall()
        for r in rows:
            self.conn.execute(
                "UPDATE deals SET normalized_company = ? WHERE id = ?",
                (normalize_company_name(r["company_name"]), r["id"]),
            )

        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_deals_norm_company ON deals(normalized_company)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_deals_score ON deals(fit_score DESC)"
        )
        self.conn.commit()

    def _find_existing_deal(self, deal: ExtractedDeal) -> tuple[Optional[sqlite3.Row], str]:
        """Find existing deal by exact URL, extra URLs, or normalized company within dedupe window."""
        row = self.conn.execute(
            "SELECT * FROM deals WHERE article_url = ?", (deal.article_url,)
        ).fetchone()
        if row is not None:
            return row, "url"

        # Check if URL already merged into extra_urls_json
        row_extra = self.conn.execute(
            "SELECT * FROM deals WHERE extra_urls_json LIKE ?",
            (f"%{deal.article_url}%",),
        ).fetchone()
        if row_extra is not None:
            return row_extra, "url"

        # Cross-source dedupe by normalized company name within +/- DEDUPE_WINDOW_DAYS
        norm = deal.normalized_company or normalize_company_name(deal.company_name)
        if norm:
            candidates = self.conn.execute(
                "SELECT * FROM deals WHERE normalized_company = ? ORDER BY published_at DESC",
                (norm,),
            ).fetchall()
            new_dt = _parse_iso(deal.published_at)
            for cand in candidates:
                cand_dt = _parse_iso(cand["published_at"])
                if new_dt is None or cand_dt is None:
                    return cand, "company"
                if abs((new_dt - cand_dt).days) <= DEDUPE_WINDOW_DAYS:
                    return cand, "company"

        return None, ""

    def upsert_deal(self, deal: ExtractedDeal) -> tuple[int, str]:
        """Insert a deal if new, or merge/refresh if duplicate by URL or normalized company.

        Returns (deal_id, action) where action is 'created', 'deduped', or 'updated'.
        """
        now = _utc_now_iso()
        norm = deal.normalized_company or normalize_company_name(deal.company_name)
        existing, match_kind = self._find_existing_deal(deal)

        if existing is None:
            cur = self.conn.execute(
                """
                INSERT INTO deals (
                    article_url, title, published_at, company_name, normalized_company,
                    source, sources_json, extra_urls_json, funding_stage, sector,
                    product_live, fit_score, why_it_fits, amount_raw, amount_usd_m,
                    valuation_raw, investors_json, city, summary, hiring_signal,
                    raw_body, website, domain, mx_provider, company_linkedin,
                    enriched_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    deal.article_url,
                    deal.title,
                    deal.published_at,
                    deal.company_name,
                    norm,
                    deal.source,
                    json.dumps([deal.source]),
                    json.dumps([]),
                    deal.funding_stage,
                    deal.sector,
                    1 if deal.product_live else 0,
                    deal.fit_score,
                    deal.why_it_fits,
                    deal.amount_raw,
                    deal.amount_usd_m,
                    deal.valuation_raw,
                    json.dumps(deal.investors),
                    deal.city,
                    deal.summary,
                    deal.hiring_signal,
                    deal.raw_body,
                    deal.website,
                    deal.domain,
                    deal.mx_provider,
                    deal.company_linkedin,
                    now if (deal.website or deal.domain) else None,
                    now,
                    now,
                ),
            )
            deal_id = int(cur.lastrowid)
            for contact in deal.contacts:
                self.upsert_contact(deal_id, contact)
            self.conn.commit()
            return deal_id, "created"

        deal_id = int(existing["id"])
        sources = json.loads(existing["sources_json"] or "[]")
        if deal.source not in sources:
            sources.append(deal.source)

        extra_urls = json.loads(existing["extra_urls_json"] or "[]")
        if deal.article_url != existing["article_url"] and deal.article_url not in extra_urls:
            extra_urls.append(deal.article_url)

        # Prefer known stage over 'undisclosed'
        best_stage = (
            deal.funding_stage
            if existing["funding_stage"] == "undisclosed" and deal.funding_stage != "undisclosed"
            else existing["funding_stage"]
        )
        # Prefer specific sector over 'General'
        best_sector = (
            deal.sector
            if existing["sector"] == "General" and deal.sector != "General"
            else existing["sector"]
        )
        # Merge investors preserving order
        old_inv = json.loads(existing["investors_json"] or "[]")
        merged_inv = list(dict.fromkeys([*old_inv, *deal.investors]))[:10]

        best_summary = (
            deal.summary if len(deal.summary) > len(existing["summary"] or "") else existing["summary"]
        )
        best_product_live = 1 if (existing["product_live"] or deal.product_live) else 0
        best_score = max(int(existing["fit_score"] or 0), int(deal.fit_score or 0))
        best_why = deal.why_it_fits if deal.fit_score >= int(existing["fit_score"] or 0) and deal.why_it_fits else existing["why_it_fits"]

        self.conn.execute(
            """
            UPDATE deals SET
                sources_json = ?,
                extra_urls_json = ?,
                funding_stage = ?,
                sector = ?,
                product_live = ?,
                fit_score = ?,
                why_it_fits = ?,
                amount_raw = COALESCE(amount_raw, ?),
                amount_usd_m = COALESCE(amount_usd_m, ?),
                valuation_raw = COALESCE(valuation_raw, ?),
                investors_json = ?,
                city = COALESCE(city, ?),
                summary = ?,
                hiring_signal = COALESCE(hiring_signal, ?),
                website = COALESCE(website, ?),
                domain = COALESCE(domain, ?),
                mx_provider = COALESCE(mx_provider, ?),
                company_linkedin = COALESCE(company_linkedin, ?),
                updated_at = ?
            WHERE id = ?
            """,
            (
                json.dumps(sources),
                json.dumps(extra_urls),
                best_stage,
                best_sector,
                best_product_live,
                best_score,
                best_why,
                deal.amount_raw,
                deal.amount_usd_m,
                deal.valuation_raw,
                json.dumps(merged_inv),
                deal.city,
                best_summary,
                deal.hiring_signal,
                deal.website,
                deal.domain,
                deal.mx_provider,
                deal.company_linkedin,
                now,
                deal_id,
            ),
        )
        for contact in deal.contacts:
            self.upsert_contact(deal_id, contact)
        self.conn.commit()
        return deal_id, ("deduped" if match_kind == "company" else "updated")

    def upsert_contact(self, deal_id: int, contact: ExtractedContact) -> int:
        now = _utc_now_iso()
        existing = self.conn.execute(
            "SELECT id, email, email_status, linkedin_url, candidate_emails_json FROM contacts WHERE deal_id = ? AND lower(name) = lower(?)",
            (deal_id, contact.name),
        ).fetchone()

        if existing is None:
            cur = self.conn.execute(
                """
                INSERT INTO contacts (
                    deal_id, name, role, linkedin_url, email,
                    candidate_emails_json, email_status, source,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    deal_id,
                    contact.name,
                    contact.role,
                    contact.linkedin_url,
                    contact.email,
                    json.dumps(contact.candidate_emails),
                    contact.email_status,
                    contact.source,
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid)

        rank = {
            "missing": 0,
            "inferred_no_mx": 1,
            "inferred_mx_ok": 2,
            "scraped": 3,
            "verified": 4,
        }
        old_rank = rank.get(existing["email_status"], 0)
        new_rank = rank.get(contact.email_status, 0)
        best_email = contact.email if new_rank >= old_rank and contact.email else existing["email"]
        best_status = contact.email_status if new_rank >= old_rank and contact.email else existing["email_status"]

        old_candidates = json.loads(existing["candidate_emails_json"] or "[]")
        merged_candidates = list(dict.fromkeys([*contact.candidate_emails, *old_candidates]))

        self.conn.execute(
            """
            UPDATE contacts SET
                role = COALESCE(?, role),
                linkedin_url = COALESCE(?, linkedin_url),
                email = ?,
                candidate_emails_json = ?,
                email_status = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                contact.role,
                contact.linkedin_url,
                best_email,
                json.dumps(merged_candidates),
                best_status,
                now,
                existing["id"],
            ),
        )
        return int(existing["id"])

    def update_deal_enrichment(
        self,
        deal_id: int,
        website: Optional[str],
        domain: Optional[str],
        mx_provider: Optional[str],
        company_linkedin: Optional[str],
        contacts: Iterable[ExtractedContact],
        fit_score: Optional[int] = None,
        why_it_fits: Optional[str] = None,
        product_live: Optional[bool] = None,
    ) -> None:
        now = _utc_now_iso()
        self.conn.execute(
            """
            UPDATE deals SET
                website = COALESCE(?, website),
                domain = COALESCE(?, domain),
                mx_provider = COALESCE(?, mx_provider),
                company_linkedin = COALESCE(?, company_linkedin),
                fit_score = COALESCE(?, fit_score),
                why_it_fits = COALESCE(?, why_it_fits),
                product_live = COALESCE(?, product_live),
                enriched_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                website,
                domain,
                mx_provider,
                company_linkedin,
                fit_score,
                why_it_fits,
                (1 if product_live else 0) if product_live is not None else None,
                now,
                now,
                deal_id,
            ),
        )
        for contact in contacts:
            self.upsert_contact(deal_id, contact)
        self.conn.commit()

    def update_deal_score(self, deal_id: int, fit_score: int, why_it_fits: str, sector: Optional[str] = None) -> None:
        now = _utc_now_iso()
        self.conn.execute(
            """
            UPDATE deals SET
                fit_score = ?,
                why_it_fits = ?,
                sector = COALESCE(?, sector),
                updated_at = ?
            WHERE id = ?
            """,
            (fit_score, why_it_fits, sector, now, deal_id),
        )
        self.conn.commit()

    def update_deal_status(
        self,
        deal_id: int,
        status: str,
        notes: Optional[str] = None,
        hook: Optional[str] = None,
        followup_days: int = 6,
    ) -> bool:
        now_dt = _utc_now()
        now = now_dt.isoformat(timespec="seconds")
        sent_at = now if status == "emailed" else None
        followup_due = (
            (now_dt + timedelta(days=followup_days)).isoformat(timespec="seconds")
            if status == "emailed"
            else None
        )

        cur = self.conn.execute(
            """
            UPDATE deals SET
                outreach_status = ?,
                sent_at = COALESCE(?, sent_at),
                followup_due = COALESCE(?, followup_due),
                notes = COALESCE(?, notes),
                personalization_hook = COALESCE(?, personalization_hook),
                updated_at = ?
            WHERE id = ?
            """,
            (status, sent_at, followup_due, notes, hook, now, deal_id),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def set_personalization_hook(self, deal_id: int, hook: str) -> bool:
        now = _utc_now_iso()
        cur = self.conn.execute(
            "UPDATE deals SET personalization_hook = ?, updated_at = ? WHERE id = ?",
            (hook.strip(), now, deal_id),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def set_deal_outcome(
        self, deal_id: int, outcome: str, notes: Optional[str] = None
    ) -> bool:
        now = _utc_now_iso()
        # Keep outreach_status consistent with outcome
        status_map = {
            "replied": "replied",
            "call": "interviewing",
            "skip": "skipped",
        }
        mapped_status = status_map.get(outcome)
        cur = self.conn.execute(
            """
            UPDATE deals SET
                outcome = ?,
                outreach_status = COALESCE(?, outreach_status),
                notes = COALESCE(?, notes),
                updated_at = ?
            WHERE id = ?
            """,
            (outcome, mapped_status, notes, now, deal_id),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def update_contact_status(
        self,
        contact_id: int,
        status: str,
        notes: Optional[str] = None,
        followup_days: int = 6,
        sent_at_override: Optional[str] = None,
    ) -> bool:
        now_dt = _utc_now()
        now = now_dt.isoformat(timespec="seconds")
        emailed_at: Optional[str] = None
        followup_due: Optional[str] = None
        if status == "sent":
            emailed_at = sent_at_override or now
            base_dt = _parse_iso(emailed_at) or now_dt
            followup_due = (base_dt + timedelta(days=followup_days)).isoformat(timespec="seconds")

        cur = self.conn.execute(
            """
            UPDATE contacts
            SET outreach_status = ?,
                emailed_at = COALESCE(?, emailed_at),
                followup_due = COALESCE(?, followup_due),
                outcome = CASE WHEN ? = 'replied' THEN 'replied' ELSE outcome END,
                notes = COALESCE(?, notes),
                updated_at = ?
            WHERE id = ?
            """,
            (status, emailed_at, followup_due, status, notes, now, contact_id),
        )
        if cur.rowcount > 0:
            row = self.conn.execute(
                "SELECT deal_id FROM contacts WHERE id = ?", (contact_id,)
            ).fetchone()
            if row:
                deal_id = int(row["deal_id"])
                if status == "sent":
                    self.conn.execute(
                        """
                        UPDATE deals SET
                            outreach_status = CASE
                                WHEN outreach_status IN ('new', 'shortlisted') THEN 'emailed'
                                ELSE outreach_status
                            END,
                            sent_at = COALESCE(sent_at, ?),
                            followup_due = COALESCE(followup_due, ?),
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (emailed_at, followup_due, now, deal_id),
                    )
                elif status == "replied":
                    self.conn.execute(
                        """
                        UPDATE deals SET
                            outreach_status = 'replied',
                            outcome = CASE WHEN outcome = 'none' THEN 'replied' ELSE outcome END,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (now, deal_id),
                    )
        self.conn.commit()
        return cur.rowcount > 0

    def get_due_followups(self, min_days: int = 6) -> list[dict[str, Any]]:
        """List deals marked sent/emailed >= min_days ago (or past followup_due) with no reply/outcome."""
        now_dt = _utc_now()
        cutoff_iso = (now_dt - timedelta(days=min_days)).isoformat(timespec="seconds")
        now_iso = now_dt.isoformat(timespec="seconds")

        rows = self.conn.execute(
            """
            SELECT d.*,
                   (SELECT COUNT(*) FROM contacts c WHERE c.deal_id = d.id AND c.outreach_status = 'sent') AS sent_contacts
            FROM deals d
            WHERE d.outreach_status = 'emailed'
              AND d.outcome = 'none'
              AND (
                  (d.sent_at IS NOT NULL AND d.sent_at <= ?)
                  OR (d.followup_due IS NOT NULL AND d.followup_due <= ?)
              )
            ORDER BY d.sent_at ASC, d.fit_score DESC
            """,
            (cutoff_iso, now_iso),
        ).fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            item = self._hydrate_deal_row(r)
            item["contacts"] = self.get_contacts_for_deal(item["id"])
            sent_dt = _parse_iso(item.get("sent_at"))
            item["days_since_sent"] = (now_dt - sent_dt).days if sent_dt else min_days
            results.append(item)
        return results

    def _hydrate_deal_row(self, row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["investors"] = json.loads(item.pop("investors_json", "[]") or "[]")
        item["sources"] = json.loads(item.pop("sources_json", '["entrackr"]') or '["entrackr"]')
        item["extra_urls"] = json.loads(item.pop("extra_urls_json", "[]") or "[]")
        item["product_live"] = bool(item.get("product_live", 0))
        return item

    def get_deal(self, deal_id: int) -> Optional[dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
        if row is None:
            return None
        deal = self._hydrate_deal_row(row)
        deal["contacts"] = self.get_contacts_for_deal(deal_id)
        return deal

    def get_contacts_for_deal(self, deal_id: int) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM contacts WHERE deal_id = ? ORDER BY id ASC", (deal_id,)
        ).fetchall()
        contacts: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["candidate_emails"] = json.loads(item.pop("candidate_emails_json") or "[]")
            contacts.append(item)
        return contacts

    def list_deals(
        self,
        stages: Optional[list[str]] = None,
        sources: Optional[list[str]] = None,
        status: Optional[str] = None,
        outcome: Optional[str] = None,
        search: Optional[str] = None,
        days: Optional[int] = None,
        unenriched_only: bool = False,
        order_by: str = "score",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if stages:
            placeholders = ",".join("?" for _ in stages)
            clauses.append(f"d.funding_stage IN ({placeholders})")
            params.extend(stages)

        if sources:
            placeholders = ",".join("?" for _ in sources)
            clauses.append(f"d.source IN ({placeholders})")
            params.extend(sources)

        if status:
            clauses.append("d.outreach_status = ?")
            params.append(status)

        if outcome:
            clauses.append("d.outcome = ?")
            params.append(outcome)

        if search:
            like = f"%{search}%"
            clauses.append(
                "(d.company_name LIKE ? OR d.title LIKE ? OR d.summary LIKE ? OR d.city LIKE ? OR d.sector LIKE ?)"
            )
            params.extend([like, like, like, like, like])

        if days is not None:
            cutoff_iso = (_utc_now() - timedelta(days=days)).isoformat(timespec="seconds")
            clauses.append("d.published_at >= ?")
            params.append(cutoff_iso)

        if unenriched_only:
            clauses.append("d.enriched_at IS NULL")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_sql = (
            "ORDER BY d.fit_score DESC, d.published_at DESC, d.id DESC"
            if order_by == "score"
            else "ORDER BY d.published_at DESC, d.fit_score DESC, d.id DESC"
        )

        sql = f"""
            SELECT d.*,
                   (SELECT COUNT(*) FROM contacts c WHERE c.deal_id = d.id) AS contact_count,
                   (SELECT COUNT(*) FROM contacts c WHERE c.deal_id = d.id AND c.email IS NOT NULL AND c.email != '' AND c.email_status != 'inferred_no_mx') AS safe_email_count,
                   (SELECT COUNT(*) FROM contacts c WHERE c.deal_id = d.id AND c.email IS NOT NULL AND c.email != '') AS email_count
            FROM deals d
            {where_sql}
            {order_sql}
            LIMIT ?
        """
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return [self._hydrate_deal_row(r) for r in rows]

    def get_stats(self) -> dict[str, Any]:
        total_deals = self.conn.execute("SELECT COUNT(*) FROM deals").fetchone()[0]
        enriched_deals = self.conn.execute(
            "SELECT COUNT(*) FROM deals WHERE enriched_at IS NOT NULL"
        ).fetchone()[0]
        total_contacts = self.conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
        safe_emails = self.conn.execute(
            "SELECT COUNT(*) FROM contacts WHERE email IS NOT NULL AND email != '' AND email_status != 'inferred_no_mx'"
        ).fetchone()[0]
        contacts_with_linkedin = self.conn.execute(
            "SELECT COUNT(*) FROM contacts WHERE linkedin_url IS NOT NULL AND linkedin_url != ''"
        ).fetchone()[0]
        due_followups = len(self.get_due_followups(min_days=6))

        stage_rows = self.conn.execute(
            "SELECT funding_stage, COUNT(*) as cnt FROM deals GROUP BY funding_stage ORDER BY cnt DESC"
        ).fetchall()
        status_rows = self.conn.execute(
            "SELECT outreach_status, COUNT(*) as cnt FROM deals GROUP BY outreach_status ORDER BY cnt DESC"
        ).fetchall()
        outcome_rows = self.conn.execute(
            "SELECT outcome, COUNT(*) as cnt FROM deals GROUP BY outcome ORDER BY cnt DESC"
        ).fetchall()

        # Reply / call rate by sector
        sector_rows = self.conn.execute(
            """
            SELECT sector,
                   COUNT(*) AS total,
                   SUM(CASE WHEN sent_at IS NOT NULL OR outreach_status IN ('emailed', 'replied', 'interviewing') THEN 1 ELSE 0 END) AS sent,
                   SUM(CASE WHEN outcome IN ('replied', 'call') THEN 1 ELSE 0 END) AS replied,
                   SUM(CASE WHEN outcome = 'call' THEN 1 ELSE 0 END) AS calls
            FROM deals
            GROUP BY sector
            ORDER BY total DESC
            """
        ).fetchall()

        # Reply / call rate by primary source
        source_rows = self.conn.execute(
            """
            SELECT source,
                   COUNT(*) AS total,
                   SUM(CASE WHEN sent_at IS NOT NULL OR outreach_status IN ('emailed', 'replied', 'interviewing') THEN 1 ELSE 0 END) AS sent,
                   SUM(CASE WHEN outcome IN ('replied', 'call') THEN 1 ELSE 0 END) AS replied,
                   SUM(CASE WHEN outcome = 'call' THEN 1 ELSE 0 END) AS calls
            FROM deals
            GROUP BY source
            ORDER BY total DESC
            """
        ).fetchall()

        def _rate_rows(rows: list[sqlite3.Row], key: str) -> list[dict[str, Any]]:
            out = []
            for r in rows:
                sent = int(r["sent"] or 0)
                replied = int(r["replied"] or 0)
                calls = int(r["calls"] or 0)
                out.append(
                    {
                        key: r[key],
                        "total": int(r["total"]),
                        "sent": sent,
                        "replied": replied,
                        "calls": calls,
                        "reply_rate": round((replied / sent) * 100, 1) if sent > 0 else 0.0,
                    }
                )
            return out

        return {
            "total_deals": total_deals,
            "enriched_deals": enriched_deals,
            "total_contacts": total_contacts,
            "safe_emails": safe_emails,
            "contacts_with_linkedin": contacts_with_linkedin,
            "due_followups": due_followups,
            "by_stage": {r["funding_stage"]: r["cnt"] for r in stage_rows},
            "by_status": {r["outreach_status"]: r["cnt"] for r in status_rows},
            "by_outcome": {r["outcome"]: r["cnt"] for r in outcome_rows},
            "by_sector": _rate_rows(sector_rows, "sector"),
            "by_source": _rate_rows(source_rows, "source"),
        }
