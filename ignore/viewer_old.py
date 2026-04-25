"""
viewer.py — Local Flask review interface for scraped Poshmark listings.

Usage:
    python viewer.py
    python viewer.py --port 5001
    python viewer.py --host 0.0.0.0   # expose on LAN

Then open http://localhost:5000 in your browser.
"""

import argparse
import sqlite3
from pathlib import Path

from flask import Flask, jsonify, render_template_string, request, send_from_directory

from config import DB_PATH, IMAGE_DIR

app = Flask(__name__)

# ── DB helpers ─────────────────────────────────────────────────────────────────

def _connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_review_columns():
    """Add review columns to listings table if they don't already exist."""
    with _connect() as conn:
        existing = {
            row[1]
            for row in conn.execute("PRAGMA table_info(listings)").fetchall()
        }
        if "reviewed" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN reviewed INTEGER DEFAULT 0")
        if "interested" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN interested INTEGER DEFAULT 0")
        if "notes" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN notes TEXT DEFAULT ''")


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template_string(HTML_TEMPLATE)


@app.route("/api/listings")
def api_listings():
    nwt        = request.args.get("nwt")           # "1" | "0" | ""
    reviewed   = request.args.get("reviewed")      # "1" | "0" | ""
    interested = request.args.get("interested")    # "1" | "0" | ""
    min_price  = request.args.get("min_price", type=float)
    max_price  = request.args.get("max_price", type=float)
    keyword    = request.args.get("keyword", "").strip()
    since      = request.args.get("since", "all")  # "1d" | "7d" | "all"

    conditions = []
    params     = []

    if nwt in ("0", "1"):
        conditions.append("is_nwt = ?")
        params.append(int(nwt))

    if reviewed in ("0", "1"):
        conditions.append("reviewed = ?")
        params.append(int(reviewed))

    if interested in ("0", "1"):
        conditions.append("interested = ?")
        params.append(int(interested))

    if min_price is not None:
        conditions.append("price >= ?")
        params.append(min_price)

    if max_price is not None:
        conditions.append("price <= ?")
        params.append(max_price)

    if keyword:
        conditions.append("title LIKE ?")
        params.append(f"%{keyword}%")

    if since == "1d":
        conditions.append("scraped_at >= datetime('now', '-1 day')")
    elif since == "7d":
        conditions.append("scraped_at >= datetime('now', '-7 days')")

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    sql = f"""
        SELECT listing_id, lister_id, title, price, size,
               is_nwt, title_says_nwt, post_url, image_url,
               local_image, scraped_at, first_seen_at,
               reviewed, interested, notes
          FROM listings
         {where}
         ORDER BY scraped_at DESC
    """

    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()

    return jsonify([dict(r) for r in rows])


@app.route("/api/stats")
def api_stats():
    with _connect() as conn:
        total     = conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        new_today = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE scraped_at >= datetime('now','-1 day')"
        ).fetchone()[0]
        unreviewed = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE reviewed = 0"
        ).fetchone()[0]
        interested = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE interested = 1"
        ).fetchone()[0]
        last_run = conn.execute(
            "SELECT finished_at, status FROM scrape_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()

    return jsonify({
        "total":      total,
        "new_today":  new_today,
        "unreviewed": unreviewed,
        "interested": interested,
        "last_run":   dict(last_run) if last_run else None,
    })


@app.route("/api/review/<listing_id>", methods=["POST"])
def api_review(listing_id):
    data = request.get_json()
    fields = {}
    if "reviewed"   in data: fields["reviewed"]   = int(bool(data["reviewed"]))
    if "interested" in data: fields["interested"] = int(bool(data["interested"]))
    if "notes"      in data: fields["notes"]       = str(data["notes"])

    if not fields:
        return jsonify({"error": "No valid fields"}), 400

    set_clause = ", ".join(f"{k} = ?" for k in fields)
    with _connect() as conn:
        conn.execute(
            f"UPDATE listings SET {set_clause} WHERE listing_id = ?",
            [*fields.values(), listing_id],
        )

    return jsonify({"ok": True})


@app.route("/api/open/<listing_id>", methods=["POST"])
def api_open(listing_id):
    with _connect() as conn:
        row = conn.execute(
            "SELECT post_url FROM listings WHERE listing_id = ?", (listing_id,)
        ).fetchone()

    if row and row["post_url"]:
        # Auto-mark as reviewed when opened
        with _connect() as conn:
            conn.execute(
                "UPDATE listings SET reviewed = 1 WHERE listing_id = ?", (listing_id,)
            )
        # Return the URL to the frontend — JS will open it via window.open()
        # (server-side webbrowser.open is unreliable inside Flask threads)
        return jsonify({"ok": True, "url": row["post_url"]})

    return jsonify({"error": "Listing not found"}), 404


@app.route("/images/<path:filename>")
def serve_image(filename):
    return send_from_directory(IMAGE_DIR, filename)


# ── HTML Template ──────────────────────────────────────────────────────────────

HTML_TEMPLATE = r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>POSH MONITOR</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Playfair+Display:ital,wght@0,400;0,700;0,900;1,400;1,700&family=DM+Mono:wght@300;400;500&family=DM+Sans:wght@300;400;500&display=swap" rel="stylesheet">
<style>
  /* ── Tokens ── */
  :root {
    --ink:       #1a1008;
    --paper:     #f5f0e8;
    --cream:     #ede7d8;
    --rule:      #c8b89a;
    --accent:    #b5341a;
    --gold:      #c9962a;
    --sage:      #4a6741;
    --ghost:     #8a7a68;
    --card-bg:   #faf7f2;
    --shadow:    0 2px 12px rgba(26,16,8,0.10);
    --shadow-lg: 0 8px 32px rgba(26,16,8,0.16);
  }

  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

  body {
    background: var(--paper);
    color: var(--ink);
    font-family: 'DM Sans', sans-serif;
    font-weight: 300;
    min-height: 100vh;
  }

  /* ── Masthead ── */
  .masthead {
    border-bottom: 3px double var(--ink);
    padding: 0 2.5rem;
    background: var(--paper);
    position: sticky;
    top: 0;
    z-index: 100;
  }
  .masthead__top {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    padding: 1.2rem 0 0.4rem;
    border-bottom: 1px solid var(--rule);
  }
  .masthead__logo {
    font-family: 'Playfair Display', serif;
    font-size: 2.2rem;
    font-weight: 900;
    letter-spacing: -0.02em;
    line-height: 1;
  }
  .masthead__logo span { color: var(--accent); font-style: italic; }
  .masthead__tagline {
    font-family: 'DM Mono', monospace;
    font-size: 0.68rem;
    letter-spacing: 0.18em;
    text-transform: uppercase;
    color: var(--ghost);
  }
  .masthead__stats {
    display: flex;
    gap: 2rem;
    padding: 0.55rem 0;
  }
  .stat {
    display: flex;
    flex-direction: column;
    align-items: center;
  }
  .stat__num {
    font-family: 'Playfair Display', serif;
    font-size: 1.4rem;
    font-weight: 700;
    line-height: 1;
  }
  .stat__label {
    font-family: 'DM Mono', monospace;
    font-size: 0.58rem;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: var(--ghost);
    margin-top: 2px;
  }
  .stat--accent .stat__num { color: var(--accent); }
  .stat--gold   .stat__num { color: var(--gold); }
  .stat--sage   .stat__num { color: var(--sage); }

  /* ── Filter bar ── */
  .filter-bar {
    background: var(--cream);
    border-bottom: 1px solid var(--rule);
    padding: 0.75rem 2.5rem;
    display: flex;
    flex-wrap: wrap;
    gap: 0.75rem;
    align-items: center;
  }
  .filter-group {
    display: flex;
    align-items: center;
    gap: 0.4rem;
  }
  .filter-label {
    font-family: 'DM Mono', monospace;
    font-size: 0.62rem;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: var(--ghost);
  }
  .filter-bar input[type="text"],
  .filter-bar input[type="number"],
  .filter-bar select {
    background: var(--card-bg);
    border: 1px solid var(--rule);
    border-radius: 2px;
    padding: 0.3rem 0.6rem;
    font-family: 'DM Sans', sans-serif;
    font-size: 0.82rem;
    color: var(--ink);
    outline: none;
    transition: border-color 0.15s;
  }
  .filter-bar input:focus,
  .filter-bar select:focus { border-color: var(--accent); }
  .filter-bar input[type="number"] { width: 5rem; }
  .filter-bar input[type="text"]   { width: 12rem; }
  .btn-filter {
    background: var(--ink);
    color: var(--paper);
    border: none;
    border-radius: 2px;
    padding: 0.35rem 1rem;
    font-family: 'DM Mono', monospace;
    font-size: 0.68rem;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    cursor: pointer;
    transition: background 0.15s;
  }
  .btn-filter:hover { background: var(--accent); }
  .btn-reset {
    background: transparent;
    color: var(--ghost);
    border: 1px solid var(--rule);
    border-radius: 2px;
    padding: 0.3rem 0.8rem;
    font-family: 'DM Mono', monospace;
    font-size: 0.65rem;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    cursor: pointer;
    transition: all 0.15s;
  }
  .btn-reset:hover { border-color: var(--ink); color: var(--ink); }

  /* ── Results bar ── */
  .results-bar {
    padding: 0.6rem 2.5rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    border-bottom: 1px solid var(--rule);
  }
  .results-count {
    font-family: 'DM Mono', monospace;
    font-size: 0.68rem;
    letter-spacing: 0.1em;
    color: var(--ghost);
    text-transform: uppercase;
  }
  .results-count strong { color: var(--ink); }
  .last-run {
    font-family: 'DM Mono', monospace;
    font-size: 0.62rem;
    color: var(--ghost);
  }
  .run-ok   { color: var(--sage); }
  .run-err  { color: var(--accent); }

  /* ── Grid ── */
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
    gap: 1.5rem;
    padding: 1.8rem 2.5rem 3rem;
  }

  /* ── Card ── */
  .card {
    background: var(--card-bg);
    border: 1px solid var(--rule);
    border-radius: 3px;
    overflow: hidden;
    box-shadow: var(--shadow);
    display: flex;
    flex-direction: column;
    transition: box-shadow 0.2s, transform 0.2s;
    animation: fadeUp 0.35s ease both;
  }
  .card:hover {
    box-shadow: var(--shadow-lg);
    transform: translateY(-3px);
  }
  .card.is-reviewed    { opacity: 0.72; }
  .card.is-interested  { border-color: var(--gold); }

  @keyframes fadeUp {
    from { opacity: 0; transform: translateY(12px); }
    to   { opacity: 1; transform: translateY(0); }
  }

  .card__image-wrap {
    position: relative;
    aspect-ratio: 3 / 4;
    overflow: hidden;
    background: var(--cream);
    cursor: pointer;
  }
  .card__image-wrap img {
    width: 100%;
    height: 100%;
    object-fit: cover;
    transition: transform 0.4s ease;
    display: block;
  }
  .card__image-wrap:hover img { transform: scale(1.04); }
  .card__image-placeholder {
    width: 100%;
    height: 100%;
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--rule);
    font-family: 'DM Mono', monospace;
    font-size: 0.7rem;
    letter-spacing: 0.1em;
  }

  .card__badges {
    position: absolute;
    top: 0.6rem;
    left: 0.6rem;
    display: flex;
    gap: 0.3rem;
    flex-wrap: wrap;
  }
  .badge {
    font-family: 'DM Mono', monospace;
    font-size: 0.58rem;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    padding: 0.2rem 0.45rem;
    border-radius: 1px;
    font-weight: 500;
  }
  .badge--nwt      { background: var(--accent); color: #fff; }
  .badge--reviewed { background: var(--ink);    color: var(--paper); }
  .badge--interest { background: var(--gold);   color: var(--ink); }

  .card__body {
    padding: 0.85rem 1rem 0.6rem;
    flex: 1;
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
  }
  .card__title {
    font-family: 'Playfair Display', serif;
    font-size: 0.92rem;
    font-weight: 400;
    line-height: 1.35;
    color: var(--ink);
  }
  .card__meta {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    margin-top: auto;
    padding-top: 0.4rem;
  }
  .card__price {
    font-family: 'Playfair Display', serif;
    font-size: 1.25rem;
    font-weight: 700;
    color: var(--accent);
  }
  .card__size {
    font-family: 'DM Mono', monospace;
    font-size: 0.65rem;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: var(--ghost);
    background: var(--cream);
    padding: 0.18rem 0.45rem;
    border-radius: 2px;
  }
  .card__date {
    font-family: 'DM Mono', monospace;
    font-size: 0.6rem;
    color: var(--rule);
    letter-spacing: 0.06em;
  }

  /* ── Card actions ── */
  .card__actions {
    display: flex;
    border-top: 1px solid var(--rule);
  }
  .card__actions button {
    flex: 1;
    background: transparent;
    border: none;
    border-right: 1px solid var(--rule);
    padding: 0.55rem 0.25rem;
    font-family: 'DM Mono', monospace;
    font-size: 0.6rem;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    color: var(--ghost);
    cursor: pointer;
    transition: background 0.15s, color 0.15s;
  }
  .card__actions button:last-child { border-right: none; }
  .card__actions button:hover { background: var(--cream); color: var(--ink); }
  .card__actions button.active-interest { color: var(--gold); }
  .card__actions button.active-reviewed { color: var(--sage); }

  /* ── Notes ── */
  .card__notes {
    padding: 0 1rem 0.7rem;
  }
  .card__notes textarea {
    width: 100%;
    background: var(--cream);
    border: 1px solid var(--rule);
    border-radius: 2px;
    padding: 0.4rem 0.5rem;
    font-family: 'DM Sans', sans-serif;
    font-size: 0.78rem;
    color: var(--ink);
    resize: vertical;
    min-height: 52px;
    outline: none;
    transition: border-color 0.15s;
  }
  .card__notes textarea:focus { border-color: var(--accent); }

  /* ── Empty state ── */
  .empty {
    grid-column: 1 / -1;
    text-align: center;
    padding: 5rem 2rem;
  }
  .empty__headline {
    font-family: 'Playfair Display', serif;
    font-size: 2rem;
    font-style: italic;
    color: var(--rule);
    margin-bottom: 0.5rem;
  }
  .empty__sub {
    font-family: 'DM Mono', monospace;
    font-size: 0.7rem;
    color: var(--rule);
    letter-spacing: 0.1em;
  }

  /* ── Divider rule ── */
  .section-rule {
    display: flex;
    align-items: center;
    gap: 1rem;
    padding: 0 2.5rem;
    margin: 0.5rem 0;
  }
  .section-rule__line { flex: 1; height: 1px; background: var(--rule); }
  .section-rule__text {
    font-family: 'DM Mono', monospace;
    font-size: 0.62rem;
    letter-spacing: 0.16em;
    text-transform: uppercase;
    color: var(--ghost);
  }
</style>
</head>
<body>

<!-- Masthead -->
<header class="masthead">
  <div class="masthead__top">
    <div>
      <div class="masthead__logo">POSH <span>Monitor</span></div>
      <div class="masthead__tagline">Men &mdash; Shirts &mdash; XXS &mdash; New York City</div>
    </div>
    <div class="masthead__stats" id="stats">
      <div class="stat">
        <div class="stat__num" id="s-total">—</div>
        <div class="stat__label">Total</div>
      </div>
      <div class="stat stat--accent">
        <div class="stat__num" id="s-today">—</div>
        <div class="stat__label">Today</div>
      </div>
      <div class="stat stat--gold">
        <div class="stat__num" id="s-interest">—</div>
        <div class="stat__label">Saved</div>
      </div>
      <div class="stat stat--sage">
        <div class="stat__num" id="s-unrev">—</div>
        <div class="stat__label">Unseen</div>
      </div>
    </div>
  </div>

  <!-- Filters -->
  <div class="filter-bar">
    <div class="filter-group">
      <span class="filter-label">Keyword</span>
      <input type="text" id="f-keyword" placeholder="brand, style…">
    </div>
    <div class="filter-group">
      <span class="filter-label">Price $</span>
      <input type="number" id="f-min" placeholder="min" min="0">
      <span class="filter-label">–</span>
      <input type="number" id="f-max" placeholder="max" min="0">
    </div>
    <div class="filter-group">
      <span class="filter-label">NWT</span>
      <select id="f-nwt">
        <option value="">All</option>
        <option value="1">Yes</option>
        <option value="0">No</option>
      </select>
    </div>
    <div class="filter-group">
      <span class="filter-label">Reviewed</span>
      <select id="f-reviewed">
        <option value="0">Unseen</option>
        <option value="">All</option>
        <option value="1">Seen</option>
      </select>
    </div>
    <div class="filter-group">
      <span class="filter-label">Saved</span>
      <select id="f-interested">
        <option value="">All</option>
        <option value="1">Yes</option>
        <option value="0">No</option>
      </select>
    </div>
    <div class="filter-group">
      <span class="filter-label">Since</span>
      <select id="f-since">
        <option value="all">All time</option>
        <option value="1d">24 hours</option>
        <option value="7d">7 days</option>
      </select>
    </div>
    <button class="btn-filter" onclick="loadListings()">Apply</button>
    <button class="btn-reset" onclick="resetFilters()">Reset</button>
  </div>
</header>

<!-- Results bar -->
<div class="results-bar">
  <div class="results-count" id="results-label">Loading…</div>
  <div class="last-run" id="last-run"></div>
</div>

<!-- Grid -->
<main class="grid" id="grid"></main>

<script>
// ── State ──────────────────────────────────────────────────────────────────────
const noteTimers = {};

// ── Boot ───────────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  loadStats();
  loadListings();
  // Refresh stats every 2 minutes
  setInterval(loadStats, 120_000);
});

// ── Stats ──────────────────────────────────────────────────────────────────────
async function loadStats() {
  const r = await fetch('/api/stats');
  const d = await r.json();
  document.getElementById('s-total').textContent   = d.total;
  document.getElementById('s-today').textContent   = d.new_today;
  document.getElementById('s-interest').textContent = d.interested;
  document.getElementById('s-unrev').textContent   = d.unreviewed;

  if (d.last_run) {
    const dt  = new Date(d.last_run.finished_at).toLocaleString();
    const cls = d.last_run.status === 'ok' ? 'run-ok' : 'run-err';
    document.getElementById('last-run').innerHTML =
      `Last scrape: <span class="${cls}">${dt} &mdash; ${d.last_run.status}</span>`;
  }
}

// ── Listings ───────────────────────────────────────────────────────────────────
async function loadListings() {
  const params = new URLSearchParams();
  const val = id => document.getElementById(id).value;

  if (val('f-keyword'))    params.set('keyword',    val('f-keyword'));
  if (val('f-min'))        params.set('min_price',  val('f-min'));
  if (val('f-max'))        params.set('max_price',  val('f-max'));
  if (val('f-nwt') !== '') params.set('nwt',        val('f-nwt'));
  if (val('f-reviewed') !== '') params.set('reviewed', val('f-reviewed'));
  if (val('f-interested') !== '') params.set('interested', val('f-interested'));
  if (val('f-since') !== 'all') params.set('since', val('f-since'));

  const grid = document.getElementById('grid');
  grid.innerHTML = '';

  const r    = await fetch('/api/listings?' + params);
  const data = await r.json();

  document.getElementById('results-label').innerHTML =
    `<strong>${data.length}</strong> listing${data.length !== 1 ? 's' : ''}`;

  if (data.length === 0) {
    grid.innerHTML = `
      <div class="empty">
        <div class="empty__headline">Nothing here yet.</div>
        <div class="empty__sub">Try adjusting your filters, or run a scrape.</div>
      </div>`;
    return;
  }

  data.forEach((item, i) => {
    const card = buildCard(item, i);
    grid.appendChild(card);
  });
}

// ── Card builder ───────────────────────────────────────────────────────────────
function buildCard(item, i) {
  const el = document.createElement('div');
  el.className = [
    'card',
    item.reviewed  ? 'is-reviewed'  : '',
    item.interested ? 'is-interested' : '',
  ].join(' ').trim();
  el.dataset.id = item.listing_id;
  el.style.animationDelay = `${Math.min(i * 0.04, 0.6)}s`;

  // Debug: log raw item so you can inspect field values in DevTools console
  if (i === 0) console.log('[POSH] First listing raw data:', item);

  const imgSrc = item.local_image
    ? `/images/${item.local_image}`
    : (item.image_url || '');

  const dateStr = item.scraped_at
    ? new Date(item.scraped_at).toLocaleDateString('en-US', { month:'short', day:'numeric', year:'numeric' })
    : '';

  // Safely handle price — DB stores as REAL, JS receives as number or null
  const price = (item.price !== null && item.price !== undefined)
    ? `$${Number(item.price).toFixed(0)}`
    : 'No price';

  // Safely handle title — may be null if parser didn't extract it
  const title = item.title || '(No title)';

  el.innerHTML = `
    <div class="card__image-wrap" onclick="openListing('${item.listing_id}')">
      ${imgSrc
        ? `<img src="${imgSrc}" alt="${esc(title)}" loading="lazy">`
        : `<div class="card__image-placeholder">NO IMAGE</div>`}
      <div class="card__badges">
        ${item.is_nwt      ? `<span class="badge badge--nwt">NWT</span>` : ''}
        ${item.interested  ? `<span class="badge badge--interest">★ Saved</span>` : ''}
        ${item.reviewed    ? `<span class="badge badge--reviewed">Seen</span>` : ''}
      </div>
    </div>
    <div class="card__body">
      <div class="card__title">${esc(title)}</div>
      <div class="card__meta">
        <div class="card__price">${price}</div>
        <div class="card__size">${esc(item.size || '—')}</div>
      </div>
      <div class="card__date">${dateStr}</div>
    </div>
    <div class="card__notes">
      <textarea
        placeholder="Notes…"
        onchange="saveNote('${item.listing_id}', this.value)"
      >${esc(item.notes || '')}</textarea>
    </div>
    <div class="card__actions">
      <button
        class="${item.reviewed ? 'active-reviewed' : ''}"
        onclick="toggleReviewed('${item.listing_id}', this)"
      >${item.reviewed ? '✓ Seen' : 'Mark seen'}</button>
      <button
        class="${item.interested ? 'active-interest' : ''}"
        onclick="toggleInterested('${item.listing_id}', this)"
      >${item.interested ? '★ Saved' : '☆ Save'}</button>
      <button onclick="openListing('${item.listing_id}')">Open ↗</button>
    </div>
  `;
  return el;
}

// ── Actions ────────────────────────────────────────────────────────────────────
async function openListing(id) {
  const r    = await fetch(`/api/open/${id}`, { method: 'POST' });
  const data = await r.json();

  // Open the listing URL in a new tab directly from the browser
  if (data.url) {
    window.open(data.url, '_blank', 'noopener,noreferrer');
  } else {
    console.warn('No URL returned for listing', id);
  }

  // Reflect reviewed state on the card immediately
  const card = document.querySelector(`[data-id="${id}"]`);
  if (card) {
    card.classList.add('is-reviewed');
    const btn = card.querySelector('.card__actions button:first-child');
    if (btn) { btn.textContent = '✓ Seen'; btn.classList.add('active-reviewed'); }
    const badges = card.querySelector('.card__badges');
    if (badges && !badges.querySelector('.badge--reviewed')) {
      badges.insertAdjacentHTML('beforeend', `<span class="badge badge--reviewed">Seen</span>`);
    }
  }
  loadStats();
}

async function toggleReviewed(id, btn) {
  const current = btn.classList.contains('active-reviewed');
  const next    = !current;
  await patch(id, { reviewed: next });
  btn.classList.toggle('active-reviewed', next);
  btn.textContent = next ? '✓ Seen' : 'Mark seen';
  const card = document.querySelector(`[data-id="${id}"]`);
  if (card) card.classList.toggle('is-reviewed', next);
  loadStats();
}

async function toggleInterested(id, btn) {
  const current = btn.classList.contains('active-interest');
  const next    = !current;
  await patch(id, { interested: next });
  btn.classList.toggle('active-interest', next);
  btn.textContent = next ? '★ Saved' : '☆ Save';
  const card = document.querySelector(`[data-id="${id}"]`);
  if (card) card.classList.toggle('is-interested', next);
  loadStats();
}

function saveNote(id, value) {
  clearTimeout(noteTimers[id]);
  noteTimers[id] = setTimeout(() => patch(id, { notes: value }), 600);
}

async function patch(id, data) {
  await fetch(`/api/review/${id}`, {
    method:  'POST',
    headers: { 'Content-Type': 'application/json' },
    body:    JSON.stringify(data),
  });
}

// ── Filters ────────────────────────────────────────────────────────────────────
function resetFilters() {
  ['f-keyword','f-min','f-max'].forEach(id => document.getElementById(id).value = '');
  document.getElementById('f-nwt').value        = '';
  document.getElementById('f-reviewed').value   = '0';
  document.getElementById('f-interested').value = '';
  document.getElementById('f-since').value      = 'all';
  loadListings();
}

// ── Utils ──────────────────────────────────────────────────────────────────────
function esc(str) {
  return String(str ?? '')
    .replace(/&/g,'&amp;').replace(/</g,'&lt;')
    .replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
</script>
</body>
</html>
"""

# ── CLI ────────────────────────────────────────────────────────────────────────

def main():
    _ensure_review_columns()

    parser = argparse.ArgumentParser(description="Poshmark Monitor — Viewer")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    parser.add_argument("--port", default=5000, type=int, help="Port to bind (default: 5000)")
    args = parser.parse_args()

    print(f"\n  POSH MONITOR  →  http://{args.host}:{args.port}\n")
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()
