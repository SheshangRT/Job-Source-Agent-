# LinkedIn Job Source Agent

Give it a LinkedIn job posting URL; it returns the company's own **job listing page**
(an ATS board like `jobs.ashbyhq.com/harvey`, or a company-hosted careers list).

```
https://www.linkedin.com/jobs/view/4427787182/  ->  https://jobs.ashbyhq.com/harvey
```

## Live demo

**https://job-source-agent.onrender.com**: paste a LinkedIn job URL and press **Find job list**.

> Hosted on Render's free tier (512 MB RAM, shared CPU). The first request after a period of inactivity
> can take about a minute while the server wakes up, and a request usually takes 30–90 s. Some
> JavaScript-heavy sites that need the headless-browser fallback may time out on this instance; the
> same postings resolve when run locally (see results below).

## Results (20 randomly selected LinkedIn postings)

| Mode | Success rate |
|---|---|
| fast | **19/20 (95%)** |
| crawl | **19/20 (95%)** |

Per-posting output: [`results_fast.md`](results_fast.md), [`results_crawl.md`](results_crawl.md) (input list: [`test_urls.txt`](test_urls.txt)).
The Harvey example resolves to `https://jobs.ashbyhq.com/harvey` in both modes. The one miss, MITRE, is
its site's bot protection blocking requests after repeated test runs; when not blocked it resolves to
`https://mitre.wd5.myworkdayjobs.com/MITRE`.

## How it works

```
LinkedIn job URL
  │  1. Public guest endpoint /jobs-guest/jobs/api/jobPosting/<id>
  │     -> company name, LinkedIn company URL, hidden "apply on company site" URL
  │  2. Public company page -> website (JSON-LD / About section); fallback: web search, domain guess
  ▼
Company website
  │  3. Web agent (static crawl, BFS depth 2, max 12 pages):
  │     - scores links by text ("Careers", "Join us", "Open roles") and URL ("/careers", "/jobs")
  │     - tries common paths (/careers, /jobs, /company/careers, …)
  │     - on every page: detects 20+ ATS providers in links, iframes and embedded JS
  │     - scores the page as a job list (number of job-detail links + listing keywords)
  │  4. Same crawl in headless Chromium (Playwright) for JS-rendered sites
  │  5. Optional: Claude picks the careers link from the homepage link inventory
  │  6. Fallbacks: company-hosted apply domain; public ATS APIs probed with slug guesses
  ▼
Job listing page (+ ATS name, method used, full agent log)
```

Two modes:
- **fast** (default): if LinkedIn's apply link points at an ATS, normalize it to the board root and verify it via the ATS's public API; otherwise crawl.
- **crawl**: always navigate from the company website (demonstrates the generic web agent).

Supported ATS detection: Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Workable, BambooHR,
Recruitee, Teamtailor, Breezy, Jobvite, iCIMS, Personio, Rippling, JazzHR, Pinpoint, Gem, Dover,
Eightfold, Oracle HCM, SuccessFactors, Taleo, Paylocity. Anything else falls through to the generic
job-list scoring.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium          # for the JS-rendering fallback
uvicorn main:app --reload            # open http://localhost:8000
pytest                               # offline unit tests
```

## Batch test (success rate)

Put 20 LinkedIn job URLs in `test_urls.txt` (optionally `url,expected_url` per line), then:

```bash
python scripts/run_batch.py test_urls.txt --mode fast  --out results_fast
python scripts/run_batch.py test_urls.txt --mode crawl --out results_crawl
```

Prints a per-URL line and the success rate, and writes `results_*.csv` / `results_*.md`.
The web UI also has a "Test many postings" box that shows a live success rate.

**Success** = a job listing page was found and confirmed (ATS board verified, or a page with ≥3
job-detail links). A careers page with no confirmed list is reported but counted as a miss.

## Deploy

Docker image is included (Playwright base, so Chromium works). On Render: New → Blueprint →
this repo (uses `render.yaml`). Railway / Fly.io work with the Dockerfile as-is.

Environment variables (all optional):

| Variable | Purpose |
|---|---|
| `SCRAPER_PREFIX` | Prefix for a scraping API, used when LinkedIn blocks the server IP. e.g. `http://api.scraperapi.com?api_key=KEY&url=` |
| `ANTHROPIC_API_KEY` | Enables the LLM fallback link picker |
| `LLM_MODEL` | Model for the fallback (default `claude-haiku-4-5`) |
| `USE_BROWSER` | `0` disables the Playwright fallback (faster, less coverage) |

## API

`POST /api/resolve` `{"url": "<linkedin job url>", "mode": "fast" | "crawl"}` → JSON with
`company_name, company_website, careers_url, job_listing_url, ats, method, success, seconds, trace`.

## Known limits

- LinkedIn rate-limits / auth-walls cloud IPs. Locally it usually works; on a deployed server set
  `SCRAPER_PREFIX` so LinkedIn requests go through a residential-proxy scraping API.
- Expired LinkedIn postings return no company data.
- Sites behind aggressive bot protection may need the browser fallback or fail.
