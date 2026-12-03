"""Domain discovery, founder LinkedIn lookup, website scraping, DNS MX check, and email finding."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

import dns.resolver
import httpx
from bs4 import BeautifulSoup
from ddgs import DDGS

from entrackr_radar.http_client import PoliteHTTPClient
from entrackr_radar.logging_config import get_logger
from entrackr_radar.models import ExtractedContact

logger = get_logger("entrackr_radar.enricher")

EXCLUDED_DOMAINS = {
    "entrackr.com",
    "inc42.com",
    "yourstory.com",
    "techcrunch.com",
    "vccircle.com",
    "crunchbase.com",
    "tracxn.com",
    "pitchbook.com",
    "cbinsights.com",
    "dealroom.co",
    "zaubacorp.com",
    "tofler.in",
    "thecompanycheck.com",
    "linkedin.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "facebook.com",
    "youtube.com",
    "wikipedia.org",
    "wikimedia.org",
    "economictimes.indiatimes.com",
    "indiatimes.com",
    "livemint.com",
    "moneycontrol.com",
    "business-standard.com",
    "thehindubusinessline.com",
    "financialexpress.com",
    "ndtv.com",
    "reuters.com",
    "bloomberg.com",
    "forbes.com",
    "forbesindia.com",
    "fortune.com",
    "angel.co",
    "wellfound.com",
    "glassdoor.com",
    "glassdoor.co.in",
    "ambitionbox.com",
    "naukri.com",
    "indeed.com",
    "g2.com",
    "capterra.com",
    "github.com",
    "medium.com",
    "substack.com",
    "reddit.com",
    "quora.com",
    "play.google.com",
    "apps.apple.com",
    "apple.com",
    "google.com",
    "bing.com",
    "duckduckgo.com",
    "yahoo.com",
    "msn.com",
    "prnewswire.com",
    "businesswire.com",
    "globenewswire.com",
    "newswire.com",
    "startupnews.fyi",
    "indianstartupnews.com",
    "startupstorymedia.com",
    "bwdisrupt.com",
    "exchange4media.com",
    "medianama.com",
    "thearcweb.com",
    "the-ken.com",
    "f6s.com",
    "signal.nfx.com",
    "ycombinator.com",
    "producthunt.com",
    "startuphub.ai",
    "thestartuplab.in",
    "tice.news",
    "startuppedia.in",
    "startuptalky.com",
    "vccircle.com",
    "techinasia.com",
    "dealstreetasia.com",
    "owler.com",
    "zoominfo.com",
    "rocketreach.co",
    "apollo.io",
    "lusha.com",
    "signalhire.com",
    "contactout.com",
    "clay.com",
}

JUNK_EMAIL_PREFIXES = (
    "noreply",
    "no-reply",
    "donotreply",
    "do-not-reply",
    "privacy",
    "legal",
    "abuse",
    "postmaster",
    "webmaster",
    "security",
    "dmarc",
    "mailer-daemon",
    "sentry",
    "unsubscribe",
    "billing",
    "invoices",
    "grievance",
    "compliance",
)

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,10}\b")


@dataclass
class EnrichmentResult:
    website: Optional[str]
    domain: Optional[str]
    mx_provider: Optional[str]
    company_linkedin: Optional[str]
    contacts: list[ExtractedContact]


def _normalize_domain(url_or_domain: str) -> Optional[str]:
    if not url_or_domain:
        return None
    raw = url_or_domain.strip()
    if "://" not in raw:
        raw = f"https://{raw}"
    try:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower().strip(".")
    except Exception:
        return None
    if host.startswith("www."):
        host = host[4:]
    if not host or "." not in host:
        return None
    return host


def _is_excluded_domain(domain: str) -> bool:
    if domain in EXCLUDED_DOMAINS:
        return True
    for excl in EXCLUDED_DOMAINS:
        if domain.endswith("." + excl):
            return True
    return False


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _search_web(query: str, max_results: int = 8) -> list[dict[str, str]]:
    for backend in ("yahoo", "google"):
        try:
            with DDGS(timeout=6) as ddgs:
                results = list(ddgs.text(query, max_results=max_results, backend=backend))
            if results:
                return [
                    {
                        "title": str(r.get("title", "")),
                        "href": str(r.get("href", "")),
                        "body": str(r.get("body", "")),
                    }
                    for r in results
                    if r.get("href")
                ]
        except Exception:
            continue
    return []


def _score_domain_candidate(domain: str, company_name: str, title: str, body: str) -> int:
    if _is_excluded_domain(domain):
        return -1000
    domain_root = _slugify(domain.split(".")[0])
    # Reject generic news/blog/magazine domains that write about startups
    news_tokens = ("news", "magazine", "times", "daily", "wire", "press", "journal", "insider", "post", "media", "herald", "tribune", "chronicle", "blog", "startup", "venture", "funding", "technews", "bizz", "bulletin", "monitor", "digest")
    comp_slug = _slugify(company_name)
    if any(tok in domain_root for tok in news_tokens) and not any(tok in comp_slug for tok in news_tokens):
        return -1000

    first_word_slug = _slugify(company_name.split()[0]) if company_name.split() else comp_slug

    score = 0
    matched_name = False
    if comp_slug and domain_root == comp_slug:
        score += 100
        matched_name = True
    elif comp_slug and (comp_slug in domain_root or domain_root in comp_slug) and len(domain_root) >= 3:
        score += 75
        matched_name = True
    elif first_word_slug and len(first_word_slug) >= 4 and first_word_slug in domain_root:
        score += 50
        matched_name = True
    elif first_word_slug and len(first_word_slug) == 3 and (domain_root == first_word_slug or domain_root.startswith(first_word_slug)):
        score += 45
        matched_name = True

    # Require the domain name itself to resemble the startup name
    if not matched_name:
        return -500

    if company_name.lower() in title.lower():
        score += 20
    if company_name.lower() in body.lower():
        score += 10

    # Slightly prefer common startup TLDs
    tld = domain.rsplit(".", 1)[-1]
    if tld in ("com", "ai", "io", "in", "co", "tech", "app", "dev", "xyz", "health", "life"):
        score += 10

    # Penalize deep subdomain blogs or docs unless no root exists
    if domain.count(".") >= 2 and not domain.endswith((".co.in", ".com.au", ".co.uk")):
        score -= 15

    return score


def discover_company_online(
    company_name: str,
    city: Optional[str] = None,
    founder_names: Optional[list[str]] = None,
    outbound_links: Optional[list[str]] = None,
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Find (website, domain, company_linkedin) for a startup."""
    website: Optional[str] = None
    domain: Optional[str] = None
    company_linkedin: Optional[str] = None

    # 1. Check if company_name itself is a domain (e.g. "Ripik.ai")
    if re.match(r"^[A-Za-z0-9\-]+\.(?:ai|io|com|in|co|app|tech|dev|xyz)$", company_name.strip(), re.I):
        dom = _normalize_domain(company_name.strip())
        if dom and not _is_excluded_domain(dom):
            domain = dom
            website = f"https://{dom}"

    # 2. Check outbound links from Entrackr article HTML
    if outbound_links:
        for link in outbound_links:
            dom = _normalize_domain(link)
            if not dom:
                continue
            if "linkedin.com/company/" in link.lower() and not company_linkedin:
                company_linkedin = link.split("?")[0]
            elif not _is_excluded_domain(dom) and not domain:
                if _score_domain_candidate(dom, company_name, "", "") >= 40:
                    domain = dom
                    website = f"https://{dom}"

    # 3. Web search for official website and LinkedIn company page
    results = _search_web(f"{company_name} official website", max_results=8)
    if not results and founder_names:
        results = _search_web(f"{company_name} {founder_names[0]} startup", max_results=8)

    best_score = 0
    best_domain: Optional[str] = None
    for r in results:
        href = r["href"]
        if "linkedin.com/company/" in href.lower() and not company_linkedin:
            company_linkedin = href.split("?")[0]
            continue
        dom = _normalize_domain(href)
        if not dom:
            continue
        sc = _score_domain_candidate(dom, company_name, r["title"], r["body"])
        if sc > best_score:
            best_score = sc
            best_domain = dom

    if not domain and best_domain and best_score >= 35:
        domain = best_domain
        website = f"https://{best_domain}"

    # Second targeted search with founder/city context if domain still not found
    if not domain:
        ctx = founder_names[0] if founder_names else (city or "India")
        results2 = _search_web(f"{company_name} {ctx} startup", max_results=8)
        best_score = 0
        best_domain = None
        for r in results2:
            href = r["href"]
            if "linkedin.com/company/" in href.lower() and not company_linkedin:
                company_linkedin = href.split("?")[0]
                continue
            dom = _normalize_domain(href)
            if not dom:
                continue
            sc = _score_domain_candidate(dom, company_name, r["title"], r["body"])
            if sc > best_score:
                best_score = sc
                best_domain = dom
        if best_domain and best_score >= 30:
            domain = best_domain
            website = f"https://{best_domain}"

    return website, domain, company_linkedin


def find_founder_linkedin(founder_name: str, company_name: str) -> Optional[str]:
    """Search for a founder's LinkedIn profile URL."""
    tokens = [t.lower() for t in re.split(r"\s+", founder_name.strip()) if len(t) >= 2]
    results = _search_web(f"{founder_name} {company_name} linkedin", max_results=6)
    for r in results:
        href = r["href"]
        if "linkedin.com/in/" not in href.lower():
            continue
        haystack = f"{href} {r['title']} {r['body']}".lower()
        matched = sum(1 for tok in tokens if tok in haystack)
        if matched >= min(2, len(tokens)):
            return href.split("?")[0]
    return None


def check_mx_records(domain: str, timeout: float = 4.0) -> Optional[str]:
    """Check DNS MX records for a domain and identify the mail provider."""
    if not domain:
        return None
    resolver = dns.resolver.Resolver()
    resolver.timeout = timeout
    resolver.lifetime = timeout
    try:
        answers = resolver.resolve(domain, "MX")
    except Exception:
        return None

    hosts = [str(r.exchange).lower().rstrip(".") for r in answers]
    if not hosts:
        return None
    joined = " ".join(hosts)
    if "google.com" in joined or "googlemail.com" in joined:
        return "Google Workspace"
    if "outlook.com" in joined or "protection.outlook.com" in joined:
        return "Microsoft 365"
    if "zoho." in joined:
        return "Zoho Mail"
    if "protonmail." in joined:
        return "Proton Mail"
    if "secureserver.net" in joined:
        return "GoDaddy Mail"
    if "amazonaws.com" in joined:
        return "Amazon SES"
    if "fastmail." in joined:
        return "Fastmail"
    if "improvmx." in joined or "cloudflare.net" in joined:
        return "Email Forwarding"
    return f"MX ({hosts[0]})"


def scrape_public_emails(
    domain: str,
    timeout: float = 5.0,
    http_client: Optional[PoliteHTTPClient] = None,
    use_cache: bool = True,
) -> list[str]:
    """Politely scrape publicly listed emails from a company's homepage and contact/careers pages."""
    if not domain:
        return []
    found: list[str] = []
    paths = ("", "/contact", "/careers")
    own_client = http_client is None
    client = http_client or PoliteHTTPClient(timeout=timeout)

    try:
        for path in paths:
            url = f"https://{domain}{path}"
            resp = client.get(url, cache_ttl=86400, use_cache=use_cache, timeout=timeout)
            if resp is None or resp.status_code >= 400:
                if path == "":
                    break
                continue
            content_type = resp.content_type.lower()
            if "text/html" not in content_type and "text/plain" not in content_type:
                continue

            soup = BeautifulSoup(resp.text, "html.parser")
            candidates: list[str] = []
            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                if href.lower().startswith("mailto:"):
                    email_part = href[7:].split("?")[0].strip()
                    candidates.append(email_part)
            candidates.extend(EMAIL_RE.findall(soup.get_text(" ")))

            for em in candidates:
                em_clean = em.strip().lower().strip(".,;:)")
                if "@" not in em_clean:
                    continue
                local, em_dom = em_clean.split("@", 1)
                if any(local.startswith(p) for p in JUNK_EMAIL_PREFIXES):
                    continue
                if em_clean.endswith((".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif", ".css", ".js")):
                    continue
                if em_dom == domain or em_dom.endswith("." + domain):
                    if em_clean not in found:
                        found.append(em_clean)
            if len(found) >= 5:
                break
    except Exception as exc:
        logger.warning("Email scrape error on %s: %s", domain, exc)
    finally:
        if own_client:
            client.close()
    return found


def generate_email_candidates(full_name: str, domain: str) -> list[str]:
    """Generate ranked probable startup founder email addresses."""
    if not full_name or not domain:
        return []
    parts = [re.sub(r"[^a-z]", "", p.lower()) for p in full_name.strip().split()]
    parts = [p for p in parts if p]
    if not parts:
        return []

    first = parts[0]
    last = parts[-1] if len(parts) >= 2 else ""

    candidates: list[str] = [f"{first}@{domain}"]
    if last:
        candidates.extend(
            [
                f"{first}.{last}@{domain}",
                f"{first}{last}@{domain}",
                f"{first[0]}{last}@{domain}",
                f"{first[0]}.{last}@{domain}",
            ]
        )
    return list(dict.fromkeys(candidates))


def _hunter_find_email(full_name: str, domain: str, api_key: str) -> Optional[str]:
    parts = full_name.strip().split()
    if len(parts) < 2 or not domain:
        return None
    try:
        resp = httpx.get(
            "https://api.hunter.io/v2/email-finder",
            params={
                "domain": domain,
                "first_name": parts[0],
                "last_name": parts[-1],
                "api_key": api_key,
            },
            timeout=10.0,
        )
        if resp.status_code != 200:
            return None
        data = resp.json().get("data") or {}
        email = data.get("email")
        score = int(data.get("score") or 0)
        if email and score >= 65:
            return str(email).lower()
    except Exception:
        return None
    return None


def _apollo_find_email(full_name: str, domain: str, api_key: str) -> tuple[Optional[str], Optional[str]]:
    parts = full_name.strip().split()
    if len(parts) < 2 or not domain:
        return None, None
    try:
        resp = httpx.post(
            "https://api.apollo.io/api/v1/people/match",
            headers={
                "Content-Type": "application/json",
                "Cache-Control": "no-cache",
                "X-Api-Key": api_key,
            },
            json={
                "first_name": parts[0],
                "last_name": parts[-1],
                "domain": domain,
                "reveal_personal_emails": False,
            },
            timeout=10.0,
        )
        if resp.status_code != 200:
            return None, None
        person = resp.json().get("person") or {}
        email = person.get("email")
        linkedin = person.get("linkedin_url")
        return (str(email).lower() if email else None, str(linkedin) if linkedin else None)
    except Exception:
        return None, None


def enrich_deal_contacts(
    company_name: str,
    city: Optional[str],
    contacts: list[ExtractedContact],
    outbound_links: Optional[list[str]] = None,
    existing_domain: Optional[str] = None,
    skip_linkedin: bool = False,
    http_client: Optional[PoliteHTTPClient] = None,
    use_cache: bool = True,
) -> EnrichmentResult:
    """Run full contact enrichment: domain -> MX -> website scrape -> LinkedIn -> email matching."""
    founder_names = [c.name for c in contacts if c.role != "Team / General"]

    website: Optional[str] = f"https://{existing_domain}" if existing_domain else None
    domain: Optional[str] = existing_domain
    company_linkedin: Optional[str] = None

    if not domain:
        try:
            website, domain, company_linkedin = discover_company_online(
                company_name=company_name,
                city=city,
                founder_names=founder_names,
                outbound_links=outbound_links,
            )
        except Exception as exc:
            logger.warning("Domain discovery failed for %s: %s", company_name, exc)

    mx_provider = check_mx_records(domain) if domain else None
    scraped_emails = (
        scrape_public_emails(domain, http_client=http_client, use_cache=use_cache)
        if domain
        else []
    )

    hunter_key = os.getenv("HUNTER_API_KEY", "").strip()
    apollo_key = os.getenv("APOLLO_API_KEY", "").strip()

    enriched_contacts: list[ExtractedContact] = []
    used_scraped: set[str] = set()

    for idx, contact in enumerate(contacts):
        linkedin_url = contact.linkedin_url
        if not linkedin_url and not skip_linkedin and contact.role != "Team / General" and idx < 3:
            linkedin_url = find_founder_linkedin(contact.name, company_name)

        email = contact.email
        email_status = contact.email_status
        candidates = generate_email_candidates(contact.name, domain) if domain else list(contact.candidate_emails)

        # 1. Optional Apollo lookup
        if apollo_key and domain and email_status != "verified":
            ap_email, ap_li = _apollo_find_email(contact.name, domain, apollo_key)
            if ap_li and not linkedin_url:
                linkedin_url = ap_li
            if ap_email:
                email = ap_email
                email_status = "verified"

        # 2. Optional Hunter.io lookup
        if hunter_key and domain and email_status != "verified":
            h_email = _hunter_find_email(contact.name, domain, hunter_key)
            if h_email:
                email = h_email
                email_status = "verified"

        # 3. Direct match against scraped company emails
        if email_status not in ("verified", "scraped") and scraped_emails:
            name_tokens = [re.sub(r"[^a-z]", "", t.lower()) for t in contact.name.split() if len(t) >= 3]
            for sem in scraped_emails:
                local = sem.split("@", 1)[0]
                if any(tok in local for tok in name_tokens):
                    email = sem
                    email_status = "scraped"
                    used_scraped.add(sem)
                    break

        # 4. Smart MX-backed pattern inference
        if email_status == "missing" and candidates:
            email = candidates[0]
            email_status = "inferred_mx_ok" if mx_provider else "inferred_no_mx"

        enriched_contacts.append(
            ExtractedContact(
                name=contact.name,
                role=contact.role,
                linkedin_url=linkedin_url,
                email=email,
                candidate_emails=candidates,
                email_status=email_status,
                source=contact.source,
            )
        )

    # Add general/hiring scraped emails (e.g., founders@, careers@, hello@) as a helpful fallback contact
    preferred_general = [
        e for e in scraped_emails
        if e not in used_scraped and any(
            e.startswith(p) for p in ("founders@", "founder@", "careers@", "hiring@", "jobs@", "hello@", "team@", "contact@", "info@")
        )
    ]
    if preferred_general:
        enriched_contacts.append(
            ExtractedContact(
                name=f"{company_name} Team",
                role="Team / General",
                linkedin_url=company_linkedin,
                email=preferred_general[0],
                candidate_emails=preferred_general,
                email_status="scraped",
                source="website",
            )
        )

    return EnrichmentResult(
        website=website,
        domain=domain,
        mx_provider=mx_provider,
        company_linkedin=company_linkedin,
        contacts=enriched_contacts,
    )
