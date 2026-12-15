"""Log the scout X account into data/browser-profile (search for auto runs reads X through it).
uv run python scripts/login_scout.py → a Chrome window opens on x.com/login; log in, the script exits once home loads.
Never log the main account in here: this profile is for reading only."""
import asyncio

from x_scout.browser import _context


async def main():
    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        ctx = await _context(pw, False)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto("https://x.com/login")
        print("log in to the scout account in the window (up to 10 min)")
        await page.wait_for_url("**/home", timeout=600_000)
        await page.wait_for_timeout(3000)
        print("logged in, session saved in data/browser-profile")
        await ctx.close()

asyncio.run(main())
