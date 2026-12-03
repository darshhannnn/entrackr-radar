"""SQLite persistence layer for deals and founder contacts."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from entrackr_radar.models import ExtractedContact, ExtractedDeal

DEFAULT_DB_PATH = Path("data/entrackr.db")


def get_db_path(custom_path: Optional[Path] = None) -> Path:
    if custom_path is not None:
        return custom_path
    env_path = os.getenv("ENTRACKR_DB_PATH")
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TrackerDB:
    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = get_db_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON;")
        self._init_schema()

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
                funding_stage TEXT NOT NULL,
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
                emailed_at TEXT,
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

    def deal_exists(self, article_url: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM deals WHERE article_url = ?", (article_url,)
        ).fetchone()
        return row is not None

    def upsert_deal(self, deal: ExtractedDeal) -> tuple[int, bool]:
        """Insert a deal if new, or refresh extracted metadata if existing.

        Returns (deal_id, created).
        """
        now = _utc_now()
        existing = self.conn.execute(
            "SELECT id, website, domain, mx_provider, company_linkedin, enriched_at FROM deals WHERE article_url = ?",
            (deal.article_url,),
        ).fetchone()

        if existing is None:
            cur = self.conn.execute(
                """
                INSERT INTO deals (
                    article_url, title, published_at, company_name, funding_stage,
                    amount_raw, amount_usd_m, valuation_raw, investors_json, city,
                    summary, hiring_signal, raw_body, website, domain, mx_provider,
                    company_linkedin, enriched_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    deal.article_url,
                    deal.title,
                    deal.published_at,
                    deal.company_name,
                    deal.funding_stage,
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
            return deal_id, True

        deal_id = int(existing["id"])
        self.conn.execute(
            """
            UPDATE deals SET
                title = ?,
                published_at = ?,
                company_name = ?,
                funding_stage = ?,
                amount_raw = COALESCE(?, amount_raw),
                amount_usd_m = COALESCE(?, amount_usd_m),
                valuation_raw = COALESCE(?, valuation_raw),
                investors_json = ?,
                city = COALESCE(?, city),
                summary = ?,
                hiring_signal = COALESCE(?, hiring_signal),
                website = COALESCE(?, website),
                domain = COALESCE(?, domain),
                mx_provider = COALESCE(?, mx_provider),
                company_linkedin = COALESCE(?, company_linkedin),
                updated_at = ?
            WHERE id = ?
            """,
            (
                deal.title,
                deal.published_at,
                deal.company_name,
                deal.funding_stage,
                deal.amount_raw,
                deal.amount_usd_m,
                deal.valuation_raw,
                json.dumps(deal.investors),
                deal.city,
                deal.summary,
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
        return deal_id, False

    def upsert_contact(self, deal_id: int, contact: ExtractedContact) -> int:
        now = _utc_now()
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

        # Keep higher-confidence email if already verified/scraped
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
    ) -> None:
        now = _utc_now()
        self.conn.execute(
            """
            UPDATE deals SET
                website = COALESCE(?, website),
                domain = COALESCE(?, domain),
                mx_provider = COALESCE(?, mx_provider),
                company_linkedin = COALESCE(?, company_linkedin),
                enriched_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (website, domain, mx_provider, company_linkedin, now, now, deal_id),
        )
        for contact in contacts:
            self.upsert_contact(deal_id, contact)
        self.conn.commit()

    def update_deal_status(
        self, deal_id: int, status: str, notes: Optional[str] = None
    ) -> bool:
        now = _utc_now()
        if notes is not None:
            cur = self.conn.execute(
                "UPDATE deals SET outreach_status = ?, notes = ?, updated_at = ? WHERE id = ?",
                (status, notes, now, deal_id),
            )
        else:
            cur = self.conn.execute(
                "UPDATE deals SET outreach_status = ?, updated_at = ? WHERE id = ?",
                (status, now, deal_id),
            )
        self.conn.commit()
        return cur.rowcount > 0

    def update_contact_status(
        self, contact_id: int, status: str, notes: Optional[str] = None
    ) -> bool:
        now = _utc_now()
        emailed_at = now if status == "sent" else None
        if notes is not None:
            cur = self.conn.execute(
                """
                UPDATE contacts
                SET outreach_status = ?, emailed_at = COALESCE(?, emailed_at), notes = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, emailed_at, notes, now, contact_id),
            )
        else:
            cur = self.conn.execute(
                """
                UPDATE contacts
                SET outreach_status = ?, emailed_at = COALESCE(?, emailed_at), updated_at = ?
                WHERE id = ?
                """,
                (status, emailed_at, now, contact_id),
            )
        self.conn.commit()
        return cur.rowcount > 0

    def get_deal(self, deal_id: int) -> Optional[dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
        if row is None:
            return None
        deal = dict(row)
        deal["investors"] = json.loads(deal.pop("investors_json") or "[]")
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
        status: Optional[str] = None,
        search: Optional[str] = None,
        days: Optional[int] = None,
        unenriched_only: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if stages:
            placeholders = ",".join("?" for _ in stages)
            clauses.append(f"funding_stage IN ({placeholders})")
            params.extend(stages)

        if status:
            clauses.append("outreach_status = ?")
            params.append(status)

        if search:
            like = f"%{search}%"
            clauses.append("(company_name LIKE ? OR title LIKE ? OR summary LIKE ? OR city LIKE ?)")
            params.extend([like, like, like, like])

        if days is not None:
            cutoff = datetime.now(timezone.utc).timestamp() - (days * 86400)
            cutoff_iso = datetime.fromtimestamp(cutoff, timezone.utc).isoformat(timespec="seconds")
            clauses.append("published_at >= ?")
            params.append(cutoff_iso)

        if unenriched_only:
            clauses.append("enriched_at IS NULL")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT d.*,
                   (SELECT COUNT(*) FROM contacts c WHERE c.deal_id = d.id) AS contact_count,
                   (SELECT COUNT(*) FROM contacts c WHERE c.deal_id = d.id AND c.email IS NOT NULL AND c.email != '') AS email_count
            FROM deals d
            {where_sql}
            ORDER BY d.published_at DESC, d.id DESC
            LIMIT ?
        """
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["investors"] = json.loads(item.pop("investors_json") or "[]")
            results.append(item)
        return results

    def get_stats(self) -> dict[str, Any]:
        total_deals = self.conn.execute("SELECT COUNT(*) FROM deals").fetchone()[0]
        enriched_deals = self.conn.execute(
            "SELECT COUNT(*) FROM deals WHERE enriched_at IS NOT NULL"
        ).fetchone()[0]
        total_contacts = self.conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
        contacts_with_email = self.conn.execute(
            "SELECT COUNT(*) FROM contacts WHERE email IS NOT NULL AND email != ''"
        ).fetchone()[0]
        contacts_with_linkedin = self.conn.execute(
            "SELECT COUNT(*) FROM contacts WHERE linkedin_url IS NOT NULL AND linkedin_url != ''"
        ).fetchone()[0]

        stage_rows = self.conn.execute(
            "SELECT funding_stage, COUNT(*) as cnt FROM deals GROUP BY funding_stage ORDER BY cnt DESC"
        ).fetchall()
        status_rows = self.conn.execute(
            "SELECT outreach_status, COUNT(*) as cnt FROM deals GROUP BY outreach_status ORDER BY cnt DESC"
        ).fetchall()
        return {
            "total_deals": total_deals,
            "enriched_deals": enriched_deals,
            "total_contacts": total_contacts,
            "contacts_with_email": contacts_with_email,
            "contacts_with_linkedin": contacts_with_linkedin,
            "by_stage": {r["funding_stage"]: r["cnt"] for r in stage_rows},
            "by_status": {r["outreach_status"]: r["cnt"] for r in status_rows},
        }
