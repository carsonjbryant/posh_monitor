"""
config.py — Central configuration for the Poshmark Monitor.
Edit values here to change behavior without touching other files.
"""

from pathlib import Path

# ── Paths ──────────────────────────────────────────────────────────────────────
BASE_DIR    = Path(__file__).parent
DATA_DIR    = BASE_DIR / "data"
IMAGE_DIR   = DATA_DIR / "images"
DB_PATH     = DATA_DIR / "listings.db"

# Create directories if they don't exist
DATA_DIR.mkdir(exist_ok=True)
IMAGE_DIR.mkdir(exist_ok=True)

# ── Scrape Target ──────────────────────────────────────────────────────────────
SEARCH_URL = (
    "https://poshmark.com/search"
    "?query="
    "&sort_by=added_desc"
    "&department=Men"
    "&category=Shirts"
    "&size%5B%5D=XXS"
)

# ── Scraper Behaviour ──────────────────────────────────────────────────────────
SCROLL_ITERATIONS   = 10        # Number of scroll steps per run (~8 listings each)
SCROLL_PAUSE_MS     = 5_000     # Milliseconds to wait between scrolls
PAGE_LOAD_TIMEOUT   = 15_000    # ms — how long to wait for the listing selector
HEADLESS            = True     # Set False to watch the browser during debugging
JITTER_SECONDS      = (30, 120) # Random extra delay added between runs (min, max)

# ── Scheduler ─────────────────────────────────────────────────────────────────
SCRAPE_INTERVAL_HOURS = 4       # How often to run (hours)

# ── Image Downloads ────────────────────────────────────────────────────────────
DOWNLOAD_IMAGES     = True      # Master toggle
IMAGE_TIMEOUT_S     = 10        # Seconds before an image download is abandoned

# ── Browser Fingerprint ────────────────────────────────────────────────────────
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

# ── Backfill ───────────────────────────────────────────────────────────────────
# Max listings the backfill will attempt to fix per scrape cycle.
# Keeps each run bounded — stragglers are caught on the next cycle.
BACKFILL_LIMIT_PER_RUN = 50

# Max times a listing is retried for backfill before being given up on.
# After N empty backfill attempts the listing is excluded from future runs.
BACKFILL_MAX_ATTEMPTS = 5

# ── Recommender Settings ──────────────────────────────────────────────────────
OLLAMA_MODEL       = "qwen3.5:9b"

# How many saved-listing images to include when building the profile.
# More = richer profile, but slower + more VRAM.
MAX_PROFILE_IMAGES = 15

# Score threshold above which a listing is considered "recommended"
RECOMMEND_THRESHOLD = 7

# Ollama API timeouts (seconds) — increase if your model is slow, decrease to fail fast
TASTE_PROFILE_TIMEOUT_S = 600
SCORING_TIMEOUT_S       = 60

# ── Debug ─────────────────────────────────────────────────────────────────────
# Write data/debug_html.html after every successful scrape (finding 5.10).
# Off by default: the dump is only useful while debugging the parser or the
# scrape itself, and overwriting it every cycle hid older copies.
DEBUG_ARTIFACTS = False
