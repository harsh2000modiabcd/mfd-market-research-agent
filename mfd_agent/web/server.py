"""FastAPI app: JSON API + the single-page dashboard. Bound to localhost by app.py.

Mode is decided by app.py before import: live (a model key is configured) or demo (no key — real RSS/AMFI
feeds, but the model steps return built-in sample outputs, in a separate sandbox store).
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import db, enrich, rag
from ..config import ROOT, settings
from ..llm import FakeLLM, LLMError, make_llm
from . import data
from .jobs import IST, Job, runner

DEMO = os.getenv("MFD_DEMO") == "1"
STATIC = Path(__file__).parent / "static"
log = logging.getLogger("mfd_agent.web")



@asynccontextmanager
async def _lifespan(_app):
    _startup()
    yield


app = FastAPI(title="MFD Research & Content Agent", docs_url="/api/docs", redoc_url=None, lifespan=_lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _llm():
    return FakeLLM(ROOT / "tests" / "fixtures") if DEMO else make_llm()


def _startup() -> None:
    db.init_db()
    try:  # make sure explainers + compliance playbook are searchable
        if rag.search("SIP", collection="evergreen_edu", k=1, recency=False) == []:
            rag.index_knowledge_files()
    except Exception as e:  # never block the UI on this
        log.warning("knowledge indexing skipped: %s", e)


# ------------------------------------------------------------------ pages
@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


# ------------------------------------------------------------------ status
@app.get("/api/status")
def status() -> dict:
    return {"config": data.config_status(DEMO), "last_scan": data.last_scan(), "usage_24h": data.llm_usage_today(),
            "busy": runner.busy(), "job": runner.current.public() if runner.current else None}


@app.get("/api/jobs/current")
def current_job() -> dict:
    return {"job": runner.current.public() if runner.current else None}


@app.get("/api/jobs")
def job_history() -> dict:
    return {"jobs": [{k: v for k, v in j.public().items() if k != "logs"} for j in runner.history]}


def _start(kind: str, fn) -> dict:
    try:
        job = runner.start(kind, fn)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"job": job.public()}


def _today() -> str:
    return datetime.now(IST).date().isoformat()


# ------------------------------------------------------------------ research + content
class ResearchRequest(BaseModel):
    skip_ingest: bool = False
    generate_content: bool = Field(True, description="Also write today's reel, carousel and blog for the top topic")


@app.post("/api/run-research")
def run_research(req: ResearchRequest = ResearchRequest()) -> dict:
    from .. import pipeline

    def work(job: Job) -> dict:
        llm = _llm()
        job.log(("DEMO mode: live feeds, sample model outputs" if DEMO else
                 f"LIVE mode: {settings.llm_provider} · scout {settings.model_scout} · writer {settings.model_writer}"))
        job.log("Step 1/3 · Fetching news (ET, Mint, Moneycontrol, Business Standard), SEBI updates and AMFI NAVs…"
                if not req.skip_ingest else "Step 1/3 · Using already-fetched news; tagging and indexing new items…")
        state = pipeline.run_research(llm, _today(), skip_ingest=req.skip_ingest)
        stats = state.get("ingest_stats", {})
        ing = stats.get("ingested", {})
        if ing:
            job.log("Fetched: " + ", ".join(f"{k} {v}" for k, v in ing.items()))
        job.log(f"Tagged {stats.get('enriched', 0)} articles · indexed {stats.get('indexed', {})}")
        scout = state["scout"]
        job.log("Step 2/3 · Scout picked: " + " | ".join(t.title for t in scout.selected_topics))
        result = {"report_date": state["run_date"], "topics": [t.model_dump() for t in scout.selected_topics]}
        if req.generate_content:
            job.log("Step 3/3 · Writing reel, carousel and blog, then running compliance checks…")
            cstate = pipeline.run_content(llm, run_date=state["run_date"])
            result["content"] = {t: r.verdict for t, r in cstate["reports"].items()}
            job.log("Compliance: " + ", ".join(f"{t} {v}" for t, v in result["content"].items()))
        return result

    return _start("market_scan", work)


class ContentRequest(BaseModel):
    topic_id: str | None = None
    run_date: str | None = None


@app.post("/api/generate-content")
def generate_content(req: ContentRequest = ContentRequest()) -> dict:
    from .. import pipeline

    if pipeline.load_research(req.run_date) is None:
        raise HTTPException(400, "No market scan yet. Run the Live Market Scan first.")

    def work(job: Job) -> dict:
        job.log(f"Writing content for topic {req.topic_id or 'top pick'}…")
        state = pipeline.run_content(_llm(), topic_id=req.topic_id, run_date=req.run_date)
        verdicts = {t: r.verdict for t, r in state["reports"].items()}
        job.log("Compliance: " + ", ".join(f"{t} {v}" for t, v in verdicts.items()))
        return {"topic": state["topic"].title, "content": verdicts}

    return _start("generate_content", work)


# ------------------------------------------------------------------ radar
@app.get("/api/radar")
def radar(hours: int = Query(72, ge=6, le=720)) -> dict:
    return data.radar(hours=hours)


# ------------------------------------------------------------------ content studio
@app.get("/api/content/latest")
def content_latest() -> dict:
    return data.latest_content()


@app.get("/api/content/{asset_id}/download")
def content_download(asset_id: str, fmt: str = Query("md", pattern="^(md|txt)$")) -> PlainTextResponse:
    item = data.content_by_id(asset_id)
    if not item:
        raise HTTPException(404, "Unknown asset")
    body = item["markdown"] if fmt == "md" else data._plain(item["copy_text"])
    filename = f"{asset_id}.{fmt}"
    return PlainTextResponse(body, media_type="text/markdown" if fmt == "md" else "text/plain",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


class Decision(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    by: str = Field(min_length=2, max_length=80)


@app.post("/api/content/{asset_id}/decision")
def content_decision(asset_id: str, d: Decision) -> dict:
    try:
        return {"asset": data.decide(asset_id, d.decision, d.by.strip())}
    except KeyError:
        raise HTTPException(404, "Unknown asset")
    except ValueError as e:
        raise HTTPException(400, str(e))


# ------------------------------------------------------------------ knowledge base
@app.get("/api/rag-status")
def rag_status() -> dict:
    return {**data.rag_status(), "config": data.config_status(DEMO)}


class IngestRequest(BaseModel):
    url: str | None = None
    text: str | None = Field(None, max_length=50000)
    title: str | None = Field(None, max_length=300)


@app.post("/api/ingest")
def ingest(req: IngestRequest) -> dict:
    if not (req.url or req.text):
        raise HTTPException(400, "Give a URL or paste some text")
    if req.text and len(req.text.split()) < 30:
        raise HTTPException(400, "Paste at least ~30 words so there's something to index")

    def work(job: Job) -> dict:
        if req.url and not req.text:
            job.log(f"Fetching {req.url} …")
            title, text = data.fetch_url_text(req.url)
        else:
            title, text = (req.title or (req.text or "")[:80]), req.text or ""
        doc_id = data.add_manual_document(title, text, req.url or "")
        job.log(f"Saved '{title[:80]}'. Tagging and indexing…")
        n = enrich.enrich_pending(_llm())
        stats = rag.index_documents()
        job.log(f"Tagged {n} · indexed {stats}")
        return {"doc_id": doc_id, "title": title}

    return _start("manual_ingest", work)


@app.exception_handler(LLMError)
def _llm_error(_, exc: LLMError):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": str(exc)}, status_code=502)
