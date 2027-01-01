# Poshmark Search Monitor

A self-hosted tool that continuously monitors Poshmark listings for a given search query, stores them locally, and uses a local AI model to score and rank them against your personal taste profile.

**In short:** Scrape Poshmark listings → curate what you like/dislike → AI scores everything → buy the best matches.

---

## ⚠️ Ethical Note

This tool scrapes Poshmark.com, which may violate their [Terms of Service](https://poshmark.com/terms). Use at your own risk. Keep scrape intervals reasonable (default: 4 hours), use jitter, and consider the impact on their servers. This project is provided as-is with no warranty.

---

## Features

- **Automated scraping** — Playwright-based browser automation scrolls through Poshmark search results and extracts listing data.
- **SQLite storage** — All listings are persisted in a local database with deduplication via upsert.
- **Backfill** — After each scrape, missing fields (images, titles, prices, descriptions) are recovered by revisiting listing detail pages.
- **Web viewer** — Flask-based UI with grid and focus modes, comprehensive filtering (keyword, price, NWT, reviewed, saved, downvoted, sort, score range), keyboard shortcuts, deep-linking, infinite scroll pagination, dark mode, and an in-browser settings page.
- **AI recommender** — Builds a taste profile from your saved and downvoted listings using a local Ollama model, then scores every new listing against that profile.
- **Auto-save to Poshmark** — Click "Save" in the viewer to save listings directly on your Poshmark account via session cookies.
- **Scheduled runs** — Scrapes every 4 hours with randomized jitter to avoid detection patterns.

---

## Resource Requirements

| Resource | Minimum | Recommended |
| --- | --- | --- |
| RAM | 8 GB | 16 GB+ (the AI model needs ~6-9 GB) |
| Disk | 2 GB | 5 GB+ (images accumulate over time) |
| Python | 3.12+ | 3.12+ |
| Ollama | Running locally | With GPU acceleration |

The default model (`qwen3.5:9b`) is ~6-9 GB. If you have limited RAM, consider a smaller model (edit `OLLAMA_MODEL` in `config.py`).

---

## Architecture

```
main.py (entrypoint + scheduler)
 ├── scraper.py         — Playwright browser automation (scroll, capture HTML)
 ├── browser.py         — Shared stealth-browser launch (headless, fingerprint, context)
 ├── parser.py          — BeautifulSoup parsing (extract listing data)
 ├── storage.py         — SQLite + image download
 ├── backfill_images.py — Recover missing fields from detail pages
 ├── recommender.py     — Ollama-based taste profile + scoring
 ├── tests/             — pytest suite
 └── viewer.py (Flask web UI, triggers recommender)
     ├── routes/        — Flask blueprints (listings, analytics, posh, recommender, settings)
     ├── templates/     — HTML template
     ├── static/        — CSS + JS modules
     └── viewer_shared.py — shared state and DB helpers
```

---

## Setup

### 1. Prerequisites

- **Python 3.12+** installed
- **Ollama** installed and running (`ollama serve`)
- A **Poshmark account**

### 2. Install

```bash
# Clone and enter the project
cd poshmark_scraper

# Create and activate a virtual environment
python -m venv .venv
.venv\Scripts\activate       # Windows
# source .venv/bin/activate   # Linux/Mac

# Install dependencies
pip install -r requirements.txt
# ...or, if you use uv (the repo ships a uv.lock):
# uv sync

# Install Playwright browser binaries
playwright install

# Pull the Ollama model
ollama pull qwen3.5:9b
```

### 3. Configure Your Search

The `SEARCH_URL` in `config.py` determines everything you scrape. To set it up:

1. Go to [Poshmark.com](https://poshmark.com) and build your ideal search:
   - Pick a department (Men, Women, etc.)
   - Pick a category (Shirts, Pants, etc.)
   - Pick sizes, price range, sort order, etc.
2. Copy the full URL from your browser's address bar.
3. Paste it into `config.py` as `SEARCH_URL`.

**Example:**
```python
SEARCH_URL = (
    "https://poshmark.com/search"
    "?query="
    "&sort_by=added_desc"          # Sort by newest first
    "&department=Men"
    "&category=Shirts"
    "&size%5B%5D=XXS"              # URL-encoded size filter
)
```

> **Tip:** Use `sort_by=added_desc` to always find the newest listings. The URL encoding (`%5B%5D` for `[]`) is handled by Poshmark — just copy the URL as-is from your browser.

### 4. Save Your Poshmark Session (One-Time)

```bash
python posh_login.py
```

A browser window will open. Log in to Poshmark normally, then press Enter in the terminal. Your session cookies are saved to `data/posh_session.json`.

> **Re-run** this whenever the session expires (typically every few weeks). The viewer shows a session status dot in the masthead — green = active, red = expired.
>
> **⚠️ Security**: `data/posh_session.json` contains your Poshmark session credentials. Never commit this file to git. It is excluded via `.gitignore`, but double-check before pushing.

---

## First-Time Workflow

Follow this sequence to get the recommender working:

### Step 1: Scrape Listings

```bash
python main.py --once
```

This runs a single scrape and exits. Check `data/monitor.log` for progress.

### Step 2: Open the Viewer

```bash
python viewer.py
```

Open `http://localhost:5000` in your browser. You should see your scraped listings.

### Step 3: Curate — Save and Downvote

The recommender **needs your input** to work. Browse your listings and:

- **Save** listings you like (click the heart/save button) — this is a *positive signal*
- **Downvote** listings you dislike (click the downvote button) — this is a *negative signal*
- **Add notes** on saved listings when possible — e.g., "love the fabric", "too boxy", "great price" — these are strong preference signals

> **You need at least 1 saved listing** before the recommender can build a profile. More is better — aim for 5-10 saved listings with varied notes for a useful profile.

### Step 4: Run the Recommender

Click **✦ Recommend** in the viewer. This:

1. Builds a taste profile from your saved + downvoted listings (sent to the local Ollama model)
2. Scores every unscored listing against that profile (0-10 scale)
3. Listings scoring ≥ 7 are marked as "recommended" (configurable via `RECOMMEND_THRESHOLD`)

### Step 5: Iterate

The more you curate, the better the recommendations get:

- Save more listings → profile gets richer
- Downvote bad matches → profile learns what to avoid
- Add notes → profile picks up on specific preferences
- Click **✦ Recommend** again → profile rebuilds automatically when your saved/downvoted counts change

---

## How the Recommender Works

The recommender has two phases:

### Phase 1: Taste Profile

Your saved and downvoted listings are sent to the Ollama model, which extracts a structured profile:

```json
{
  "preferred_brands": ["Ralph Lauren", "Brooks Brothers"],
  "avoided_brands": ["H&M", "Fast Fashion"],
  "price_ceiling": 25,
  "style_keywords": ["slim fit", "linen", "minimalist"],
  "avoided_styles": ["graphics", "oversized"],
  "preferred_conditions": ["NWT", "Like New"],
  "color_palette": ["navy", "white", "earth tones"],
  "pattern_notes": "Prefers solid colors and subtle patterns"
}
```

This profile is cached in `data/taste_profile.json` and rebuilt automatically when your saved/downvoted counts change.

### Phase 2: Scoring

Every unscored listing is scored (0-10) against the profile. The score and a one-sentence reason are stored in the database. Listings scoring at or above `RECOMMEND_THRESHOLD` (default: 7) are highlighted as recommended.

### How Downvoting Affects Scoring

Downvoted listings serve as **negative examples** in your taste profile. When the Ollama model builds your profile, it analyzes both your saved listings (what you like) and your downvoted listings (what you dislike) to learn the contrast. This makes the profile more precise:

- **Brands/styles you avoid** — downvoted listings populate `avoided_brands` and `avoided_styles` in the profile
- **Price sensitivity** — if you downvote expensive items, the model infers a price ceiling
- **Condition preferences** — downvoting used items teaches the model you prefer NWT
- **Pattern/color aversions** — repeated downvotes on certain patterns or colors strengthen avoidance signals

**Tip:** Downvote liberally. Even 3-5 downvotes significantly improve profile accuracy by giving the model something to contrast against your saved listings.

**What influences scores:**
- Brands matching your preferences/avoidances
- Price relative to your ceiling
- Style keywords and patterns
- Condition (NWT vs used)
- Color and pattern preferences
- Your notes on similar saved listings

---

## Usage

### Running the Scraper

```bash
# Scrape immediately, then schedule future runs every 4 hours
python main.py

# Single scrape only (no scheduler)
python main.py --once

# Start scheduler only (no immediate scrape)
python main.py --schedule
```

**Stopping the scheduler:** Press `Ctrl+C` (SIGINT) to gracefully shut down. The scheduler catches the signal and exits cleanly.

### Viewing and Curating Listings

```bash
# Start the web viewer (default: localhost:5000)
python viewer.py

# Custom port/host
python viewer.py --port 5001 --host 0.0.0.0
```

**Viewer features:**

| Feature | Description |
| --- | --- |
| Grid view | Browse listings in a card grid (loads 200 initially, auto-fetches on scroll) |
| Focus mode | View one listing at a time; auto-loads more when hitting the loaded boundary |
| Analytics | Score distribution, price histogram (fixed-width and Bayesian Blocks bins), listings over time, and scrape run history — opens from the ↗ Analytics button |
| Filter bar | 10 controls: keyword, price range, NWT, reviewed, saved, downvoted, since, sort, score filter, score range |
| Settings page | Adjust scrape interval, scroll settings, and more — saved to `data/settings.json` |
| Dark mode | ◐ toggle button in the masthead, persisted in browser `localStorage` |
| ✦ Recommend | Builds/refreshes taste profile and scores all unscored, non-downvoted listings |
| ☆ Save | Saves the listing directly on your Poshmark account (requires session) |
| Deep-linking | Right-click a card → open in new tab → auto-opens focus mode for that listing |

**Keyboard shortcuts:**

| Key | Action |
| --- | --- |
| `←/→` | Navigate to previous/next listing |
| `S` | Save/unsave listing |
| `R` | Mark as reviewed |
| `N` | Focus notes |
| `D` | Toggle downvote |
| `O` | Open listing on Poshmark |
| `F` | Toggle between grid and focus mode |
| `Esc` | Return to grid mode |
| `Enter` | Apply filters (when typing in the filter bar) |

### Running the Recommender from CLI

```bash
# Full pipeline (profile + scoring)
python recommender.py

# Rebuild taste profile only
python recommender.py --profile-only

# Force rebuild profile (ignore cache)
python recommender.py --profile-only --force-profile

# Rescore all listings
python recommender.py --rescore-all

# Dev: rescore downvoted listings only
python recommender.py --rescore-downvoted
```

### Manual Backfill

```bash
# Preview what would be backfilled
python backfill_images.py --dry-run

# Run for real
python backfill_images.py
```

---

## Configuration

All settings are in `config.py`:

| Setting | Default | Description |
| --- | --- | --- |
| `SEARCH_URL` | *(your search)* | Poshmark search URL to monitor |
| `SCROLL_ITERATIONS` | 10 | Scroll steps per run (~8 listings each) |
| `SCROLL_PAUSE_MS` | 5000 | Pause between scrolls (ms) |
| `PAGE_LOAD_TIMEOUT` | 15000 | Timeout for page load (ms) |
| `SCRAPE_INTERVAL_HOURS` | 4 | Hours between scheduled scrapes |
| `JITTER_SECONDS` | (30, 120) | Random extra delay between runs (min, max) |
| `HEADLESS` | True | Set False to watch the browser during debugging |
| `DOWNLOAD_IMAGES` | True | Download listing images locally |
| `IMAGE_TIMEOUT_S` | 10 | Seconds before an image download is abandoned |
| `BACKFILL_LIMIT_PER_RUN` | 50 | Max listings to backfill per scrape cycle |
| `BACKFILL_MAX_ATTEMPTS` | 5 | Max backfill retries per listing before giving up |
| `USER_AGENT` | `Mozilla/5.0 ...` | Browser fingerprint for Playwright |
| `OLLAMA_MODEL` | `qwen3.5:9b` | Local AI model for scoring |
| `MAX_PROFILE_IMAGES` | 15 | Images included in taste profile (more = slower) |
| `RECOMMEND_THRESHOLD` | 7 | Score above which a listing is "recommended" |
| `TASTE_PROFILE_TIMEOUT_S` | 600 | Ollama timeout for profile build (seconds) |
| `SCORING_TIMEOUT_S` | 60 | Ollama timeout for scoring (seconds) |

---

## Troubleshooting

### Common Issues

**"No saved listings found" when running recommender**
- You need to save at least one listing in the viewer before the recommender can build a profile.

**Session expired / "no_session" errors**
- Re-run `python posh_login.py` to capture a fresh session. Check the session status dot in the viewer masthead.

**Ollama errors / recommender fails**
- Ensure Ollama is running: `ollama serve`
- Ensure the model is pulled: `ollama pull qwen3.5:9b`
- Check `data/monitor_viewer.log` for detailed error messages

**Playwright browser errors**
- Install browser binaries: `playwright install`
- If using a custom browser path, set the `PLAYWRIGHT_BROWSERS_PATH` environment variable

**Missing images or titles on some listings**
- The scraper captures search-result tiles, which may have incomplete data. Backfill runs automatically after each scrape to recover missing fields from detail pages. Some listings may permanently fail backfill (capped at 5 attempts per listing).

**Scrape returns no listings**
- Verify your `SEARCH_URL` works in a browser first.
- Check that the query returns results on Poshmark.com.
- Try `HEADLESS = False` in `config.py` to watch the browser and debug.

**High memory usage during scoring**
- The Ollama model loads into RAM. Reduce `MAX_PROFILE_IMAGES` or switch to a smaller model in `config.py`.
- The model is automatically unloaded after scoring completes.

**Scheduler won't stop**
- Press `Ctrl+C` in the terminal running `main.py`. The scheduler catches SIGINT and shuts down cleanly. On Windows, `Ctrl+C` is the only supported signal.

### Settings Page

The viewer has a built-in settings page (click the gear icon) where you can adjust most configuration values without editing `config.py`. Changes are saved to `data/settings.json` and take effect at the next scrape cycle.

**Settings requiring a `main.py` restart:** `SCRAPE_INTERVAL_HOURS`, `JITTER_SECONDS` (scheduler already started). Other settings apply on the next scrape.

**Settings excluded from the UI:** `USER_AGENT`, `DB_PATH`, `DATA_DIR`, `IMAGE_DIR`, `BASE_DIR` (these should not be changed by users).

### Log Files

- `data/monitor.log` — Scraper and scheduler logs
- `data/monitor_viewer.log` — Viewer and recommender logs

---

## Database

SQLite database at `data/listings.db`:

**listings** — listing_id, lister_id, title, price, size, is_nwt, title_says_nwt, scraped_at, first_seen_at, post_url, image_url, local_image, description, reviewed, interested, notes, downvoted, score, score_reason, backfill_attempts

**scrape_runs** — id, started_at, finished_at, new_listings, total_scraped, status

---

## Data Directory

```
data/
├── images/              # Downloaded listing images
├── listings.db          # SQLite database
├── posh_session.json    # Poshmark session cookies
├── settings.json        # User settings overrides
├── taste_profile.json   # Cached AI taste profile
├── monitor.log          # Scraper logs
└── monitor_viewer.log   # Viewer + recommender logs
```

---

## Additional Notes

- **Session expiry** — `posh_login.py` must be re-run every few weeks when the Poshmark session expires. The viewer shows a session status dot in the masthead.
- **Ollama model** — Must be running (`ollama serve`) for the recommender. The model is automatically unloaded after scoring to free memory.
- **Backfill** — After each scrape, up to 50 listings with missing fields are revisited to recover data. Listings that fail 5 backfill attempts are permanently skipped.
- **Deduplication** — `storage.save_listings()` uses SQLite `ON CONFLICT` upsert, so re-scraping the same listings is safe.
- **Schema setup** — The database schema is created and updated automatically at startup (`storage.init_db()`), including the recommender's score columns — no manual migration needed.
- **Pagination** — The viewer loads 200 listings initially, then auto-fetches more as you scroll. Focus mode lazy-loads when hitting the loaded boundary. The "Scroll for more" hint appears in grid mode when more listings are available.
- **Settings sync** — `config.py` holds defaults. `data/settings.json` holds user overrides (edited via the settings page). `get_settings()` merges both; hand-edited values are type-checked, and invalid ones fall back to the default with a warning. Changes to `SCRAPE_INTERVAL_HOURS` or `JITTER_SECONDS` require a `main.py` restart; other settings apply on the next scrape cycle.

---

## License

[MIT](LICENSE)