"""Layer 2: enrich new articles (summary, categories, sentiment, relevance) with the cheap model.

Articles are tagged in batches (ENRICH_BATCH_SIZE per request) so ~200 daily articles need ~15
requests instead of 200 — important on rate-limited API tiers.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

from . import db
from .config import settings
from .llm import LLMError, StructuredLLM
from .schemas import ArticleEnrichment, EnrichmentBatch

log = logging.getLogger(__name__)

ENRICH_SYSTEM = """You tag Indian financial news for a Mutual Fund Distributor's research desk.
For each article (headline + RSS summary) return a neutral summary and tags, copying its doc_id exactly.
investor_relevance: 1.0 = directly changes what a retail/HNI mutual fund investor should understand
(markets, MF flows, SEBI/AMFI rules, tax, rates, SIP behaviour); 0.0 = irrelevant (single-stock tips,
corporate gossip, enforcement orders against individuals). Do not invent facts beyond the text.
Return exactly one item per input article."""


def _format(rows) -> str:
    return "\n\n".join(
        f"doc_id: {r['doc_id']}\nSource: {r['source']}\nPublished: {r['published_at']}\n"
        f"Headline: {r['title']}\nSummary: {(r['summary'] or '(none)')[:2500]}"
        for r in rows
    )


def _enrich_batch(llm: StructuredLLM, rows) -> dict[str, ArticleEnrichment]:
    try:
        out = llm.structured(purpose="enrich", model=settings.model_enrich, system=ENRICH_SYSTEM,
                             user=_format(rows), schema=EnrichmentBatch, effort="low", max_tokens=8000)
    except LLMError as e:
        log.warning("enrich batch of %d failed: %s", len(rows), e)
        return {}
    wanted = {r["doc_id"] for r in rows}
    result = {}
    for item in out.items:
        if item.doc_id in wanted:
            result[item.doc_id] = ArticleEnrichment(**item.model_dump(exclude={"doc_id"}))
    missing = wanted - result.keys()
    if missing:
        log.warning("enrich: %d articles missing from batch output; they'll retry next run", len(missing))
    return result


def enrich_pending(llm: StructuredLLM, limit: int = 300) -> int:
    with db.connect() as c:
        rows = c.execute(
            "SELECT * FROM raw_documents WHERE enriched=0 ORDER BY published_at DESC LIMIT ?", (limit,)
        ).fetchall()
    if not rows:
        return 0
    size = max(1, settings.enrich_batch_size)
    batches = [rows[i:i + size] for i in range(0, len(rows), size)]
    with ThreadPoolExecutor(max_workers=settings.max_parallel_calls) as pool:
        results = list(pool.map(lambda b: _enrich_batch(llm, b), batches))
    done = 0
    with db.connect() as c:
        for res in results:
            for doc_id, enrichment in res.items():
                c.execute("UPDATE raw_documents SET enriched=1, enrichment=? WHERE doc_id=?",
                          (db.to_json(enrichment), doc_id))
                done += 1
    return done
