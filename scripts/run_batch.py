"""Run the agent on a list of LinkedIn job URLs and report the success rate.

Usage:
    python scripts/run_batch.py test_urls.txt --mode fast --out results
Input file: one URL per line; optionally "url,expected_job_list_url" to also score accuracy.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from jobsource.agent import resolve  # noqa: E402
from jobsource.fetcher import Fetcher  # noqa: E402


def same_board(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    pa, pb = urlparse(a), urlparse(b)
    norm = lambda p: (p.netloc.replace("www.", "").replace("boards.greenhouse", "job-boards.greenhouse"), p.path.strip("/").split("/")[0].lower())
    return norm(pa) == norm(pb)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--mode", default="fast", choices=["fast", "crawl"])
    ap.add_argument("--out", default="results")
    ap.add_argument("--concurrency", type=int, default=3)
    args = ap.parse_args()

    rows = []
    for line in Path(args.file).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            parts = [p.strip() for p in line.split(",")]
            rows.append((parts[0], parts[1] if len(parts) > 1 else None))

    fetcher = Fetcher()
    sem = asyncio.Semaphore(args.concurrency)

    async def one(i, url, expected):
        async with sem:
            r = await resolve(fetcher, url, args.mode)
            mark = "OK  " if r.success else "FAIL"
            print(f"[{i+1:>2}/{len(rows)}] {mark} {r.seconds:>5}s  {r.company_name or '?':<28} -> {r.job_listing_url or r.error}")
            return r, expected

    results = await asyncio.gather(*(one(i, u, e) for i, (u, e) in enumerate(rows)))
    await fetcher.close()

    ok = sum(r.success for r, _ in results)
    with_expected = [(r, e) for r, e in results if e]
    correct = sum(same_board(r.job_listing_url, e) for r, e in with_expected)

    out_csv, out_md = Path(args.out + ".csv"), Path(args.out + ".md")
    with out_csv.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["linkedin_url", "success", "company", "website", "careers_url", "job_listing_url", "ats", "method", "seconds", "error"])
        for r, _ in results:
            w.writerow([r.input_url, r.success, r.company_name, r.company_website, r.careers_url, r.job_listing_url, r.ats, r.method, r.seconds, r.error])

    lines = [f"# Job source agent results ({args.mode} mode)", "",
             f"**Success rate: {ok}/{len(results)} = {ok / max(len(results), 1):.0%}**", ""]
    if with_expected:
        lines.append(f"Accuracy vs expected: {correct}/{len(with_expected)}\n")
    lines += ["| # | Company | Job listing page | Method | Time |", "|---|---|---|---|---|"]
    for i, (r, _) in enumerate(results, 1):
        lines.append(f"| {i} | {r.company_name or '?'} | {r.job_listing_url or '❌ ' + (r.error or '')} | {r.method or ''} | {r.seconds}s |")
    out_md.write_text("\n".join(lines), encoding="utf-8")

    print(f"\nSuccess rate: {ok}/{len(results)} = {ok / max(len(results), 1):.0%}")
    if with_expected:
        print(f"Accuracy vs expected: {correct}/{len(with_expected)}")
    print(f"Wrote {out_csv} and {out_md}")


if __name__ == "__main__":
    asyncio.run(main())
