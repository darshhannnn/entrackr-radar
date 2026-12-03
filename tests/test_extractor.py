"""Unit tests for funding classification, stage parsing, company, and founder extraction."""

from entrackr_radar.enricher import _score_domain_candidate, generate_email_candidates
from entrackr_radar.extractor import (
    extract_amount,
    extract_company_name,
    extract_deal,
    extract_founders,
    extract_funding_stage,
    is_funding_article,
)
from entrackr_radar.models import RawArticle


def _make_article(title: str, body: str = "") -> RawArticle:
    return RawArticle(
        title=title,
        url="https://entrackr.com/snippets/example-123",
        published_at="2026-12-03T10:00:00+00:00",
        categories=["Snippets"],
        author="Test Author",
        description_html="",
        body_text=body,
    )


def test_funding_classification_filters_noise() -> None:
    assert is_funding_article(
        _make_article("RTP Global leads $3.5 Mn seed round in enterprise technology startup Isomorph")
    )
    assert is_funding_article(
        _make_article("VedaNova raises $200K in pre-seed round at $3 Mn valuation")
    )
    assert not is_funding_article(
        _make_article("Inflexor Ventures secures AIIB commitment for Rs 1,250 Cr Fund III")
    )
    assert not is_funding_article(
        _make_article("FirstCry-backed Swara Baby Products raises Rs 239.6 Cr from anchor investors ahead of IPO")
    )
    assert not is_funding_article(
        _make_article("Indian startup funding rebounds 26% to $857 Mn in November")
    )
    assert not is_funding_article(
        _make_article("Decoding: PowerUp Money founder retains 19.25% stake after Series A")
    )
    assert not is_funding_article(
        _make_article("Emversity acquires DFLY International")
    )


def test_company_name_extraction() -> None:
    assert (
        extract_company_name(
            "RTP Global leads $3.5 Mn seed round in enterprise technology startup Isomorph", ""
        )
        == "Isomorph"
    )
    assert (
        extract_company_name(
            "Deep-tech startup Anubal Fusion raises Rs 25 Cr led by Rainmatter, Speciale Invest", ""
        )
        == "Anubal Fusion"
    )
    assert (
        extract_company_name(
            "Exclusive: Simplismart set to raise $42 Mn led by Peak XV at $243 Mn valuation", ""
        )
        == "Simplismart"
    )
    assert (
        extract_company_name(
            "Navam Capital leads $3 Mn Series A round in NeuralGarage", ""
        )
        == "NeuralGarage"
    )
    assert (
        extract_company_name(
            "VedaNova raises $200K in pre-seed round at $3 Mn valuation", ""
        )
        == "VedaNova"
    )


def test_stage_ignores_competitor_paragraphs() -> None:
    body = (
        "Enterprise technology startup Isomorph has emerged from stealth and raised $3.5 million "
        "in a seed funding round led by RTP Global. The proceeds will be deployed towards expanding its team.\n\n"
        "Several Indian startups are attracting investor interest in this space. "
        "UnifyApps raised $50 million in a Series B round and Lyzr raised $8 million in a Series A round."
    )
    assert extract_funding_stage("RTP Global leads $3.5 Mn seed round in startup Isomorph", body) == "seed"

    body_sc = (
        "Generative AI startup Simplismart is set to raise Rs 396 crore or $42 million in a Series C round "
        "led by Peak XV."
    )
    assert (
        extract_funding_stage("Exclusive: Simplismart set to raise $42 Mn led by Peak XV", body_sc)
        == "series-c"
    )


def test_amount_extraction() -> None:
    raw, usd = extract_amount("VedaNova raises $200K in pre-seed round", "")
    assert raw == "$200K"
    assert usd == 0.2

    raw2, usd2 = extract_amount("Anubal Fusion raises Rs 25 Cr led by Rainmatter", "")
    assert raw2 == "Rs 25 Cr"
    assert usd2 is not None and 2.5 < usd2 < 3.5


def test_founder_extraction_and_hiring_signal() -> None:
    body = (
        "Enterprise technology startup Isomorph has emerged from stealth and raised $3.5 million "
        "in a seed funding round led by RTP Global, with participation from angel investors including "
        "Shaadi.com founder Anupam Mittal.\n\n"
        "The proceeds will be deployed towards expanding its team and strengthening its go-to-market presence.\n\n"
        "Co-founded just three months back by Saketh BSV and Pranay Reddy, Isomorph builds an enterprise platform."
    )
    art = _make_article(
        "RTP Global leads $3.5 Mn seed round in enterprise technology startup Isomorph", body
    )
    deal = extract_deal(art)
    names = [c.name for c in deal.contacts]
    assert "Saketh BSV" in names
    assert "Pranay Reddy" in names
    assert "Anupam Mittal" not in names
    assert deal.hiring_signal is not None
    assert "expanding its team" in deal.hiring_signal.lower()


def test_founder_extraction_strips_role_prefix() -> None:
    body = (
        "Founded in 2022 by former Oracle and Google engineers Amritanshu Jain and Devansh Ghatak, "
        "Simplismart develops AI infrastructure software."
    )
    contacts = extract_founders(body, "Simplismart")
    names = [c.name for c in contacts]
    assert names == ["Amritanshu Jain", "Devansh Ghatak"]


def test_email_candidate_generation() -> None:
    cands = generate_email_candidates("Saketh BSV", "isomorph.ai")
    assert cands[0] == "saketh@isomorph.ai"
    assert "saketh.bsv@isomorph.ai" in cands


def test_domain_scoring_rejects_news_sites() -> None:
    assert _score_domain_candidate(
        "theunicornmagazine.com", "Isomorph", "Isomorph raises $3.5M", "Isomorph news"
    ) < 0
    assert _score_domain_candidate(
        "isomorph.ai", "Isomorph", "Isomorph - Enterprise AI", "Isomorph platform"
    ) >= 100

