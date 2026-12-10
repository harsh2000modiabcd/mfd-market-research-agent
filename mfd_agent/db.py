"""SQLite store for structured facts, content registry, audit log and LLM call log.

SQLite keeps the MVP zero-ops; the schema maps 1:1 to the Postgres tables in the blueprint.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_documents (
    doc_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT,
    url TEXT NOT NULL,
    published_at TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    enriched INTEGER NOT NULL DEFAULT 0,
    enrichment TEXT
);
CREATE INDEX IF NOT EXISTS idx_raw_fp ON raw_documents(fingerprint);

CREATE TABLE IF NOT EXISTS nav_daily (
    scheme_code TEXT NOT NULL,
    scheme_name TEXT NOT NULL,
    amc TEXT,
    category TEXT,
    nav REAL,
    nav_date TEXT NOT NULL,
    PRIMARY KEY (scheme_code, nav_date)
);

CREATE TABLE IF NOT EXISTS competitor_posts (
    post_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    handle TEXT NOT NULL,
    title TEXT NOT NULL,
    published_at TEXT,
    views INTEGER, likes INTEGER, comments INTEGER,
    engagement_rate REAL,
    url TEXT,
    ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS content_registry (
    asset_id TEXT PRIMARY KEY,
    run_date TEXT NOT NULL,
    asset_type TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    topic_title TEXT NOT NULL,
    status TEXT NOT NULL,            -- draft | compliance_failed | pending_approval | approved | rejected
    payload TEXT NOT NULL,
    compliance_report TEXT,
    revisions INTEGER NOT NULL DEFAULT 0,
    approved_by TEXT,
    decided_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scout_reports (
    report_date TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scout_evidence (
    report_date TEXT PRIMARY KEY,
    evidence TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    purpose TEXT NOT NULL,
    model TEXT NOT NULL,
    request_id TEXT,
    stop_reason TEXT,
    input_tokens INTEGER, output_tokens INTEGER,
    cache_read_tokens INTEGER, cache_write_tokens INTEGER
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with connect() as c:
        c.executescript(SCHEMA)


def to_json(obj: Any) -> str:
    if hasattr(obj, "model_dump"):
        obj = obj.model_dump()
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)
