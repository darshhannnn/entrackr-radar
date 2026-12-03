"""Comprehensive tests for dedupe, stage filtering, scoring, follow-ups, outcomes, export safety, and HTTP client."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.robotparser import RobotFileParser

from entrackr_radar.db import TrackerDB
from entrackr_radar.exporter import export_leads_csv
from entrackr_radar.extractor import extract_deal, extract_founders, is_funding_article
from entrackr_radar.http_client import CachedResponse, PoliteHTTPClient
from entrackr_radar.models import (
    DEFAULT_STAGES,
    ExtractedContact,
    ExtractedDeal,
    RawArticle,
    normalize_company_name,
)
from entrackr_radar.scoring import score_deal


def _art(
    title: str,
    body: str,
    url: str = "https://entrackr.com/snippets/test-1",
    source: str = "entrackr",
    published_at: str = "2026-12-03T10:00:00+00:00",
) -> RawArticle:
    return RawArticle(
        title=title,
        url=url,
        published_at=published_at,
        categories=["Funding"],
        author="Reporter",
        description_html="",
        body_text=body,
        source=source,
    )


def test_default_stages_are_pre_seed_and_seed_only() -> None:
    assert DEFAULT_STAGES == ("pre-seed", "seed")


def test_non_funding_raise_phrases_filtered_out() -> None:
    assert not is_funding_article(
        _art("AI math breakthroughs raise fears of cracking encryption", "")
    )
    assert not is_funding_article(
        _art("Startup news and updates: Daily roundup (December 3, 2026)", "")
    )
    assert not is_funding_article(
        _art("OpenAI struggles to close $20 billion fundraise as investor doubts grow", "")
    )
    assert is_funding_article(
        _art("Exclusive: Former Nazara, Absolute Sports Execs’ Gaming Startup MetaMob Raises $5.7 Mn", "")
    )
    assert is_funding_article(
        _art("Anubal Fusion Bags ₹25 Cr To Advance Nuclear Fusion R&D", "")
    )


def test_founder_extraction_titles_multiple_and_missing() -> None:
    body_titles = (
        "Isomorph raised $3.5 million in seed funding. "
        "\"We are hiring engineers rapidly,\" said Saketh BSV, Co-founder & CEO. "
        "Co-founder and CTO Pranay Reddy leads infrastructure."
    )
    contacts = extract_founders(body_titles, "Isomorph")
    by_name = {c.name: c.role for c in contacts}
    assert "Saketh BSV" in by_name
    assert "CEO" in by_name["Saketh BSV"]
    assert "Pranay Reddy" in by_name
    assert "CTO" in by_name["Pranay Reddy"]

    # Missing founders returns empty list cleanly without crashing
    body_missing = "Rangsons Aerospace raised Rs 170 crore from ValueQuest Tristar Fund."
    assert extract_founders(body_missing, "Rangsons Aerospace") == []


def test_cross_source_dedupe_and_idempotent_rerun(tmp_path: Path) -> None:
    db_file = tmp_path / "test.db"
    with TrackerDB(db_file) as db:
        art_entrackr = _art(
            title="Deep-tech startup Anubal Fusion raises Rs 25 Cr led by Rainmatter",
            body="Bengaluru-based Anubal Fusion raised Rs 25 crore. Founded by Pravin Kini and Mukul Jain.",
            url="https://entrackr.com/snippets/anubal-1",
            source="entrackr",
        )
        art_inc42 = _art(
            title="Anubal Fusion Technologies Bags ₹25 Cr in Seed Round",
            body="Anubal Fusion Technologies raised Rs 25 crore in a seed round to expand its engineering team.",
            url="https://inc42.com/buzz/anubal-fusion-bags-25-cr/",
            source="inc42",
        )

        deal1 = extract_deal(art_entrackr)
        id1, act1 = db.upsert_deal(deal1)
        assert act1 == "created"

        # Re-running the exact same URL must not create a duplicate
        id1_again, act1_again = db.upsert_deal(deal1)
        assert id1_again == id1
        assert act1_again == "updated"

        # Second source reporting the same company within 30 days merges into id1
        deal2 = extract_deal(art_inc42)
        assert normalize_company_name("Anubal Fusion") == normalize_company_name("Anubal Fusion Technologies")
        id2, act2 = db.upsert_deal(deal2)
        assert id2 == id1
        assert act2 == "deduped"

        merged = db.get_deal(id1)
        assert merged is not None
        assert set(merged["sources"]) == {"entrackr", "inc42"}
        # Stage upgraded from undisclosed -> seed from second source
        assert merged["funding_stage"] == "seed"
        assert len(db.list_deals(limit=50)) == 1


def test_scoring_why_it_fits_and_top_ordering(tmp_path: Path) -> None:
    now = datetime(2026, 12, 3, 18, 0, 0, tzinfo=timezone.utc)
    hot_score, hot_why = score_deal(
        title="Isomorph raises $3.5 Mn seed round",
        body="Enterprise AI startup Isomorph has gone live with 10 enterprises and is expanding its team.",
        published_at=(now - timedelta(hours=6)).isoformat(),
        funding_stage="seed",
        amount_raw="$3.5 Mn",
        amount_usd_m=3.5,
        sector="AI/SaaS",
        hiring_signal="The proceeds will be deployed towards expanding its team.",
        product_live=True,
        now=now,
    )
    cold_score, cold_why = score_deal(
        title="Legacy Co raises $50 Mn Series C",
        body="Legacy Co operates retail outlets.",
        published_at=(now - timedelta(days=15)).isoformat(),
        funding_stage="series-c",
        amount_raw="$50 Mn",
        amount_usd_m=50.0,
        sector="General",
        hiring_signal=None,
        product_live=False,
        now=now,
    )
    assert hot_score >= 90
    assert hot_score > cold_score + 50
    assert "AI/SaaS" in hot_why
    assert "$3.5 Mn seed" in hot_why
    assert "today" in hot_why
    assert "hiring" in hot_why
    assert "product live" in hot_why

    db_file = tmp_path / "score.db"
    with TrackerDB(db_file) as db:
        db.upsert_deal(
            ExtractedDeal(
                article_url="https://entrackr.com/1",
                title="Low Score Seed",
                published_at=now.isoformat(),
                company_name="LowCo",
                funding_stage="seed",
                fit_score=40,
                why_it_fits="General, seed",
            )
        )
        db.upsert_deal(
            ExtractedDeal(
                article_url="https://entrackr.com/2",
                title="High Score Seed",
                published_at=now.isoformat(),
                company_name="HighCo",
                funding_stage="seed",
                fit_score=95,
                why_it_fits="AI/SaaS, $3.5 Mn seed, today, hiring",
            )
        )
        db.upsert_deal(
            ExtractedDeal(
                article_url="https://entrackr.com/3",
                title="Series B Deal",
                published_at=now.isoformat(),
                company_name="LateCo",
                funding_stage="series-b",
                fit_score=99,
                why_it_fits="Late stage",
            )
        )

        # Stage filter (pre-seed, seed) + top 1 returns HighCo, never LateCo
        top1 = db.list_deals(stages=list(DEFAULT_STAGES), order_by="score", limit=1)
        assert len(top1) == 1
        assert top1[0]["company_name"] == "HighCo"


def test_export_excludes_inferred_no_mx_by_default(tmp_path: Path) -> None:
    db_file = tmp_path / "export.db"
    with TrackerDB(db_file) as db:
        deal_id, _ = db.upsert_deal(
            ExtractedDeal(
                article_url="https://entrackr.com/exp-1",
                title="Mixed MX Startup raises $1M seed",
                published_at="2026-12-03T10:00:00+00:00",
                company_name="MixedCo",
                funding_stage="seed",
                fit_score=80,
                why_it_fits="AI/SaaS, $1M seed, today",
                contacts=[
                    ExtractedContact(
                        name="Good Founder",
                        email="good@mixedco.ai",
                        email_status="inferred_mx_ok",
                    ),
                    ExtractedContact(
                        name="Dead Domain Founder",
                        email="dead@deadco.life",
                        email_status="inferred_no_mx",
                    ),
                ],
            )
        )
        assert deal_id > 0

        safe_csv = tmp_path / "safe.csv"
        _, _, row_cnt, excl = export_leads_csv(db, out_path=safe_csv, stages=["seed"], include_no_mx=False)
        assert excl == 1
        assert row_cnt == 1
        rows = list(csv.DictReader(safe_csv.open(encoding="utf-8-sig")))
        assert [r["primary_email"] for r in rows] == ["good@mixedco.ai"]

        all_csv = tmp_path / "all.csv"
        _, _, row_cnt_all, excl_all = export_leads_csv(db, out_path=all_csv, stages=["seed"], include_no_mx=True)
        assert excl_all == 0
        assert row_cnt_all == 2


def test_followups_hooks_and_outcome_stats(tmp_path: Path) -> None:
    db_file = tmp_path / "crm.db"
    with TrackerDB(db_file) as db:
        d1, _ = db.upsert_deal(
            ExtractedDeal(
                article_url="https://entrackr.com/f1",
                title="FollowupCo raises $2M seed",
                published_at="2026-11-20T10:00:00+00:00",
                company_name="FollowupCo",
                source="entrackr",
                sector="AI/SaaS",
                funding_stage="seed",
                contacts=[ExtractedContact(name="Alice Rao", email="alice@followup.ai", email_status="inferred_mx_ok")],
            )
        )
        d2, _ = db.upsert_deal(
            ExtractedDeal(
                article_url="https://inc42.com/f2",
                title="RepliedCo raises $3M seed",
                published_at="2026-11-20T10:00:00+00:00",
                company_name="RepliedCo",
                source="inc42",
                sector="AI/SaaS",
                funding_stage="seed",
                contacts=[ExtractedContact(name="Bob Sen", email="bob@replied.ai", email_status="verified")],
            )
        )

        # Save personalization hook
        assert db.set_personalization_hook(d1, "Loved your open-source agent runtime")
        assert db.get_deal(d1)["personalization_hook"] == "Loved your open-source agent runtime"

        # Mark both sent 8 days ago
        eight_days_ago = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat(timespec="seconds")
        c1 = db.get_contacts_for_deal(d1)[0]["id"]
        c2 = db.get_contacts_for_deal(d2)[0]["id"]
        db.update_contact_status(c1, "sent", followup_days=6, sent_at_override=eight_days_ago)
        db.update_contact_status(c2, "sent", followup_days=6, sent_at_override=eight_days_ago)

        # Mark d2 as 'call' outcome -> only d1 should appear in due follow-ups!
        db.set_deal_outcome(d2, "call", notes="Booked 20m chat")
        due = db.get_due_followups(min_days=6)
        assert [d["company_name"] for d in due] == ["FollowupCo"]

        # Stats should show 50% reply rate for AI/SaaS (1 call out of 2 sent) and 100% for inc42
        stats = db.get_stats()
        ai_stat = next(r for r in stats["by_sector"] if r["sector"] == "AI/SaaS")
        assert ai_stat["sent"] == 2
        assert ai_stat["replied"] == 1
        assert ai_stat["calls"] == 1
        assert ai_stat["reply_rate"] == 50.0

        inc42_stat = next(r for r in stats["by_source"] if r["source"] == "inc42")
        assert inc42_stat["reply_rate"] == 100.0


def test_http_client_robots_and_cache(tmp_path: Path) -> None:
    with PoliteHTTPClient(cache_dir=tmp_path / "cache", min_delay_sec=0.0) as client:
        # Inject a robots.txt rule disallowing /private/
        rp = RobotFileParser()
        rp.parse(["User-agent: *", "Disallow: /private/"])
        client._robots_parsers["https://example.com"] = rp

        assert client.is_allowed("https://example.com/public")
        assert not client.is_allowed("https://example.com/private/secret")
        assert client.get("https://example.com/private/secret") is None

        # Verify disk response cache hit works without network
        cached = CachedResponse(
            url="https://example.com/public",
            status_code=200,
            content_type="text/html",
            text="<html>ok</html>",
        )
        client._write_http_cache(cached)
        hit = client.get("https://example.com/public", cache_ttl=3600, use_cache=True)
        assert hit is not None
        assert hit.from_cache is True
        assert hit.text == "<html>ok</html>"


def test_dashboard_http_api(tmp_path: Path) -> None:
    import json
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    from entrackr_radar.dashboard import make_handler

    db_file = tmp_path / "dash.db"
    with TrackerDB(db_file) as db:
        deal_id, _ = db.upsert_deal(
            ExtractedDeal(
                article_url="https://entrackr.com/dash-1",
                title="DashCo raises $2M seed",
                published_at="2026-12-03T10:00:00+00:00",
                company_name="DashCo",
                funding_stage="seed",
                fit_score=92,
                why_it_fits="AI/SaaS, $2M seed, today",
                contacts=[ExtractedContact(name="Jane Doe", email="jane@dash.ai", email_status="inferred_mx_ok")],
            )
        )

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(db_file))
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/data", timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
        assert len(data["deals"]) == 1
        assert data["deals"][0]["company_name"] == "DashCo"

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/deals/{deal_id}/hook",
            data=json.dumps({"hook": "Loved the launch"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            assert json.loads(r.read().decode("utf-8"))["ok"] is True

        with TrackerDB(db_file) as db:
            assert db.get_deal(deal_id)["personalization_hook"] == "Loved the launch"
    finally:
        server.shutdown()
        server.server_close()

