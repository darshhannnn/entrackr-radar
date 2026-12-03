# Daily sync runner for Windows Task Scheduler
# Schedule this script to run each morning (e.g. 9:00 AM) to pull fresh
# Pre-seed / Seed / Pre-Series A / Series A startups from Entrackr and export CSV.

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

uv run entrackr sync --stages pre-seed,seed,pre-series-a,series-a --include-undisclosed --export
