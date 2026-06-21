# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Poshmark Search Monitor** — A Python scraper that monitors Poshmark.com for new listings for the specified search URL, using Playwright browser automation, BeautifulSoup parsing, SQLite storage, and an Ollama-powered AI recommender system.

## Architecture

```text
┌─────────────────────────────────────────────────────────────────┐
│                        main.py                                  │
│         (entrypoint: scrape + scheduler orchestration)          │
└─────────────────────────────────────────────────────────────────┘
          │                    │                    │
          ▼                    ▼                    ▼
┌─────────────────┐  ┌─────────────────┐  ┌──────────────────┐
│   scraper.py    │  │    parser.py    │  │   storage.py     │
│  Playwright     │  │  BeautifulSoup  │  │  SQLite + image  │
│  scroll iterator│  │  extracts data  │  │  download        │
└─────────────────┘  └─────────────────┘  └──────────────────┘
          │                    │                    │
          └────────────────┬───┴────────────────────┘
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│                   viewer.py (Flask web UI)                      │
│  • Grid view / Focus mode                                       │
│  • Filter bar: keyword, price, NWT, reviewed, saved,            │
│    downvoted, since, sort, score, score range slider            │
│  • Deep-linking: right-click a card → new tab with              │
│    `?listing=<id>&mode=focus` → auto-opens focus mode           │
│  • Focus mode: shows listing description and image (populated   │
│    by backfill_images.py), and recommender scoring details      │
│  • Like button automation via posh_session.json                 │
│  • /api/recommend → triggers recommender                        │
│  • Keyboard shortcuts, toasts, session status dot, score badges │
└─────────────────────────────────────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│         recommender.py (Ollama-based scoring)                   │
│  • build_taste_profile() — likes + downvotes + notes; force     │
│  • score_listings() — profile vs listings; limit + progress_cb  │
│  • run_recommender() — combined pipeline (profile + score)      │
│  • _unload_model() — frees Ollama memory after scoring          │
│  • Caches profile to data/taste_profile.json                    │
└─────────────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────┐
│   scheduler.py                           │
│   APScheduler wrapper with jitter        │
│   (imported by main.py, runs 4h interval)│
└──────────────────────────────────────────┘
```

## Key Files

| File | Purpose |
| ------ | --------- |
| `main.py` | Entry point. `--once` for single run, `--schedule` for scheduler only, default = scrape + schedule. Installs SIGINT/SIGTERM handlers for graceful shutdown (SIGTERM skipped on Windows). |
| `scraper.py` | Playwright automation: launches browser, performs 10 scroll iterations (~8 listings each), saves HTML. |
| `parser.py` | BeautifulSoup-based HTML parsing. Extracts listing_id, title, price, size, NWT flag, image_url, description. Pure Python — easy to test in isolation. |
| `storage.py` | SQLite DB operations + image downloading. Handles deduplication via upsert. |
| `viewer.py` | Flask web UI entry point. Registers blueprints from `routes/`. Warming Bayesian Blocks cache at startup. `--port` / `--host` CLI args. Grid/focus modes, filter bar, deep-linking, keyboard shortcuts, toast notifications. |
| `recommender.py` | Ollama-based AI scoring. Uses saved, downvoted, and user notes to build a taste profile, then scores new listings. |
| `scheduler.py` | APScheduler wrapper with jitter. Imports from main.py, provides `run_scheduler()`. |
| `backfill_images.py` | Revisits listing detail pages to recover missing fields (image, title, price, url, description). Runs after every scrape. |
| `posh_login.py` | One-time setup: logs in to Poshmark manually and saves session cookies to `data/posh_session.json`. Re-run when session expires. |
| `viewer_shared.py` | Shared state: `_connect()` DB helper, `_ensure_review_columns()` migration, `_recommender_state` dict, `SESSION_FILE` path. |
| `routes/listings.py` | Blueprint: `/api/listings` (filtered query), `/api/review/<id>`, `/api/mark-all-seen`, `/api/downvote/<id>`, `/api/open/<id>` |
| `routes/analytics.py` | Blueprint: `/api/stats`, `/api/analytics` (score histogram, price histogram, cumulative, run history, Bayesian Blocks adaptive bins) |
| `routes/posh.py` | Blueprint: `/api/posh_save/<id>` (headless Playwright like button), `/api/session_status` |
| `routes/recommender.py` | Blueprint: `/api/recommend` (POST, background thread), `/api/recommend/status` |
| `bayesian_blocks.py` | Bayesian Blocks (Vanderplas 2012) for adaptive price histogram binning on log-transformed prices. Cached with TTL in analytics blueprint. |
| `kde.js` | Kernel density estimation JS, served by viewer for smooth chart rendering |
| `config.py` | All configuration: scrape URL, scroll settings, scrape interval (4h), Ollama model, etc. |

## Quick Start

```bash
# 1. Activate virtual environment (if needed)
.venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Login to save session (ONE-TIME ONLY)
python posh_login.py
# → Log in to Poshmark in the browser, then press Enter

# 4. Run the scraper
python main.py
# → Scrapes immediately, then again every `SCRAPE_INTERVAL_HOURS`

# 5. View listings and auto-save
python viewer.py
# → Open http://localhost:5000
# → Click "✦ Recommend" to automatically (re)build a taste profile and score listings
# → Click "☆ Save" to save listings directly on your Poshmark account
```

## Development Commands

```bash
# Run a single scrape (no scheduler)
python main.py --once

# Start scheduler only (no immediate scrape)
python main.py --schedule

# Run viewer on different port
python viewer.py --port 5001 --host 0.0.0.0

# Manual backfill (recover missing fields)
python backfill_images.py --dry-run   # Preview changes
python backfill_images.py             # Run for real

# Rebuild taste profile only 
python recommender.py --profile-only                  # If stale
python recommender.py --profile-only --force-profile  # Force rebuild
```

## Configuration (config.py)

Edit these values to change behavior:

```python
SEARCH_URL = "https://poshmark.com/search?query=&sort_by=added_desc&department=Men&category=Shirts&size%5B%5D=XXS"
SCROLL_ITERATIONS   = 10        # Number of scroll steps per run (~8 listings each)
SCROLL_PAUSE_MS     = 5_000     # Milliseconds to wait between scrolls
PAGE_LOAD_TIMEOUT   = 15_000    # ms — how long to wait for the listing selector
HEADLESS            = True      # Set False to watch the browser during debugging
JITTER_SECONDS      = (30, 120) # Random extra delay added between runs (min, max)
SCRAPE_INTERVAL_HOURS = 4       # How often to run (hours)
DOWNLOAD_IMAGES     = True      # Master toggle for image downloads
IMAGE_TIMEOUT_S     = 10        # Seconds before an image download is abandoned
BACKFILL_LIMIT_PER_RUN = 50     # Max listings to backfill per scrape cycle
BACKFILL_MAX_ATTEMPTS  = 5       # Max retries per listing before giving up
USER_AGENT = "Mozilla/5.0 ..."  # Browser fingerprint for Playwright
OLLAMA_MODEL       = "qwen3.5:9b"      # Local model for scoring
MAX_PROFILE_IMAGES = 15                # Images to include in taste profile
RECOMMEND_THRESHOLD = 7               # Score threshold for "recommended"
TASTE_PROFILE_TIMEOUT_S = 600         # Ollama API timeout for profile build (seconds)
SCORING_TIMEOUT_S       = 60          # Ollama API timeout for scoring (seconds)
```

## Database Schema

**listings** table:

- `listing_id` (PK) — Poshmark's unique listing identifier
- `lister_id` — Seller's user ID
- `title`, `price`, `size`, `is_nwt`, `title_says_nwt`
- `scraped_at`, `first_seen_at`
- `post_url`, `image_url`, `local_image`
- `description` — Full listing description (backfilled from detail pages)
- `reviewed`, `interested`, `notes`, `downvoted`
- `score`, `score_reason` — AI recommendation score and rationale
- `backfill_attempts` — Integer counter; listings exceeding `BACKFILL_MAX_ATTEMPTS` are excluded from future backfill runs

**scrape_runs** table:

- `id` (PK) — Run number
- `started_at`, `finished_at`
- `new_listings`, `total_scraped`
- `status` (running|ok|error)

## Data Directories

- `data/images/` — Downloaded listing images
- `data/listings.db` — SQLite database
- `data/posh_session.json` — Poshmark login session
- `data/taste_profile.json` — AI taste profile cache
- `data/monitor.log` — Scraper logs
- `data/monitor_viewer.log` — Viewer (and embedded recommender runs) log

## Important Notes

1. **Playwright session**: `posh_login.py` must be run every few weeks when the session expires. Check viewer's session dot in the masthead.

2. **Ollama requirements**: Scoring requires:
   - `ollama serve` running locally
   - Model pulled: `ollama pull qwen3.5:9b`
   - Model is unloaded after each scoring run (`_unload_model()`) to free memory.

3. **Scheduler timing**: Runs every 4 hours with 30-120 second jitter to avoid synchronized scrapes across machines. Implemented in `scheduler.py`.

4. **Deduplication**: `storage.save_listings()` uses `ON CONFLICT` upsert to add new listings without duplicates.

5. **Filter bar**: The viewer has a comprehensive filter bar (10 controls). The `/api/listings` endpoint builds a SQL WHERE clause from the selected filters. All filters compose with AND logic.

6. **Focus mode**: Displays listing image, description, and recommender score. Auto-marks listing as reviewed when displayed.

   Keyboard shortcuts:
   - `F`: toggle Grid Mode/Focus Mode from UI
   - `←/→`: navigate
   - `S`: save/unsave
   - `R`: mark seen
   - `N`: focus notes
   - `D`: downvote
   - `O`: open listing
   - `Esc`: return back to Grid Mode

7. **Recommender**: `run_recommender()` is the combined pipeline entry point (profile build + scoring). Downvoted listings serve as negative signal in the taste profile. User notes from saved listings are fed into the scoring prompt. The recommender runs in background threads via `viewer.py` with `_recommender_state` progress tracking.

8. **Backfill cap**: After every scrape, backfill runs with `BACKFILL_LIMIT_PER_RUN = 50` to avoid extending the cycle too long.

9. **Database migration**: Columns are added at runtime via `ALTER TABLE` if missing:
   - `_ensure_review_columns()` in `viewer_shared.py` adds `reviewed`, `interested`, `notes`, `downvoted`, `description`
   - `_ensure_score_columns()` in `recommender.py` adds `score`, `score_reason`
   - `storage.init_db()` adds `backfill_attempts`

10. **Analytics**: The `/api/analytics` endpoint returns score histogram, price histogram ($10-wide buckets up to $250), optional Bayesian Blocks adaptive bins (`?bayes=1`), cumulative listings over time, scrape run history (last 60), and a summary breakdown. Bayesian Blocks are cached with a 3-hour TTL and pre-computed at viewer startup via `_warm_bayes_cache()`.

11. **Signal handling**: `main.py` installs SIGINT/SIGTERM handlers that call `sched.stop()` + `sys.exit(0)`. SIGTERM is skipped on Windows (`sys.platform != "win32"`) because `signal.signal(SIGTERM)` raises `OSError` on that platform.
