"""Web agent: navigate from a company homepage to its job listing page.

Strategy (cheap -> expensive):
  1. Static crawl: homepage -> scored career links + common career paths, BFS depth 2.
     On every page look for ATS boards (links, iframes, embedded JS) and score the page as a job list.
  2. Headless browser re-crawl of the best candidates (for JS-rendered sites / runtime-injected widgets).
  3. Optional LLM pick from the collected link inventory (if ANTHROPIC_API_KEY is set).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .ats import find_ats_urls, match_ats, unwrap_redirect
from .website import registered_domain

CAREER_TEXT = re.compile(r"\b(careers?|jobs?|join (us|our team|the team)|work (with|at|for) us|we'?re hiring|hiring|open (roles|positions)|opportunities|vacancies|life at)\b", re.I)
CAREER_HREF = re.compile(r"(careers?|jobs?|join|hiring|vacanc|opportunit|work-with-us|workwithus|open-?positions|openings)", re.I)
LISTING_TEXT = re.compile(r"\b(open (positions|roles)|current openings|job openings|all (jobs|openings|positions|roles|listings)|see (all )?(open )?(jobs|roles|positions)|view (all )?(open )?(jobs|roles|positions|openings|listings)|search jobs|browse jobs|find (your|a) (job|role))\b", re.I)
# A "/careers/<slug>" link only counts as a job posting when the slug carries an id (digits / UUID):
# "/careers/application-process" or "/careers/corporate-functions" are info and department pages, not jobs.
JOB_DETAIL_HREF = re.compile(r"(/jobs?/[\w-]{3,}|/positions?/[\w-]{3,}|/openings?/[\w-]{3,}|/vacanc(y|ies)/[\w-]{3,}|/careers?/(?=[\w-]*\d)[\w-]+-[\w-]+|[./]jobs?[./_-]\d{3,}|gh_jid=|/requisition|/job-details|/jobdetail|/posting)", re.I)
NEGATIVE_HREF = re.compile(r"(blog|news|press|privacy|terms|cookie|login|signin|sign-in|investor|\.pdf$|mailto:|tel:|linkedin\.com|twitter\.com|facebook\.com|instagram\.com|youtube\.com)", re.I)
# University / career-services pages help students find jobs elsewhere; they are not the employer's job list.
CAREER_SERVICES = re.compile(r"(/(students?|alumni|employers?|outcomes|career-(services|center|centre|fairs?|exploration|development))(/|[-.]|$)|\bcareer (center|centre|services|fair|exploration|development)\b)", re.I)
RENDER_MAX_PAGES = 5  # each headless render costs ~15-25s; the browser pass only needs the few best candidates
COMMON_PATHS = ["/careers", "/jobs", "/careers/", "/company/careers", "/about/careers", "/en/careers", "/join-us", "/join", "/work-with-us", "/careers/jobs", "/careers/open-positions"]


@dataclass
class CareersResult:
    careers_url: str | None = None
    job_listing_url: str | None = None
    ats: str | None = None
    method: str | None = None
    trace: list[str] = field(default_factory=list)


def _links(html: str, base: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "javascript:")):
            continue
        text = " ".join(a.get_text(" ", strip=True).split())[:120] or (a.get("aria-label") or a.get("title") or "")
        out.append((unwrap_redirect(urljoin(base, href)), text))
    return out


def score_career_link(url: str, text: str, site_domain: str) -> float:
    if NEGATIVE_HREF.search(url):
        return -1
    s = 0.0
    if CAREER_TEXT.search(text):
        s += 3
    if LISTING_TEXT.search(text):
        s += 3
    path = urlparse(url).path + "?" + urlparse(url).query
    if CAREER_HREF.search(path) or CAREER_HREF.search(urlparse(url).netloc.split(".")[0]):
        s += 2
    if match_ats(url):
        s += 5
    if registered_domain(url) != site_domain and not match_ats(url):
        s -= 2.5  # off-site non-ATS link
    if CAREER_SERVICES.search(urlparse(url).path) or CAREER_SERVICES.search(text):
        s -= 3
    return s


def job_detail_links(html: str, url: str) -> set[str]:
    """Links on this page that look like individual job postings."""
    self_url = url.split("#")[0].rstrip("/")
    job_links = set()
    for u, _ in _links(html, url):
        u = u.split("#")[0]  # same-page anchors (accordions, tabs) are not separate postings
        if u.rstrip("/") == self_url or NEGATIVE_HREF.search(u):
            continue
        if JOB_DETAIL_HREF.search(urlparse(u).path + "?" + urlparse(u).query):
            job_links.add(u)
    return job_links


def listing_score(html: str, url: str) -> tuple[float, int]:
    """How much does this page look like a list of jobs? Returns (score, number_of_job_links)."""
    job_links = job_detail_links(html, url)
    text = BeautifulSoup(html, "lxml").get_text(" ", strip=True)[:200000].lower()
    s = min(len(job_links), 15)
    for kw in ("open positions", "open roles", "current openings", "job openings", "all departments", "all locations", "apply now", "full-time", "remote"):
        if kw in text:
            s += 1
    return s, len(job_links)


class CareersAgent:
    def __init__(self, fetcher, max_pages: int = 12):
        self.f = fetcher
        self.max_pages = max_pages

    async def _check_page(self, page, res: CareersResult) -> bool:
        """Inspect one page; return True if a job listing URL was found."""
        ats_hits = find_ats_urls(page.text)
        self_ats = match_ats(page.url)
        if self_ats:  # we were redirected onto an ATS board
            res.ats, res.job_listing_url, res.method = self_ats[0], self_ats[1], "redirected to ATS"
            return True
        if ats_hits:
            res.ats, res.job_listing_url = ats_hits[0]
            res.method = "ATS board referenced on page"
            res.careers_url = res.careers_url or page.url
            res.trace.append(f"found {res.ats} board referenced on {page.url}")
            return True
        score, n_jobs = listing_score(page.text, page.url)
        res.trace.append(f"visited {page.url} (listing score {score:.0f}, {n_jobs} job links)")
        if n_jobs >= 3 and score >= 5:
            res.job_listing_url, res.method = page.url, "company-hosted job list"
            res.careers_url = res.careers_url or page.url
            hit = await self._ats_behind_postings(page, res)
            if hit:
                res.ats, res.job_listing_url = hit
                res.method = "ATS board linked from company-hosted postings"
            return True
        return False

    async def _ats_behind_postings(self, page, res: CareersResult, sample: int = 2) -> tuple[str, str] | None:
        """Many companies mirror their ATS board on their own careers page (e.g. harvey.ai/careers lists
        postings whose Apply buttons go to jobs.ashbyhq.com/harvey). Open a couple of the on-site postings;
        if they reference an ATS board, that board is the canonical job list. Single-job apply links that
        cannot be normalized to a board (match_ats returns None) leave the company-hosted list in place."""
        site = registered_domain(page.url)
        postings = sorted(u for u in job_detail_links(page.text, page.url) if registered_domain(u) == site)[:sample]
        for u in postings:
            p = await self.f.get(u, retries=1)
            if p and p.status < 400:
                hits = find_ats_urls(p.text)
                if hits:
                    res.trace.append(f"posting {u} links to {hits[0][0]} board {hits[0][1]}")
                    return hits[0]
        if postings:
            res.trace.append(f"checked {len(postings)} on-site postings: no ATS board referenced")
        return None

    async def _crawl(self, website: str, res: CareersResult, render: bool) -> bool:
        get = self.f.render if render else self.f.get
        site_domain = registered_domain(website)
        home = await get(website)
        if not home or home.status >= 400:
            res.trace.append(f"could not load {website}{' (browser)' if render else ''}")
            return False
        if await self._check_page(home, res):
            return True

        # candidate queue: scored homepage links + common paths
        cands: dict[str, float] = {}
        for u, t in _links(home.text, home.url):
            sc = score_career_link(u, t, site_domain)
            if sc >= 2:
                cands[u.split("#")[0]] = max(cands.get(u.split("#")[0], 0), sc)
        if not render:
            base = f"{urlparse(home.url).scheme}://{urlparse(home.url).netloc}"
            for p in COMMON_PATHS:
                cands.setdefault(base + p, 1.0)
        elif res.careers_url:
            # The static pass already located the careers page; its job list is usually what needed JS.
            # Without this, the browser pass only saw whatever links the rendered homepage exposed.
            key = res.careers_url.split("#")[0]
            cands[key] = max(cands.get(key, 0), 3.0)

        visited, pages = {home.url.rstrip("/")}, 0
        max_pages = min(self.max_pages, RENDER_MAX_PAGES) if render else self.max_pages
        queue = sorted(cands.items(), key=lambda kv: -kv[1])
        while queue and pages < max_pages:
            url, sc = queue.pop(0)
            key = url.rstrip("/")
            if key in visited:
                continue
            visited.add(key)
            hit = match_ats(url)
            if hit:
                res.ats, res.job_listing_url, res.method = hit[0], hit[1], "ATS link on site"
                res.trace.append(f"followed link to {hit[0]} board {hit[1]}")
                return True
            page = await get(url)
            pages += 1
            if not page or page.status >= 400:
                continue
            if sc >= 2 and not res.careers_url and CAREER_HREF.search(page.url):
                res.careers_url = page.url
            if await self._check_page(page, res):
                return True
            # depth 2: "see open positions" style links on a careers landing page
            for u, t in _links(page.text, page.url):
                # "See open positions" links jump ahead; other sub-page links rank just below equally scored
                # homepage links, so one large careers section cannot use up the whole page budget.
                s2 = score_career_link(u, t, site_domain) + (2 if LISTING_TEXT.search(t) else -0.5)
                if s2 >= 4 and u.rstrip("/") not in visited:
                    queue.insert(0, (u.split("#")[0], s2))
            queue.sort(key=lambda kv: -kv[1])
        return False

    async def _llm_pick(self, website: str, company: str, res: CareersResult) -> bool:
        if not os.getenv("ANTHROPIC_API_KEY"):
            return False
        page = await self.f.render(website) or await self.f.get(website)
        if not page:
            return False
        links = [(u, t) for u, t in _links(page.text, page.url) if not NEGATIVE_HREF.search(u)][:150]
        try:
            from anthropic import AsyncAnthropic
            client = AsyncAnthropic()
            msg = await client.messages.create(
                model=os.getenv("LLM_MODEL", "claude-haiku-4-5"),
                max_tokens=200,
                messages=[{"role": "user", "content":
                    f"Company: {company}\nWebsite: {website}\nLinks (url | text):\n" +
                    "\n".join(f"{u} | {t}" for u, t in links) +
                    '\n\nWhich single URL most likely leads to the careers / open jobs page? '
                    'Reply with JSON only: {"url": "..."} or {"url": null}.'}],
            )
            url = json.loads(re.search(r"\{.*\}", msg.content[0].text, re.S).group(0)).get("url")
        except Exception as e:
            res.trace.append(f"LLM fallback failed: {e.__class__.__name__}")
            return False
        if not url:
            return False
        res.trace.append(f"LLM suggested {url}")
        hit = match_ats(url)
        if hit:
            res.ats, res.job_listing_url, res.method = hit[0], hit[1], "LLM-selected ATS link"
            return True
        p = await self.f.render(url) or await self.f.get(url)
        if p and await self._check_page(p, res):
            res.method = "LLM-guided " + (res.method or "")
            return True
        res.careers_url, res.job_listing_url, res.method = url, url, "LLM-selected careers page (unverified)"
        return True

    async def run(self, website: str, company: str) -> CareersResult:
        res = CareersResult()
        res.trace.append(f"crawling {website}")
        if await self._crawl(website, res, render=False):
            return res
        res.trace.append("static crawl found no job list; retrying with headless browser")
        if await self._crawl(website, res, render=True):
            res.method = (res.method or "") + " (rendered)"
            return res
        if await self._llm_pick(website, company, res):
            return res
        # a careers page without a confirmed list is still useful output
        if res.careers_url:
            res.job_listing_url, res.method = res.careers_url, "careers page (job list not confirmed)"
        return res
