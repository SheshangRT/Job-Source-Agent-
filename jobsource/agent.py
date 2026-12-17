"""Orchestrator: LinkedIn job URL -> company -> website -> careers page -> job listing page."""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from urllib.parse import urlparse

from .ats import match_ats, probe_ats_apis, slug_candidates, verify_board
from .careers import CareersAgent
from .linkedin import extract_job_id, fetch_linkedin_job
from .website import find_website, registered_domain, root_url


@dataclass
class AgentResult:
    input_url: str
    success: bool = False
    job_title: str | None = None
    company_name: str | None = None
    company_linkedin_url: str | None = None
    company_website: str | None = None
    careers_url: str | None = None
    job_listing_url: str | None = None
    ats: str | None = None
    method: str | None = None
    seconds: float = 0.0
    trace: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self):
        return asdict(self)


async def resolve(fetcher, linkedin_url: str, mode: str = "fast") -> AgentResult:
    """mode='fast': use LinkedIn's external apply link when it points to an ATS, then crawl if needed.
    mode='crawl': always navigate from the company website (pure web-agent path)."""
    t0 = time.time()
    r = AgentResult(input_url=linkedin_url)
    try:
        if not extract_job_id(linkedin_url):
            r.error = "Not a LinkedIn job URL (expected …/jobs/view/<id>)"
            return r

        # Step 1: LinkedIn
        job = await fetch_linkedin_job(fetcher, linkedin_url)
        r.job_title, r.company_name = job.title, job.company_name
        r.company_linkedin_url, r.company_website = job.company_linkedin_url, job.company_website
        r.trace.append(f"LinkedIn: company={job.company_name!r} website={job.company_website!r} apply_url={job.apply_url!r}")
        r.trace += job.notes
        if not job.company_name:
            r.error = "Could not read the LinkedIn job (blocked, expired or private). Set SCRAPER_PREFIX to use a scraping proxy."
            return r

        apply_ats = match_ats(job.apply_url) if job.apply_url else None

        # Step 2 (fast path): LinkedIn "Apply on company website" link points at an ATS
        if mode == "fast" and apply_ats and await verify_board(fetcher, *apply_ats):
            r.ats, r.job_listing_url, r.method = apply_ats[0], apply_ats[1], "LinkedIn apply link -> ATS board"
            r.trace.append(f"apply link is a {apply_ats[0]} posting; board root {apply_ats[1]} verified")

        # Step 3: company website
        if not r.company_website:
            site, how = await find_website(fetcher, job.company_name)
            r.company_website = site
            r.trace.append(f"website via {how}: {site}")
        if r.company_website:
            r.company_website = root_url(r.company_website)

        # Step 4: navigate website -> careers -> job list
        if not r.job_listing_url and r.company_website:
            cr = await CareersAgent(fetcher).run(r.company_website, job.company_name)
            r.trace += cr.trace
            r.careers_url = cr.careers_url
            if cr.job_listing_url:
                r.job_listing_url, r.ats, r.method = cr.job_listing_url, cr.ats, cr.method

        # Step 5: company-hosted apply link (e.g. careers.acme.com/job/123) -> crawl that host
        if (not r.job_listing_url or "not confirmed" in (r.method or "")) and job.apply_url and not apply_ats:
            host_root = root_url(job.apply_url)
            if registered_domain(host_root) == registered_domain(r.company_website or host_root) or not r.company_website:
                cr = await CareersAgent(fetcher, max_pages=6).run(host_root, job.company_name)
                r.trace += ["(apply-host) " + t for t in cr.trace]
                if cr.job_listing_url and "not confirmed" not in (cr.method or ""):
                    r.job_listing_url, r.ats, r.method = cr.job_listing_url, cr.ats, "company apply host: " + (cr.method or "")
                    r.careers_url = r.careers_url or cr.careers_url

        # Step 6: apply link ATS (crawl mode fallback) or guess slugs on public ATS APIs
        if not r.job_listing_url or "not confirmed" in (r.method or ""):
            if apply_ats:
                r.ats, r.job_listing_url, r.method = apply_ats[0], apply_ats[1], "LinkedIn apply link -> ATS board (fallback)"
            else:
                # Registered domain, not the host: "access.paylocity.com" used to yield the slug "access",
                # which matched an unrelated company's Ashby board.
                domain = registered_domain(r.company_website) if r.company_website else None
                hit = await probe_ats_apis(fetcher, slug_candidates(job.company_name, domain))
                if hit:
                    r.ats, r.job_listing_url, r.method = hit[0], hit[1], "ATS API slug probe"
                    r.trace.append(f"found {hit[0]} board by slug probe: {hit[1]}")

        r.success = bool(r.job_listing_url) and "not confirmed" not in (r.method or "")
        if not r.job_listing_url:
            r.error = "No job listing page found"
        return r
    except Exception as e:  # never crash a batch
        r.error = f"{e.__class__.__name__}: {e}"
        return r
    finally:
        r.seconds = round(time.time() - t0, 1)
