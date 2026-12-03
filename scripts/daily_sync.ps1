# Daily sync runner for Windows Task Scheduler
# Runs polite multi-source sync (Entrackr, Inc42, YourStory, ET Tech),
# defaults to Pre-seed & Seed startups, scores leads, enriches contacts,
# and exports the top 20 leads (excluding no-MX domains).
# All activity and errors are logged to logs/entrackr.log.

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

uv run entrackr sync --stages pre-seed,seed --top 20 --export
uv run entrackr followups
