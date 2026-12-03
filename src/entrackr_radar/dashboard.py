"""Lightweight local web dashboard backed directly by SQLite (zero extra dependencies)."""

from __future__ import annotations

import json
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from entrackr_radar.db import TrackerDB
from entrackr_radar.exporter import export_leads_csv
from entrackr_radar.logging_config import get_logger
from entrackr_radar.models import CONTACT_STATUSES, DEFAULT_STAGES, OUTCOMES

logger = get_logger("entrackr_radar.dashboard")

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Entrackr Radar — Live Outreach Dashboard</title>
<style>
  :root {
    --bg: #0b0f17;
    --card: #111827;
    --card-2: #161f30;
    --border: #243045;
    --text: #e5edf8;
    --muted: #94a3b8;
    --primary: #3b82f6;
    --primary-fg: #ffffff;
    --success: #10b981;
    --warning: #f59e0b;
    --danger: #ef4444;
    --chip: #1e293b;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    font-size: 14px;
    line-height: 1.45;
  }
  a { color: #60a5fa; text-decoration: none; }
  a:hover { text-decoration: underline; }
  .wrap { max-width: 1320px; margin: 0 auto; padding: 20px; }
  header {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 14px; padding-bottom: 16px; border-bottom: 1px solid var(--border); margin-bottom: 18px;
  }
  .title-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  h1 { margin: 0; font-size: 20px; font-weight: 700; letter-spacing: -0.02em; }
  .pill {
    display: inline-flex; align-items: center; padding: 2px 9px; border-radius: 999px;
    font-size: 12px; background: var(--chip); color: var(--muted); border: 1px solid var(--border);
  }
  .pill-live { background: rgba(16,185,129,0.14); color: var(--success); border-color: rgba(16,185,129,0.35); }
  .pill-hire { background: rgba(16,185,129,0.14); color: var(--success); border-color: rgba(16,185,129,0.3); }
  .pill-warn { background: rgba(245,158,11,0.14); color: var(--warning); border-color: rgba(245,158,11,0.3); }
  .pill-stage { background: rgba(59,130,246,0.14); color: #93c5fd; border-color: rgba(59,130,246,0.3); }
  .sub { margin: 4px 0 0; font-size: 12px; color: var(--muted); }
  .tabs {
    display: inline-flex; gap: 4px; padding: 4px; border-radius: 10px;
    background: var(--card); border: 1px solid var(--border);
  }
  .tab-btn {
    border: none; background: transparent; color: var(--muted); padding: 6px 12px;
    border-radius: 7px; font-size: 12px; font-weight: 600; cursor: pointer;
  }
  .tab-btn.active { background: var(--primary); color: var(--primary-fg); }
  .actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .btn {
    border: 1px solid var(--border); background: var(--chip); color: var(--text);
    padding: 6px 11px; border-radius: 8px; font-size: 12px; font-weight: 600; cursor: pointer;
  }
  .btn:hover { border-color: #475569; }
  .btn-primary { background: var(--primary); border-color: var(--primary); color: #fff; }
  .btn-success { background: var(--success); border-color: var(--success); color: #052e16; }
  .kpis {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr));
    gap: 12px; margin-bottom: 16px;
  }
  .kpi {
    background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px;
  }
  .kpi-label { font-size: 12px; color: var(--muted); }
  .kpi-val { font-size: 24px; font-weight: 700; margin-top: 4px; font-variant-numeric: tabular-nums; }
  .kpi-sub { font-size: 12px; color: var(--muted); margin-left: 6px; font-weight: 400; }
  .progress { height: 7px; background: var(--chip); border-radius: 999px; overflow: hidden; margin-top: 8px; }
  .progress > div { height: 100%; background: var(--primary); transition: width 0.25s; }
  .toolbar {
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 10px; background: var(--card); border: 1px solid var(--border);
    border-radius: 12px; padding: 10px 12px; margin-bottom: 14px;
  }
  .filter-group { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
  input[type="text"], select, textarea {
    background: var(--bg); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 6px 10px; font-size: 12px; font-family: inherit;
  }
  textarea { width: 100%; resize: vertical; }
  .split { display: grid; grid-template-columns: 1.25fr 1fr; gap: 16px; align-items: start; }
  @media (max-width: 960px) { .split { grid-template-columns: 1fr; } }
  .deal-list { display: flex; flex-direction: column; gap: 10px; }
  .deal-card {
    background: var(--card); border: 1px solid var(--border); border-radius: 12px;
    padding: 13px 15px; cursor: pointer; transition: border-color 0.15s, background 0.15s;
    display: flex; justify-content: space-between; gap: 12px; align-items: flex-start;
  }
  .deal-card:hover { border-color: #475569; background: var(--card-2); }
  .deal-card.selected { border-color: var(--primary); box-shadow: 0 0 0 1px var(--primary); background: var(--card-2); }
  .score-box {
    width: 48px; height: 48px; border-radius: 10px; border: 2px solid var(--border);
    display: flex; flex-direction: column; align-items: center; justify-content: center; flex-shrink: 0;
  }
  .score-hi { border-color: var(--success); color: var(--success); }
  .score-mid { border-color: var(--primary); color: #93c5fd; }
  .score-low { border-color: var(--border); color: var(--muted); }
  .score-num { font-size: 16px; font-weight: 800; line-height: 1; }
  .score-lbl { font-size: 10px; opacity: 0.8; margin-top: 2px; }
  .inspector {
    position: sticky; top: 16px; background: var(--card); border: 1px solid var(--border);
    border-radius: 12px; padding: 16px; display: flex; flex-direction: column; gap: 14px;
  }
  .meta-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
  .meta-box {
    background: var(--bg); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; font-size: 12px;
  }
  .hiring-box {
    background: rgba(16,185,129,0.08); border: 1px solid rgba(16,185,129,0.35);
    border-radius: 8px; padding: 9px 11px; font-size: 12px;
  }
  .contact-card {
    background: var(--bg); border: 1px solid var(--border); border-radius: 9px; padding: 10px 12px;
    display: flex; flex-direction: column; gap: 6px;
  }
  .row-between { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }
  .hidden { display: none !important; }
  .grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 14px; }
  .panel { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }
  .bar-row { margin-bottom: 10px; font-size: 12px; }
  .bar-track { height: 8px; background: var(--chip); border-radius: 999px; overflow: hidden; margin-top: 4px; }
  .bar-fill { height: 100%; border-radius: 999px; }
  .toast {
    position: fixed; bottom: 18px; right: 18px; background: #1e293b; color: #f8fafc;
    border: 1px solid var(--primary); padding: 9px 14px; border-radius: 10px; font-size: 12px;
    box-shadow: 0 8px 24px rgba(0,0,0,0.4); opacity: 0; pointer-events: none; transition: opacity 0.2s;
  }
  .toast.show { opacity: 1; }
  table { width: 100%; border-collapse: collapse; font-size: 12px; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-weight: 600; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <div class="title-row">
        <h1>Entrackr Radar</h1>
        <span class="pill pill-live">● Live SQLite Connected</span>
        <span class="pill">Entrackr · Inc42 · YourStory · ET Tech</span>
      </div>
      <p class="sub">Pre-seed &amp; seed startup funding tracker · Fit-scored 0–100 · Hooks, sent status &amp; outcomes save directly to <code>data/entrackr.db</code></p>
    </div>
    <div class="actions">
      <div class="tabs">
        <button id="tab-leads" class="tab-btn active" onclick="switchTab('leads')">Ranked Leads</button>
        <button id="tab-followups" class="tab-btn" onclick="switchTab('followups')">Follow-ups (<span id="tab-fu-cnt">0</span>)</button>
        <button id="tab-analytics" class="tab-btn" onclick="switchTab('analytics')">Analytics &amp; Scoring</button>
      </div>
      <button class="btn" onclick="exportCsv()">Export Safe CSV</button>
      <button class="btn" onclick="loadData(true)">Refresh</button>
    </div>
  </header>

  <section class="kpis">
    <div class="kpi">
      <div class="kpi-label">Pre-seed &amp; Seed Deals</div>
      <div class="kpi-val"><span id="kpi-early">0</span><span class="kpi-sub">of <span id="kpi-total">0</span> total</span></div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Safe Emails (MX OK / Verified)</div>
      <div class="kpi-val" style="color:var(--success)" id="kpi-safe">0</div>
      <div class="kpi-label" style="margin-top:2px">no-MX excluded by default</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Founder LinkedIns</div>
      <div class="kpi-val"><span id="kpi-li">0</span><span class="kpi-sub">of <span id="kpi-contacts">0</span> contacts</span></div>
    </div>
    <div class="kpi">
      <div class="kpi-label">6-Day Follow-ups Due</div>
      <div class="kpi-val" style="color:var(--warning)" id="kpi-fu">0</div>
      <div class="kpi-label" style="margin-top:2px">sent ≥ 6d ago, no reply</div>
    </div>
    <div class="kpi">
      <div class="row-between">
        <span class="kpi-label">Outreach Volume</span>
        <span class="mono" id="kpi-sent">0 / 20</span>
      </div>
      <div class="progress"><div id="kpi-sent-bar" style="width:0%"></div></div>
      <div class="kpi-label" style="margin-top:6px">Target: ~20 personalized/day</div>
    </div>
  </section>

  <!-- LEADS TAB -->
  <section id="view-leads">
    <div class="toolbar">
      <div class="filter-group">
        <button data-preset="early" class="btn btn-primary preset-btn" onclick="setPreset('early')">Pre-seed &amp; Seed</button>
        <button data-preset="all" class="btn preset-btn" onclick="setPreset('all')">All Stages</button>
        <button data-preset="undisclosed" class="btn preset-btn" onclick="setPreset('undisclosed')">Undisclosed</button>
        <button data-preset="series-a" class="btn preset-btn" onclick="setPreset('series-a')">Pre-A / Series A</button>
      </div>
      <div class="filter-group">
        <select id="f-sector" onchange="renderLeads()">
          <option value="">All Sectors</option>
        </select>
        <select id="f-source" onchange="renderLeads()">
          <option value="">All Sources</option>
          <option value="entrackr">Entrackr</option>
          <option value="inc42">Inc42</option>
          <option value="yourstory">YourStory</option>
          <option value="ettech">ET Tech</option>
        </select>
        <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:5px;cursor:pointer;">
          <input id="f-hide-nomx" type="checkbox" checked onchange="renderDetail()" /> Hide no-MX
        </label>
        <input id="f-search" type="text" placeholder="Search startup, founder, city..." oninput="renderLeads()" style="width:200px;" />
      </div>
    </div>

    <div class="split">
      <div id="deal-list" class="deal-list"></div>
      <div id="deal-detail" class="inspector"></div>
    </div>
  </section>

  <!-- FOLLOWUPS TAB -->
  <section id="view-followups" class="hidden">
    <div class="panel">
      <h2 style="margin:0 0 10px;font-size:15px;">Companies Emailed ≥ 6 Days Ago (No Reply Yet)</h2>
      <div id="followups-body"></div>
    </div>
  </section>

  <!-- ANALYTICS TAB -->
  <section id="view-analytics" class="hidden">
    <div class="grid-3" style="margin-bottom:14px;">
      <div class="panel">
        <h2 style="margin:0 0 12px;font-size:15px;">Deals by Funding Stage</h2>
        <div id="chart-stage"></div>
      </div>
      <div class="panel">
        <h2 style="margin:0 0 12px;font-size:15px;">Performance by Sector</h2>
        <div id="chart-sector"></div>
      </div>
      <div class="panel">
        <h2 style="margin:0 0 12px;font-size:15px;">Performance by Source</h2>
        <div id="chart-source"></div>
      </div>
    </div>
    <div class="panel">
      <h2 style="margin:0 0 10px;font-size:15px;">How Fit Score (0–100) Works</h2>
      <div class="grid-3">
        <div class="meta-box"><strong>Recency (30 pts)</strong><br/><span style="color:var(--muted)">&lt;24h = 30 pts, 1–2d = 24 pts, 3–5d = 18 pts. Speed wins.</span></div>
        <div class="meta-box"><strong>Stage &amp; Round Size (25 pts)</strong><br/><span style="color:var(--muted)">Pre-seed/Seed (+15) + $0.2M–$8M sweet spot (+10) where founders still hire directly.</span></div>
        <div class="meta-box"><strong>Sector + Hiring + Live (45 pts)</strong><br/><span style="color:var(--muted)">Sector/stack match (+20), explicit hiring signal (+15), live product/MX (+10).</span></div>
      </div>
    </div>
  </section>
</div>

<div id="toast" class="toast"></div>

<script>
let STATE = { deals: [], stats: {}, followups: [] };
let preset = "early";
let selectedId = null;
const CHART_COLORS = ["#3b82f6", "#10b981", "#f59e0b", "#a855f7", "#ec4899", "#06b6d4"];

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 2200);
}

function esc(s) {
  return String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
}

function switchTab(t) {
  ["leads", "followups", "analytics"].forEach(name => {
    document.getElementById("view-" + name).classList.toggle("hidden", name !== t);
    document.getElementById("tab-" + name).classList.toggle("active", name === t);
  });
  if (t === "analytics") renderAnalytics();
  if (t === "followups") renderFollowups();
}

function setPreset(p) {
  preset = p;
  document.querySelectorAll(".preset-btn").forEach(b => {
    b.classList.toggle("btn-primary", b.dataset.preset === p);
  });
  renderLeads();
}

async function loadData(showNotice = false) {
  const resp = await fetch("/api/data");
  STATE = await resp.json();

  const deals = STATE.deals || [];
  const stats = STATE.stats || {};
  const earlyCount = deals.filter(d => ["pre-seed", "seed"].includes(d.funding_stage)).length;
  const sentContacts = deals.reduce((acc, d) => acc + d.contacts.filter(c => c.outreach_status === "sent").length, 0);

  document.getElementById("kpi-early").textContent = earlyCount;
  document.getElementById("kpi-total").textContent = stats.total_deals ?? deals.length;
  document.getElementById("kpi-safe").textContent = stats.safe_emails ?? 0;
  document.getElementById("kpi-li").textContent = stats.contacts_with_linkedin ?? 0;
  document.getElementById("kpi-contacts").textContent = stats.total_contacts ?? 0;
  document.getElementById("kpi-fu").textContent = (STATE.followups || []).length;
  document.getElementById("tab-fu-cnt").textContent = (STATE.followups || []).length;
  document.getElementById("kpi-sent").textContent = `${sentContacts} / 20`;
  document.getElementById("kpi-sent-bar").style.width = `${Math.min(100, (sentContacts / 20) * 100)}%`;

  // Populate sector dropdown dynamically
  const secSel = document.getElementById("f-sector");
  const curSec = secSel.value;
  const sectors = [...new Set(deals.map(d => d.sector).filter(Boolean))].sort();
  secSel.innerHTML = `<option value="">All Sectors</option>` + sectors.map(s => `<option value="${esc(s)}">${esc(s)}</option>`).join("");
  secSel.value = curSec;

  renderLeads();
  renderFollowups();
  if (showNotice) toast("Refreshed live SQLite data");
}

function getFiltered() {
  const sec = document.getElementById("f-sector").value;
  const src = document.getElementById("f-source").value;
  const q = document.getElementById("f-search").value.trim().toLowerCase();

  return (STATE.deals || []).filter(d => {
    if (preset === "early" && !["pre-seed", "seed"].includes(d.funding_stage)) return false;
    if (preset === "undisclosed" && d.funding_stage !== "undisclosed") return false;
    if (preset === "series-a" && !["pre-series-a", "series-a"].includes(d.funding_stage)) return false;
    if (sec && d.sector !== sec) return false;
    if (src && !(d.sources || [d.source]).includes(src)) return false;
    if (q) {
      const hay = `${d.company_name} ${d.sector} ${d.city || ""} ${d.why_it_fits} ${(d.contacts || []).map(c => c.name).join(" ")}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function renderLeads() {
  const deals = getFiltered();
  const list = document.getElementById("deal-list");
  if (!deals.length) {
    list.innerHTML = `<div class="panel" style="color:var(--muted);text-align:center;">No startups match these filters.</div>`;
    return;
  }
  if (!deals.some(d => d.id === selectedId)) selectedId = deals[0].id;

  list.innerHTML = deals.map(d => {
    const safeEmails = (d.contacts || []).filter(c => c.email && c.email_status !== "inferred_no_mx").length;
    const scCls = d.fit_score >= 80 ? "score-hi" : (d.fit_score >= 65 ? "score-mid" : "score-low");
    const sel = d.id === selectedId ? "selected" : "";
    return `
      <div class="deal-card ${sel}" onclick="selectDeal(${d.id})">
        <div style="min-width:0;flex:1;">
          <div class="title-row" style="gap:6px;">
            <strong style="font-size:15px;">${esc(d.company_name)}</strong>
            <span class="pill pill-stage">${esc(d.funding_stage)}</span>
            <span style="color:var(--success);font-weight:600;font-size:12px;">${esc(d.amount_raw || "-")}</span>
            ${d.hiring_signal ? `<span class="pill pill-hire">Hiring</span>` : ""}
            ${d.outcome && d.outcome !== "none" ? `<span class="pill pill-warn">${esc(d.outcome)}</span>` : ""}
            ${d.personalization_hook ? `<span class="pill">Hook</span>` : ""}
          </div>
          <div style="font-size:12px;color:var(--muted);margin-top:4px;">${esc(d.why_it_fits)}</div>
          <div style="font-size:12px;color:var(--muted);margin-top:7px;display:flex;gap:8px;flex-wrap:wrap;">
            <span>${esc(d.city || "India")}</span>·
            <span>${(d.sources || [d.source]).map(s => esc(s.toUpperCase())).join(" + ")}</span>·
            <span>${safeEmails}/${(d.contacts || []).length} safe emails</span>
            ${d.domain ? `· <span style="color:#60a5fa;">${esc(d.domain)}</span>` : ""}
          </div>
        </div>
        <div class="score-box ${scCls}">
          <span class="score-num">${d.fit_score}</span>
          <span class="score-lbl">FIT</span>
        </div>
      </div>
    `;
  }).join("");

  renderDetail();
}

function selectDeal(id) {
  selectedId = id;
  renderLeads();
}

function renderDetail() {
  const d = (STATE.deals || []).find(x => x.id === selectedId);
  const el = document.getElementById("deal-detail");
  if (!d) return;

  const hideNoMx = document.getElementById("f-hide-nomx").checked;
  const allContacts = d.contacts || [];
  const visible = allContacts.filter(c => !(hideNoMx && c.email_status === "inferred_no_mx"));
  const hiddenNoMx = allContacts.length - visible.length;

  const contactsHtml = visible.length ? visible.map(c => {
    const sent = c.outreach_status === "sent";
    const backups = (c.candidate_emails || []).filter(e => e !== c.email).slice(0, 3);
    return `
      <div class="contact-card">
        <div class="row-between">
          <div>
            <strong>${esc(c.name)}</strong>
            <div style="font-size:12px;color:var(--muted);">${esc(c.role)}</div>
          </div>
          <div style="display:flex;gap:6px;">
            ${c.linkedin_url ? `<a class="btn" href="${esc(c.linkedin_url)}" target="_blank" rel="noopener">LinkedIn ↗</a>` : ""}
            <button class="btn ${sent ? "btn-success" : ""}" onclick="toggleContactSent(${c.id}, '${sent ? "pending" : "sent"}')">
              ${sent ? "✓ Sent" : "Mark Sent"}
            </button>
          </div>
        </div>
        ${c.email ? `
          <div class="row-between">
            <div>
              <span class="mono">${esc(c.email)}</span>
              <span class="pill" style="margin-left:6px;">${esc(c.email_status)}</span>
            </div>
            <button class="btn" onclick="copyText('${esc(c.email)}')">Copy Email</button>
          </div>
          ${backups.length ? `<div class="mono" style="font-size:11px;color:var(--muted);">Backups: ${esc(backups.join(", "))}</div>` : ""}
        ` : `<div style="font-size:12px;color:var(--muted);">Not enriched yet — run <code>entrackr enrich --deal-id ${d.id}</code></div>`}
      </div>
    `;
  }).join("") : `<div class="meta-box" style="color:var(--muted);">${hiddenNoMx ? `All ${hiddenNoMx} contact(s) hidden (no MX record). Uncheck "Hide no-MX" to view.` : "No founders extracted for this article."}</div>`;

  el.innerHTML = `
    <div class="row-between" style="border-bottom:1px solid var(--border);padding-bottom:10px;">
      <div>
        <div style="font-size:16px;font-weight:700;">#${d.id} ${esc(d.company_name)}</div>
        <div style="font-size:12px;color:var(--muted);margin-top:2px;">${esc(d.why_it_fits)}</div>
      </div>
      <div style="text-align:right;">
        <div style="font-size:18px;font-weight:800;color:${d.fit_score >= 80 ? "var(--success)" : "#93c5fd"}">${d.fit_score}/100</div>
        <div style="font-size:11px;color:var(--muted);">${esc((d.published_at || "").slice(0, 10))}</div>
      </div>
    </div>

    <div class="meta-grid">
      <div class="meta-box"><span style="color:var(--muted)">Domain / Mail</span><br/>${d.domain ? `<a href="${esc(d.website)}" target="_blank">${esc(d.domain)}</a>` : "-"} ${d.mx_provider ? `· ${esc(d.mx_provider)}` : ""}</div>
      <div class="meta-box"><span style="color:var(--muted)">Investors</span><br/>${esc((d.investors || []).slice(0, 3).join(", ") || "-")}</div>
      <div class="meta-box"><span style="color:var(--muted)">Sent / Follow-up Due</span><br/>${esc((d.sent_at || "-").slice(0, 10))} / ${esc((d.followup_due || "-").slice(0, 10))}</div>
      <div class="meta-box"><span style="color:var(--muted)">Sources</span><br/>${esc((d.sources || [d.source]).join(", "))}</div>
    </div>

    <div style="font-size:13px;">${esc(d.summary)}</div>
    ${d.hiring_signal ? `<div class="hiring-box"><strong style="color:var(--success)">Hiring Signal:</strong> ${esc(d.hiring_signal)}</div>` : ""}
    <div><a href="${esc(d.article_url)}" target="_blank" rel="noopener" style="font-size:12px;">Read source article ↗</a></div>

    <div style="display:flex;flex-direction:column;gap:8px;">
      <div class="row-between">
        <strong style="font-size:12px;color:var(--muted);text-transform:uppercase;">Founders &amp; Direct Contacts (${visible.length})</strong>
        ${hiddenNoMx ? `<span style="font-size:12px;color:var(--warning);">${hiddenNoMx} no-MX hidden</span>` : ""}
      </div>
      ${contactsHtml}
    </div>

    <div style="border-top:1px solid var(--border);padding-top:12px;display:flex;flex-direction:column;gap:8px;">
      <div class="row-between">
        <strong style="font-size:12px;">Personalization Hook (saved to SQLite)</strong>
        <button class="btn btn-primary" onclick="saveHook(${d.id})">Save Hook</button>
      </div>
      <textarea id="hook-box" rows="2" placeholder="Write the specific observation you'll mention in your cold email...">${esc(d.personalization_hook || "")}</textarea>

      <div class="row-between" style="margin-top:4px;">
        <strong style="font-size:12px;">Outcome:</strong>
        <div style="display:flex;gap:5px;flex-wrap:wrap;">
          ${["none","replied","call","rejected","skip"].map(o => `
            <button class="btn ${d.outcome === o ? "btn-primary" : ""}" onclick="saveOutcome(${d.id}, '${o}')">${o}</button>
          `).join("")}
        </div>
      </div>
    </div>
  `;
}

async function saveHook(dealId) {
  const hook = document.getElementById("hook-box").value;
  await fetch(`/api/deals/${dealId}/hook`, {
    method: "POST", headers: {"Content-Type":"application/json"},
    body: JSON.stringify({ hook })
  });
  toast("Saved personalization hook to SQLite");
  await loadData(false);
}

async function saveOutcome(dealId, outcome) {
  await fetch(`/api/deals/${dealId}/outcome`, {
    method: "POST", headers: {"Content-Type":"application/json"},
    body: JSON.stringify({ outcome })
  });
  toast(`Outcome updated → ${outcome}`);
  await loadData(false);
}

async function toggleContactSent(contactId, status) {
  await fetch(`/api/contacts/${contactId}/status`, {
    method: "POST", headers: {"Content-Type":"application/json"},
    body: JSON.stringify({ status })
  });
  toast(status === "sent" ? "Marked sent (6-day follow-up scheduled)" : "Reset contact to pending");
  await loadData(false);
}

async function exportCsv() {
  const r = await fetch("/api/export", { method: "POST" });
  const data = await r.json();
  toast(`Exported ${data.deals} deals (${data.rows} rows) → ${data.path}`);
}

function renderFollowups() {
  const list = STATE.followups || [];
  const el = document.getElementById("followups-body");
  if (!list.length) {
    el.innerHTML = `<div style="color:var(--muted);font-size:13px;">No follow-ups due right now. When you mark a founder <strong>Sent</strong>, they automatically appear here 6 days later if there is no reply.</div>`;
    return;
  }
  el.innerHTML = `<table>
    <thead><tr><th>Company</th><th>Sent</th><th>Due</th><th>Days</th><th>Emails</th><th>Personalization Hook</th></tr></thead>
    <tbody>
      ${list.map(d => `
        <tr>
          <td><strong>${esc(d.company_name)}</strong></td>
          <td>${esc((d.sent_at || "-").slice(0,10))}</td>
          <td style="color:var(--warning)">${esc((d.followup_due || "-").slice(0,10))}</td>
          <td>${d.days_since_sent}d</td>
          <td class="mono">${esc((d.contacts || []).map(c => c.email).filter(Boolean).join(", "))}</td>
          <td>${esc(d.personalization_hook || "-")}</td>
        </tr>
      `).join("")}
    </tbody>
  </table>`;
}

function renderBar(elId, rows) {
  const max = Math.max(1, ...rows.map(r => r.val));
  document.getElementById(elId).innerHTML = rows.map((r, i) => `
    <div class="bar-row">
      <div class="row-between"><span>${esc(r.label)}</span><span class="mono" style="color:var(--muted)">${esc(r.right)}</span></div>
      <div class="bar-track"><div class="bar-fill" style="width:${Math.round((r.val/max)*100)}%;background:${CHART_COLORS[i % CHART_COLORS.length]}"></div></div>
    </div>
  `).join("");
}

function renderAnalytics() {
  const s = STATE.stats || {};
  renderBar("chart-stage", Object.entries(s.by_stage || {}).map(([k, v]) => ({ label: k, val: v, right: `${v} deals` })));
  renderBar("chart-sector", (s.by_sector || []).map(r => ({
    label: r.sector, val: r.total, right: `${r.total} deals · ${r.sent} sent · ${r.sent ? r.reply_rate + "% reply" : "-"}`
  })));
  renderBar("chart-source", (s.by_source || []).map(r => ({
    label: r.source, val: r.total, right: `${r.total} deals · ${r.sent} sent · ${r.sent ? r.reply_rate + "% reply" : "-"}`
  })));
}

function copyText(txt) {
  navigator.clipboard.writeText(txt).then(() => toast(`Copied ${txt}`));
}

loadData(false);
</script>
</body>
</html>
"""


def make_handler(db_path: Optional[Path] = None) -> type[BaseHTTPRequestHandler]:
    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            logger.debug("Dashboard HTTP: " + format, *args)

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html_str: str) -> None:
            body = html_str.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            try:
                return json.loads(raw)
            except Exception:
                return {}

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                self._send_html(DASHBOARD_HTML)
                return

            if parsed.path == "/api/data":
                with TrackerDB(db_path) as db:
                    rows = db.list_deals(order_by="score", limit=200)
                    deals = []
                    for r in rows:
                        full = db.get_deal(r["id"])
                        if full:
                            full.pop("raw_body", None)
                            deals.append(full)
                    stats = db.get_stats()
                    followups = db.get_due_followups(min_days=6)
                    for fu in followups:
                        fu.pop("raw_body", None)
                self._send_json({"deals": deals, "stats": stats, "followups": followups})
                return

            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            body = self._read_json_body()

            m_hook = re.match(r"^/api/deals/(\d+)/hook$", parsed.path)
            if m_hook:
                deal_id = int(m_hook.group(1))
                with TrackerDB(db_path) as db:
                    ok = db.set_personalization_hook(deal_id, str(body.get("hook", "")))
                self._send_json({"ok": ok}, status=HTTPStatus.OK if ok else HTTPStatus.NOT_FOUND)
                return

            m_out = re.match(r"^/api/deals/(\d+)/outcome$", parsed.path)
            if m_out:
                deal_id = int(m_out.group(1))
                val = str(body.get("outcome", "none")).strip().lower()
                if val not in OUTCOMES:
                    self._send_json({"error": "Invalid outcome"}, status=HTTPStatus.BAD_REQUEST)
                    return
                with TrackerDB(db_path) as db:
                    ok = db.set_deal_outcome(deal_id, val)
                self._send_json({"ok": ok}, status=HTTPStatus.OK if ok else HTTPStatus.NOT_FOUND)
                return

            m_contact = re.match(r"^/api/contacts/(\d+)/status$", parsed.path)
            if m_contact:
                contact_id = int(m_contact.group(1))
                val = str(body.get("status", "pending")).strip().lower()
                if val not in CONTACT_STATUSES:
                    self._send_json({"error": "Invalid status"}, status=HTTPStatus.BAD_REQUEST)
                    return
                with TrackerDB(db_path) as db:
                    ok = db.update_contact_status(contact_id, val)
                self._send_json({"ok": ok}, status=HTTPStatus.OK if ok else HTTPStatus.NOT_FOUND)
                return

            if parsed.path == "/api/export":
                with TrackerDB(db_path) as db:
                    csv_path, deal_cnt, row_cnt, excl_cnt = export_leads_csv(
                        db, stages=list(DEFAULT_STAGES), top=20, include_no_mx=False
                    )
                self._send_json(
                    {
                        "path": str(csv_path),
                        "deals": deal_cnt,
                        "rows": row_cnt,
                        "excluded_no_mx": excl_cnt,
                    }
                )
                return

            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    return DashboardHandler


def run_dashboard_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    db_path: Optional[Path] = None,
) -> None:
    """Start the local dashboard HTTP server."""
    server = ThreadingHTTPServer((host, port), make_handler(db_path))
    logger.info("Dashboard listening at http://%s:%d", host, port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
