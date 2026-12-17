"""Offline unit tests for the parsing / detection logic (no network)."""
from jobsource.ats import find_ats_urls, match_ats, slug_candidates
from jobsource.careers import listing_score, score_career_link
from jobsource.linkedin import extract_job_id, parse_company_html, parse_job_html

GUEST_JOB = """
<section class="top-card-layout">
  <h2 class="top-card-layout__title">Software Engineer, Infrastructure</h2>
  <a class="topcard__org-name-link" href="https://www.linkedin.com/company/harvey-ai?trk=public_jobs_topcard-org-name">
     Harvey
  </a>
  <code id="applyUrl" style="display: none"><!--"https://www.linkedin.com/jobs/view/externalApply/4427787182?url=https%3A%2F%2Fjobs%2Eashbyhq%2Ecom%2Fharvey%2Fabc-123%3Futm_source%3D58AzKxpoq0&amp;urlHash=x"--></code>
</section>"""

COMPANY = """<script type="application/ld+json">{"@context":"http://schema.org","@graph":[{"@type":"Organization","name":"Harvey","sameAs":"https://www.harvey.ai"}]}</script>"""


def test_job_id():
    assert extract_job_id("https://www.linkedin.com/jobs/view/4427787182/") == "4427787182"
    assert extract_job_id("https://www.linkedin.com/jobs/view/software-engineer-at-harvey-4427787182?trk=x") == "4427787182"
    assert extract_job_id("https://www.linkedin.com/jobs/collections/recommended/?currentJobId=4427787182") == "4427787182"
    assert extract_job_id("https://example.com") is None


def test_parse_guest_job():
    j = parse_job_html("4427787182", GUEST_JOB)
    assert j.company_name == "Harvey"
    assert j.company_linkedin_url == "https://www.linkedin.com/company/harvey-ai/"
    assert j.apply_url.startswith("https://jobs.ashbyhq.com/harvey/")
    assert match_ats(j.apply_url) == ("ashby", "https://jobs.ashbyhq.com/harvey")


def test_school_org_and_similar_jobs_ignored():
    # CMU's posting links a /school/ page; the first /company/ link on the page is a "similar jobs" card
    # for a law firm, whose website the agent used to crawl.
    html = """
    <a class="topcard__org-name-link" href="https://www.linkedin.com/school/carnegie-mellon-university/?trk=public_jobs_topcard-org-name">Carnegie Mellon University</a>
    <a data-tracking-control-name="public_jobs_similar-jobs_main-jobs-card-subtitle" href="https://www.linkedin.com/company/metz-lewis?trk=x">Metz Lewis</a>"""
    j = parse_job_html("4484852849", html)
    assert j.company_name == "Carnegie Mellon University"
    assert j.company_linkedin_url == "https://www.linkedin.com/school/carnegie-mellon-university/"
    only_similar = parse_job_html("1", '<a data-tracking-control-name="public_jobs_similar-jobs_x" href="https://www.linkedin.com/company/metz-lewis">Metz Lewis</a>')
    assert only_similar.company_linkedin_url is None


def test_company_website():
    assert parse_company_html(COMPANY) == "https://www.harvey.ai"
    redir = '<div data-test-id="about-us__website"><a href="https://www.linkedin.com/redir/redirect?url=https%3A%2F%2Facme%2Ecom&urlhash=1">acme.com</a></div>'
    assert parse_company_html(redir) == "https://acme.com"


def test_ats_normalization():
    assert match_ats("https://boards.greenhouse.io/stripe/jobs/123") == ("greenhouse", "https://job-boards.greenhouse.io/stripe")
    assert match_ats("https://jobs.lever.co/ekimetrics/d9d64766") == ("lever", "https://jobs.lever.co/ekimetrics")
    assert match_ats("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/x")[1] == \
        "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"
    assert match_ats("https://boards.greenhouse.io/embed/job_board?for=airbnb") == ("greenhouse", "https://job-boards.greenhouse.io/airbnb")
    assert match_ats("https://acme.com/careers") is None


def test_ats_in_embedded_js():
    html = '<script>window.cfg={"board":"https:\\/\\/boards.greenhouse.io\\/embed\\/job_board\\/js?for=figma"}</script>'
    assert find_ats_urls(html)[0] == ("greenhouse", "https://job-boards.greenhouse.io/figma")


def test_career_link_scoring():
    assert score_career_link("https://acme.com/careers", "Careers", "acme.com") >= 4
    assert score_career_link("https://acme.com/blog/hiring-tips", "Blog", "acme.com") < 0
    assert score_career_link("https://jobs.lever.co/acme", "Join us", "acme.com") > 5


def test_listing_score():
    rows = "".join(f'<a href="/careers/jobs/engineer-{i}">Engineer {i}</a>' for i in range(6))
    s, n = listing_score(f"<h2>Open positions</h2>{rows}<p>Full-time Remote</p>", "https://acme.com/careers")
    assert n == 6 and s >= 5


def test_listing_score_ignores_info_pages_and_anchors():
    # IBM's /careers/application-process was accepted as a "job list": it linked to itself, to two
    # accordion anchors on the same page, and to /careers/phishing-scams.
    url = "https://www.ibm.com/careers/application-process"
    links = [url, url + "#accordion-1", url + "#accordion-2", "https://www.ibm.com/careers/phishing-scams",
             "https://www.paylocity.com/company/careers/corporate-functions/"]
    html = "".join(f'<a href="{u}">x</a>' for u in links)
    assert listing_score(html, url)[1] == 0


def test_listing_score_counts_id_style_job_links():
    harvey = "".join(f'<a href="/company/careers/00490dce-ffff-44f8-a28e-fc6b27d17b{i:02d}">Role</a>' for i in range(4))
    assert listing_score(harvey, "https://www.harvey.ai/careers")[1] == 4
    paylocity = "".join(f'<a href="/company/careers/all-listings.job.4713{i}/">Role</a>' for i in range(4))
    assert listing_score(paylocity, "https://www.paylocity.com/company/careers/all-listings/")[1] == 4


def test_paylocity_ats():
    board = "https://recruiting.paylocity.com/recruiting/jobs/All/c43deb96-834e-409d-adc2-80ebc9051c83/Aptima-Inc"
    assert match_ats(board) == ("paylocity", board)
    assert find_ats_urls(f'<iframe src="{board}"></iframe>') == [("paylocity", board)]
    # a single-job apply link has no company GUID, so it must not be mistaken for a board
    assert match_ats("https://2000recruiting.paylocity.com/recruiting/jobs/Apply/47133/Paylocity/Manager") is None


def test_employer_jobs_outrank_student_career_services():
    # cmu.edu links both; the crawl spent its whole page budget inside the student Career Center.
    jobs = score_career_link("https://www.cmu.edu/jobs/", "Careers at CMU", "cmu.edu")
    center = score_career_link("https://www.cmu.edu/career/outcomes/post-grad-dashboard.html", "Career Center", "cmu.edu")
    fair = score_career_link("https://www.cmu.edu/career/employers/attend-a-career-event.html", "Attend a career event", "cmu.edu")
    assert jobs >= 4 and center < jobs and fair < jobs


def test_listing_link_text():
    assert score_career_link("https://www.paylocity.com/company/careers/all-listings/", "All Listings", "paylocity.com") >= 4


class _FakeFetcher:
    """Serves canned pages so CareersAgent can be exercised offline."""
    def __init__(self, pages):
        self.pages = pages

    async def get(self, url, **_):
        from jobsource.fetcher import Page
        return Page(url, 200, self.pages[url]) if url in self.pages else None


def _check(pages, list_url):
    import asyncio
    from jobsource.careers import CareersAgent, CareersResult
    from jobsource.fetcher import Page
    res = CareersResult()
    found = asyncio.run(CareersAgent(_FakeFetcher(pages))._check_page(Page(list_url, 200, pages[list_url]), res))
    return found, res


def test_company_list_upgraded_to_ats_board_from_postings():
    # harvey.ai/careers lists on-site postings whose Apply buttons go to the Ashby board (assessment example).
    jobs = [f"https://www.harvey.ai/company/careers/00490dce-ffff-44f8-a28e-fc6b27d17b{i:02d}" for i in range(4)]
    pages = {"https://www.harvey.ai/careers": "<h2>Open roles</h2>" + "".join(f'<a href="{u}">Role</a>' for u in jobs)}
    for u in jobs:
        pages[u] = f'<a href="https://jobs.ashbyhq.com/harvey/{u[-12:]}/application">Apply</a>'
    found, res = _check(pages, "https://www.harvey.ai/careers")
    assert found and res.job_listing_url == "https://jobs.ashbyhq.com/harvey" and res.ats == "ashby"


def test_company_list_kept_when_postings_have_no_board():
    # Paylocity postings link to single-job apply forms, which carry no board id: keep the company list.
    url = "https://www.paylocity.com/company/careers/all-listings/"
    jobs = [f"https://www.paylocity.com/company/careers/all-listings.job.4713{i}/" for i in range(4)]
    pages = {url: "<h2>Open positions</h2>" + "".join(f'<a href="{u}">Role</a>' for u in jobs)}
    for u in jobs:
        pages[u] = '<a href="https://2000recruiting.paylocity.com/recruiting/jobs/Apply/47133/Paylocity/X">Apply</a>'
    found, res = _check(pages, url)
    assert found and res.job_listing_url == url and res.method == "company-hosted job list"


def test_slugs():
    assert slug_candidates("Harvey AI, Inc.", "harvey.ai")[0] == "harvey"


def test_slug_from_registered_domain_not_subdomain():
    # access.paylocity.com once produced the slug "access" -> an unrelated company's Ashby board.
    from jobsource.website import registered_domain
    assert registered_domain("https://access.paylocity.com") == "paylocity.com"
    assert "access" not in slug_candidates("Paylocity", registered_domain("https://access.paylocity.com"))
