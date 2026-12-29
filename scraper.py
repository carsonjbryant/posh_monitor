"""
scraper.py — Playwright-based browser automation.
Responsible ONLY for loading the page and returning raw HTML.
All parsing logic lives in parser.py.
"""

import logging
import random

from playwright.async_api import async_playwright, TimeoutError as PWTimeout
from playwright_stealth import Stealth

from config import DATA_DIR
from settings import get_settings

log = logging.getLogger(__name__)


async def fetch_search_html() -> str | None:
    """
    Open the Poshmark search page in a stealth Chromium browser,
    scroll through SCROLL_ITERATIONS pages of results, and return
    the fully-rendered HTML as a string.

    Returns None if the page could not be loaded.
    """
    cfg = get_settings()
    log.info("Launching browser (headless=%s)", cfg["HEADLESS"])

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=cfg["HEADLESS"])
        context = await browser.new_context(
            user_agent=cfg["USER_AGENT"],
            viewport={"width": 1440, "height": 900},
            locale="en-US",
            timezone_id="America/New_York",
        )

        # Apply stealth patches to the context before any page is created so
        # that init scripts run on every page opened from this context.
        # (2.x API: Stealth.apply_stealth_async takes a context, not a page.)
        await Stealth().apply_stealth_async(context)

        page = await context.new_page()

        try:
            log.info("Navigating to search URL …")
            # domcontentloaded is far more reliable than networkidle as the
            # primary gate — Poshmark's ad/tracker requests can delay networkidle
            # by many seconds even on a clean load.
            await page.goto(cfg["SEARCH_URL"], wait_until="domcontentloaded", timeout=30_000)

            # Let network activity settle, but don't hard-fail if it never goes
            # fully idle (e.g. long-polling or analytics requests).
            try:
                await page.wait_for_load_state("networkidle", timeout=10_000)
            except PWTimeout:
                log.warning("networkidle not reached — continuing anyway")

            # Fast-fail if the page body is suspiciously empty, which is the
            # fingerprint of a PerimeterX/HUMAN silent block.
            body_text = await page.inner_text("body")
            if len(body_text.strip()) < 100:
                blocked_path = DATA_DIR / "debug_blocked.png"
                await page.screenshot(path=blocked_path, full_page=True)
                log.error(
                    "Page body nearly empty (%d chars) — likely bot-blocked. "
                    "Screenshot saved to %s.",
                    len(body_text.strip()),
                    blocked_path,
                )
                await browser.close()
                return None

            # Wait for at least one listing tile to be present in the DOM.
            await page.wait_for_selector(
                "[data-et-prop-listing_id]",
                timeout=cfg["PAGE_LOAD_TIMEOUT"],
            )
            log.info("Listings detected in DOM — beginning scroll sequence")

        except PWTimeout:
            timeout_path = DATA_DIR / "debug_timeout.png"
            await page.screenshot(path=timeout_path, full_page=True)
            log.error(
                "Timed out waiting for listings to appear. "
                "Screenshot saved to %s.",
                timeout_path,
            )
            await browser.close()
            return None

        # ── Scroll loop ────────────────────────────────────────────────────────
        for i in range(cfg["SCROLL_ITERATIONS"]):
            await page.evaluate("window.scrollBy(0, window.innerHeight * 1.2)")
            # Randomise pause slightly to avoid robotic regularity
            jitter = random.uniform(0.8, 1.4)
            await page.wait_for_timeout(int(cfg["SCROLL_PAUSE_MS"] * jitter))
            # Write to log every 5th scroll iteration
            if (i + 1) % 5 == 0:
                log.info("Scroll %d/%d complete", i + 1, cfg["SCROLL_ITERATIONS"])

        # Allow any lazy-loaded images / XHR to settle
        await page.wait_for_timeout(2000)

        html = await page.content()
        log.info("HTML captured — length %d chars", len(html))

        await browser.close()

        # DEBUG save HTML
        debug_html_path = DATA_DIR / "debug_html.html"
        with open(debug_html_path, "w", encoding="utf-8") as f:
            f.write(html)
        log.info("Wrote scraped HTML to %s", debug_html_path)

        return html