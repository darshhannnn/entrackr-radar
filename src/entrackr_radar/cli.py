"""Typer CLI for Entrackr Radar."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from entrackr_radar.db import TrackerDB
from entrackr_radar.enricher import enrich_deal_contacts
from entrackr_radar.exporter import export_leads_csv
from entrackr_radar.extractor import extract_deal, is_funding_article
from entrackr_radar.models import (
    CONTACT_STATUSES,
    DEAL_STATUSES,
    EARLY_STAGES,
    VALID_STAGES,
    ExtractedContact,
)
from entrackr_radar.scraper import (
    extract_outbound_links_from_html,
    fetch_rss_articles,
)

load_dotenv()

app = typer.Typer(
    name="entrackr",
    help="Scrape Entrackr funding news, extract founders & emails, and track cold outreach.",
    no_args_is_help=True,
)
console = Console()


def _parse_stages(stages_str: Optional[str], all_stages: bool = False) -> Optional[list[str]]:
    if all_stages:
        return None
    if not stages_str:
        return list(EARLY_STAGES)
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


@app.command()
def sync(
    stages: str = typer.Option(
        ",".join(EARLY_STAGES),
        "--stages",
        "-s",
        help="Comma-separated stages to enrich/export (or 'all').",
    ),
    include_undisclosed: bool = typer.Option(
        False,
        "--include-undisclosed",
        help="Also include undisclosed-stage rounds when enriching/exporting.",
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
    out: Optional[Path] = typer.Option(
        None,
        "--out",
        "-o",
        help="Custom CSV output path (defaults to exports/entrackr_leads_YYYY-MM-DD.csv).",
    ),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Fetch latest Entrackr funding stories, store in SQLite, enrich contacts, and export CSV."""
    target_stages = _parse_stages(stages)
    if target_stages is not None and include_undisclosed and "undisclosed" not in target_stages:
        target_stages.append("undisclosed")

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
    ) as progress:
        t_fetch = progress.add_task("Fetching Entrackr RSS feed...", total=None)
        articles = fetch_rss_articles()
        progress.update(t_fetch, description=f"Fetched {len(articles)} RSS articles")

    funding_articles = [a for a in articles if is_funding_article(a)]
    console.print(
        f"Found [bold cyan]{len(funding_articles)}[/bold cyan] funding articles out of {len(articles)} RSS posts."
    )

    new_count = 0
    updated_count = 0
    matched_stage_ids: list[tuple[int, list[str]]] = []

    with TrackerDB(db_path) as db:
        for art in funding_articles:
            deal = extract_deal(art)
            deal_id, created = db.upsert_deal(deal)
            if created:
                new_count += 1
            else:
                updated_count += 1

            stage_ok = target_stages is None or deal.funding_stage in target_stages
            if stage_ok:
                existing = db.get_deal(deal_id)
                if existing and existing.get("enriched_at") is None:
                    links = extract_outbound_links_from_html(art.description_html)
                    matched_stage_ids.append((deal_id, links))

        console.print(
            f"Saved to [bold]{db.db_path}[/bold]: "
            f"[green]{new_count} new[/green], {updated_count} refreshed."
        )

        if enrich and matched_stage_ids:
            console.print(
                f"Enriching [bold cyan]{len(matched_stage_ids)}[/bold cyan] matching startup(s)..."
            )
            for idx, (deal_id, outbound_links) in enumerate(matched_stage_ids, start=1):
                deal_row = db.get_deal(deal_id)
                if not deal_row:
                    continue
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
                )
                db.update_deal_enrichment(
                    deal_id=deal_id,
                    website=res.website,
                    domain=res.domain,
                    mx_provider=res.mx_provider,
                    company_linkedin=res.company_linkedin,
                    contacts=res.contacts,
                )
                em_cnt = sum(1 for c in res.contacts if c.email)
                li_cnt = sum(1 for c in res.contacts if c.linkedin_url)
                console.print(
                    f"  [{idx}/{len(matched_stage_ids)}] [bold]{deal_row['company_name']}[/bold] "
                    f"({deal_row['funding_stage']}) -> "
                    f"domain=[cyan]{res.domain or '-'}[/cyan] "
                    f"mx=[green]{res.mx_provider or '-'}[/green] "
                    f"emails={em_cnt}/{len(res.contacts)} linkedin={li_cnt}"
                )
        elif enrich:
            console.print("[dim]All matching deals are already enriched.[/dim]")

        if export:
            csv_path, deal_cnt, row_cnt = export_leads_csv(db, out_path=out, stages=target_stages)
            console.print(
                f"Exported [bold green]{deal_cnt} deals ({row_cnt} contact rows)[/bold green] -> [bold]{csv_path}[/bold]"
            )


@app.command("list")
def list_deals_cmd(
    stages: str = typer.Option(
        ",".join(EARLY_STAGES),
        "--stages",
        "-s",
        help="Comma-separated stages to show (or 'all').",
    ),
    all_stages: bool = typer.Option(False, "--all", "-a", help="Show all funding stages."),
    status: Optional[str] = typer.Option(None, "--status", help="Filter by outreach status."),
    days: Optional[int] = typer.Option(None, "--days", "-d", help="Only show deals from last N days."),
    search: Optional[str] = typer.Option(None, "--search", "-q", help="Search company, title, or city."),
    limit: int = typer.Option(50, "--limit", "-n", help="Maximum deals to display."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """List tracked funding deals filtered by stage, recency, or outreach status."""
    stage_list = _parse_stages(stages, all_stages=all_stages)
    if status and status not in DEAL_STATUSES:
        console.print(f"[red]Invalid status '{status}'. Valid: {', '.join(DEAL_STATUSES)}[/red]")
        raise typer.Exit(code=1)

    with TrackerDB(db_path) as db:
        deals = db.list_deals(
            stages=stage_list,
            status=status,
            search=search,
            days=days,
            limit=limit,
        )

    if not deals:
        console.print("[yellow]No matching deals found. Run 'entrackr sync' first or broaden --stages/--all.[/yellow]")
        return

    table = Table(title=f"Entrackr Funding Deals ({len(deals)})", show_lines=False, expand=True)
    table.add_column("ID", style="bold cyan", justify="right", width=3)
    table.add_column("Date", width=10)
    table.add_column("Company", style="bold", min_width=14, ratio=2)
    table.add_column("Stage", style="magenta", min_width=8, ratio=1)
    table.add_column("Amount", style="green", min_width=8, ratio=1)
    table.add_column("City", min_width=8, ratio=1)
    table.add_column("Domain / MX", min_width=12, ratio=2)
    table.add_column("Emails", justify="right", width=6)
    table.add_column("Hire", justify="center", width=4)
    table.add_column("Status", style="yellow", width=8)

    for d in deals:
        dom_text = d["domain"] or "-"
        if d["mx_provider"]:
            dom_text = f"{dom_text} ({d['mx_provider'].split()[0]})"
        contacts_text = f"{d['email_count']}/{d['contact_count']}"
        hiring_flag = "[green]YES[/green]" if d["hiring_signal"] else "-"
        table.add_row(
            str(d["id"]),
            (d["published_at"] or "")[:10],
            d["company_name"],
            d["funding_stage"],
            d["amount_raw"] or "-",
            d["city"] or "-",
            dom_text,
            contacts_text,
            hiring_flag,
            d["outreach_status"],
        )

    console.print(table)


@app.command()
def show(
    deal_id: int = typer.Argument(..., help="Deal ID from 'entrackr list'."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Show full details, hiring signal, founders, LinkedIn links, and emails for a deal."""
    with TrackerDB(db_path) as db:
        deal = db.get_deal(deal_id)

    if not deal:
        console.print(f"[red]Deal #{deal_id} not found.[/red]")
        raise typer.Exit(code=1)

    investors_str = ", ".join(deal["investors"]) if deal["investors"] else "-"
    meta_lines = [
        f"[bold]Stage:[/bold] {deal['funding_stage']}   [bold]Amount:[/bold] {deal['amount_raw'] or '-'}   [bold]Valuation:[/bold] {deal['valuation_raw'] or '-'}",
        f"[bold]Published:[/bold] {deal['published_at'][:10]}   [bold]City:[/bold] {deal['city'] or '-'}   [bold]Status:[/bold] {deal['outreach_status']}",
        f"[bold]Investors:[/bold] {investors_str}",
        f"[bold]Website:[/bold] {deal['website'] or '-'}   [bold]MX:[/bold] {deal['mx_provider'] or '-'}",
        f"[bold]Company LinkedIn:[/bold] {deal['company_linkedin'] or '-'}",
        f"[bold]Article:[/bold] {deal['article_url']}",
        "",
        f"[bold]Summary:[/bold] {deal['summary']}",
    ]
    if deal["hiring_signal"]:
        meta_lines.append("")
        meta_lines.append(f"[bold green]Hiring Signal:[/bold green] {deal['hiring_signal']}")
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

    ctable = Table(title=f"Founders & Contacts ({len(contacts)})")
    ctable.add_column("CID", style="cyan", justify="right", no_wrap=True)
    ctable.add_column("Name", style="bold")
    ctable.add_column("Role")
    ctable.add_column("Primary Email", style="green")
    ctable.add_column("Confidence", no_wrap=True)
    ctable.add_column("LinkedIn")
    ctable.add_column("Status", style="yellow", no_wrap=True)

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

    # Also show backup email candidates when inferred
    for c in contacts:
        fallbacks = [e for e in c["candidate_emails"] if e != c["email"]]
        if fallbacks:
            console.print(
                f"  [dim]Backup patterns for {c['name']}: {', '.join(fallbacks[:3])}[/dim]"
            )


@app.command()
def enrich(
    deal_id: Optional[int] = typer.Option(None, "--deal-id", help="Enrich a specific deal ID."),
    domain: Optional[str] = typer.Option(
        None,
        "--domain",
        help="Manual domain override (e.g. 'isomorph.ai') when used with --deal-id.",
    ),
    stages: str = typer.Option(
        ",".join(EARLY_STAGES),
        "--stages",
        "-s",
        help="Stages to enrich when --deal-id is not given (or 'all').",
    ),
    force: bool = typer.Option(False, "--force", help="Re-enrich deals even if already enriched."),
    skip_linkedin: bool = typer.Option(False, "--skip-linkedin", help="Skip LinkedIn lookups."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Enrich unenriched deals (or re-enrich a specific deal with an optional --domain override)."""
    with TrackerDB(db_path) as db:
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

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            task = progress.add_task("Enriching...", total=len(targets))
            for d in targets:
                progress.update(task, description=f"Enriching [bold]{d['company_name']}[/bold]...")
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
                )
                db.update_deal_enrichment(
                    deal_id=d["id"],
                    website=res.website,
                    domain=res.domain,
                    mx_provider=res.mx_provider,
                    company_linkedin=res.company_linkedin,
                    contacts=res.contacts,
                )
                progress.advance(task)

        console.print(f"[green]Enriched {len(targets)} deal(s).[/green]")


@app.command()
def status(
    deal_id: int = typer.Argument(..., help="Deal ID."),
    new_status: str = typer.Argument(
        ..., help=f"One of: {', '.join(DEAL_STATUSES)}"
    ),
    notes: Optional[str] = typer.Option(None, "--notes", "-m", help="Optional outreach notes."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Update outreach status for a startup deal."""
    val = new_status.strip().lower()
    if val not in DEAL_STATUSES:
        console.print(f"[red]Invalid status '{val}'. Valid: {', '.join(DEAL_STATUSES)}[/red]")
        raise typer.Exit(code=1)
    with TrackerDB(db_path) as db:
        ok = db.update_deal_status(deal_id, val, notes=notes)
    if not ok:
        console.print(f"[red]Deal #{deal_id} not found.[/red]")
        raise typer.Exit(code=1)
    console.print(f"Updated deal [bold]#{deal_id}[/bold] -> [bold yellow]{val}[/bold yellow]")


@app.command("contact")
def contact_status(
    contact_id: int = typer.Argument(..., help="Contact ID (CID from 'entrackr show')."),
    new_status: str = typer.Argument(
        ..., help=f"One of: {', '.join(CONTACT_STATUSES)}"
    ),
    notes: Optional[str] = typer.Option(None, "--notes", "-m", help="Optional notes."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Update outreach status for an individual founder/contact."""
    val = new_status.strip().lower()
    if val not in CONTACT_STATUSES:
        console.print(f"[red]Invalid contact status '{val}'. Valid: {', '.join(CONTACT_STATUSES)}[/red]")
        raise typer.Exit(code=1)
    with TrackerDB(db_path) as db:
        ok = db.update_contact_status(contact_id, val, notes=notes)
        if not ok:
            console.print(f"[red]Contact #{contact_id} not found.[/red]")
            raise typer.Exit(code=1)
        # Auto-advance parent deal to 'emailed' when a contact is marked 'sent'
        if val == "sent":
            row = db.conn.execute("SELECT deal_id FROM contacts WHERE id = ?", (contact_id,)).fetchone()
            if row:
                deal = db.get_deal(row["deal_id"])
                if deal and deal["outreach_status"] in ("new", "shortlisted"):
                    db.update_deal_status(deal["id"], "emailed")
    console.print(f"Updated contact [bold]#{contact_id}[/bold] -> [bold yellow]{val}[/bold yellow]")


@app.command()
def export(
    out: Optional[Path] = typer.Option(
        None, "--out", "-o", help="Output CSV path (defaults to exports/entrackr_leads_YYYY-MM-DD.csv)."
    ),
    stages: str = typer.Option(
        ",".join(EARLY_STAGES),
        "--stages",
        "-s",
        help="Comma-separated stages to export (or 'all').",
    ),
    all_stages: bool = typer.Option(False, "--all", "-a", help="Export all funding stages."),
    status_filter: Optional[str] = typer.Option(None, "--status", help="Filter by deal outreach status."),
    days: Optional[int] = typer.Option(None, "--days", "-d", help="Only export deals from last N days."),
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Export deals and founder contacts to an outreach-ready CSV."""
    stage_list = _parse_stages(stages, all_stages=all_stages)
    with TrackerDB(db_path) as db:
        csv_path, deal_cnt, row_cnt = export_leads_csv(
            db, out_path=out, stages=stage_list, status=status_filter, days=days
        )
    console.print(
        f"Exported [bold green]{deal_cnt} deals ({row_cnt} contact rows)[/bold green] -> [bold]{csv_path}[/bold]"
    )


@app.command()
def stats(
    db_path: Optional[Path] = typer.Option(None, "--db", help="Custom SQLite database path."),
) -> None:
    """Show pipeline and outreach funnel statistics."""
    with TrackerDB(db_path) as db:
        s = db.get_stats()

    console.print(
        Panel(
            f"[bold]Total Deals:[/bold] {s['total_deals']}  |  "
            f"[bold]Enriched:[/bold] {s['enriched_deals']}\n"
            f"[bold]Founders/Contacts:[/bold] {s['total_contacts']}  |  "
            f"[bold]With Email:[/bold] {s['contacts_with_email']}  |  "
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

    status_table = Table(title="Deals by Outreach Status")
    status_table.add_column("Status", style="yellow")
    status_table.add_column("Count", justify="right", style="bold")
    for k, v in s["by_status"].items():
        status_table.add_row(k, str(v))
    console.print(status_table)


if __name__ == "__main__":
    app()
