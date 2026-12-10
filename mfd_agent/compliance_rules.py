"""Deterministic compliance rules engine (layer 2a). No LLM, fully unit-testable.

These rules encode the blueprint's R01-R10. They are a first filter, not legal sign-off:
verify the lists against current SEBI/AMFI guidance and your AMCs' requirements.
"""
from __future__ import annotations

import re

from pydantic import BaseModel

from .config import PAST_PERFORMANCE_LINE, STANDARD_WARNING, settings
from .schemas import BlogPost, Carousel, ReelScript, RuleResult

BANNED_PHRASES = [
    r"guarantee(?:d|s)?", r"assured\s+returns?", r"risk[\s-]?free", r"safe\s+returns?",
    r"sure[\s-]?shot", r"double\s+your\s+money", r"best\s+(?:mutual\s+)?funds?", r"no\s+loss",
    r"fixed\s+returns?", r"zero\s+risk", r"can'?t\s+lose", r"100\s*%\s+safe", r"multibagger",
    r"pakka\s+return", r"guaranteed\s+munafa", r"paisa\s+double",
]
ADVISOR_TERMS = [
    r"\badvis[oe]r\b", r"\badvis[oe]rs\b", r"wealth\s+manager", r"financial\s+planner", r"\bIFA\b",
    r"investment\s+advice\s+from\s+us",
]
# Terms that commonly signal a negated, compliant use ("no fund is guaranteed") — reviewed by humans.
NEGATION_WINDOW = re.compile(r"\b(no|not|never|nothing|isn'?t|aren'?t|cannot|can'?t|doesn'?t|don'?t|without)\b[^.]{0,40}$", re.I)
HINGLISH_NEGATION_AFTER = re.compile(r"^[^.!?\n]{0,20}?\b(nahi|nahin|nahi\s+hai|nahi\s+hoti|mat)\b|^\s*नहीं", re.I)
PERFORMANCE_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?\s*%\s*(?:returns?|cagr|xirr|gain|growth)|returns?\s+of\s+\d+(?:\.\d+)?\s*%|cagr)", re.I
)
TAX_PATTERN = re.compile(r"\b(ltcg|stcg|tax[- ]free|section\s+80c|capital\s+gains?\s+tax|tax\s+saving)\b", re.I)
SCHEME_PATTERN = re.compile(
    r"\b[A-Z][A-Za-z&]+(?:\s+[A-Z][A-Za-z&]+){0,3}\s+(?:Bluechip|Flexi\s?Cap|Mid\s?Cap|Small\s?Cap|"
    r"Large\s?Cap|ELSS|Tax\s?Saver|Liquid|Gilt|Balanced\s+Advantage)\s+Fund\b"
)
THIRD_PARTY_BRANDS = re.compile(r"mutual\s+fund\s+sahi\s+hai", re.I)


def asset_text(asset: BaseModel) -> str:
    """Flatten every human-visible string in an asset into one text blob."""
    parts: list[str] = []

    def walk(v):
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, BaseModel):
            for name, val in v:
                if name in {"evidence_ids", "source_id", "url", "cited_id"}:
                    continue
                walk(val)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)

    walk(asset)
    return "\n".join(parts)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _find_unnegated(patterns: list[str], text: str) -> list[str]:
    hits = []
    for p in patterns:
        for m in re.finditer(p, text, re.I):
            prefix = text[max(0, m.start() - 60): m.start()]
            if NEGATION_WINDOW.search(prefix):
                continue
            # Hindi/Hinglish negates after the word: "guarantee nahi hoti", "koi guarantee nahin".
            suffix = text[m.end(): m.end() + 30]
            if HINGLISH_NEGATION_AFTER.search(suffix) or re.search(r"\bkoi\s+$", prefix, re.I):
                continue
            # A question ("Does a SIP guarantee returns?") is not a claim; the answer gets checked separately.
            end = re.search(r"[.!?\n]", text[m.end():])
            if end and end.group(0) == "?":
                continue
            hits.append(m.group(0))
    return hits


def run_rules(asset: BaseModel) -> list[RuleResult]:
    text = asset_text(asset)
    norm = _norm(text)
    results: list[RuleResult] = []

    banned = _find_unnegated(BANNED_PHRASES, text)
    results.append(RuleResult(rule_id="R01", status="FAIL" if banned else "PASS",
                              detail=f"Banned phrases: {sorted(set(banned))}" if banned else ""))

    has_warning = _norm(STANDARD_WARNING).rstrip(".") in norm
    results.append(RuleResult(rule_id="R02", status="PASS" if has_warning else "FAIL",
                              detail="" if has_warning else "Standard market-risk warning missing or altered"))

    has_identity = settings.arn.lower() in norm and "mutual fund distributor" in norm
    results.append(RuleResult(rule_id="R03", status="PASS" if has_identity else "FAIL",
                              detail="" if has_identity else f"Must show '{settings.distributor_tag}'"))

    # Referring readers to "your" / "a SEBI-registered" adviser is fine; describing ourselves as one is not.
    advisor = []
    for p in ADVISOR_TERMS:
        for m in re.finditer(p, text, re.I):
            prefix = text[max(0, m.start() - 30): m.start()].lower()
            if re.search(r"(your|registered|independent investment)\s*(financial\s+|investment\s+|tax\s+)?$", prefix):
                continue
            advisor.append(m.group(0))
    results.append(RuleResult(rule_id="R04", status="FAIL" if advisor else "PASS",
                              detail=f"Prohibited self-description: {sorted(set(advisor))}" if advisor else ""))

    perf = PERFORMANCE_PATTERN.findall(text)
    if perf and _norm(PAST_PERFORMANCE_LINE).rstrip(".") not in norm:
        results.append(RuleResult(rule_id="R05", status="FAIL",
                                  detail=f"Performance figures {perf[:3]} without past-performance line"))
    else:
        results.append(RuleResult(rule_id="R05", status="PASS"))

    schemes = SCHEME_PATTERN.findall(text)
    results.append(RuleResult(rule_id="R06", status="NEEDS_HUMAN" if schemes else "PASS",
                              detail=f"Specific scheme names: {schemes[:3]}" if schemes else ""))

    brands = THIRD_PARTY_BRANDS.findall(text)
    results.append(RuleResult(rule_id="R07", status="NEEDS_HUMAN" if brands else "PASS",
                              detail="Third-party campaign branding used" if brands else ""))

    if isinstance(asset, ReelScript):
        ok = asset.disclaimer_on_screen and asset.disclaimer_voiced
        cta_scene = [s for s in asset.scenes if s.section == "cta"]
        voiced = any(_norm(STANDARD_WARNING).rstrip(".") in _norm(s.spoken) for s in cta_scene)
        results.append(RuleResult(rule_id="R08", status="PASS" if ok and voiced else "FAIL",
                                  detail="" if ok and voiced else "Warning must be on screen AND spoken in the CTA scene"))
        if not 45 <= asset.duration_sec <= 60:
            results.append(RuleResult(rule_id="F01", status="FAIL", detail=f"Duration {asset.duration_sec}s not in 45-60s"))

    tax = TAX_PATTERN.findall(text)
    sources = getattr(asset, "sources", [])
    # The internal playbook doesn't count: tax claims need an official (SEBI/CBDT/AMFI) source.
    has_reg_source = any(s.source_id.startswith("reg_") and not s.source_id.startswith("reg_playbook_") for s in sources)
    results.append(RuleResult(rule_id="R09", status="NEEDS_HUMAN" if tax and not has_reg_source else "PASS",
                              detail="Tax statements without a regulatory source — verify current-FY rules" if tax and not has_reg_source else ""))

    if isinstance(asset, BlogPost):
        words = len(asset.body_markdown.split())
        if not 550 <= words <= 900:
            results.append(RuleResult(rule_id="F02", status="FAIL", detail=f"Blog body is {words} words (target 600-800)"))
        consent = "consent" in _norm(asset.lead_magnet_block) or "privacy" in _norm(asset.lead_magnet_block)
        results.append(RuleResult(rule_id="R10", status="PASS" if consent else "FAIL",
                                  detail="" if consent else "Lead form block needs consent/privacy-policy wording"))

    if isinstance(asset, Carousel) and not 6 <= len(asset.slides) <= 10:
        results.append(RuleResult(rule_id="F03", status="FAIL", detail=f"{len(asset.slides)} slides (target 8)"))

    if not sources:
        results.append(RuleResult(rule_id="S01", status="FAIL", detail="No sources listed"))

    return results


def summarize(results: list[RuleResult]) -> str:
    if any(r.status == "FAIL" for r in results):
        return "FAIL"
    if any(r.status == "NEEDS_HUMAN" for r in results):
        return "NEEDS_HUMAN"
    return "PASS"
