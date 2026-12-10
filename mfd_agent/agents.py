"""The three agents: Market & Competitor Scout, Content & Lead-Gen Engine, Compliance & Trust Filter."""
from __future__ import annotations

import json
import logging
import re

from pydantic import BaseModel

from . import compliance_rules, market_data, prompts, rag
from .config import settings
from .llm import LLMError, StructuredLLM
from .schemas import (
    ASSET_MODELS, ComplianceJudgement, ComplianceReport, RuleResult, ScoutReport, SelectedTopic,
)

log = logging.getLogger(__name__)
ID_RE = re.compile(r"^\[([^\]]+)\]", re.M)


def evidence_ids(evidence: str) -> set[str]:
    return set(ID_RE.findall(evidence)) | market_data.known_sql_ids()


# ---------------- Agent 1: Scout ----------------
def gather_scout_evidence(report_date: str) -> str:
    news = rag.format_hits(rag.recent_top_news(hours=36, min_relevance=0.6, k=35))
    regulatory = rag.format_hits(rag.search("SEBI mutual fund circular investor rule change", collection="regulatory",
                                            k=5, recency=False))
    hooks = rag.format_hits(rag.search("mutual fund SIP investing hook", collection="competitor_hooks", k=10,
                                       recency=False))
    return prompts.scout_user(report_date, news, market_data.nav_category_snapshot(), hooks, regulatory)


def run_scout(llm: StructuredLLM, report_date: str) -> tuple[ScoutReport, str]:
    evidence = gather_scout_evidence(report_date)
    report = llm.structured(purpose="scout", model=settings.model_scout, system=prompts.SCOUT_SYSTEM,
                            user=evidence, schema=ScoutReport, effort="medium", max_tokens=16000)
    # Drop any evidence id the model didn't actually receive.
    valid = evidence_ids(evidence)
    for t in report.selected_topics:
        t.evidence_ids = [i for i in t.evidence_ids if i in valid]
    report.market_facts = [f for f in report.market_facts if f.source_id in valid]
    report.selected_topics.sort(key=lambda t: t.priority_score, reverse=True)
    return report, evidence


# ---------------- Agent 3: Content ----------------
def gather_topic_evidence(topic: SelectedTopic, scout_evidence: str) -> str:
    """Scout's cited chunks + a fresh topic search + approved explainers + SQL facts."""
    blocks = scout_evidence.split("\n\n")
    cited = [b for b in blocks if (m := ID_RE.match(b.strip())) and m.group(1) in set(topic.evidence_ids)]
    query = f"{topic.title}. {topic.angle}. {topic.primary_keyword}"
    news = rag.search(query, collection="news_live", k=6, since_days=14)
    edu = rag.search(query, collection="evergreen_edu", k=3, recency=False)
    reg = rag.search(query, collection="regulatory", k=3, recency=False)
    seen = {ID_RE.match(b.strip()).group(1) for b in cited}
    extra = [h for h in news + edu + reg if h.chunk_id not in seen]
    return "\n\n".join(
        ["CITED BY SCOUT", "\n\n".join(cited) or "(none)",
         "ADDITIONAL RETRIEVED CONTEXT", rag.format_hits(extra) or "(none)",
         "STRUCTURED MARKET DATA", market_data.nav_category_snapshot()]
    )


def _task_prompt(asset_type: str, topic: SelectedTopic, hook_style: str) -> str:
    if asset_type == "reel":
        rule = prompts.REEL_LANGUAGE_RULES.get(settings.reel_language, prompts.REEL_LANGUAGE_RULES["hinglish"])
        return prompts.REEL_TASK.format(title=topic.title, angle=topic.angle, hook_style=hook_style,
                                        language_rule=rule)
    if asset_type == "carousel":
        return prompts.CAROUSEL_TASK.format(title=topic.title, angle=topic.angle)
    return prompts.BLOG_TASK.format(title=topic.title, angle=topic.angle, primary_keyword=topic.primary_keyword,
                                    secondary_keywords=", ".join(topic.secondary_keywords), website=settings.website)


def generate_asset(llm: StructuredLLM, asset_type: str, topic: SelectedTopic, evidence: str, hook_style: str,
                   previous: BaseModel | None = None, issues: list[str] | None = None) -> BaseModel:
    task = _task_prompt(asset_type, topic, hook_style)
    if previous is not None:
        task += "\n\n" + prompts.REVISION_TASK.format(
            issues="\n".join(f"- {i}" for i in issues or []),
            draft=previous.model_dump_json(indent=1),
        )
    user = f"EVIDENCE\n{evidence}\n\nRISK FLAGS FROM SCOUT: {topic.risk_flags}\n\nTASK\n{task}"
    return llm.structured(purpose=f"write_{asset_type}" + ("_rev" if previous else ""), model=settings.model_writer,
                          system=prompts.writer_system(), user=user, schema=ASSET_MODELS[asset_type],
                          effort="medium", max_tokens=16000)


# ---------------- Agent 2: Compliance ----------------
def check_asset(llm: StructuredLLM, asset_id: str, asset_type: str, asset: BaseModel, evidence: str) -> ComplianceReport:
    rules = compliance_rules.run_rules(asset)

    # Every cited source must be something the writer was actually given.
    valid = evidence_ids(evidence)
    bad = [s.source_id for s in getattr(asset, "sources", []) if s.source_id not in valid]
    rules.append(RuleResult(rule_id="S02", status="FAIL" if bad else "PASS",
                            detail=f"Sources not in evidence: {bad}" if bad else ""))

    try:
        judgement: ComplianceJudgement = llm.structured(
            purpose=f"compliance_{asset_type}", model=settings.model_compliance, system=prompts.COMPLIANCE_SYSTEM,
            user=prompts.compliance_user(asset_type, asset.model_dump_json(indent=1), evidence),
            schema=ComplianceJudgement, effort="medium", max_tokens=12000,
        )
    except LLMError as e:
        # Without the claim check, a human has to verify the facts: never auto-PASS.
        log.warning("compliance check for %s unavailable: %s", asset_id, e)
        rules.append(RuleResult(rule_id="C00", status="NEEDS_HUMAN",
                                detail=f"Automated claim/tone check did not run ({e}). Verify every fact by hand."))
        instructions = [f"[{r.rule_id}] {r.detail}" for r in rules if r.status == "FAIL"]
        verdict = "FAIL" if compliance_rules.summarize(rules) == "FAIL" else "NEEDS_HUMAN"
        return ComplianceReport(asset_id=asset_id, verdict=verdict, rule_results=rules, judgement=None,
                                revision_instructions=instructions)

    instructions = [f"[{r.rule_id}] {r.detail}" for r in rules if r.status == "FAIL"]
    bad_claims = [c for c in judgement.claims if c.status in ("UNSUPPORTED", "CONTRADICTED")]
    instructions += [f"Claim '{c.claim}' is {c.status}: {c.fix}" for c in bad_claims]
    tone = judgement.tone.model_dump()
    low_tone = {k: v for k, v in tone.items() if v < 4}
    if low_tone:
        instructions.append(f"Tone scores below 4: {low_tone}")
    if judgement.advice_risk:
        instructions.append("Reads as personalised advice or a scheme pitch: reframe as general education.")
    instructions += judgement.revision_instructions if (bad_claims or low_tone or judgement.advice_risk) else []

    rule_verdict = compliance_rules.summarize(rules)
    if rule_verdict == "FAIL" or bad_claims or low_tone or judgement.advice_risk:
        verdict = "FAIL"
    elif rule_verdict == "NEEDS_HUMAN" or any(c.status == "PARTIAL" for c in judgement.claims):
        verdict = "NEEDS_HUMAN"
    else:
        verdict = "PASS"
    return ComplianceReport(asset_id=asset_id, verdict=verdict, rule_results=rules, judgement=judgement,
                            revision_instructions=instructions)


def hook_style_from(report: ScoutReport) -> str:
    if report.competitor_patterns:
        p = report.competitor_patterns[0]
        return f"{p.hook_archetype} ({p.format})"
    return "question hook that names the investor's worry"


def dump(obj: BaseModel) -> str:
    return json.dumps(obj.model_dump(), ensure_ascii=False, indent=1)
