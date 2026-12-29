"""Poshmark session and auto-save routes."""

import asyncio
import json
import random
import threading
from pathlib import Path

from flask import Blueprint, jsonify, request

from viewer_shared import SESSION_FILE, _connect

posh_bp = Blueprint("posh", __name__)

# How long the request waits for the background browser work before giving
# up and reporting honestly (finding 2.3).
POSH_SAVE_TIMEOUT_S = 30


@posh_bp.route("/api/posh_save/<listing_id>", methods=["POST"])
def api_posh_save(listing_id):
    """
    Headlessly load the listing page using the saved Poshmark session
    and click the like/save button. The request waits up to
    POSH_SAVE_TIMEOUT_S seconds for the browser work to finish and
    returns its outcome. If the wait expires first, the save may still
    complete in the background — the response says so (status
    "timeout") instead of claiming failure.
    Returns {ok, status, message} where status is one of:
        saved        — like button clicked successfully
        already_saved — listing was already liked
        no_session   — posh_session.json does not exist
        login_required — session exists but user is not logged in
        timeout      — still running after POSH_SAVE_TIMEOUT_S; may still succeed
        error        — unexpected failure
    """
    if not SESSION_FILE.exists():
        return jsonify({
            "ok": False,
            "status": "no_session",
            "message": "No session file found. Run posh_login.py first.",
        })

    with _connect() as conn:
        row = conn.execute(
            "SELECT post_url FROM listings WHERE listing_id = ?", (listing_id,)
        ).fetchone()

    if not row or not row["post_url"]:
        return jsonify({"ok": False, "status": "error", "message": "No post_url for listing."})

    post_url = row["post_url"]

    # Run the Playwright save in a background thread so Flask responds immediately
    result = {}
    event  = threading.Event()

    def _run():
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            outcome = loop.run_until_complete(_playwright_save(post_url))
            result.update(outcome)
        except Exception as exc:
            result.update({"ok": False, "status": "error", "message": str(exc)})
        finally:
            event.set()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    event.wait(timeout=POSH_SAVE_TIMEOUT_S)  # block, then report honestly if still running

    if not result:
        # The save thread may still be working — it can finish seconds
        # after this response. Say so instead of claiming failure
        # (finding 2.3).
        return jsonify({
            "ok": False,
            "status": "timeout",
            "message": (
                "Save is taking longer than expected — it may still "
                "complete. Check Poshmark in a moment."
            ),
        })

    return jsonify(result)


async def _playwright_save(post_url: str) -> dict:
    """
    Open the listing page with the saved session and click the like button.
    Returns a result dict with ok / status / message keys.
    """
    from playwright.async_api import async_playwright, TimeoutError as PWTimeout

    session_state = json.loads(SESSION_FILE.read_text(encoding="utf-8"))

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            context = await browser.new_context(
                storage_state=session_state,
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                locale="en-US",
            )

            page = await context.new_page()

            try:
                await page.goto(post_url, wait_until="networkidle", timeout=20_000)
            except PWTimeout:
                return {"ok": False, "status": "error", "message": "Page load timed out."}

            # ── Check login state ──────────────────────────────────────────────
            # Poshmark shows a login modal or redirects if the session expired.
            # A reliable signal is the presence of the user avatar / account menu.
            is_logged_in = await page.locator("[data-et-name='profile_picture']").count() > 0
            if not is_logged_in:
                # Try a secondary signal — the nav bar account link
                is_logged_in = await page.locator("a[href*='/closet/']").count() > 0

            if not is_logged_in:
                return {
                    "ok": False,
                    "status": "login_required",
                    "message": "Session has expired. Run posh_login.py to re-authenticate.",
                }

            # ── Find the like/save button ──────────────────────────────────────
            # Poshmark uses a heart/like icon. Several selectors to try in priority order.
            like_selectors = [
                "[data-et-name='like']",
                ".like-v2",
                "[aria-label='Like']",
                ".social-action-bar__action--like",
            ]

            like_btn = None
            for sel in like_selectors:
                loc = page.locator(sel).first
                if await loc.count() > 0:
                    like_btn = loc
                    break

            if like_btn is None:
                return {"ok": False, "status": "error", "message": "Could not find like button on page."}

            # ── Check if already liked ─────────────────────────────────────────
            # When already liked, the button typically has an 'active' or 'liked' class
            classes = await like_btn.get_attribute("class") or ""
            if "active" in classes or "liked" in classes or "like-v2--liked" in classes:
                return {"ok": True, "status": "already_saved", "message": "Already saved on Poshmark."}

            # ── Click it ───────────────────────────────────────────────────────
            # Small random delay to appear more human
            await page.wait_for_timeout(random.randint(400, 900))
            await like_btn.click()
            # Brief wait to let the action register before closing
            await page.wait_for_timeout(random.randint(600, 1200))

        finally:
            await browser.close()

    return {"ok": True, "status": "saved", "message": "Saved to Poshmark account."}


@posh_bp.route("/api/session_status")
def api_session_status():
    """Return whether a saved session file exists."""
    return jsonify({"has_session": SESSION_FILE.exists()})
