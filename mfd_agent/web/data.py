"""Read models for the dashboard: radar, knowledge-base status, content, manual ingest."""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx
import markdown as md_lib

from .. import db, render
from ..config import DATA_DIR, ROOT, settings
from ..schemas import ASSET_MODELS, ComplianceReport, ScoutReport

KNOWLEDGE_DIR = ROOT / "knowledge"
KEY_VARS = {
    "GEMINI_API_KEY": "Gemini (content + research models)",
    "ANTHROPIC_API_KEY": "Anthropic Claude (optional alternative provider)",
    "YOUTUBE_API_KEY": "YouTube Data API (optional competitor tracking)",
}


def _since(hours: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")


# ------------------------------------------------------------------ status
def config_status(demo: bool) -> dict:
    keys = [{"name": k, "purpose": v, "set": bool(os.getenv(k, "").strip())} for k, v in KEY_VARS.items()]
    identity_ok = settings.arn != "ARN-000000" and settings.distributor_name != "Your Firm Name"
    return {
        "mode": "demo" if demo else "live",
        "provider": settings.llm_provider,
        "models": {"scout": settings.model_scout, "writer": settings.model_writer,
                   "compliance": settings.model_compliance, "enrich": settings.model_enrich},
        "reel_language": settings.reel_language,
        "keys": keys,
        "identity": {"distributor_name": settings.distributor_name, "arn": settings.arn,
                     "website": settings.website, "complete": identity_ok},
        "data_dir": str(DATA_DIR),
    }


def llm_usage_today() -> list[dict]:
    with db.connect() as c:
        rows = c.execute("SELECT model, count(*) n, sum(input_tokens) i, sum(output_tokens) o FROM llm_calls "
                         "WHERE ts >= ? GROUP BY model", (_since(24),)).fetchall()
    return [dict(r) for r in rows]


def last_scan() -> dict | None:
    with db.connect() as c:
        row = c.execute("SELECT report_date, created_at FROM scout_reports ORDER BY created_at DESC LIMIT 1").fetchone()
        ing = c.execute("SELECT max(ingested_at) FROM raw_documents").fetchone()[0]
    if not row and not ing:
        return None
    return {"report_date": row["report_date"] if row else None, "scout_at": row["created_at"] if row else None,
            "ingested_at": ing}


# ------------------------------------------------------------------ radar
def latest_scout() -> ScoutReport | None:
    with db.connect() as c:
        row = c.execute("SELECT payload FROM scout_reports ORDER BY created_at DESC LIMIT 1").fetchone()
    return ScoutReport.model_validate_json(row["payload"]) if row else None


def radar(hours: int = 72, limit: int = 30) -> dict:
    with db.connect() as c:
        rows = c.execute(
            "SELECT doc_id, source, doc_type, title, url, published_at, enrichment FROM raw_documents "
            "WHERE enrichment IS NOT NULL AND published_at >= ? ORDER BY published_at DESC LIMIT 400",
            (_since(hours),)).fetchall()
        hooks_rows = c.execute("SELECT platform, handle, title, engagement_rate, url, published_at FROM competitor_posts "
                               "ORDER BY engagement_rate DESC LIMIT 20").fetchall()
    news, kw = [], Counter()
    for r in rows:
        e = json.loads(r["enrichment"])
        kw.update(k.lower().strip() for k in e.get("keywords", []))
        news.append({"title": r["title"], "source": r["source"], "url": r["url"], "published_at": r["published_at"],
                     "summary": e.get("summary", ""), "categories": e.get("fund_categories", []),
                     "sentiment": e.get("sentiment"), "relevance": e.get("investor_relevance", 0),
                     "event_type": e.get("event_type"), "doc_type": r["doc_type"]})
    news.sort(key=lambda n: (n["relevance"], n["published_at"]), reverse=True)

    scout = latest_scout()
    hooks = [{"platform": h["platform"], "handle": h["handle"], "text": h["title"], "engagement_rate": h["engagement_rate"],
              "url": h["url"], "kind": "tracked"} for h in hooks_rows]
    sf = KNOWLEDGE_DIR / "swipe_file.csv"
    if sf.exists():
        import csv
        with sf.open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                hooks.append({"platform": row.get("platform"), "handle": row.get("handle"), "text": row.get("hook_text"),
                              "engagement_rate": float(row.get("engagement_rate") or 0), "url": row.get("url"),
                              "kind": "swipe file", "format": row.get("format")})
    return {
        "news": news[:limit],
        "news_total": len(news),
        "keywords_from_news": [{"keyword": k, "count": n} for k, n in kw.most_common(24)],
        "scout": scout.model_dump() if scout else None,
        "hooks": hooks,
    }


# ------------------------------------------------------------------ knowledge base
def rag_status() -> dict:
    from .. import rag
    collections = {}
    client = rag._client()
    for name in rag.COLLECTIONS:
        collections[name] = client.count(name).count if client.collection_exists(name) else 0
    with db.connect() as c:
        docs = c.execute("SELECT count(*) total, sum(enriched=0) pending, sum(enriched>=1) enriched, "
                         "sum(enriched=2) \"indexed\", max(ingested_at) \"last\" FROM raw_documents").fetchone()
        by_source = c.execute("SELECT source, count(*) n FROM raw_documents GROUP BY source ORDER BY n DESC").fetchall()
        nav = c.execute("SELECT count(*) n, max(nav_date) d, count(DISTINCT nav_date) days FROM nav_daily").fetchone()
        manual = c.execute("SELECT title, url, ingested_at FROM raw_documents WHERE source LIKE 'Manual%' "
                           "ORDER BY ingested_at DESC LIMIT 10").fetchall()
    return {
        "collections": collections,
        "documents": {k: (docs[k] or 0) if k != "last" else docs[k] for k in ("total", "pending", "enriched", "indexed", "last")},
        "by_source": [dict(r) for r in by_source],
        "nav": {"rows": nav["n"], "latest_date": nav["d"], "days_stored": nav["days"]},
        "manual": [dict(r) for r in manual],
    }


# ------------------------------------------------------------------ manual ingest
_P_RE = re.compile(r"<p[^>]*>(.*?)</p>", re.S | re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG_RE.sub(" ", s))).strip()


def fetch_url_text(url: str) -> tuple[str, str]:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Only http(s) URLs are supported")
    r = httpx.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; mfd-research-agent/0.1)"},
                  timeout=25, follow_redirects=True)
    r.raise_for_status()
    page = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", r.text, flags=re.S | re.I)
    title = _clean(_TITLE_RE.search(page).group(1)) if _TITLE_RE.search(page) else url
    paras = [_clean(p) for p in _P_RE.findall(page)]
    text = "\n".join(p for p in paras if len(p.split()) >= 8)
    if len(text.split()) < 40:
        raise ValueError("Couldn't extract readable article text from that page; paste the text instead")
    return title[:300], text


def add_manual_document(title: str, text: str, url: str = "") -> str:
    """Store a manual document; enrichment + indexing happen in the ingest job."""
    db.init_db()
    url = url or f"manual://{hashlib.sha1(text.encode()).hexdigest()[:12]}"
    doc_id = hashlib.sha1(url.encode()).hexdigest()[:12]
    source = f"Manual: {urlparse(url).netloc}" if url.startswith("http") else "Manual: pasted text"
    with db.connect() as c:
        c.execute(
            "INSERT OR REPLACE INTO raw_documents(doc_id,source,doc_type,title,summary,url,published_at,ingested_at,"
            "fingerprint,enriched,enrichment) VALUES (?,?,?,?,?,?,?,?,?,0,NULL)",
            (doc_id, source, "news", title.strip()[:300] or "Untitled", text.strip()[:20000], url,
             db.now_iso(), db.now_iso(), f"manual_{doc_id}"),
        )
    return doc_id


# ------------------------------------------------------------------ content
def _plain(md_text: str) -> str:
    t = re.sub(r"^#+\s*", "", md_text, flags=re.M)
    t = re.sub(r"\*\*(.*?)\*\*", r"\1", t)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", t)
    return t


def _safe_html(md_text: str) -> str:
    # Model output is untrusted: escape raw HTML before Markdown rendering.
    return md_lib.markdown(md_text.replace("<", "&lt;"), extensions=["tables", "sane_lists"])


def asset_markdown(asset_type: str, asset) -> str:
    renderers = {"reel": render._reel_md, "carousel": render._carousel_md, "blog": render._blog_md}
    body = renderers[asset_type](asset)
    sources = "\n".join(f"- {s.title} — {s.as_of} ({s.url})" for s in asset.sources)
    return f"{body}\n\n**Sources:**\n{sources}" if sources else body


def copy_text(asset_type: str, asset) -> str:
    """What the 'Copy' button puts on the clipboard: ready-to-post text, no internal ids."""
    if asset_type == "reel":
        lines = [f"[{s.t_start}-{s.t_end}s] {s.spoken}\n   ON SCREEN: {s.on_screen}" for s in asset.scenes]
        return "\n".join(lines) + f"\n\nCAPTION:\n{asset.caption}\n\n{' '.join(asset.hashtags)}"
    if asset_type == "carousel":
        slides = "\n\n".join(f"SLIDE {s.n}: {s.headline}\n{s.body}" + (f"\n({s.source_caption})" if s.source_caption else "")
                             for s in asset.slides)
        return f"{slides}\n\n{asset.footer}\n\nINSTAGRAM CAPTION:\n{asset.instagram_caption}\n\nLINKEDIN POST:\n{asset.linkedin_post}"
    faq = "\n\n".join(f"Q: {f.q}\nA: {f.a}" for f in asset.faq)
    return f"# {asset.h1}\n\n{asset.body_markdown}\n\n{asset.lead_magnet_block}\n\nFAQs\n\n{faq}\n\n{asset.disclaimer_block}"


def _row_to_asset(r) -> dict:
    model = ASSET_MODELS[r["asset_type"]]
    asset = model.model_validate_json(r["payload"])
    rep = ComplianceReport.model_validate_json(r["compliance_report"]) if r["compliance_report"] else None
    md_text = asset_markdown(r["asset_type"], asset)
    return {
        "asset_id": r["asset_id"], "type": r["asset_type"], "run_date": r["run_date"], "topic_id": r["topic_id"],
        "topic_title": r["topic_title"], "status": r["status"], "revisions": r["revisions"],
        "approved_by": r["approved_by"], "decided_at": r["decided_at"], "created_at": r["created_at"],
        "asset": asset.model_dump(), "compliance": rep.model_dump() if rep else None,
        "markdown": md_text, "html": _safe_html(md_text), "copy_text": copy_text(r["asset_type"], asset),
    }


def latest_content() -> dict:
    with db.connect() as c:
        head = c.execute("SELECT run_date, topic_id FROM content_registry ORDER BY created_at DESC LIMIT 1").fetchone()
        if not head:
            return {"assets": [], "run_date": None}
        rows = c.execute("SELECT * FROM content_registry WHERE run_date=? AND topic_id=?",
                         (head["run_date"], head["topic_id"])).fetchall()
        recent = c.execute("SELECT run_date, topic_id, topic_title, max(created_at) at FROM content_registry "
                           "GROUP BY run_date, topic_id ORDER BY at DESC LIMIT 10").fetchall()
    order = {"reel": 0, "carousel": 1, "blog": 2}
    assets = sorted((_row_to_asset(r) for r in rows), key=lambda a: order.get(a["type"], 9))
    return {"assets": assets, "run_date": head["run_date"], "topic_id": head["topic_id"],
            "history": [dict(r) for r in recent]}


def content_by_id(asset_id: str) -> dict | None:
    with db.connect() as c:
        r = c.execute("SELECT * FROM content_registry WHERE asset_id=?", (asset_id,)).fetchone()
    return _row_to_asset(r) if r else None


def decide(asset_id: str, decision: str, by: str) -> dict:
    status = {"approve": "approved", "reject": "rejected"}[decision]
    with db.connect() as c:
        row = c.execute("SELECT status FROM content_registry WHERE asset_id=?", (asset_id,)).fetchone()
        if not row:
            raise KeyError(asset_id)
        if status == "approved" and row["status"] == "compliance_failed":
            raise ValueError("This asset failed compliance checks and can't be approved. Regenerate it.")
        c.execute("UPDATE content_registry SET status=?, approved_by=?, decided_at=? WHERE asset_id=?",
                  (status, by, db.now_iso(), asset_id))
    return content_by_id(asset_id)
