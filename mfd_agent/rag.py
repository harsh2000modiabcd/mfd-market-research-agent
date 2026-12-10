"""Layer 3: hybrid (dense + BM25 sparse) Qdrant store with recency-weighted retrieval.

Runs Qdrant in embedded local mode (no server). Point `QdrantClient(url=...)` at a Qdrant server
or Qdrant Cloud when you scale; nothing else changes.
"""
from __future__ import annotations

import atexit
import csv
import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from fastembed import SparseTextEmbedding, TextEmbedding
from qdrant_client import QdrantClient, models

from . import db
from .config import QDRANT_PATH, ROOT, settings

COLLECTIONS = ("news_live", "news_archive", "regulatory", "evergreen_edu", "competitor_hooks")
KNOWLEDGE_DIR = ROOT / "knowledge"


@dataclass
class Chunk:
    chunk_id: str
    text: str
    payload: dict


@dataclass
class Hit:
    chunk_id: str
    text: str
    payload: dict
    score: float


@lru_cache(maxsize=1)
def _client() -> QdrantClient:
    client = QdrantClient(path=str(QDRANT_PATH))
    atexit.register(client.close)
    return client


@lru_cache(maxsize=1)
def _dense() -> TextEmbedding:
    return TextEmbedding(settings.embed_model)


@lru_cache(maxsize=1)
def _sparse() -> SparseTextEmbedding:
    return SparseTextEmbedding("Qdrant/bm25")


def ensure_collections() -> None:
    client = _client()
    dim = len(next(iter(_dense().embed(["dimension probe"]))))
    for name in COLLECTIONS:
        if client.collection_exists(name):
            continue
        client.create_collection(
            name,
            vectors_config={"dense": models.VectorParams(size=dim, distance=models.Distance.COSINE)},
            sparse_vectors_config={"sparse": models.SparseVectorParams(modifier=models.Modifier.IDF)},
        )


def chunk_text(text: str, max_words: int = 350, overlap: int = 50) -> list[str]:
    """Paragraph-aware splitter (~400-500 tokens per chunk with overlap)."""
    words = text.split()
    if len(words) <= max_words:
        return [text]
    out, start = [], 0
    while start < len(words):
        out.append(" ".join(words[start:start + max_words]))
        start += max_words - overlap
    return out


def _point_id(chunk_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, chunk_id))


def upsert(collection: str, chunks: list[Chunk]) -> int:
    if not chunks:
        return 0
    texts = [c.text for c in chunks]
    dense = list(_dense().embed(texts))
    sparse = list(_sparse().embed(texts))
    points = [
        models.PointStruct(
            id=_point_id(c.chunk_id),
            vector={"dense": d.tolist(), "sparse": models.SparseVector(indices=s.indices.tolist(), values=s.values.tolist())},
            payload={**c.payload, "chunk_id": c.chunk_id, "text": c.text},
        )
        for c, d, s in zip(chunks, dense, sparse)
    ]
    _client().upsert(collection, points=points)
    return len(points)


# ---------- indexing from the SQLite store ----------
def index_documents() -> dict[str, int]:
    """Index enriched docs not yet in Qdrant (tracked by enriched=2)."""
    ensure_collections()
    with db.connect() as c:
        rows = c.execute("SELECT * FROM raw_documents WHERE enriched=1").fetchall()
    by_coll: dict[str, list[Chunk]] = {"news_live": [], "regulatory": []}
    for r in rows:
        e = json.loads(r["enrichment"])
        coll = "regulatory" if r["doc_type"] == "regulatory" else "news_live"
        header = f"{r['source']} · {r['published_at'][:10]} · {r['title']}"
        body = f"{e['summary']}\n{r['summary'] or ''}".strip()
        for i, piece in enumerate(chunk_text(body)):
            prefix = "reg_" if coll == "regulatory" else "news_"
            by_coll[coll].append(Chunk(
                chunk_id=f"{prefix}{r['published_at'][:10]}_{r['doc_id']}_{i:02d}",
                text=f"{header}\n{piece}",
                payload={
                    "doc_id": r["doc_id"], "source": r["source"], "source_url": r["url"], "title": r["title"],
                    "published_at": r["published_at"], "doc_type": r["doc_type"],
                    "event_type": e["event_type"], "fund_categories": e["fund_categories"],
                    "sentiment": e["sentiment"], "investor_relevance": e["investor_relevance"],
                    "keywords": e["keywords"],
                },
            ))
    stats = {k: upsert(k, v) for k, v in by_coll.items()}
    with db.connect() as c:
        c.executemany("UPDATE raw_documents SET enriched=2 WHERE doc_id=?", [(r["doc_id"],) for r in rows])
    stats["competitor_hooks"] = index_competitor_hooks()
    return stats


def index_knowledge_files() -> dict[str, int]:
    """Load your approved evergreen explainers and compliance playbook from ./knowledge."""
    ensure_collections()
    stats = {}
    for coll, folder, prefix in (("evergreen_edu", "evergreen", "edu_"), ("regulatory", "compliance", "reg_playbook_")):
        chunks = []
        for path in sorted((KNOWLEDGE_DIR / folder).glob("*.md")):
            text = path.read_text(encoding="utf-8")
            for i, section in enumerate(text.split("\n## ")):
                if len(section.split()) < 15:  # skip title-only fragments; keep ids stable
                    continue
                chunks.append(Chunk(
                    chunk_id=f"{prefix}{path.stem}_{i:02d}",
                    text=f"{path.stem.replace('_', ' ').title()} · {section.strip()}",
                    payload={"source": f"Internal: {path.name}", "source_url": f"knowledge/{folder}/{path.name}",
                             "title": path.stem, "published_at": "evergreen", "doc_type": coll},
                ))
        stats[coll] = upsert(coll, chunks)
    return stats


def index_competitor_hooks() -> int:
    chunks: list[Chunk] = []
    with db.connect() as c:
        for r in c.execute("SELECT * FROM competitor_posts"):
            chunks.append(Chunk(
                chunk_id=f"hook_{r['post_id']}",
                text=f"{r['platform']} · @{r['handle']} · ER {r['engagement_rate']}\n{r['title']}",
                payload={"platform": r["platform"], "handle": r["handle"], "engagement_rate": r["engagement_rate"],
                         "source_url": r["url"], "published_at": r["published_at"], "title": r["title"],
                         "source": r["platform"]},
            ))
    swipe = KNOWLEDGE_DIR / "swipe_file.csv"  # manual LinkedIn/Instagram saves
    if swipe.exists():
        with swipe.open(encoding="utf-8") as f:
            for i, row in enumerate(csv.DictReader(f)):
                chunks.append(Chunk(
                    chunk_id=f"hook_swipe_{i:04d}",
                    text=f"{row['platform']} · @{row['handle']} · {row['format']} · ER {row['engagement_rate']}\n{row['hook_text']}",
                    payload={"platform": row["platform"], "handle": row["handle"], "format": row["format"],
                             "engagement_rate": float(row["engagement_rate"] or 0), "source": "swipe_file",
                             "source_url": row.get("url", ""), "published_at": row.get("date", ""),
                             "title": row["hook_text"][:120]},
                ))
    return upsert("competitor_hooks", chunks)


def archive_old_news() -> int:
    """Move news_live points older than NEWS_TTL_DAYS into news_archive."""
    client = _client()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=settings.news_ttl_days)).isoformat()
    moved, offset = 0, None
    while True:
        points, offset = client.scroll("news_live", limit=256, offset=offset, with_vectors=True, with_payload=True)
        old = [p for p in points if p.payload.get("published_at", "9999") < cutoff]
        if old:
            client.upsert("news_archive", points=[models.PointStruct(id=p.id, vector=p.vector, payload=p.payload) for p in old])
            client.delete("news_live", points_selector=models.PointIdsList(points=[p.id for p in old]))
            moved += len(old)
        if offset is None:
            break
    return moved


# ---------- retrieval ----------
def search(query: str, collection: str = "news_live", k: int = 8, since_days: int | None = None,
           min_relevance: float | None = None, recency: bool = True) -> list[Hit]:
    client = _client()
    if not client.collection_exists(collection):
        return []
    must = []
    if since_days is not None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=since_days)).isoformat()
        must.append(models.FieldCondition(key="published_at", range=models.DatetimeRange(gte=cutoff)))
    if min_relevance is not None:
        must.append(models.FieldCondition(key="investor_relevance", range=models.Range(gte=min_relevance)))
    flt = models.Filter(must=must) if must else None

    dq = next(iter(_dense().query_embed(query))).tolist()
    sq = next(iter(_sparse().query_embed(query)))
    res = client.query_points(
        collection,
        prefetch=[
            models.Prefetch(query=dq, using="dense", limit=40, filter=flt),
            models.Prefetch(query=models.SparseVector(indices=sq.indices.tolist(), values=sq.values.tolist()),
                            using="sparse", limit=40, filter=flt),
        ],
        query=models.FusionQuery(fusion=models.Fusion.RRF),
        limit=40,
        with_payload=True,
    ).points

    now = datetime.now(timezone.utc)
    hits = []
    top = max((p.score for p in res), default=1.0) or 1.0
    for p in res:
        score = p.score / top
        if recency and collection == "news_live":
            try:
                age = (now - datetime.fromisoformat(p.payload["published_at"])).total_seconds() / 86400
                score = 0.7 * score + 0.3 * math.exp(-age / settings.recency_half_life_days)
            except (KeyError, ValueError):
                pass
        hits.append(Hit(p.payload["chunk_id"], p.payload["text"], p.payload, score))
    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:k]


def recent_top_news(hours: int = 36, min_relevance: float = 0.6, k: int = 40) -> list[Hit]:
    """Today's most investor-relevant news, without a query (for the Scout)."""
    client = _client()
    if not client.collection_exists("news_live"):
        return []
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    flt = models.Filter(must=[
        models.FieldCondition(key="published_at", range=models.DatetimeRange(gte=cutoff)),
        models.FieldCondition(key="investor_relevance", range=models.Range(gte=min_relevance)),
    ])
    points, _ = client.scroll("news_live", scroll_filter=flt, limit=500, with_payload=True)
    points.sort(key=lambda p: p.payload.get("investor_relevance", 0), reverse=True)
    return [Hit(p.payload["chunk_id"], p.payload["text"], p.payload, p.payload.get("investor_relevance", 0)) for p in points[:k]]


def format_hits(hits: list[Hit]) -> str:
    return "\n\n".join(
        f"[{h.chunk_id}] (source: {h.payload.get('source')}, as of {str(h.payload.get('published_at'))[:10]}, "
        f"url: {h.payload.get('source_url', '')})\n{h.text}"
        for h in hits
    )
