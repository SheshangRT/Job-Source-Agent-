"""Extract company name, LinkedIn company URL, company website and external apply URL from a LinkedIn job."""
from __future__ import annotations

import html as htmllib
import json
import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Comment

from .ats import unwrap_redirect

JOB_ID_RX = re.compile(r"(?:/jobs/view/(?:[^/?#]*?-)?|currentJobId=|jobPosting[:/])(\d{6,})")


@dataclass
class LinkedInJob:
    job_id: str
    title: str | None = None
    company_name: str | None = None
    company_linkedin_url: str | None = None
    company_website: str | None = None
    apply_url: str | None = None      # external apply URL if the job is "Apply on company website"
    notes: list[str] = field(default_factory=list)


def extract_job_id(url: str) -> str | None:
    m = JOB_ID_RX.search(url)
    return m.group(1) if m else None


def _clean_company_url(href: str | None) -> str | None:
    if not href:
        return None
    # Universities and some brands have /school/ or /showcase/ pages instead of /company/ pages.
    m = re.search(r"linkedin\.com/(company|school|showcase)/([^/?#]+)", href)
    return f"https://www.linkedin.com/{m.group(1)}/{m.group(2)}/" if m else None


def parse_job_html(job_id: str, html: str) -> LinkedInJob:
    soup = BeautifulSoup(html, "lxml")
    job = LinkedInJob(job_id=job_id)

    # 1) JSON-LD (present on /jobs/view public pages)
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except Exception:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            job.title = job.title or data.get("title")
            org = data.get("hiringOrganization") or {}
            job.company_name = job.company_name or org.get("name")
            same = org.get("sameAs") or org.get("url")
            if same:
                if "linkedin.com/company" in same:
                    job.company_linkedin_url = _clean_company_url(same)
                else:
                    job.company_website = same

    # 2) Guest top card markup
    if not job.title:
        t = soup.select_one("h2.top-card-layout__title, h1.top-card-layout__title, h1.topcard__title")
        job.title = t.get_text(strip=True) if t else None
    org_a = soup.select_one("a.topcard__org-name-link, .topcard__flavor a[href*='/company/'], a[data-tracking-control-name*='org-name']")
    if org_a:
        job.company_name = job.company_name or org_a.get_text(strip=True)
        job.company_linkedin_url = job.company_linkedin_url or _clean_company_url(org_a.get("href"))
    if not job.company_linkedin_url:
        # The public page also carries "similar jobs" cards from other employers; never take those.
        for a in soup.find_all("a", href=re.compile(r"linkedin\.com/(company|school|showcase)/")):
            if "similar" in (a.get("data-tracking-control-name") or "") or a.find_parent(class_=re.compile("similar")):
                continue
            text = a.get_text(strip=True)
            if job.company_name and text and text.lower() != job.company_name.lower():
                continue
            job.company_linkedin_url = _clean_company_url(a["href"])
            job.company_name = job.company_name or text or None
            break

    # 3) Off-site apply URL (hidden <code id="applyUrl"><!--"…"--></code>)
    code = soup.find("code", id="applyUrl")
    if code:
        for c in code.find_all(string=lambda s: isinstance(s, Comment)):
            raw = htmllib.unescape(c.strip().strip('"'))
            if raw.startswith("http"):
                job.apply_url = unwrap_redirect(raw)
    if not job.apply_url:
        m = re.search(r"externalApply/[^\"'\s]*?url=([^&\"'\s]+)", html)
        if m:
            from urllib.parse import unquote
            job.apply_url = unquote(m.group(1))

    if job.company_name:
        job.company_name = re.sub(r"\s+", " ", job.company_name).strip()
    return job


def parse_company_html(html: str) -> str | None:
    """Return the company website from a public LinkedIn company page."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except Exception:
            continue
        items = data.get("@graph", [data]) if isinstance(data, dict) else data
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict) and it.get("@type") == "Organization":
                for key in ("sameAs", "url"):
                    v = it.get(key)
                    if isinstance(v, str) and v.startswith("http") and "linkedin.com" not in v:
                        return v
    a = soup.select_one("[data-test-id='about-us__website'] a, a[data-tracking-control-name*='about_website']")
    if a and a.get("href"):
        return unwrap_redirect(a["href"])
    m = re.search(r"linkedin\.com/redir/redirect\?url=([^&\"']+)", html)
    if m:
        from urllib.parse import unquote
        return unquote(m.group(1))
    return None


async def fetch_linkedin_job(fetcher, url: str) -> LinkedInJob | None:
    job_id = extract_job_id(url)
    if not job_id:
        return None
    job = LinkedInJob(job_id=job_id)
    # Guest API endpoint is the most reliable public source; fall back to the public view page.
    for endpoint in (f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}",
                     f"https://www.linkedin.com/jobs/view/{job_id}/"):
        for via_proxy in (False, True):
            page = await fetcher.get(endpoint, via_proxy=via_proxy)
            if page and page.status == 200 and "authwall" not in page.url:
                parsed = parse_job_html(job_id, page.text)
                for k in ("title", "company_name", "company_linkedin_url", "company_website", "apply_url"):
                    if not getattr(job, k) and getattr(parsed, k):
                        setattr(job, k, getattr(parsed, k))
                if job.company_name and job.company_linkedin_url:
                    break
        if job.company_name and job.company_linkedin_url:
            break

    if job.company_linkedin_url and not job.company_website:
        for via_proxy in (False, True):
            page = await fetcher.get(job.company_linkedin_url, via_proxy=via_proxy)
            if page and page.status == 200 and "authwall" not in page.url:
                site = parse_company_html(page.text)
                if site:
                    job.company_website = site
                    break
        if not job.company_website:
            job.notes.append("LinkedIn company page blocked or had no website")
    return job
