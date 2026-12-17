"""Find a company's official website when LinkedIn doesn't expose it."""
from __future__ import annotations

import base64
import re
from urllib.parse import parse_qs, quote_plus, urlparse

import tldextract
from bs4 import BeautifulSoup

from .ats import match_ats

_tld = tldextract.TLDExtract(suffix_list_urls=())  # bundled snapshot, no network call

NOT_OFFICIAL = {
    "linkedin", "wikipedia", "glassdoor", "indeed", "crunchbase", "bloomberg", "facebook", "twitter", "x",
    "instagram", "youtube", "zoominfo", "pitchbook", "builtin", "wellfound", "angel", "ycombinator", "craft",
    "tracxn", "dnb", "apollo", "rocketreach", "comparably", "levels", "reddit", "medium", "github", "ziprecruiter",
    "simplyhired", "monster", "lever", "greenhouse", "ashbyhq", "workable", "myworkdayjobs", "cbinsights", "owler",
}


def root_url(url: str) -> str:
    p = urlparse(url if url.startswith("http") else "https://" + url)
    return f"{p.scheme or 'https'}://{p.netloc}"


def registered_domain(url: str) -> str:
    ext = _tld(url)
    return f"{ext.domain}.{ext.suffix}" if ext.suffix else ext.domain


def _name_tokens(name: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", name.lower()) if w not in {"inc", "llc", "ltd", "the", "co", "corp", "group"}]


async def _ddg_results(fetcher, query: str) -> list[str]:
    page = await fetcher.get(f"https://html.duckduckgo.com/html/?q={quote_plus(query)}", retries=1)
    if not page or page.status != 200:
        return []
    out = []
    for a in BeautifulSoup(page.text, "lxml").select("a.result__a")[:10]:
        href = a.get("href", "")
        if "uddg=" in href:
            href = parse_qs(urlparse(href).query).get("uddg", [href])[0]
        out.append(href)
    return out


async def _bing_results(fetcher, query: str) -> list[str]:
    """Bing HTML search; result links are wrapped as bing.com/ck/a?...&u=a1<base64url target>."""
    page = await fetcher.get(f"https://www.bing.com/search?q={quote_plus(query)}", retries=1)
    if not page or page.status != 200:
        return []
    out = []
    for a in BeautifulSoup(page.text, "lxml").select("li.b_algo h2 a")[:10]:
        href = a.get("href", "")
        if "bing.com/ck/" in href:
            u = parse_qs(urlparse(href).query).get("u", [""])[0]
            if not u.startswith("a1"):
                continue
            try:
                href = base64.urlsafe_b64decode(u[2:] + "=" * (-len(u[2:]) % 4)).decode()
            except Exception:
                continue
        out.append(href)
    return out


async def search_website(fetcher, company_name: str) -> str | None:
    """Web search for '<company> official website', pick the first plausible official domain.
    DuckDuckGo throttles automated queries (it intermittently returns no results), so Bing is the fallback."""
    m = re.search(r"\(([A-Za-z0-9&]{2,})\)", company_name)  # "Innovative Defense Technologies (IDT)"
    alias = m.group(1).lower() if m else None
    base_name = re.sub(r"\([^)]*\)", " ", company_name)
    query = f"{base_name.strip()} official website"
    tokens = _name_tokens(base_name)
    joined = "".join(tokens)
    # Initials catch organisations known by an acronym domain (Carnegie Mellon University -> cmu.edu).
    acronym = "".join(t[0] for t in tokens) if len(tokens) >= 2 else None
    to_verify, tried = [], set()
    for engine in (_ddg_results, _bing_results):
        for href in await engine(fetcher, query):
            if not href.startswith("http") or match_ats(href):
                continue
            ext = _tld(href)
            dom = ext.domain.lower().replace("-", "")
            if ext.domain.lower() in NOT_OFFICIAL or dom in tried:
                continue
            tried.add(dom)
            strong = (len(dom) >= 3 and dom in joined) or joined in dom or dom == acronym or \
                bool(alias and dom.startswith(alias))
            # A hit on a subdomain (access.paylocity.com is the customer login, investors.* is IR) is not the
            # company homepage; use the registered domain and let its redirect pick www.
            site = f"https://{registered_domain(href)}"
            if tokens and strong:
                return site
            to_verify.append(site)
    # Results that share only one ordinary word with the name ("innovative" -> innovativeos.com) or none at
    # all (a dictionary page) are accepted only if their homepage actually names the company.
    for site in to_verify[:3]:
        if await _homepage_names_company(fetcher, site, tokens, alias):
            return site
    return None


async def _homepage_names_company(fetcher, site: str, tokens: list[str], alias: str | None) -> bool:
    page = await fetcher.get(site, retries=0)
    if not page or page.status >= 400:
        return False
    soup = BeautifulSoup(page.text[:200000], "lxml")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    text = (title + " " + soup.get_text(" ", strip=True)[:5000]).lower()
    words = [t for t in tokens if len(t) >= 3]
    if not words:
        return False
    if alias and re.search(rf"\b{re.escape(alias)}\b", text) and sum(t in text for t in words) >= 1:
        return True
    return sum(t in text for t in words) / len(words) >= 0.67


async def guess_domain(fetcher, company_name: str) -> str | None:
    tokens = _name_tokens(company_name)
    if not tokens:
        return None
    base = "".join(tokens)
    for tld in ("com", "org", "ai", "io", "co"):
        page = await fetcher.get(f"https://{base}.{tld}", retries=0)
        if tld == "com" and page and page.status in (401, 403):
            # Large corporate sites (e.g. crowe.com) reject non-browser clients; the domain still exists,
            # and the crawler's headless-browser pass can load it. Falling through picked unrelated domains.
            return root_url(page.url)
        if page and page.status < 400:
            title = (BeautifulSoup(page.text[:20000], "lxml").title or "")
            title = title.get_text().lower() if title else ""
            if tokens[0] in title or tokens[0] in page.text[:5000].lower():
                return root_url(page.url)
    return None


async def find_website(fetcher, company_name: str) -> tuple[str | None, str]:
    site = await search_website(fetcher, company_name)
    if site:
        return site, "web search"
    site = await guess_domain(fetcher, company_name)
    if site:
        return site, "domain guess"
    return None, "not found"
