"""Pydantic models used as Claude structured-output formats and pipeline state."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

FundCategory = Literal[
    "large_cap", "mid_cap", "small_cap", "flexi_cap", "multi_cap", "elss", "index_etf",
    "sectoral_thematic", "hybrid", "debt", "liquid", "gilt", "gold_silver", "international", "none",
]
EventType = Literal[
    "market_move", "fund_flow", "regulatory", "rate_decision", "nfo", "tax", "macro",
    "earnings", "investor_behaviour", "other",
]


# ---------- Enrichment (Haiku) ----------
class ArticleEnrichment(BaseModel):
    summary: str = Field(description="2-3 sentence neutral summary for an Indian MF investor")
    event_type: EventType
    fund_categories: list[FundCategory]
    sentiment: Literal["positive", "neutral", "negative"]
    investor_relevance: float = Field(description="0.0-1.0: how relevant to retail/HNI MF investors")
    keywords: list[str] = Field(description="3-6 search-style keywords an investor might type")


class TaggedArticle(ArticleEnrichment):
    doc_id: str = Field(description="The doc_id given for the article, copied exactly")


class EnrichmentBatch(BaseModel):
    items: list[TaggedArticle] = Field(description="One entry per input article, same doc_ids")


# ---------- Scout (Agent 1) ----------
class SourcedFact(BaseModel):
    fact: str
    source_id: str = Field(description="chunk_id or sql:<table> it came from")


class TrendingKeyword(BaseModel):
    keyword: str
    language: Literal["en", "hi", "hinglish"]
    why: str


class CompetitorPattern(BaseModel):
    format: str
    hook_archetype: str
    evidence_ids: list[str]


class GrowthTrigger(BaseModel):
    trigger: str
    investor_action: Literal[
        "start_sip", "continue_sip", "step_up_sip", "rebalance", "goal_plan", "tax_saving",
        "emergency_fund", "review_portfolio",
    ]
    lead_magnet: str


class SelectedTopic(BaseModel):
    topic_id: str
    title: str
    angle: str
    audience: list[Literal["retail", "hni", "nri"]]
    primary_keyword: str
    secondary_keywords: list[str]
    evidence_ids: list[str]
    risk_flags: list[str]
    priority_score: float


class ScoutReport(BaseModel):
    report_date: str
    market_mood: Literal["risk_off", "neutral", "risk_on"]
    market_facts: list[SourcedFact]
    trending_keywords: list[TrendingKeyword]
    competitor_patterns: list[CompetitorPattern]
    aum_growth_triggers: list[GrowthTrigger]
    selected_topics: list[SelectedTopic] = Field(description="Exactly 3 topics, best first")


# ---------- Content (Agent 3) ----------
class Source(BaseModel):
    source_id: str
    title: str
    url: str
    as_of: str


class ReelScene(BaseModel):
    t_start: int
    t_end: int
    section: Literal["hook", "context", "insight", "takeaway", "cta"]
    spoken: str
    on_screen: str
    visual: str
    evidence_ids: list[str]


class ReelScript(BaseModel):
    language: Literal["en", "hi", "hinglish"]
    duration_sec: int
    hook_spoken: str
    hook_on_screen: str
    hook_archetype: str
    scenes: list[ReelScene]
    cta_text: str
    disclaimer_on_screen: bool
    disclaimer_voiced: bool
    disclaimer_text: str
    distributor_tag: str
    caption: str
    hashtags: list[str]
    sources: list[Source]


class Slide(BaseModel):
    n: int
    role: Literal["hook", "context", "relevance", "principle", "checklist", "cta"]
    headline: str
    body: str
    visual: str
    evidence_ids: list[str]
    source_caption: str


class Carousel(BaseModel):
    slides: list[Slide]
    footer: str = Field(description="Distributor tag + standard warning, shown on the last slide")
    instagram_caption: str
    linkedin_post: str
    alt_text: list[str]
    cta_text: str
    sources: list[Source]


class FAQ(BaseModel):
    q: str
    a: str


class BlogPost(BaseModel):
    slug: str
    title_tag: str
    meta_description: str
    primary_keyword: str
    secondary_keywords: list[str]
    h1: str
    body_markdown: str = Field(description="Full article body in Markdown, 600-800 words, H2 sections")
    lead_magnet_block: str
    faq: list[FAQ]
    disclaimer_block: str
    sources: list[Source]


AssetType = Literal["reel", "carousel", "blog"]
ASSET_MODELS: dict[str, type[BaseModel]] = {"reel": ReelScript, "carousel": Carousel, "blog": BlogPost}


# ---------- Compliance (Agent 2) ----------
class ClaimCheck(BaseModel):
    claim: str
    cited_id: str
    status: Literal["SUPPORTED", "PARTIAL", "UNSUPPORTED", "CONTRADICTED"]
    fix: str


class ToneScores(BaseModel):
    no_fear_mongering: int = Field(description="1-5, 5 = calm, no fear-bait")
    no_fomo: int = Field(description="1-5, 5 = no return-chasing/urgency")
    acknowledges_uncertainty: int = Field(description="1-5, 5 = clearly avoids certainty about markets")
    balanced_risk_framing: int
    educational_value: int


class ComplianceJudgement(BaseModel):
    claims: list[ClaimCheck]
    tone: ToneScores
    advice_risk: bool = Field(description="True if it reads as a personalised recommendation or scheme pitch")
    revision_instructions: list[str]


class RuleResult(BaseModel):
    rule_id: str
    status: Literal["PASS", "FAIL", "NEEDS_HUMAN"]
    detail: str = ""


class ComplianceReport(BaseModel):
    asset_id: str
    verdict: Literal["PASS", "FAIL", "NEEDS_HUMAN"]
    rule_results: list[RuleResult]
    judgement: ComplianceJudgement | None = None
    revision_instructions: list[str]
