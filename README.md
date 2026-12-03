# Entrackr Radar

End-to-end Python CLI pipeline that tracks freshly funded **pre-seed and seed** startups across **Entrackr, Inc42, YourStory, and ET Tech**, deduplicates rounds by normalized company name, scores every startup (`0–100`) with a one-line **"why it fits"** summary, discovers domains/LinkedIn/MX-verified emails, tracks **personalization hooks, 6-day follow-ups, and outcomes**, and exports safe outreach CSVs.

## Setup

```powershell
uv sync --python 3.12
```

(Optional) Copy `.env.example` to `.env` to set `ENTRACKR_TARGET_SECTORS` (e.g. `ai,saas,devtools,fintech`) or optional `HUNTER_API_KEY` / `APOLLO_API_KEY`. Keys are only read from environment / `.env`, and `.env` is in `.gitignore`. The pipeline works out of the box with **zero API keys**.

## Quick Start

```powershell
# 1. Sync all 4 RSS sources, dedupe, score, enrich pre-seed & seed startups, and export top 20
uv run entrackr sync --top 20

# Include undisclosed-stage rounds or other stages when desired
uv run entrackr sync --stages pre-seed,seed --include-undisclosed
uv run entrackr sync --stages pre-seed,seed,pre-series-a,series-a

# 2. View your top 20 leads ranked by fit score (with "why it fits")
uv run entrackr list --top 20
uv run entrackr list --all --sort date

# 3. Inspect a startup (fit score, hiring signal, founders, LinkedIns, primary + backup emails)
uv run entrackr show 1

# 4. Save a hand-written personalization hook for your cold email
uv run entrackr hook 1 "Saw you went live with 10 enterprises like Shadowfax in 3 months"

# 5. Mark outreach sent (auto-sets sent_at and 6-day followup_due)
uv run entrackr contact 1 sent

# 6. Check who is due for a 6-day follow-up with no reply yet
uv run entrackr followups

# 7. Record outcomes to track what actually converts
uv run entrackr outcome 1 replied
uv run entrackr outcome 1 call --notes "Intro chat with CTO on Friday"

# 8. Check reply rate & call rate by sector and source
uv run entrackr stats

# 9. Export top 20 safe leads (inferred_no_mx excluded by default)
uv run entrackr export --top 20

# 10. Launch the live local web dashboard (persists hooks, sent status & outcomes to SQLite)
uv run entrackr dashboard --port 8765
```

## Scoring (`0–100`) & "Why it fits"

Each deal is scored automatically on 5 signals and summarized into a scannable `why_it_fits` line (e.g. `AI/SaaS, $3.5 Mn seed, today, hiring, product live`):

- **Recency** (up to 30 pts): `<24h` scores highest so you land in the first wave of outreach
- **Stage & Round Size** (up to 25 pts): `pre-seed` and `seed` + `$0.2M–$8M` sweet spot where founders still hire directly
- **Sector / Stack Match** (up to 20 pts): boosts your `ENTRACKR_TARGET_SECTORS` keywords (or default high-velocity tech sectors)
- **Hiring Signal** (up to 15 pts): explicit team-expansion / hiring language in the funding announcement
- **Product Live** (up to 10 pts): customers/traction/launch mentioned or live domain with active MX records

## Reliability, Politeness & Logging

- **Clear User-Agent & `robots.txt`**: Uses `EntrackrRadar/0.2 (+https://github.com/darshhannnn/entrackr-radar)` and checks `robots.txt` per host before fetching RSS feeds or company pages.
- **Throttling & Caching**: Enforces a per-host request delay (`ENTRACKR_REQUEST_DELAY`, default `1.0s`) and caches HTTP responses under `data/cache/` (bypass with `--no-cache`).
- **Error Isolation & File Logging**: Failures on a single feed, article, or domain lookup are logged to `logs/entrackr.log` (rotating file log) without stopping the rest of the sync.
- **Cross-Source Deduplication**: Matching companies reported by multiple outlets (e.g. Entrackr + Inc42) within 30 days merge into a single deal row instead of duplicating.

## Email Confidence & Safety Notes

| `email_status` | Meaning | Included in CSV by default? |
| --- | --- | --- |
| `verified` | Verified via optional Hunter.io or Apollo.io API | Yes |
| `scraped` | Found directly on the startup's public website | Yes |
| `inferred_mx_ok` | Generated startup pattern (`first@domain`, etc.) on a domain with confirmed DNS MX records | Yes |
| `inferred_no_mx` | Generated pattern on a domain with no confirmed MX records | **No** (pass `--include-no-mx` to override) |

**Outreach Hygiene:**
- Keep daily volume to roughly **20 personalized emails/day** rather than high-volume blasts.
- **Do not bulk-mail inferred addresses** — bounces damage your Gmail/domain sender reputation. Always verify or send carefully in small batches, and keep `inferred_no_mx` excluded.
- Use personal emails scraped from company websites strictly for **relevant, direct professional outreach**.

## Daily Scheduling (Windows Task Scheduler)

Schedule `scripts/daily_sync.ps1` daily via Task Scheduler (logs go to `logs/entrackr.log`):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\daily_sync.ps1
```
