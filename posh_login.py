"""
posh_login.py — One-time script to capture your Poshmark login session.

Run this once before using the auto-save feature in the viewer:
    python posh_login.py

A real Chromium window will open. Log in to Poshmark normally, then press
Enter in this terminal. Your session cookies will be saved to:
    data/posh_session.json

Re-run this script whenever the session expires (typically every few weeks).
"""

import asyncio
import json
from pathlib import Path
from playwright.async_api import async_playwright
from config import DATA_DIR

SESSION_FILE = DATA_DIR / "posh_session.json"


async def capture_session() -> None:
    print("\n  POSH MONITOR — Session Capture")
    print("  ─────────────────────────────────────────────")
    print("  A browser window will open. Log in to Poshmark,")
    print("  then come back here and press Enter.\n")

    async with async_playwright() as p:
        # Launch a VISIBLE browser — user must log in manually
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 800},
            locale="en-US",
        )
        page = await context.new_page()
        await page.goto("https://poshmark.com/login", wait_until="networkidle")

        # Wait for the user to log in and press Enter
        input("  ➤  Log in to Poshmark in the browser, then press Enter here: ")

        # Verify login succeeded by checking for a logged-in indicator
        cookies = await context.cookies()
        has_auth = any(
            c["name"] in ("ui_tok", "_csrf", "jwt") for c in cookies
        )
        if not has_auth:
            print("\n  ⚠  Warning: login may not have completed — no auth cookies found.")
            print("     The session file will still be saved; try the viewer and re-run if needed.\n")
        else:
            print("\n  ✓  Login detected.\n")

        # Save full browser state (cookies + localStorage)
        storage_state = await context.storage_state()
        SESSION_FILE.write_text(
            json.dumps(storage_state, indent=2), encoding="utf-8"
        )
        print(f"  ✓  Session saved to {SESSION_FILE}")
        print("     You can now start viewer.py — auto-save is ready.\n")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(capture_session())
