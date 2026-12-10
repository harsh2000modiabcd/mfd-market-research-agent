"""LangGraph orchestration.

research stage: ingest -> scout                 (persists the ScoutReport + its evidence)
content stage:  prepare -> generate -> compliance -> (revise loop) -> finalize (human-approval queue)
"all" runs both back to back (the CLI's daily run). The web app runs them separately.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from . import agents, db, enrich, ingest, rag, render
from .config import settings
from .llm import LLMError, StructuredLLM
from .schemas import ASSET_MODELS, ComplianceReport, ScoutReport, SelectedTopic

log = logging.getLogger(__name__)
ASSET_TYPES = ("reel", "carousel", "blog")


class RunState(TypedDict, total=False):
    run_date: str
    skip_ingest: bool
    topic_id: str                    # optional: which scout topic to write about (default: best)
    ingest_stats: dict[str, Any]
    scout: ScoutReport
    scout_evidence: str
    topic: SelectedTopic
    topic_evidence: str
    assets: dict[str, Any]           # asset_type -> pydantic asset
    reports: dict[str, ComplianceReport]
    revisions: dict[str, int]
    checked_rev: dict[str, int]      # revision number each asset was last checked at
    output_dir: str


def build_graph(llm: StructuredLLM, stage: str = "all"):
    if stage not in ("all", "research", "content"):
        raise ValueError(f"unknown stage {stage!r}")

    def ingest_node(state: RunState) -> RunState:
        stats: dict[str, Any] = {}
        if not state.get("skip_ingest"):
            stats["ingested"] = ingest.run_ingestion()
        stats["enriched"] = enrich.enrich_pending(llm)
        stats["indexed"] = rag.index_documents()
        stats["archived"] = rag.archive_old_news()
        log.info("ingestion: %s", stats)
        return {"ingest_stats": stats}

    def scout_node(state: RunState) -> RunState:
        report, evidence = agents.run_scout(llm, state["run_date"])
        with db.connect() as c:
            c.execute("INSERT OR REPLACE INTO scout_reports VALUES (?,?,?)",
                      (state["run_date"], db.to_json(report), db.now_iso()))
            c.execute("INSERT OR REPLACE INTO scout_evidence VALUES (?,?)", (state["run_date"], evidence))
        log.info("scout picked: %s", " | ".join(t.title for t in report.selected_topics))
        return {"scout": report, "scout_evidence": evidence}

    def prepare_node(state: RunState) -> RunState:
        topics = state["scout"].selected_topics
        topic = next((t for t in topics if t.topic_id == state.get("topic_id")), topics[0])
        log.info("writing about: %s", topic.title)
        return {"topic": topic, "topic_evidence": agents.gather_topic_evidence(topic, state["scout_evidence"])}

    def generate_node(state: RunState) -> RunState:
        style = agents.hook_style_from(state["scout"])

        def gen(t: str):
            try:
                return t, agents.generate_asset(llm, t, state["topic"], state["topic_evidence"], style)
            except LLMError as e:  # one failed asset shouldn't sink the other two
                log.error("writing %s failed: %s", t, e)
                return t, None

        with ThreadPoolExecutor(max_workers=settings.max_parallel_calls) as pool:
            assets = {t: a for t, a in pool.map(gen, ASSET_TYPES) if a is not None}
        if not assets:
            raise LLMError("No asset could be written today; see the errors above.")
        return {"assets": assets, "revisions": {t: 0 for t in assets}}

    def compliance_node(state: RunState) -> RunState:
        reports = dict(state.get("reports", {}))
        checked = dict(state.get("checked_rev", {}))
        todo = [t for t in state["assets"] if checked.get(t) != state["revisions"][t]]

        def check(t: str):
            return t, agents.check_asset(llm, _asset_id(state, t), t, state["assets"][t], state["topic_evidence"])

        with ThreadPoolExecutor(max_workers=settings.max_parallel_calls) as pool:
            reports.update(dict(pool.map(check, todo)))
        checked.update({t: state["revisions"][t] for t in todo})
        log.info("compliance: %s", {t: r.verdict for t, r in reports.items()})
        return {"reports": reports, "checked_rev": checked}

    def revise_node(state: RunState) -> RunState:
        style = agents.hook_style_from(state["scout"])
        failed = [t for t, r in state["reports"].items() if r.verdict == "FAIL" and state["revisions"][t] < settings.max_revisions]

        def rev(t: str):
            try:
                return t, agents.generate_asset(llm, t, state["topic"], state["topic_evidence"], style,
                                                previous=state["assets"][t],
                                                issues=state["reports"][t].revision_instructions)
            except LLMError as e:
                log.error("revising %s failed: %s", t, e)
                return t, None

        with ThreadPoolExecutor(max_workers=settings.max_parallel_calls) as pool:
            results = dict(pool.map(rev, failed))
        fixed = {t: a for t, a in results.items() if a is not None}
        revisions = {t: n + (t in fixed) for t, n in state["revisions"].items()}
        checked = dict(state.get("checked_rev", {}))
        for t in results.keys() - fixed.keys():  # revision call failed: stop retrying, keep the last report
            revisions[t] = settings.max_revisions
            checked[t] = revisions[t]
        return {"assets": {**state["assets"], **fixed}, "revisions": revisions, "checked_rev": checked}

    def route_after_compliance(state: RunState) -> str:
        retry = any(r.verdict == "FAIL" and state["revisions"][t] < settings.max_revisions
                    for t, r in state["reports"].items())
        return "revise" if retry else "finalize"

    def finalize_node(state: RunState) -> RunState:
        out_dir = render.write_outputs(state)
        with db.connect() as c:
            for t in state["assets"]:
                rep = state["reports"][t]
                status = "compliance_failed" if rep.verdict == "FAIL" else "pending_approval"
                c.execute(
                    "INSERT OR REPLACE INTO content_registry(asset_id,run_date,asset_type,topic_id,topic_title,status,"
                    "payload,compliance_report,revisions,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (_asset_id(state, t), state["run_date"], t, state["topic"].topic_id, state["topic"].title, status,
                     db.to_json(state["assets"][t]), db.to_json(rep), state["revisions"][t], db.now_iso()),
                )
        return {"output_dir": str(out_dir)}

    g = StateGraph(RunState)
    nodes = {"ingest": ingest_node, "scout": scout_node, "prepare": prepare_node, "generate": generate_node,
             "compliance": compliance_node, "revise": revise_node, "finalize": finalize_node}
    research, content = stage in ("research", "all"), stage in ("content", "all")
    for name, fn in nodes.items():
        if (name in ("ingest", "scout") and research) or (name not in ("ingest", "scout") and content):
            g.add_node(name, fn)
    if research:
        g.add_edge(START, "ingest")
        g.add_edge("ingest", "scout")
        g.add_edge("scout", "prepare" if content else END)
    else:
        g.add_edge(START, "prepare")
    if content:
        g.add_edge("prepare", "generate")
        g.add_edge("generate", "compliance")
        g.add_conditional_edges("compliance", route_after_compliance, {"revise": "revise", "finalize": "finalize"})
        g.add_edge("revise", "compliance")
        g.add_edge("finalize", END)
    return g.compile()


def _asset_id(state: RunState, asset_type: str) -> str:
    return f"{state['run_date']}_{state['topic'].topic_id}_{asset_type}"


def run_daily(llm: StructuredLLM, run_date: str, skip_ingest: bool = False) -> RunState:
    db.init_db()
    return build_graph(llm, "all").invoke({"run_date": run_date, "skip_ingest": skip_ingest})


def run_research(llm: StructuredLLM, run_date: str, skip_ingest: bool = False) -> RunState:
    db.init_db()
    return build_graph(llm, "research").invoke({"run_date": run_date, "skip_ingest": skip_ingest})


def load_research(run_date: str | None = None) -> tuple[str, ScoutReport, str] | None:
    """Latest (or given date's) scout report and its evidence, as saved by the research stage."""
    with db.connect() as c:
        q = ("SELECT r.report_date, r.payload, e.evidence FROM scout_reports r JOIN scout_evidence e "
             "ON e.report_date = r.report_date ")
        row = (c.execute(q + "WHERE r.report_date=?", (run_date,)) if run_date
               else c.execute(q + "ORDER BY r.created_at DESC LIMIT 1")).fetchone()
    if not row:
        return None
    return row["report_date"], ScoutReport.model_validate_json(row["payload"]), row["evidence"]


def run_content(llm: StructuredLLM, topic_id: str | None = None, run_date: str | None = None) -> RunState:
    db.init_db()
    research = load_research(run_date)
    if research is None:
        raise LLMError("No market scan found yet. Run the research stage first.")
    date, scout, evidence = research
    state: RunState = {"run_date": date, "scout": scout, "scout_evidence": evidence}
    if topic_id:
        state["topic_id"] = topic_id
    return build_graph(llm, "content").invoke(state)


__all__ = ["run_daily", "run_research", "run_content", "load_research", "build_graph", "ASSET_MODELS"]
