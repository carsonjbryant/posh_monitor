"""
scraper.py — Playwright-based browser automation.
Responsible ONLY for loading the page and returning raw HTML.
All parsing logic lives in parser.py.
"""

import logging
import random

from playwright.async_api import async_playwright, TimeoutError as PWTimeout

from config import (
    SEARCH_URL,
    SCROLL_ITERATIONS,
    SCROLL_PAUSE_MS,
    PAGE_LOAD_TIMEOUT,
    HEADLESS,
    USER_AGENT,
)

log = logging.getLogger(__name__)


# ── Stealth init script ────────────────────────────────────────────────────────
# Masks the most common Playwright/WebDriver fingerprint signals.
_STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', { get: () => false });
Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3] });
Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
window.chrome = { runtime: {} };
"""


async def fetch_search_html() -> str | None:
    """
    Open the Poshmark search page in a stealth Chromium browser,
    scroll through SCROLL_ITERATIONS pages of results, and return
    the fully-rendered HTML as a string.

    Returns None if the page could not be loaded.
    """
    log.info("Launching browser (headless=%s)", HEADLESS)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=HEADLESS)
        context = await browser.new_context(
            user_agent=USER_AGENT,
            viewport={"width": 1440, "height": 900},
            locale="en-US",
            timezone_id="America/New_York",
        )

        # Apply stealth patches before any page loads
        await context.add_init_script(_STEALTH_JS)

        page = await context.new_page()

        try:
            log.info("Navigating to search URL …")
            await page.goto(SEARCH_URL, wait_until="networkidle", timeout=30_000)

            # Wait for at least one listing tile to be present in the DOM
            await page.wait_for_selector(
                "[data-et-prop-listing_id]",
                timeout=PAGE_LOAD_TIMEOUT,
            )
            log.info("Listings detected in DOM — beginning scroll sequence")

        except PWTimeout:
            log.error("Timed out waiting for listings to appear. Page may be blocked.")
            await browser.close()
            return None

        # ── Scroll loop ────────────────────────────────────────────────────────
        for i in range(SCROLL_ITERATIONS):
            await page.evaluate("window.scrollBy(0, window.innerHeight * 1.2)")
            # Randomise pause slightly to avoid robotic regularity
            jitter = random.uniform(0.8, 1.4)
            await page.wait_for_timeout(int(SCROLL_PAUSE_MS * jitter))
            # Write to log every 5th scroll iteration
            if (i + 1) % 5 == 0:
                log.info("Scroll %d/%d complete", i + 1, SCROLL_ITERATIONS)

        # Allow any lazy-loaded images / XHR to settle
        await page.wait_for_timeout(2000)

        html = await page.content()
        log.info("HTML captured — length %d chars", len(html))

        await browser.close()
        
        # DEBUG save HTML
        with open("data/debug_html.html", "w", encoding="utf-8") as f:
            f.write(html)
        log.info("Wrote scraped HTML to file")
        
        return html
