# Entrackr Radar

End-to-end Python CLI pipeline that tracks freshly funded startups from **Entrackr**, filters by funding stage (`pre-seed`, `seed`, `pre-series-a`, `series-a`, etc.), extracts founders and hiring signals, discovers company domains, LinkedIn profiles, DNS MX records, and probable/verified emails, and saves everything to a local **SQLite** database with **CSV export**.

## Setup

```powershell
uv sync --python 3.12
```

(Optional) Copy `.env.example` to `.env` if you want to add a `HUNTER_API_KEY` or `APOLLO_API_KEY` for API-verified emails. The pipeline works out of the box with **zero API keys**.

## Quick Start

```powershell
# 1. Run the full end-to-end sync (defaults to Pre-seed, Seed, Pre-Series A, Series A)
uv run entrackr sync

# Include undisclosed-stage rounds as well (often early-stage deals without an explicit label)
uv run entrackr sync --include-undisclosed

# 2. List early-stage startups in the tracker
uv run entrackr list
uv run entrackr list --stages pre-seed,seed
uv run entrackr list --all

# 3. Inspect a startup (summary, hiring signal, founders, LinkedIns, primary + backup emails)
uv run entrackr show 1

# 4. Track your cold outreach
uv run entrackr status 1 shortlisted --notes "Strong fit for backend role"
uv run entrackr contact 1 sent

# 5. Export outreach-ready CSV (Excel / Google Sheets compatible)
uv run entrackr export --stages pre-seed,seed,series-a

# 6. View funnel stats
uv run entrackr stats
```

## Email Confidence Levels

Every contact row includes an `email_status` so you always know how the email was obtained:

| `email_status` | Meaning |
| --- | --- |
| `verified` | Verified via optional Hunter.io or Apollo.io API |
| `scraped` | Found directly on the startup's public website |
| `inferred_mx_ok` | Generated startup pattern (`first@domain`, `first.last@domain`, etc.) on a domain with confirmed DNS MX records |
| `inferred_no_mx` | Generated pattern on a domain where MX records could not be confirmed |
| `missing` | Company domain not yet discovered (set manually with `uv run entrackr enrich --deal-id <ID> --domain <domain>`) |

## Daily Scheduling (Windows Task Scheduler)

Run `scripts/daily_sync.ps1` daily via Task Scheduler, or run:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\daily_sync.ps1
```
