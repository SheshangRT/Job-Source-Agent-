"""FastAPI server: web UI + JSON API."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from jobsource.agent import resolve
from jobsource.fetcher import Fetcher

STATE: dict = {}
SEM = asyncio.Semaphore(3)  # be polite to LinkedIn


@asynccontextmanager
async def lifespan(app: FastAPI):
    STATE["fetcher"] = Fetcher()
    yield
    await STATE["fetcher"].close()


app = FastAPI(title="LinkedIn Job Source Agent", lifespan=lifespan)


class ResolveIn(BaseModel):
    url: str
    mode: str = "fast"  # "fast" | "crawl"


@app.post("/api/resolve")
async def api_resolve(body: ResolveIn):
    if body.mode not in ("fast", "crawl"):
        raise HTTPException(400, "mode must be 'fast' or 'crawl'")
    async with SEM:
        result = await asyncio.wait_for(resolve(STATE["fetcher"], body.url.strip(), body.mode), timeout=120)
    return result.to_dict()


@app.get("/api/health")
async def health():
    return {"ok": True}


@app.get("/")
async def index():
    return FileResponse(Path(__file__).parent / "static" / "index.html")
