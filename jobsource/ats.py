"""Applicant-tracking-system (ATS) detection, normalization to the board root, and API probing."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

# Each entry: name, regex applied to a full URL, function(match) -> canonical job-board URL.
# Regexes are deliberately permissive about subpaths (a single job URL normalizes to the board root).
_ATS = [
    ("greenhouse", re.compile(r"https?://(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/embed/job_board(?:/js)?\?for=([\w-]+)", re.I),
     lambda m: f"https://job-boards.greenhouse.io/{m.group(1)}"),
    ("greenhouse", re.compile(r"https?://(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?!embed)([\w-]+)", re.I),
     lambda m: f"https://job-boards.greenhouse.io/{m.group(1)}"),
    ("lever", re.compile(r"https?://jobs(?:\.eu)?\.lever\.co/([\w.-]+)", re.I),
     lambda m: f"https://jobs.lever.co/{m.group(1)}"),
    ("ashby", re.compile(r"https?://jobs\.ashbyhq\.com/([\w.%-]+)", re.I),
     lambda m: f"https://jobs.ashbyhq.com/{m.group(1)}"),
    ("workday", re.compile(r"https?://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)", re.I),
     lambda m: f"https://{m.group(1)}.{m.group(2)}.myworkdayjobs.com/{m.group(3)}"),
    ("smartrecruiters", re.compile(r"https?://(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)", re.I),
     lambda m: f"https://jobs.smartrecruiters.com/{m.group(1)}"),
    ("workable", re.compile(r"https?://apply\.workable\.com/([\w-]+)", re.I),
     lambda m: f"https://apply.workable.com/{m.group(1)}/"),
    ("bamboohr", re.compile(r"https?://([\w-]+)\.bamboohr\.com", re.I),
     lambda m: f"https://{m.group(1)}.bamboohr.com/careers"),
    ("recruitee", re.compile(r"https?://([\w-]+)\.recruitee\.com", re.I),
     lambda m: f"https://{m.group(1)}.recruitee.com/"),
    ("teamtailor", re.compile(r"https?://([\w-]+)\.teamtailor\.com", re.I),
     lambda m: f"https://{m.group(1)}.teamtailor.com/jobs"),
    ("breezy", re.compile(r"https?://([\w-]+)\.breezy\.hr", re.I),
     lambda m: f"https://{m.group(1)}.breezy.hr/"),
    ("jobvite", re.compile(r"https?://jobs\.jobvite\.com/([\w-]+)", re.I),
     lambda m: f"https://jobs.jobvite.com/{m.group(1)}/jobs"),
    ("icims", re.compile(r"https?://([\w-]+)\.icims\.com", re.I),
     lambda m: f"https://{m.group(1)}.icims.com/jobs/search"),
    ("personio", re.compile(r"https?://([\w-]+)\.jobs\.personio\.(?:de|com)", re.I),
     lambda m: f"https://{m.group(1)}.jobs.personio.com/"),
    ("rippling", re.compile(r"https?://ats\.rippling\.com/([\w-]+)", re.I),
     lambda m: f"https://ats.rippling.com/{m.group(1)}/jobs"),
    ("jazzhr", re.compile(r"https?://([\w-]+)\.applytojob\.com", re.I),
     lambda m: f"https://{m.group(1)}.applytojob.com/apply"),
    ("pinpoint", re.compile(r"https?://([\w-]+)\.pinpointhq\.com", re.I),
     lambda m: f"https://{m.group(1)}.pinpointhq.com/"),
    ("gem", re.compile(r"https?://jobs\.gem\.com/([\w-]+)", re.I),
     lambda m: f"https://jobs.gem.com/{m.group(1)}"),
    ("dover", re.compile(r"https?://app\.dover\.(?:com|io)/jobs/([\w-]+)", re.I),
     lambda m: f"https://app.dover.com/jobs/{m.group(1)}"),
    ("eightfold", re.compile(r"https?://([\w-]+)\.eightfold\.ai/careers", re.I),
     lambda m: f"https://{m.group(1)}.eightfold.ai/careers"),
    ("oracle", re.compile(r"https?://([\w.-]+\.oraclecloud\.com/hcmUI/CandidateExperience/[\w-]+/sites/[\w-]+)", re.I),
     lambda m: f"https://{m.group(1)}"),
    ("successfactors", re.compile(r"https?://(career\d*\.successfactors\.(?:com|eu)/career\?company=[\w-]+)", re.I),
     lambda m: f"https://{m.group(1)}"),
    ("taleo", re.compile(r"https?://([\w-]+\.taleo\.net/careersection/[\w-]+)", re.I),
     lambda m: f"https://{m.group(1)}/jobsearch.ftl"),
    # Only the board form carries the company GUID; single-job "/jobs/Apply/<id>/..." links cannot be normalized.
    ("paylocity", re.compile(r"https?://(\d*recruiting\.paylocity\.com/recruiting/jobs/All/[0-9a-f]{8}-[0-9a-f-]{27})(/[\w%.-]+)?", re.I),
     lambda m: f"https://{m.group(1)}{m.group(2) or ''}"),
]

# Paths that are not company slugs on shared ATS hosts
_BAD_SLUGS = {"embed", "api", "v1", "jobs", "careers", "search", "privacy", "static", "assets", "www", "app", "help", "support"}

ATS_URL_IN_TEXT = re.compile(
    r"https?://[\w.-]*(?:greenhouse\.io|lever\.co|ashbyhq\.com|myworkdayjobs\.com|smartrecruiters\.com|workable\.com|"
    r"bamboohr\.com|recruitee\.com|teamtailor\.com|breezy\.hr|jobvite\.com|icims\.com|personio\.(?:de|com)|rippling\.com|"
    r"applytojob\.com|pinpointhq\.com|jobs\.gem\.com|dover\.(?:com|io)|eightfold\.ai|oraclecloud\.com|successfactors\.(?:com|eu)|taleo\.net|recruiting\.paylocity\.com)"
    r"[^\s\"'<>\\)]*",
    re.I,
)


def match_ats(url: str) -> tuple[str, str] | None:
    """Return (ats_name, board_root_url) if url belongs to a known ATS."""
    if not url:
        return None
    for name, rx, norm in _ATS:
        m = rx.search(url)
        if m:
            slug = m.group(1).split("/")[0].lower()
            if slug in _BAD_SLUGS:
                continue
            return name, norm(m)
    return None


def find_ats_urls(html: str) -> list[tuple[str, str]]:
    """Find all ATS board URLs referenced anywhere in raw HTML/JS (links, iframes, script configs)."""
    seen, out = set(), []
    for raw in ATS_URL_IN_TEXT.findall(html.replace("\\/", "/")):
        hit = match_ats(raw)
        if hit and hit[1] not in seen:
            seen.add(hit[1])
            out.append(hit)
    return out


# ---------- slug guessing against public ATS APIs (no auth needed) ----------
def slug_candidates(company_name: str, domain: str | None) -> list[str]:
    cands = []
    if domain:
        cands.append(domain.split(".")[0])
    name = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|gmbh|plc|technologies|technology|labs|ai|hq)\b\.?", "", company_name.lower())
    words = re.findall(r"[a-z0-9]+", name)
    if words:
        cands += ["".join(words), "-".join(words), words[0]]
    seen, out = set(), []
    for c in cands:
        if c and c not in seen and len(c) > 1:
            seen.add(c)
            out.append(c)
    return out[:4]


async def probe_ats_apis(fetcher, slugs: list[str]) -> tuple[str, str] | None:
    """Try public job-board APIs. Return (ats, board_url) for the first slug that has open jobs."""
    for slug in slugs:
        data = await fetcher.get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
        if data and data.get("jobs"):
            return "greenhouse", f"https://job-boards.greenhouse.io/{slug}"
        data = await fetcher.get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=1")
        if isinstance(data, list) and data:
            return "lever", f"https://jobs.lever.co/{slug}"
        data = await fetcher.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
        if data and data.get("jobs"):
            return "ashby", f"https://jobs.ashbyhq.com/{slug}"
        data = await fetcher.get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1")
        if data and data.get("totalFound"):
            return "smartrecruiters", f"https://jobs.smartrecruiters.com/{slug}"
    return None


async def verify_board(fetcher, ats: str, board_url: str) -> bool:
    """Cheap validation that a board URL is a live job list (API where possible, else HTTP 200)."""
    slug = urlparse(board_url).path.strip("/").split("/")[0]
    if ats == "greenhouse":
        d = await fetcher.get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
        return bool(d and "jobs" in d)
    if ats == "lever":
        d = await fetcher.get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=1")
        return isinstance(d, list)
    if ats == "ashby":
        d = await fetcher.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
        return bool(d and "jobs" in d)
    page = await fetcher.get(board_url, retries=1)
    return bool(page and page.status < 400)


def unwrap_redirect(url: str) -> str:
    """Decode LinkedIn / tracking redirect wrappers (…?url=https%3A%2F%2F…)."""
    try:
        q = parse_qs(urlparse(url).query)
        for key in ("url", "u", "target", "dest"):
            if key in q and q[key][0].startswith("http"):
                return q[key][0]
    except Exception:
        pass
    return url
