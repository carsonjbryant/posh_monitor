"""browser.py — one stealth browser stack for every Playwright user.

scraper.py, backfill_images.py, and routes/posh.py all drive Poshmark
through Playwright. Before finding 3.11 they each launched differently —
backfill used a bare headless Chromium with no fingerprint settings at
all, and posh hardcoded its own user agent (3.10) — so the same app
presented three different browser fingerprints to Poshmark. This module
is the single place that builds the browser and the context.

The fingerprint values below are deliberately NOT settings: an odd
viewport or timezone is itself a detection risk, and these exact values
have run unblocked for months.
"""

from playwright.async_api import Browser, BrowserContext, Playwright
from playwright_stealth import Stealth

from settings import get_settings

_VIEWPORT = {"width": 1440, "height": 900}
_LOCALE = "en-US"
_TIMEZONE_ID = "America/New_York"


async def launch_stealth(
    p: Playwright,
    *,
    headless: bool | None = None,
    viewport: dict | None = None,
    storage_state: dict | str | None = None,
) -> tuple[Browser, BrowserContext]:
    """Launch Chromium and build a stealth-configured context.

    Args:
        p:             The Playwright instance from
                       ``async with async_playwright() as p:``.
        headless:      Override the HEADLESS setting (default: use it).
        viewport:      Override the shared viewport dimensions.
        storage_state: Optional session state (cookies/local storage) to
                       load into the context — used by the Poshmark save
                       flow, which runs as the logged-in user.

    Returns:
        (browser, context). Create pages with ``context.new_page()`` —
        pages inherit the user agent, viewport, locale, timezone, and
        the stealth init scripts. (playwright-stealth 2.x applies to a
        context, not a page, so every page gets the patches.)
    """
    cfg = get_settings()
    if headless is None:
        headless = cfg["HEADLESS"]

    browser = await p.chromium.launch(headless=headless)
    context = await browser.new_context(
        user_agent=cfg["USER_AGENT"],
        viewport=viewport or _VIEWPORT,
        locale=_LOCALE,
        timezone_id=_TIMEZONE_ID,
        storage_state=storage_state,
    )
    await Stealth().apply_stealth_async(context)
    return browser, context