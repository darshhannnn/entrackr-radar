"""Typer CLI for Entrackr Radar — multi-source funding tracker, scorer, enricher, and outreach CRM."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from entrackr_radar.dashboard import run_dashboard_server
from entrackr_radar.db import TrackerDB
from entrackr_radar.enricher import enrich_deal_contacts
from entrackr_radar.exporter import export_leads_csv
from entrackr_radar.extractor import extract_deal, is_funding_article
from entrackr_radar.http_client import PoliteHTTPClient
from entrackr_radar.logging_config import configure_logging, get_logger
from entrackr_radar.models import (
    CONTACT_STATUSES,
    DEAL_STATUSES,
    DEFAULT_STAGES,
    OUTCOMES,
    VALID_SOURCES,
    VALID_STAGES,
    ExtractedContact,
)
from entrackr_radar.scoring import detect_product_live, score_deal
from entrackr_radar.scraper import extract_outbound_links_from_html, fetch_all_sources

load_dotenv()

app = typer.Typer(
    name="entrackr",
    help="Multi-source startup funding scraper (Entrackr, Inc42, YourStory, ET Tech), scorer, enricher, and outreach tracker.",
    no_args_is_help=True,
)
console = Console()
logger = get_logger("entrackr_radar.cli")


@app.callback()
def _init_cli() -> None:
    configure_logging()


def _parse_stages(stages_str: Optional[str], all_stages: bool = False) -> Optional[list[str]]:
    if all_stages:
        return None
    if not stages_str:
        return list(DEFAULT_STAGES)
    if stages_str.strip().lower() == "all":
        return None
    stages = [s.strip().lower() for s in stages_str.split(",") if s.strip()]
    invalid = [s for s in stages if s not in VALID_STAGES]
    if invalid:
        console.print(
            f"[red]Invalid stage(s): {', '.join(invalid)}[/red]. "
            f"Valid options: {', '.join(VALID_STAGES)}"
        )
        raise typer.Exit(code=1)
    return stages


def _parse_sources(sources_str: str) -> list[str]:
    if sources_str.strip().lower() == "all":
        return list(VALID_SOURCES)
    sources = [s.strip().lower() for s in sources_str.split(",") if s.strip()]
    invalid = [s for s in sources if s not in VALID_SOURCES]
    if invalid:
        console.print(
            f"[red]Invalid source(s): {', '.join(invalid)}[/red]. "
            f"Valid options: {', '.join(VALID_SOURCES)}"
        )
        raise typer.Exit(code=1)
    return sources


@app.command()
def sync(
    sources: str = typer.Option(
        ",".join(VALID_SOURCES),
        "--sources",
        help="Comma-separated RSS sources (entrackr,inc42,yourstory,ettech).",
    ),
    stages: str = typer.Option(
        ",".join(DEFAULT_STAGES),
        "--stages",
        "-s",
        help="Comma-separated stages to enrich/export (default: pre-seed,seed; or 'all').",
    ),
    include_undisclosed: bool = typer.Option(
        False,
        "--include-undisclosed",
        help="Also include undisclosed-stage rounds when enriching/exporting.",
    ),
    top: Optional[int] = typer.Option(
        None,
        "--top",
        help="Cap exported leads to top N by fit score (e.g. --top 20).",
    ),
    enrich: bool = typer.Option(
        True,
        "--enrich/--no-enrich",
        help="Discover domains, founder LinkedIns, DNS MX records, and emails.",
    ),
    skip_linkedin: bool = typer.Option(
        False,
        "--skip-linkedin",
        help="Skip founder LinkedIn searches for faster enrichment.",
    ),
    export: bool = typer.Option(
        True,
        "--export/--no-export",
        help="Automatically export matching leads to CSV after syncing.",
    ),
    include_no_mx: bool = typer.Option(
        False,
        "--include-no-mx",
        help="Include inferred_no_mx emails in CSV export (excluded by default to protect sender reputation).",
    ),
    no_cache: bool = typer.Option(
        False,
        "--no-cache",
        help="Bypass local HTTP response cache and fetch fresh pages.",
    ),
    out: Optional[Path] = typer.Option(
        None,
        "--out",
        "-o",
        help="Custom CSV output path (defaults to exports/entrackr_leads_YYYY-MM-DD.csv).",
    ),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Fetch funding stories from configured RSS feeds, dedupe, score, enrich contacts, and export CSV."""
    source_list = _parse_sources(sources)
    target_stages = _parse_stages(stages)
    if target_stages is not None and include_undisclosed and "undisclosed" not in target_stages:
        target_stages.append("undisclosed")

    logger.info(
        "Starting sync: sources=%s stages=%s enrich=%s use_cache=%s",
        source_list,
        target_stages or "all",
        enrich,
        not no_cache,
    )

    with PoliteHTTPClient() as http_client:
        console.print(f"Fetching RSS feeds from: [bold cyan]{', '.join(source_list)}[/bold cyan]...")
        articles, src_counts = fetch_all_sources(
            source_list, http_client=http_client, use_cache=not no_cache
        )
        counts_str = ", ".join(f"{k}={v}" for k, v in src_counts.items())
        console.print(f"Fetched [bold]{len(articles)}[/bold] RSS items ({counts_str}).")

        funding_articles = [a for a in articles if is_funding_article(a)]
        console.print(
            f"Classified [bold cyan]{len(funding_articles)}[/bold cyan] startup funding announcements."
        )

        created_cnt = 0
        deduped_cnt = 0
        updated_cnt = 0
        error_cnt = 0
        matched_stage_ids: list[tuple[int, list[str]]] = []
        seen_ids: set[int] = set()

        with TrackerDB(db_path) as db:
            for art in funding_articles:
                try:
                    deal = extract_deal(art)
                    deal_id, action = db.upsert_deal(deal)
                    if action == "created":
                        created_cnt += 1
                    elif action == "deduped":
                        deduped_cnt += 1
                    else:
                        updated_cnt += 1

                    row = db.get_deal(deal_id)
                    if row is None:
                        continue
                    stage_ok = target_stages is None or row["funding_stage"] in target_stages
                    if stage_ok and row.get("enriched_at") is None and deal_id not in seen_ids:
                        seen_ids.add(deal_id)
                        links = extract_outbound_links_from_html(art.description_html)
                        matched_stage_ids.append((deal_id, links))
                except Exception as exc:
                    error_cnt += 1
                    logger.exception("Failed processing article %s: %s", art.url, exc)
                    console.print(f"[yellow]Warning: skipped article due to error ({art.title[:60]}): {exc}[/yellow]")
                    continue

            console.print(
                f"Saved to [bold]{db.db_path}[/bold]: "
                f"[green]{created_cnt} new[/green], "
                f"[cyan]{deduped_cnt} cross-source deduped[/cyan], "
                f"{updated_cnt} refreshed"
                + (f", [red]{error_cnt} errors[/red]" if error_cnt else "")
                + "."
            )

            if enrich and matched_stage_ids:
                console.print(
                    f"Enriching [bold cyan]{len(matched_stage_ids)}[/bold cyan] matching startup(s)..."
                )
                for idx, (deal_id, outbound_links) in enumerate(matched_stage_ids, start=1):
                    deal_row = db.get_deal(deal_id)
                    if not deal_row:
                        continue
                    try:
                        contacts = [
                            ExtractedContact(
                                name=c["name"],
                                role=c["role"],
                                linkedin_url=c["linkedin_url"],
                                email=c["email"],
                                candidate_emails=c["candidate_emails"],
                                email_status=c["email_status"],
                                source=c["source"],
                            )
                            for c in deal_row["contacts"]
                        ]
                        res = enrich_deal_contacts(
                            company_name=deal_row["company_name"],
                            city=deal_row["city"],
                            contacts=contacts,
                            outbound_links=outbound_links,
                            existing_domain=deal_row["domain"],
                            skip_linkedin=skip_linkedin,
                            http_client=http_client,
                            use_cache=not no_cache,
                        )
                        prod_live = detect_product_live(
                            deal_row["raw_body"], domain=res.domain, mx_provider=res.mx_provider
                        )
                        new_score, new_why = score_deal(
                            title=deal_row["title"],
                            body=deal_row["raw_body"],
                            published_at=deal_row["published_at"],
                            funding_stage=deal_row["funding_stage"],
                            amount_raw=deal_row["amount_raw"],
                            amount_usd_m=deal_row["amount_usd_m"],
                            sector=deal_row["sector"],
                            hiring_signal=deal_row["hiring_signal"],
                            product_live=prod_live,
                        )
                        db.update_deal_enrichment(
                            deal_id=deal_id,
                            website=res.website,
                            domain=res.domain,
                            mx_provider=res.mx_provider,
                            company_linkedin=res.company_linkedin,
                            contacts=res.contacts,
                            fit_score=new_score,
                            why_it_fits=new_why,
                            product_live=prod_live,
                        )
                        safe_cnt = sum(
                            1 for c in res.contacts if c.email and c.email_status != "inferred_no_mx"
                        )
                        li_cnt = sum(1 for c in res.contacts if c.linkedin_url)
                        console.print(
                            f"  [{idx}/{len(matched_stage_ids)}] [bold]{deal_row['company_name']}[/bold] "
                            f"(score=[bold green]{new_score}[/bold green], {deal_row['funding_stage']}) -> "
                            f"domain=[cyan]{res.domain or '-'}[/cyan] "
                            f"mx=[green]{res.mx_provider or '-'}[/green] "
                            f"safe_emails={safe_cnt}/{len(res.contacts)} linkedin={li_cnt}"
                        )
                    except Exception as exc:
                        logger.exception(
                            "Enrichment failed for deal #%d (%s): %s",
                            deal_id,
                            deal_row["company_name"],
                            exc,
                        )
                        console.print(
                            f"  [{idx}/{len(matched_stage_ids)}] [yellow]Skipped enrichment for {deal_row['company_name']}: {exc}[/yellow]"
                        )
                        continue
            elif enrich:
                console.print("[dim]All matching deals are already enriched.[/dim]")

            if export:
                csv_path, deal_cnt, row_cnt, excl_cnt = export_leads_csv(
                    db,
                    out_path=out,
                    stages=target_stages,
                    top=top,
                    include_no_mx=include_no_mx,
                )
                msg = (
                    f"Exported [bold green]{deal_cnt} deals ({row_cnt} contact rows)[/bold green] "
                    f"-> [bold]{csv_path}[/bold]"
                )
                if excl_cnt:
                    msg += f" [dim](excluded {excl_cnt} no-MX email(s) for sender safety)[/dim]"
                console.print(msg)

    logger.info(
        "Completed sync: new=%d deduped=%d updated=%d errors=%d",
        created_cnt,
        deduped_cnt,
        updated_cnt,
        error_cnt,
    )


@app.command("list")
def list_deals_cmd(
    stages: str = typer.Option(
        ",".join(DEFAULT_STAGES),
        "--stages",
        "-s",
        help="Comma-separated stages to show (default: pre-seed,seed; or 'all').",
    ),
    all_stages: bool = typer.Option(False, "--all", "-a", help="Show all funding stages."),
    sources: Optional[str] = typer.Option(None, "--sources", help="Filter by source(s)."),
    status: Optional[str] = typer.Option(None, "--status", help="Filter by outreach status."),
    outcome: Optional[str] = typer.Option(None, "--outcome", help="Filter by outcome."),
    days: Optional[int] = typer.Option(None, "--days", "-d", help="Only show deals from last N days."),
    search: Optional[str] = typer.Option(None, "--search", "-q", help="Search company, sector, title, or city."),
    top: Optional[int] = typer.Option(
        None, "--top", help="Show top N deals ranked by fit score (e.g. --top 20)."
    ),
    sort: str = typer.Option("score", "--sort", help="Sort order: 'score' (default) or 'date'."),
    limit: int = typer.Option(50, "--limit", "-n", help="Maximum deals to display."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """List ranked startup deals with fit score and a concise 'why it fits' line."""
    stage_list = _parse_stages(stages, all_stages=all_stages)
    source_list = _parse_sources(sources) if sources else None
    if status and status not in DEAL_STATUSES:
        console.print(f"[red]Invalid status '{status}'. Valid: {', '.join(DEAL_STATUSES)}[/red]")
        raise typer.Exit(code=1)
    if outcome and outcome not in OUTCOMES:
        console.print(f"[red]Invalid outcome '{outcome}'. Valid: {', '.join(OUTCOMES)}[/red]")
        raise typer.Exit(code=1)

    effective_limit = top if top is not None else limit
    effective_sort = "score" if top is not None else sort

    with TrackerDB(db_path) as db:
        deals = db.list_deals(
            stages=stage_list,
            sources=source_list,
            status=status,
            outcome=outcome,
            search=search,
            days=days,
            order_by=effective_sort,
            limit=effective_limit,
        )

    if not deals:
        console.print("[yellow]No matching deals found. Run 'entrackr sync' first or broaden --stages/--all.[/yellow]")
        return

    title_suffix = f"Top {len(deals)} by Fit Score" if top is not None else f"{len(deals)} deals"
    table = Table(title=f"Entrackr Radar ({title_suffix})", show_lines=False, expand=True)
    table.add_column("ID", style="bold cyan", justify="right", width=3)
    table.add_column("Score", style="bold green", justify="right", width=5)
    table.add_column("Company", style="bold", min_width=13, ratio=2)
    table.add_column("Why it fits", min_width=24, ratio=4)
    table.add_column("Domain", style="cyan", min_width=12, ratio=2)
    table.add_column("Emails", justify="right", width=6)
    table.add_column("Outcome", style="yellow", width=9)

    for d in deals:
        safe_em = d.get("safe_email_count", 0)
        tot_c = d.get("contact_count", 0)
        state_txt = d["outcome"] if d["outcome"] != "none" else d["outreach_status"]
        table.add_row(
            str(d["id"]),
            str(d["fit_score"]),
            d["company_name"],
            d["why_it_fits"] or f"{d['sector']}, {d['funding_stage']}",
            d["domain"] or "-",
            f"{safe_em}/{tot_c}",
            state_txt,
        )

    console.print(table)


@app.command()
def show(
    deal_id: int = typer.Argument(..., help="Deal ID from 'entrackr list'."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Show full details, fit score, why it fits, personalization hook, founders, and emails."""
    with TrackerDB(db_path) as db:
        deal = db.get_deal(deal_id)

    if not deal:
        console.print(f"[red]Deal #{deal_id} not found.[/red]")
        raise typer.Exit(code=1)

    investors_str = ", ".join(deal["investors"]) if deal["investors"] else "-"
    sources_str = ", ".join(deal["sources"]) if deal["sources"] else deal["source"]
    meta_lines = [
        f"[bold green]Fit Score:[/bold green] {deal['fit_score']}/100   [bold]Why it fits:[/bold] {deal['why_it_fits']}",
        f"[bold]Stage:[/bold] {deal['funding_stage']}   [bold]Sector:[/bold] {deal['sector']}   [bold]Amount:[/bold] {deal['amount_raw'] or '-'}   [bold]Valuation:[/bold] {deal['valuation_raw'] or '-'}",
        f"[bold]Published:[/bold] {deal['published_at'][:10]}   [bold]City:[/bold] {deal['city'] or '-'}   [bold]Sources:[/bold] {sources_str}",
        f"[bold]Status:[/bold] {deal['outreach_status']}   [bold]Outcome:[/bold] {deal['outcome']}   [bold]Sent:[/bold] {(deal['sent_at'] or '-')[:10]}   [bold]Follow-up due:[/bold] {(deal['followup_due'] or '-')[:10]}",
        f"[bold]Investors:[/bold] {investors_str}",
        f"[bold]Website:[/bold] {deal['website'] or '-'}   [bold]MX:[/bold] {deal['mx_provider'] or '-'}   [bold]Product Live:[/bold] {'Yes' if deal['product_live'] else 'No'}",
        f"[bold]Company LinkedIn:[/bold] {deal['company_linkedin'] or '-'}",
        f"[bold]Article:[/bold] {deal['article_url']}",
        "",
        f"[bold]Summary:[/bold] {deal['summary']}",
    ]
    if deal["hiring_signal"]:
        meta_lines.append("")
        meta_lines.append(f"[bold green]Hiring Signal:[/bold green] {deal['hiring_signal']}")
    if deal["personalization_hook"]:
        meta_lines.append("")
        meta_lines.append(f"[bold magenta]Personalization Hook:[/bold magenta] {deal['personalization_hook']}")
    if deal["notes"]:
        meta_lines.append("")
        meta_lines.append(f"[bold yellow]Notes:[/bold yellow] {deal['notes']}")

    console.print(
        Panel(
            "\n".join(meta_lines),
            title=f"#{deal['id']} {deal['company_name']}",
            border_style="cyan",
        )
    )

    contacts = deal["contacts"]
    if not contacts:
        console.print("[yellow]No founders extracted yet for this deal.[/yellow]")
        return

    ctable = Table(title=f"Founders & Contacts ({len(contacts)})", expand=True)
    ctable.add_column("CID", style="cyan", justify="right", width=4)
    ctable.add_column("Name", style="bold", min_width=12)
    ctable.add_column("Role", min_width=10)
    ctable.add_column("Primary Email", style="green", min_width=18)
    ctable.add_column("Confidence", width=15)
    ctable.add_column("LinkedIn", min_width=14)
    ctable.add_column("Status", style="yellow", width=8)

    for c in contacts:
        ctable.add_row(
            str(c["id"]),
            c["name"],
            c["role"],
            c["email"] or "-",
            c["email_status"],
            c["linkedin_url"] or "-",
            c["outreach_status"],
        )
    console.print(ctable)

    for c in contacts:
        fallbacks = [e for e in c["candidate_emails"] if e != c["email"]]
        if fallbacks:
            console.print(
                f"  [dim]Backup patterns for {c['name']}: {', '.join(fallbacks[:3])}[/dim]"
            )


@app.command()
def hook(
    deal_id: int = typer.Argument(..., help="Deal ID."),
    text: str = typer.Argument(..., help="Hand-written personalization hook to mention in your email."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Save a hand-written personalization hook for a startup."""
    with TrackerDB(db_path) as db:
        ok = db.set_personalization_hook(deal_id, text)
    if not ok:
        console.print(f"[red]Deal #{deal_id} not found.[/red]")
        raise typer.Exit(code=1)
    console.print(f"Saved personalization hook for deal [bold]#{deal_id}[/bold].")


@app.command()
def outcome(
    deal_id: int = typer.Argument(..., help="Deal ID."),
    value: str = typer.Argument(..., help=f"One of: {', '.join(OUTCOMES)}"),
    notes: Optional[str] = typer.Option(None, "--notes", "-m", help="Optional notes."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Record outreach outcome (replied, call, rejected, skip) to power reply-rate analytics."""
    val = value.strip().lower()
    if val not in OUTCOMES:
        console.print(f"[red]Invalid outcome '{val}'. Valid: {', '.join(OUTCOMES)}[/red]")
        raise typer.Exit(code=1)
    with TrackerDB(db_path) as db:
        ok = db.set_deal_outcome(deal_id, val, notes=notes)
    if not ok:
        console.print(f"[red]Deal #{deal_id} not found.[/red]")
        raise typer.Exit(code=1)
    console.print(f"Updated deal [bold]#{deal_id}[/bold] outcome -> [bold green]{val}[/bold green]")


@app.command()
def followups(
    days: int = typer.Option(
        6,
        "--days",
        "-d",
        help="List companies marked sent at least N days ago with no reply (default: 6).",
    ),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """List companies emailed >= 6 days ago (or past followup_due) with no reply yet."""
    with TrackerDB(db_path) as db:
        due = db.get_due_followups(min_days=days)

    if not due:
        console.print(f"[green]No follow-ups due (checked deals sent >= {days} days ago with no reply).[/green]")
        return

    table = Table(title=f"Follow-Ups Due ({len(due)})", expand=True)
    table.add_column("ID", style="bold cyan", justify="right", width=3)
    table.add_column("Company", style="bold", min_width=14)
    table.add_column("Sent", width=10)
    table.add_column("Due", style="red", width=10)
    table.add_column("Days", justify="right", width=5)
    table.add_column("Contacts / Emails", min_width=22, ratio=2)
    table.add_column("Personalization Hook", min_width=20, ratio=2)

    for d in due:
        sent_contacts = [
            f"{c['name']} <{c['email'] or '-'}>"
            for c in d["contacts"]
            if c["outreach_status"] == "sent" or c["email"]
        ]
        table.add_row(
            str(d["id"]),
            d["company_name"],
            (d["sent_at"] or "-")[:10],
            (d["followup_due"] or "-")[:10],
            f"{d['days_since_sent']}d",
            "; ".join(sent_contacts[:2]) or "-",
            d["personalization_hook"] or "[dim](none)[/dim]",
        )
    console.print(table)


@app.command()
def enrich(
    deal_id: Optional[int] = typer.Option(None, "--deal-id", help="Enrich a specific deal ID."),
    domain: Optional[str] = typer.Option(
        None,
        "--domain",
        help="Manual domain override (e.g. 'isomorph.ai') when used with --deal-id.",
    ),
    stages: str = typer.Option(
        ",".join(DEFAULT_STAGES),
        "--stages",
        "-s",
        help="Stages to enrich when --deal-id is not given (default: pre-seed,seed; or 'all').",
    ),
    force: bool = typer.Option(False, "--force", help="Re-enrich deals even if already enriched."),
    skip_linkedin: bool = typer.Option(False, "--skip-linkedin", help="Skip LinkedIn lookups."),
    no_cache: bool = typer.Option(False, "--no-cache", help="Bypass HTTP cache."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Enrich unenriched deals (or re-enrich a specific deal with an optional --domain override)."""
    with PoliteHTTPClient() as http_client, TrackerDB(db_path) as db:
        if deal_id is not None:
            d = db.get_deal(deal_id)
            if not d:
                console.print(f"[red]Deal #{deal_id} not found.[/red]")
                raise typer.Exit(code=1)
            targets = [d]
        else:
            stage_list = _parse_stages(stages)
            rows = db.list_deals(stages=stage_list, unenriched_only=not force, limit=200)
            targets = [db.get_deal(r["id"]) for r in rows]
            targets = [t for t in targets if t is not None]

        if not targets:
            console.print("[yellow]No deals need enrichment.[/yellow]")
            return

        done = 0
        for idx, d in enumerate(targets, start=1):
            try:
                contacts = [
                    ExtractedContact(
                        name=c["name"],
                        role=c["role"],
                        linkedin_url=c["linkedin_url"],
                        email=None if domain else c["email"],
                        candidate_emails=[] if domain else c["candidate_emails"],
                        email_status="missing" if domain else c["email_status"],
                        source=c["source"],
                    )
                    for c in d["contacts"]
                ]
                res = enrich_deal_contacts(
                    company_name=d["company_name"],
                    city=d["city"],
                    contacts=contacts,
                    existing_domain=domain or (None if force else d["domain"]),
                    skip_linkedin=skip_linkedin,
                    http_client=http_client,
                    use_cache=not no_cache,
                )
                prod_live = detect_product_live(
                    d["raw_body"], domain=res.domain, mx_provider=res.mx_provider
                )
                new_score, new_why = score_deal(
                    title=d["title"],
                    body=d["raw_body"],
                    published_at=d["published_at"],
                    funding_stage=d["funding_stage"],
                    amount_raw=d["amount_raw"],
                    amount_usd_m=d["amount_usd_m"],
                    sector=d["sector"],
                    hiring_signal=d["hiring_signal"],
                    product_live=prod_live,
                )
                db.update_deal_enrichment(
                    deal_id=d["id"],
                    website=res.website,
                    domain=res.domain,
                    mx_provider=res.mx_provider,
                    company_linkedin=res.company_linkedin,
                    contacts=res.contacts,
                    fit_score=new_score,
                    why_it_fits=new_why,
                    product_live=prod_live,
                )
                done += 1
                console.print(
                    f"  [{idx}/{len(targets)}] [bold]{d['company_name']}[/bold] -> "
                    f"domain=[cyan]{res.domain or '-'}[/cyan] mx=[green]{res.mx_provider or '-'}[/green]"
                )
            except Exception as exc:
                logger.exception("Enrich failed for #%d (%s): %s", d["id"], d["company_name"], exc)
                console.print(f"  [{idx}/{len(targets)}] [yellow]Failed {d['company_name']}: {exc}[/yellow]")

        console.print(f"[green]Enriched {done}/{len(targets)} deal(s).[/green]")


@app.command()
def status(
    deal_id: int = typer.Argument(..., help="Deal ID."),
    new_status: str = typer.Argument(..., help=f"One of: {', '.join(DEAL_STATUSES)}"),
    notes: Optional[str] = typer.Option(None, "--notes", "-m", help="Optional outreach notes."),
    hook_text: Optional[str] = typer.Option(None, "--hook", help="Optional personalization hook."),
    followup_days: int = typer.Option(6, "--followup-days", help="Days until follow-up when marking emailed."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Update outreach status for a startup deal (auto-sets sent_at & followup_due when emailed)."""
    val = new_status.strip().lower()
    if val not in DEAL_STATUSES:
        console.print(f"[red]Invalid status '{val}'. Valid: {', '.join(DEAL_STATUSES)}[/red]")
        raise typer.Exit(code=1)
    with TrackerDB(db_path) as db:
        ok = db.update_deal_status(
            deal_id, val, notes=notes, hook=hook_text, followup_days=followup_days
        )
    if not ok:
        console.print(f"[red]Deal #{deal_id} not found.[/red]")
        raise typer.Exit(code=1)
    console.print(f"Updated deal [bold]#{deal_id}[/bold] -> [bold yellow]{val}[/bold yellow]")


@app.command("contact")
def contact_status(
    contact_id: int = typer.Argument(..., help="Contact ID (CID from 'entrackr show')."),
    new_status: str = typer.Argument(..., help=f"One of: {', '.join(CONTACT_STATUSES)}"),
    notes: Optional[str] = typer.Option(None, "--notes", "-m", help="Optional notes."),
    followup_days: int = typer.Option(6, "--followup-days", help="Days until follow-up when marked sent."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Update outreach status for an individual founder/contact (sets sent_at & followup_due)."""
    val = new_status.strip().lower()
    if val not in CONTACT_STATUSES:
        console.print(f"[red]Invalid contact status '{val}'. Valid: {', '.join(CONTACT_STATUSES)}[/red]")
        raise typer.Exit(code=1)
    with TrackerDB(db_path) as db:
        ok = db.update_contact_status(
            contact_id, val, notes=notes, followup_days=followup_days
        )
    if not ok:
        console.print(f"[red]Contact #{contact_id} not found.[/red]")
        raise typer.Exit(code=1)
    console.print(f"Updated contact [bold]#{contact_id}[/bold] -> [bold yellow]{val}[/bold yellow]")


@app.command()
def export(
    out: Optional[Path] = typer.Option(
        None, "--out", "-o", help="Output CSV path (defaults to exports/entrackr_leads_YYYY-MM-DD.csv)."
    ),
    stages: str = typer.Option(
        ",".join(DEFAULT_STAGES),
        "--stages",
        "-s",
        help="Comma-separated stages to export (default: pre-seed,seed; or 'all').",
    ),
    all_stages: bool = typer.Option(False, "--all", "-a", help="Export all funding stages."),
    sources: Optional[str] = typer.Option(None, "--sources", help="Filter by source(s)."),
    status_filter: Optional[str] = typer.Option(None, "--status", help="Filter by deal outreach status."),
    days: Optional[int] = typer.Option(None, "--days", "-d", help="Only export deals from last N days."),
    top: Optional[int] = typer.Option(None, "--top", help="Export top N deals by fit score (e.g. --top 20)."),
    include_no_mx: bool = typer.Option(
        False,
        "--include-no-mx",
        help="Include inferred_no_mx emails (excluded by default to protect sender reputation).",
    ),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Export scored deals & safe founder emails to an outreach-ready CSV."""
    stage_list = _parse_stages(stages, all_stages=all_stages)
    source_list = _parse_sources(sources) if sources else None
    with TrackerDB(db_path) as db:
        csv_path, deal_cnt, row_cnt, excl_cnt = export_leads_csv(
            db,
            out_path=out,
            stages=stage_list,
            sources=source_list,
            status=status_filter,
            days=days,
            top=top,
            include_no_mx=include_no_mx,
        )
    msg = (
        f"Exported [bold green]{deal_cnt} deals ({row_cnt} contact rows)[/bold green] "
        f"-> [bold]{csv_path}[/bold]"
    )
    if excl_cnt:
        msg += f" [dim](excluded {excl_cnt} no-MX email(s) for sender safety)[/dim]"
    console.print(msg)


@app.command()
def stats(
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Show pipeline funnel plus reply & call rates broken down by sector and source."""
    with TrackerDB(db_path) as db:
        s = db.get_stats()

    console.print(
        Panel(
            f"[bold]Total Deals:[/bold] {s['total_deals']}  |  "
            f"[bold]Enriched:[/bold] {s['enriched_deals']}  |  "
            f"[bold red]Follow-ups Due:[/bold red] {s['due_followups']}\n"
            f"[bold]Founders/Contacts:[/bold] {s['total_contacts']}  |  "
            f"[bold]Safe Emails (MX OK / Verified):[/bold] {s['safe_emails']}  |  "
            f"[bold]With LinkedIn:[/bold] {s['contacts_with_linkedin']}",
            title="Entrackr Radar Funnel",
            border_style="green",
        )
    )

    stage_table = Table(title="Deals by Funding Stage")
    stage_table.add_column("Stage", style="magenta")
    stage_table.add_column("Count", justify="right", style="bold")
    for k, v in s["by_stage"].items():
        stage_table.add_row(k, str(v))
    console.print(stage_table)

    sector_table = Table(title="Performance by Sector")
    sector_table.add_column("Sector", style="cyan")
    sector_table.add_column("Deals", justify="right")
    sector_table.add_column("Sent", justify="right")
    sector_table.add_column("Replied", justify="right", style="green")
    sector_table.add_column("Calls", justify="right", style="bold green")
    sector_table.add_column("Reply Rate", justify="right", style="yellow")
    for row in s["by_sector"]:
        sector_table.add_row(
            row["sector"],
            str(row["total"]),
            str(row["sent"]),
            str(row["replied"]),
            str(row["calls"]),
            f"{row['reply_rate']}%" if row["sent"] else "-",
        )
    console.print(sector_table)

    source_table = Table(title="Performance by Source")
    source_table.add_column("Source", style="blue")
    source_table.add_column("Deals", justify="right")
    source_table.add_column("Sent", justify="right")
    source_table.add_column("Replied", justify="right", style="green")
    source_table.add_column("Calls", justify="right", style="bold green")
    source_table.add_column("Reply Rate", justify="right", style="yellow")
    for row in s["by_source"]:
        source_table.add_row(
            row["source"],
            str(row["total"]),
            str(row["sent"]),
            str(row["replied"]),
            str(row["calls"]),
            f"{row['reply_rate']}%" if row["sent"] else "-",
        )
    console.print(source_table)


@app.command()
def dashboard(
    host: str = typer.Option("127.0.0.1", "--host", help="Host interface to bind."),
    port: int = typer.Option(8765, "--port", "-p", help="Local port for the web dashboard."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Launch the live local web dashboard backed directly by SQLite."""
    console.print(
        f"Starting Entrackr Radar dashboard at [bold cyan]http://{host}:{port}[/bold cyan] "
        "(press Ctrl+C to stop)..."
    )
    run_dashboard_server(host=host, port=port, db_path=db_path)


if __name__ == "__main__":
    app()
