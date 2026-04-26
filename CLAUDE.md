# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Poshmark XXS Shirt Monitor** — A Python scraper that monitors Poshmark.com for new XXS shirts in the Men's category, using Playwright browser automation, BeautifulSoup parsing, SQLite storage, and an Ollama-powered AI recommender system.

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
| `main.py` | Entry point. Run `python main.py` to scrape immediately + start scheduler. `--once` for single run. `--schedule` to start scheduler only. |
| `scraper.py` | Playwright automation: launches browser, performs 50 scroll iterations (~8 listings each), saves HTML. |
| `parser.py` | BeautifulSoup-based HTML parsing. Extracts listing_id, title, price, size, NWT flag, image_url. Pure Python — easy to test in isolation. |
| `storage.py` | SQLite DB operations + image downloading. Handles deduplication via upsert. |
| `viewer.py` | Flask web UI with grid/focus modes, filter bar (keyword, price, NWT, reviewed, saved, downvoted, time, sort, score, score range), keyboard shortcuts, toast notifications, auto-save to Poshmark. |
| `recommender.py` | Ollama-based AI scoring. Uses saved, downvoted, and user notes to build a taste profile, then scores new listings. |
| `scheduler.py` | APScheduler wrapper with jitter. Imports from main.py, provides `run_scheduler()`. |
| `backfill_images.py` | Revisits listing detail pages to recover missing fields (image, title, price, url). Runs after every scrape. |
| `posh_login.py` | One-time setup: logs in to Poshmark manually and saves session cookies to `data/posh_session.json`. Re-run when session expires. |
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
# → Scrapes immediately, then starts 4-hour scheduler

# 5. View listings and auto-save
python viewer.py
# → Open http://localhost:5000
# → Click "✦ Recommend" to score listings
# → Click "☆ Save" to like listings on Poshmark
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
python recommender.py --profile-only --force-profile
```

## Configuration (config.py)

Edit these values to change behavior:

```python
SEARCH_URL = "https://poshmark.com/search?query=&sort_by=added_desc&department=Men&category=Shirts&size%5B%5D=XXS"
SCROLL_ITERATIONS = 50           # Number of scroll steps (~8 listings each)
SCROLL_PAUSE_MS = 5_000          # Milliseconds between scrolls
SCRAPE_INTERVAL_HOURS = 4        # How often to run (hours)
JITTER_SECONDS = (30, 120)       # Random delay between runs
OLLAMA_MODEL = "qwen3.5:9b"      # Local model for scoring
MAX_PROFILE_IMAGES = 25          # Images to include in taste profile
RECOMMEND_THRESHOLD = 7          # Score threshold for "recommended"
```

## Database Schema

**listings** table:

- `listing_id` (PK) — Poshmark's unique listing identifier
- `lister_id` — Seller's user ID
- `title`, `price`, `size`, `is_nwt`, `title_says_nwt`
- `post_url`, `image_url`, `local_image`
- `score`, `score_reason` — AI recommendation score
- `reviewed`, `interested`, `notes`, `downvoted`
- `scraped_at`, `first_seen_at`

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

## Important Notes

1. **Playwright session**: `posh_login.py` must be run every few weeks when the session expires. Check viewer's session dot in the masthead.

2. **Ollama requirements**: Scoring requires:
   - `ollama serve` running locally
   - Model pulled: `ollama pull qwen3.5:9b`
   - Model is unloaded after each scoring run (`_unload_model()`) to free memory.

3. **Scheduler timing**: Runs every 4 hours with 30-120 second jitter to avoid synchronized scrapes across machines. Implemented in `scheduler.py`.

4. **Deduplication**: `storage.save_listings()` uses `ON CONFLICT` upsert to add new listings without duplicates.

5. **Filter bar**: The viewer has a comprehensive filter bar (10 controls). The `/api/listings` endpoint builds a SQL WHERE clause from the selected filters. All filters compose with AND logic.

6. **Focus mode**: Press `F` or toggle from UI. Keyboard shortcuts: ←/→ navigate, S save/unsave, R mark seen, N focus notes, D downvote, O open listing, Esc back to grid. Auto-marks as reviewed when displayed.

7. **Recommender**: `run_recommender()` is the combined pipeline entry point (profile build + scoring). Downvoted listings serve as negative signal in the taste profile. User notes from saved listings are fed into the scoring prompt. The recommender runs in background threads via `viewer.py` with `_recommender_state` progress tracking.

8. **Backfill cap**: After every scrape, backfill runs with `BACKFILL_LIMIT_PER_RUN = 200` to avoid extending the cycle too long.

9. **Database migration**: The `downvoted` column is added at runtime via `ALTER TABLE` in `viewer.py` if it doesn't exist. The `_ensure_score_columns()` function in `recommender.py` handles score/score_reason columns similarly.
