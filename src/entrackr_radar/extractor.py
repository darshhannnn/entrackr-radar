"""Classify funding articles and extract structured startup, round, founder, and scoring info."""

from __future__ import annotations

import re
from typing import Optional

from entrackr_radar.models import ExtractedContact, ExtractedDeal, RawArticle, normalize_company_name
from entrackr_radar.scoring import detect_product_live, detect_sector, score_deal

# Approximate INR/USD rate used solely for rough USD sorting/filtering
INR_PER_USD = 85.0

POSITIVE_TITLE_PATTERNS = [
    re.compile(r"\braises?\s+(?:\$|rs\.?|inr|₹|over\s+|about\s+|nearly\s+|around\s+|usd|funding|capital|funds|seed|pre-seed|series|\d)", re.I),
    re.compile(r"\bset\s+to\s+raise\s+(?:\$|rs\.?|inr|₹|over\s+|funds|capital|\d)", re.I),
    re.compile(r"\bto\s+raise\s+(?:\$|rs\.?|inr|₹|over\s+|funds|capital|\d)", re.I),
    re.compile(r"\bleads\b.*(?:\$|rs\.?|inr|₹|\bround\b)", re.I),
    re.compile(r"\bbags\b.*(?:\$|rs\.?|inr|₹|mn|cr|k|funding|round)", re.I),
    re.compile(r"\bsecures\b.*(?:\$|rs\.?|inr|₹|mn|cr|k|funding|round)", re.I),
    re.compile(r"\bsnags\b.*(?:\$|rs\.?|inr|₹|mn|cr|k|funding|round)", re.I),
    re.compile(r"\bmops\s+up\b", re.I),
    re.compile(r"\bscoops\s+up\b", re.I),
    re.compile(r"\bnets\b.*(?:\$|rs\.?|inr|₹|mn|cr|k|funding|round)", re.I),
    re.compile(r"\bcloses\b.*(?:\$|rs\.?|inr|₹|mn|cr|k).*\bround\b", re.I),
    re.compile(r"\b(?:pre-seed|seed|pre-series\s*a|series\s*[a-f])\s*(?:round|funding)\b", re.I),
]

NEGATIVE_TITLE_PATTERNS = [
    re.compile(r"^\s*decoding\s*:", re.I),
    re.compile(r"\braise\s+(?:fears|concerns|questions|alarms|stakes|prices|tariffs|taxes|the\s+bar|eyebrows|doubts)\b", re.I),
    re.compile(r"\b(?:daily|weekly|monthly)\s+(?:roundup|funding)\b", re.I),
    re.compile(r"\bstartup\s+news\s+and\s+updates\b", re.I),
    re.compile(r"\bfund\s+(?:i|ii|iii|iv|v|vi|\d+)\b", re.I),
    re.compile(r"\b(?:maiden|venture|vc|debt|credit|growth)\s+fund\b", re.I),
    re.compile(r"\banchor\s+investors\b", re.I),
    re.compile(r"\b(?:drhp|rhp|ipo\s+papers|fresh\s+issue|ofs)\b", re.I),
    re.compile(r"\bconverts\s+into\s+public\b", re.I),
    re.compile(r"\bfunding\s+and\s+acquisitions\b", re.I),
    re.compile(r"\bstartup\s+funding\s+(?:rebounds|falls|drops|surges|hits|crosses)\b", re.I),
    re.compile(r"\bthis\s+week\s*\[", re.I),
    re.compile(r"\bacquires\b", re.I),
    re.compile(r"\bappoints\b", re.I),
    re.compile(r"\bposts\s+rs\b", re.I),
    re.compile(r"\brevenue\s+in\s+(?:fy|h1|h2|q[1-4])\b", re.I),
    re.compile(r"\bstruggles\s+to\s+close\b", re.I),
    re.compile(r"\bin\s+early\s+talks\s+for\s+funding\b", re.I),
    re.compile(r"\beyes\s+around\s+\w+\s+deals\b", re.I),
]

STAGE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("pre-seed", re.compile(r"\bpre[\s-]*seed\b", re.I)),
    ("pre-series-a", re.compile(r"\bpre[\s-]*series[\s-]*a\b", re.I)),
    ("seed", re.compile(r"\bseed\b|\bangel\s+(?:round|funding)\b", re.I)),
    ("series-a", re.compile(r"\bseries[\s-]*a\b", re.I)),
    ("series-b", re.compile(r"\b(?:pre[\s-]*)?series[\s-]*b\b", re.I)),
    ("series-c", re.compile(r"\b(?:pre[\s-]*)?series[\s-]*c\b", re.I)),
    (
        "series-d+",
        re.compile(
            r"\bseries[\s-]*[d-h]\b|\bpre[\s-]*ipo\b|\bahead\s+of\b.*\bipo\b|\blate[\s-]*stage\b",
            re.I,
        ),
    ),
    ("debt", re.compile(r"\b(?:venture\s+)?debt\s+(?:round|funding|financing|facility)\b", re.I)),
]

DESCRIPTOR_HEAD_WORDS = (
    r"(?:startup|platform|firm|company|maker|brand|app|provider|network|player|venture|"
    r"marketplace|aggregator|studio|labs?|solutions?|services?|tech|fintech|edtech|"
    r"healthtech|medtech|agritech|agrifood|deeptech|deep-tech|spacetech|climate-tech|"
    r"climatetech|insurtech|proptech|biotech|wealthtech|logitech|adtech|martech|"
    r"saas|ai|d2c|b2b|b2c|ev|nb|lender|neobank|broker|developer|operator|manufacturer|"
    r"retailer|chain|clinic|exchange|infra|infrastructure|software|hardware|robotics|"
    r"semiconductor|aerospace|mobility|logistics|healthcare|commerce|ecommerce|e-commerce|"
    r"payments?|cybersecurity|security|enterprise|consumer|gaming|media|travel|hospitality)"
)

KNOWN_CITIES = [
    "Bengaluru",
    "Bangalore",
    "Mumbai",
    "Gurugram",
    "Gurgaon",
    "New Delhi",
    "Delhi NCR",
    "Delhi",
    "Noida",
    "Greater Noida",
    "Hyderabad",
    "Pune",
    "Chennai",
    "Kolkata",
    "Ahmedabad",
    "Jaipur",
    "Mysuru",
    "Kochi",
    "Indore",
    "Chandigarh",
    "San Francisco",
    "New York",
]

HIRING_KEYWORDS = re.compile(
    r"\b(?:expanding\s+(?:its|the)\s+team|expand\s+(?:its|the)\s+team|"
    r"strengthen(?:ing)?\s+(?:its|the)\s+(?:\w+\s+)?team|"
    r"scale\s+(?:its|the)\s+(?:\w+\s+)?team|grow(?:ing)?\s+(?:its|the)\s+team|"
    r"hiring|talent\s+acquisition|recruit(?:ing|ment)|engineering\s+team|"
    r"product\s+and\s+engineering|headcount|onboard\s+(?:talent|engineers))\b",
    re.I,
)

ROLE_PREFIX_RE = re.compile(
    r"^(?:former\s+[A-Z][\w&.\-]*(?:\s*(?:,|and|&)\s*[A-Z][\w&.\-]*)*\s+"
    r"(?:engineers?|executives?|execs?|employees?|leaders?|veterans?|alumni|graduates?|scientists?|researchers?)\s+|"
    r"(?:IIT|IIM|BITS|NIT|ISB|Stanford|Harvard|MIT)(?:\s+[A-Z][a-z]+)?\s+"
    r"(?:alumni|graduates?|batchmates?)\s+|"
    r"(?:serial\s+entrepreneurs?|industry\s+veterans?|brothers?|sisters?|siblings?|"
    r"husband[\s-]wife\s+duo|duo|trio|engineers?|doctors?|researchers?|scientists?|"
    r"ex-[A-Z][\w.\-]*\s+(?:executives?|engineers?|leaders?))\s+)+",
    re.I,
)

NOT_PERSON_WORDS = {
    "the",
    "a",
    "an",
    "in",
    "on",
    "at",
    "of",
    "for",
    "to",
    "with",
    "from",
    "which",
    "that",
    "this",
    "its",
    "their",
    "his",
    "her",
    "company",
    "startup",
    "platform",
    "ventures",
    "capital",
    "partners",
    "fund",
    "group",
    "india",
    "global",
    "private",
    "limited",
    "inc",
    "llc",
    "technologies",
    "labs",
    "solutions",
    "services",
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
    "others",
    "team",
    "founders",
    "co-founders",
    "investors",
    "angels",
    "network",
    "xv",
    "asset",
    "alternate",
    "equity",
    "advisors",
    "management",
    "holdings",
    "foundation",
}


def _company_paragraphs(body: str, max_paragraphs: int = 8) -> list[str]:
    """Return paragraphs belonging to the target startup, stopping before competitor roundups."""
    if not body:
        return []
    paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
    relevant: list[str] = []
    for idx, para in enumerate(paragraphs[:max_paragraphs]):
        if idx >= 3 and re.search(
            r"\b(?:several\s+indian|competes?\s+with|other\s+startups|in\s+this\s+space|rivals?\s+include)\b",
            para,
            re.I,
        ):
            break
        relevant.append(para)
    return relevant


def is_funding_article(article: RawArticle) -> bool:
    """Return True if the article is a genuine startup funding round announcement."""
    title = article.title.strip()
    for neg in NEGATIVE_TITLE_PATTERNS:
        if neg.search(title):
            return False

    for pos in POSITIVE_TITLE_PATTERNS:
        if pos.search(title):
            return True

    lead = _first_sentences(article.body_text, 2)
    if re.search(
        r"\bhas\s+raised\s+(?:\$|rs\.?|inr|₹)|\braised\s+(?:\$|rs\.?|inr|₹)|\b(?:pre-seed|seed|series\s*[a-d])\s+(?:funding\s+)?round\b",
        lead,
        re.I,
    ):
        return True
    return False


def _first_sentences(text: str, count: int = 2) -> str:
    if not text:
        return ""
    flat = re.sub(r"\s+", " ", text).strip()
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z])", flat)
    return " ".join(parts[:count])


def _clean_company_candidate(raw: str) -> str:
    s = raw.strip(" :-–—|\"'‘’“”,.")
    s = re.sub(r"^(?:Exclusive|Breaking|Scoop|Update)\s*:\s*", "", s, flags=re.I)
    s = re.sub(r"^(?:[A-Z][\w.&'-]+-backed\s+)", "", s)
    s = re.sub(r"^(?:[A-Z][\w\s&'-]+-based\s+)", "", s)
    # Strip possessive founder intro e.g. "Former Nazara, Absolute Sports Execs’ Gaming Startup MetaMob"
    s = re.sub(r"^.*?[’']s?\s+", "", s) if ("startup " in s.lower() and ("’" in s or "'" in s)) else s

    m = re.search(
        rf"^(?:[\w&/\-,’']+\s+){{0,7}}{DESCRIPTOR_HEAD_WORDS}\s+([A-Z0-9][\w.&'\-]*(?:\s+[A-Z0-9][\w.&'\-]*){{0,3}})$",
        s,
        re.I,
    )
    if m:
        s = m.group(1).strip()

    s = re.sub(r"^(?:the|a|an)\s+", "", s, flags=re.I)
    return s.strip(" :-–—|\"'‘’“”,.")


def extract_company_name(
    title: str,
    body: str,
    keywords: Optional[list[str]] = None,
) -> str:
    clean_title = re.sub(r"^(?:Exclusive|Breaking|Scoop|Update)\s*:\s*", "", title.strip(), flags=re.I)

    # Pattern 1: "<Investor> leads $X ... round in [descriptor] <Company>"
    m_leads = re.search(
        r"\bleads\b.*?\bin\s+(.+?)(?:\s+at\s+|\s+for\s+|\s+to\s+|\s*;|\s*$)",
        clean_title,
        re.I,
    )
    if m_leads:
        cand = _clean_company_candidate(m_leads.group(1))
        if cand:
            return cand

    # Pattern 2: "[Descriptor] <Company> raises/bags/secures/snags/mops up..."
    m_raises = re.search(
        r"^(.+?)\s+(?:is\s+set\s+to\s+raise|set\s+to\s+raise|to\s+raise|raises|raised|bags|secures|snags|mops\s+up|scoops\s+up|nets|closes|lands)\b",
        clean_title,
        re.I,
    )
    if m_raises:
        cand = _clean_company_candidate(m_raises.group(1))
        if cand:
            return cand

    if keywords:
        for kw in keywords:
            if kw.lower() not in {"funding", "startup", "snippets", "exclusive", "news"}:
                return kw

    lead = _first_sentences(body, 1)
    m_body = re.search(
        r"^(.+?)\s+(?:has\s+emerged|has\s+raised|is\s+set\s+to\s+raise|raised)\b",
        lead,
        re.I,
    )
    if m_body:
        cand = _clean_company_candidate(m_body.group(1))
        if cand:
            return cand

    return clean_title.split(" ")[0]


def extract_funding_stage(title: str, body: str) -> str:
    """Extract normalized funding stage from title and lead sentences only."""
    lead = _first_sentences(body, 2)
    for scope in (title, lead):
        for stage_name, pattern in STAGE_PATTERNS:
            if pattern.search(scope):
                return stage_name
    return "undisclosed"


def extract_amount(title: str, body: str) -> tuple[Optional[str], Optional[float]]:
    """Extract raw funding amount string and approximate USD millions."""
    scopes = [title, _first_sentences(body, 1)]

    for scope in scopes:
        usd_match = re.search(
            r"\$\s*(\d+(?:,\d+)*(?:\.\d+)?)\s*(billion|bn|b|million|mn|m|thousand|k)?\b",
            scope,
            re.I,
        )
        if usd_match:
            num = float(usd_match.group(1).replace(",", ""))
            unit = (usd_match.group(2) or "").lower()
            if unit in ("billion", "bn", "b"):
                return f"${usd_match.group(1)} Bn", round(num * 1000.0, 3)
            if unit in ("million", "mn", "m"):
                return f"${usd_match.group(1)} Mn", round(num, 3)
            if unit in ("thousand", "k"):
                return f"${usd_match.group(1)}K", round(num / 1000.0, 3)
            if num >= 1000:
                return f"${usd_match.group(1)}", round(num / 1_000_000.0, 4)

        inr_match = re.search(
            r"(?:Rs\.?|INR|₹)\s*(\d+(?:,\d+)*(?:\.\d+)?)\s*(crore|cr|lakh|lakhs|million|mn)?\b",
            scope,
            re.I,
        )
        if inr_match:
            num = float(inr_match.group(1).replace(",", ""))
            unit = (inr_match.group(2) or "").lower()
            if unit in ("crore", "cr"):
                usd_m = (num * 10_000_000.0) / INR_PER_USD / 1_000_000.0
                return f"Rs {inr_match.group(1)} Cr", round(usd_m, 3)
            if unit in ("lakh", "lakhs"):
                usd_m = (num * 100_000.0) / INR_PER_USD / 1_000_000.0
                return f"Rs {inr_match.group(1)} Lakh", round(usd_m, 4)
            if unit in ("million", "mn"):
                usd_m = num / INR_PER_USD
                return f"Rs {inr_match.group(1)} Mn", round(usd_m, 3)

    return None, None


def extract_valuation(title: str, body: str) -> Optional[str]:
    scope = f"{title}. {_first_sentences(body, 4)}"
    m = re.search(
        r"(?:valuation\s+(?:of|stands\s+at|would\s+stand\s+at)|at\s+(?:a\s+)?(?:post-money\s+)?(?:valuation\s+of\s+)?)"
        r"((?:\$|Rs\.?|INR|₹)\s*\d+(?:,\d+)*(?:\.\d+)?\s*(?:billion|bn|million|mn|crore|cr|k)?)",
        scope,
        re.I,
    )
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    m2 = re.search(
        r"at\s+((?:\$|Rs\.?|INR|₹)\s*\d+(?:,\d+)*(?:\.\d+)?\s*(?:billion|bn|million|mn|crore|cr|k)?)\s+valuation",
        scope,
        re.I,
    )
    if m2:
        return re.sub(r"\s+", " ", m2.group(1)).strip()
    return None


def extract_investors(title: str, body: str) -> list[str]:
    lead = _first_sentences(body, 2)
    investors: list[str] = []

    m_title_lead = re.search(r"^(?:Exclusive\s*:\s*)?([A-Z][\w&.\-\s]{1,45}?)\s+leads\b", title.strip())
    if m_title_lead:
        investors.append(m_title_lead.group(1).strip())

    m_led = re.search(
        r"\bled\s+by\s+([^.;]+?)(?:,\s*with\s+participation\s+from\s+([^.;]+?))?(?:\.|;|\s+taking\b|\s+at\s+a\b|\s+to\s+(?:scale|expand|build))",
        lead,
        re.I,
    )
    if m_led:
        for grp in (m_led.group(1), m_led.group(2)):
            if not grp:
                continue
            cleaned = re.sub(
                r"\b(?:existing\s+investors?|new\s+investors?|angel\s+investors?|and\s+other\s+investors?|others|through\s+its.*)\b",
                "",
                grp,
                flags=re.I,
            )
            cleaned = re.sub(r"\bincluding\b.*", "", cleaned, flags=re.I)
            parts = re.split(r",\s*|\s+and\s+", cleaned)
            for p in parts:
                p = p.strip(" ,.;:-")
                p = re.sub(r"^(?:Mumbai|Bengaluru|Delhi|US|Singapore)-based\s+", "", p, flags=re.I)
                if 2 <= len(p) <= 50 and any(ch.isupper() for ch in p):
                    if p not in investors:
                        investors.append(p)

    if not investors:
        m_from = re.search(r"\bfrom\s+([A-Z][\w&.\-,\s]{1,60}?)(?:\s+at\b|\s+for\b|\s+to\b|$)", title)
        if m_from:
            for p in re.split(r",\s*|\s+and\s+", m_from.group(1)):
                p = p.strip(" ,.")
                if p and p.lower() != "others" and p not in investors:
                    investors.append(p)

    return investors[:8]


def extract_city(body: str) -> Optional[str]:
    own_text = "\n\n".join(_company_paragraphs(body, max_paragraphs=6))
    if not own_text:
        return None
    for city in KNOWN_CITIES:
        if re.search(
            rf"\b{re.escape(city)}-based\b|\b(?:based|headquartered)\s+in\s+{re.escape(city)}\b",
            own_text,
            re.I,
        ):
            return "Bengaluru" if city.lower() == "bangalore" else city
    early = "\n".join(_company_paragraphs(body, max_paragraphs=3))
    for city in KNOWN_CITIES:
        if re.search(rf"\b{re.escape(city)}\b", early):
            return "Bengaluru" if city.lower() == "bangalore" else city
    return None


def _is_valid_person_name(name: str) -> bool:
    tokens = [t for t in re.split(r"\s+", name.strip()) if t]
    if not (2 <= len(tokens) <= 4):
        return False
    lower_tokens = [t.lower().strip(".") for t in tokens]
    if any(t in NOT_PERSON_WORDS for t in lower_tokens):
        return False
    for t in tokens:
        if not re.match(r"^[A-Z][A-Za-z'.\-]*$", t):
            return False
    return True


def _split_founder_names(raw_clause: str) -> list[str]:
    clause = raw_clause.strip(" ,.;:()")
    clause = re.sub(r"\([^)]*\)", "", clause)
    clause = ROLE_PREFIX_RE.sub("", clause).strip(" ,")
    clause = re.sub(
        r"^(?:former\s+[\w&.\-\s]{2,40}?\s+(?:engineers?|executives?|execs?|leaders?|veterans?|alumni)\s+)",
        "",
        clause,
        flags=re.I,
    ).strip(" ,")

    parts = re.split(r",\s*(?:and\s+)?|\s+and\s+|\s*&\s*", clause)
    names: list[str] = []
    for part in parts:
        cand = ROLE_PREFIX_RE.sub("", part.strip(" ,.;:-")).strip()
        cand = re.sub(r"^(?:Dr\.?|Mr\.?|Ms\.?|Mrs\.?|Prof\.?)\s+", "", cand)
        cand = re.sub(
            r"\s+(?:as\s+)?(?:CEO|CTO|COO|CFO|CPO|MD|Founder|Co-founder).*$",
            "",
            cand,
            flags=re.I,
        ).strip()
        if _is_valid_person_name(cand) and cand not in names:
            names.append(cand)
    return names


def extract_founders(body: str, company_name: str) -> list[ExtractedContact]:
    """Extract founders/co-founders/CXOs of the target startup from the article body."""
    if not body:
        return []

    scope = " ".join(_company_paragraphs(body, max_paragraphs=9))
    found: dict[str, ExtractedContact] = {}
    first_comp_word = re.escape(company_name.split()[0]) if company_name.split() else ""

    # Pattern 1: "(Co-)?Founded [in 2022 / ...] by <Names>[,|.]"
    p_founded = re.compile(
        r"\b(?:co-?founded|founded|started|launched|set\s+up)\b"
        r"(?:[^.;]{0,70}?)\bby\s+"
        r"([^.;]+?)(?:,\s*(?:"
        + first_comp_word
        + r"|the\s+(?:startup|company|platform|firm|bengaluru|mumbai|delhi|gurugram|hyderabad|pune|chennai)|it\b|which\b)|\.|;|\s+in\s+\d{4}\b)",
        re.I,
    )
    for m in p_founded.finditer(scope):
        for name in _split_founder_names(m.group(1)):
            found.setdefault(name.lower(), ExtractedContact(name=name, role="Co-founder / Founder"))

    # Pattern 2: Fallback generic "(co-)founded ... by <Names>"
    p_founded_generic = re.compile(
        r"\b(?:co-?founded|founded)\b(?:[^.;]{0,55}?)\bby\s+([A-Z][^.;]{2,140}?)(?:,|\.|;|\s+aims?\b|\s+builds?\b|\s+operates?\b|\s+offers?\b|\s+develops?\b|\s+is\b|\s+in\s+\d{4}\b)",
        re.I,
    )
    if not found:
        for m in p_founded_generic.finditer(scope):
            for name in _split_founder_names(m.group(1)):
                found.setdefault(name.lower(), ExtractedContact(name=name, role="Co-founder / Founder"))

    # Pattern 3: "<Name>, Co-founder & CEO" / "<Name>, founder and CTO" / "Co-founder & CEO <Name>"
    role_pat = (
        r"(?i:(?:co-?founder|founder)(?:\s*(?:&|and|,)\s*(?:CEO|CTO|COO|CFO|CPO|MD|Managing\s+Director|Chief\s+\w+\s+Officer))?"
        r"|(?:CEO|CTO|COO|CPO)\s*(?:&|and)\s*(?:co-?founder|founder))"
    )
    # Keep name group case-sensitive so lowercase words like "said" are never captured
    p_name_then_role = re.compile(
        rf"\b([A-Z][a-z]+(?:\s+[A-Z][A-Za-z'.\-]+){{1,2}})\s*,\s*({role_pat})\b"
    )
    for m in p_name_then_role.finditer(scope):
        name = m.group(1).strip()
        role = re.sub(r"\s+", " ", m.group(2)).strip()
        prefix = scope[max(0, m.start() - 60) : m.start()]
        if re.search(r"\b(?:angel|investor|participat|partner|ventures|capital)\b", prefix, re.I):
            continue
        if _is_valid_person_name(name):
            key = name.lower()
            if key in found:
                found[key].role = role
            else:
                found[key] = ExtractedContact(name=name, role=role)

    p_role_then_name = re.compile(
        rf"\b({role_pat})\s+([A-Z][a-z]+(?:\s+[A-Z][A-Za-z'.\-]+){{1,2}})\b"
    )
    for m in p_role_then_name.finditer(scope):
        role = re.sub(r"\s+", " ", m.group(1)).strip()
        name = m.group(2).strip()
        prefix = scope[max(0, m.start() - 60) : m.start()]
        stripped_prefix = prefix.rstrip()
        # If immediately after a sentence boundary or start of text, it's safe
        at_sentence_start = not stripped_prefix or stripped_prefix[-1] in ".!?:;\"'"
        if not at_sentence_start:
            # Skip references to other companies' founders (e.g., "Shaadi.com founder Anupam Mittal", "Juspay founder Vimal Kumar")
            if re.search(r"(?:\.com|\.in|\.ai|angel|investor|participat|ventures|capital)\s*$", prefix, re.I):
                continue
            if re.search(r"\b[A-Z][\w.&'-]+\s+$", prefix) and not (
                first_comp_word and re.search(rf"\b{first_comp_word}\s+$", prefix, re.I)
            ):
                last_word = stripped_prefix.split()[-1].lower()
                if last_word not in {"said", "its", "the", "and", "with", "by", "including", "startup", "company"}:
                    continue
        if _is_valid_person_name(name):
            key = name.lower()
            if key in found:
                found[key].role = role
            else:
                found[key] = ExtractedContact(name=name, role=role)

    # Pattern 4: "<Company> ... led by founder/CEO <Name>" (requires explicit leadership title)
    if first_comp_word:
        p_led_by = re.compile(
            rf"\b{first_comp_word}\b[^.]{{0,80}}\b(?:led|headed)\s+by\s+"
            r"(founder|co-?founder|CEO|chief\s+executive|managing\s+director)\s+"
            r"([A-Z][a-z]+(?:\s+[A-Z][A-Za-z'.\-]+){1,2})",
            re.I,
        )
        for m in p_led_by.finditer(scope):
            role = m.group(1).strip()
            name = m.group(2).strip()
            if _is_valid_person_name(name):
                found.setdefault(name.lower(), ExtractedContact(name=name, role=role))

    return list(found.values())


def extract_hiring_signal(body: str) -> Optional[str]:
    if not body:
        return None
    flat = re.sub(r"\s+", " ", body).strip()
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", flat)
    for sent in sentences[:6]:
        if HIRING_KEYWORDS.search(sent):
            return sent.strip()
    return None


def extract_summary(body: str, company_name: str) -> str:
    """Build a crisp 2-sentence summary focusing on what the company builds & raises."""
    if not body:
        return ""
    flat = re.sub(r"\s+", " ", body).strip()
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", flat)
    selected: list[str] = []
    if sentences:
        selected.append(sentences[0])
    for sent in sentences[1:5]:
        if re.search(
            r"\b(?:builds?|develops?|operates?|offers?|provides?|enables?|platform|founded|co-founded)\b",
            sent,
            re.I,
        ):
            selected.append(sent)
            break
    if len(selected) == 1 and len(sentences) > 1:
        selected.append(sentences[1])
    return " ".join(selected).strip()


def extract_deal(
    article: RawArticle,
    keywords: Optional[list[str]] = None,
    target_keywords: Optional[list[str]] = None,
) -> ExtractedDeal:
    company_name = extract_company_name(article.title, article.body_text, keywords=keywords)
    funding_stage = extract_funding_stage(article.title, article.body_text)
    amount_raw, amount_usd_m = extract_amount(article.title, article.body_text)
    valuation_raw = extract_valuation(article.title, article.body_text)
    investors = extract_investors(article.title, article.body_text)
    city = extract_city(article.body_text)
    hiring_signal = extract_hiring_signal(article.body_text)
    summary = extract_summary(article.body_text, company_name)
    contacts = extract_founders(article.body_text, company_name)
    sector = detect_sector(article.title, article.body_text)
    product_live = detect_product_live(article.body_text)
    fit_score, why_it_fits = score_deal(
        title=article.title,
        body=article.body_text,
        published_at=article.published_at,
        funding_stage=funding_stage,
        amount_raw=amount_raw,
        amount_usd_m=amount_usd_m,
        sector=sector,
        hiring_signal=hiring_signal,
        product_live=product_live,
        target_keywords=target_keywords,
    )

    return ExtractedDeal(
        article_url=article.url,
        title=article.title,
        published_at=article.published_at,
        company_name=company_name,
        normalized_company=normalize_company_name(company_name),
        source=article.source,
        funding_stage=funding_stage,
        sector=sector,
        product_live=product_live,
        fit_score=fit_score,
        why_it_fits=why_it_fits,
        amount_raw=amount_raw,
        amount_usd_m=amount_usd_m,
        valuation_raw=valuation_raw,
        investors=investors,
        city=city,
        summary=summary,
        hiring_signal=hiring_signal,
        raw_body=article.body_text,
        contacts=contacts,
    )
