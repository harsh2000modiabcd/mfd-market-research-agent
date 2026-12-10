"""CLI: python -m mfd_agent <command>"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parent.parent

PRICES = {  # USD per 1M tokens (input, output). Claude: list prices Dec 2026. Gemini: approximate paid-tier
    # rates — check ai.google.dev/pricing; the free tier costs nothing but has strict rate limits.
    "claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
    # Gemini 3.5 rates not verified here — free-tier keys are not billed.
}


def today_ist() -> str:
    return datetime.now(IST).date().isoformat()


def cmd_ingest(_):
    from . import ingest
    for k, v in ingest.run_ingestion().items():
        print(f"{k:32} {v}")


def cmd_index_knowledge(_):
    from . import rag
    print(rag.index_knowledge_files())


def cmd_run(args):
    from . import pipeline, rag
    from .config import settings
    from .llm import FakeLLM, make_llm
    if args.dry_run:
        rag.index_knowledge_files()
        llm = FakeLLM(ROOT / "tests" / "fixtures")
    else:
        llm = make_llm()
        print(f"Provider: {settings.llm_provider} | scout/writer: {settings.model_writer} | "
              f"compliance: {settings.model_compliance} | enrich: {settings.model_enrich}")
    state = pipeline.run_daily(llm, args.date or today_ist(), skip_ingest=args.skip_ingest)
    print(f"\nTopic: {state['topic'].title}")
    for t, r in state["reports"].items():
        print(f"  {t:9} {r.verdict:12} revisions={state['revisions'][t]}")
    print(f"\nReview sheet: {state['output_dir']}\\REVIEW.md")


def cmd_models(_):
    """List models the configured key can use (Gemini), to pick MODEL_* values."""
    from .config import settings
    if settings.llm_provider != "gemini":
        sys.exit("`models` lists Gemini models; set LLM_PROVIDER=gemini")
    from google import genai
    client = genai.Client()  # keep a reference: the pager needs the client open while it iterates
    for m in client.models.list():
        if "generateContent" in (m.supported_actions or []):
            print(f"{m.name.removeprefix('models/'):40} {m.display_name}")


def cmd_review(_):
    from . import db
    with db.connect() as c:
        rows = c.execute("SELECT asset_id, status, topic_title FROM content_registry "
                         "WHERE status IN ('pending_approval','compliance_failed') ORDER BY created_at DESC").fetchall()
    for r in rows:
        print(f"{r['asset_id']:40} {r['status']:18} {r['topic_title']}")
    if not rows:
        print("Nothing waiting for review.")


def _decide(asset_id: str, status: str, by: str):
    from . import db
    with db.connect() as c:
        row = c.execute("SELECT status FROM content_registry WHERE asset_id=?", (asset_id,)).fetchone()
        if not row:
            sys.exit(f"Unknown asset {asset_id}")
        if status == "approved" and row["status"] == "compliance_failed":
            sys.exit("This asset failed compliance. Fix it and re-run before approving.")
        c.execute("UPDATE content_registry SET status=?, approved_by=?, decided_at=? WHERE asset_id=?",
                  (status, by, db.now_iso(), asset_id))
    print(f"{asset_id} -> {status} by {by}")


def cmd_costs(_):
    from . import db
    with db.connect() as c:
        rows = c.execute("SELECT substr(ts,1,10) d, model, sum(input_tokens) i, sum(output_tokens) o, "
                         "sum(cache_read_tokens) cr, sum(cache_write_tokens) cw, count(*) n "
                         "FROM llm_calls GROUP BY d, model ORDER BY d DESC LIMIT 30").fetchall()
    for r in rows:
        pin, pout = PRICES.get(r["model"], (0, 0))
        usd = (r["i"] * pin + r["cw"] * pin * 1.25 + r["cr"] * pin * 0.1 + r["o"] * pout) / 1e6
        print(f"{r['d']} {r['model']:20} calls={r['n']:4} in={r['i']:>8} out={r['o']:>7} cache_read={r['cr']:>8} ≈ ${usd:.3f}")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpx2", "anthropic", "google_genai.models"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    p = argparse.ArgumentParser(prog="mfd_agent", description="MFD market research & content agent")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ingest", help="Fetch news, SEBI updates, AMFI NAVs, YouTube competitors").set_defaults(fn=cmd_ingest)
    sub.add_parser("index-knowledge", help="Load ./knowledge explainers + compliance playbook").set_defaults(fn=cmd_index_knowledge)
    r = sub.add_parser("run", help="Full daily pipeline: ingest -> scout -> write -> compliance -> review sheet")
    r.add_argument("--date", help="Run date YYYY-MM-DD (default: today IST)")
    r.add_argument("--skip-ingest", action="store_true", help="Use already-ingested data")
    r.add_argument("--dry-run", action="store_true", help="Use fixture outputs instead of calling Claude")
    r.set_defaults(fn=cmd_run)
    sub.add_parser("models", help="List Gemini models your API key can use").set_defaults(fn=cmd_models)
    sub.add_parser("review", help="List assets waiting for a decision").set_defaults(fn=cmd_review)
    a = sub.add_parser("approve"); a.add_argument("asset_id"); a.add_argument("--by", required=True)
    a.set_defaults(fn=lambda x: _decide(x.asset_id, "approved", x.by))
    j = sub.add_parser("reject"); j.add_argument("asset_id"); j.add_argument("--by", required=True)
    j.set_defaults(fn=lambda x: _decide(x.asset_id, "rejected", x.by))
    sub.add_parser("costs", help="Claude token usage and estimated cost per day").set_defaults(fn=cmd_costs)
    args = p.parse_args()
    if getattr(args, "dry_run", False):
        # Sandbox: real feeds, fixture LLM outputs, separate store and output folder.
        base = Path(os.environ["LOCALAPPDATA"]) / "mfd_agent" if os.getenv("LOCALAPPDATA") else ROOT / "data"
        os.environ["MFD_DATA_DIR"] = str(base / "dryrun")
        os.environ["MFD_OUTPUT_DIR"] = str(ROOT / "outputs" / "dryrun")
    from . import db
    db.init_db()
    args.fn(args)


if __name__ == "__main__":
    main()
