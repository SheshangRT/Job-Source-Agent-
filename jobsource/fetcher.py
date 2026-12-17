"""HTTP fetching with retries, UA rotation, optional scraping-proxy and optional headless browser."""
from __future__ import annotations

import asyncio
import os
import random
from dataclasses import dataclass
from urllib.parse import quote

import httpx

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
]

# Optional third-party scraping API for LinkedIn (LinkedIn rate-limits datacenter IPs).
# Example (ScraperAPI): SCRAPER_PREFIX="http://api.scraperapi.com?api_key=KEY&url="
SCRAPER_PREFIX = os.getenv("SCRAPER_PREFIX", "").strip()
USE_BROWSER = os.getenv("USE_BROWSER", "1") == "1"


@dataclass
class Page:
    url: str          # final URL after redirects
    status: int
    text: str


class Fetcher:
    def __init__(self, timeout: float = 15.0):
        self.client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=timeout,
            headers={
                "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        self._browser = None
        self._pw = None
        self._browser_lock = asyncio.Lock()

    async def get(self, url: str, *, via_proxy: bool = False, retries: int = 2) -> Page | None:
        target = SCRAPER_PREFIX + quote(url, safe="") if (via_proxy and SCRAPER_PREFIX) else url
        for attempt in range(retries + 1):
            try:
                r = await self.client.get(target, headers={"User-Agent": random.choice(USER_AGENTS)})
                if r.status_code in (429, 999) or r.status_code >= 500:
                    await asyncio.sleep(1.5 * (attempt + 1) + random.random())
                    continue
                final = url if (via_proxy and SCRAPER_PREFIX) else str(r.url)
                return Page(final, r.status_code, r.text)
            except (httpx.HTTPError, UnicodeDecodeError):
                await asyncio.sleep(0.5 * (attempt + 1))
        return None

    async def get_json(self, url: str):
        try:
            r = await self.client.get(url, headers={"User-Agent": random.choice(USER_AGENTS)})
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        return None

    async def render(self, url: str, wait_ms: int = 2500) -> Page | None:
        """Render a JS-heavy page with headless Chromium (Playwright). Returns None if unavailable."""
        if not USE_BROWSER:
            return None
        try:
            async with self._browser_lock:
                if self._browser is None:
                    from playwright.async_api import async_playwright
                    self._pw = await async_playwright().start()
                    self._browser = await self._pw.chromium.launch(headless=True, args=["--no-sandbox"])
            ctx = await self._browser.new_context(user_agent=random.choice(USER_AGENTS))
            page = await ctx.new_page()
            try:
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=25000)
                # Job lists are often fetched by JS after load; a fixed short wait made results flaky.
                try:
                    await page.wait_for_load_state("networkidle", timeout=10000)
                except Exception:
                    pass  # sites with endless polling never go idle; fall through to the fixed wait
                await page.wait_for_timeout(wait_ms)
                html = await page.content()
                # include iframe srcs that were injected at runtime
                frames = " ".join(f'<iframe src="{f.url}"></iframe>' for f in page.frames[1:] if f.url)
                return Page(page.url, resp.status if resp else 200, html + frames)
            finally:
                await ctx.close()
        except Exception:
            return None

    async def close(self):
        await self.client.aclose()
        if self._browser:
            await self._browser.close()
        if self._pw:
            await self._pw.stop()
