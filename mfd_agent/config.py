"""Central configuration: environment, models, sources, paths."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# MFD_DATA_DIR / MFD_OUTPUT_DIR let dry runs and tests use a sandbox instead of the real store.
# The store lives outside OneDrive by default: OneDrive sync locks files mid-write and breaks Qdrant.
DEFAULT_DATA_DIR = Path(os.environ["LOCALAPPDATA"]) / "mfd_agent" if os.getenv("LOCALAPPDATA") else ROOT / "data"
DATA_DIR = Path(os.getenv("MFD_DATA_DIR") or DEFAULT_DATA_DIR)
OUTPUT_DIR = Path(os.getenv("MFD_OUTPUT_DIR") or ROOT / "outputs")
DB_PATH = DATA_DIR / "mfd_agent.sqlite3"
QDRANT_PATH = DATA_DIR / "qdrant"

STANDARD_WARNING = (
    "Mutual Fund investments are subject to market risks, "
    "read all scheme related documents carefully."
)
PAST_PERFORMANCE_LINE = "Past performance may or may not be sustained in future."


@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    doc_type: str = "news"  # news | regulatory


# Publisher RSS feeds. We store headline + RSS summary + link only (no full-text republishing).
FEEDS: list[Feed] = [
    Feed("Economic Times Markets", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    Feed("Economic Times Mutual Funds", "https://economictimes.indiatimes.com/mf/rssfeeds/359241701.cms"),
    Feed("Mint Markets", "https://www.livemint.com/rss/markets"),
    Feed("Mint Money", "https://www.livemint.com/rss/money"),
    Feed("Moneycontrol Market Reports", "https://www.moneycontrol.com/rss/marketreports.xml"),
    Feed("Business Standard Markets", "https://www.business-standard.com/rss/markets-106.rss"),
    Feed("SEBI", "https://www.sebi.gov.in/sebirss.xml", doc_type="regulatory"),
]

AMFI_NAV_URL = "https://portal.amfiindia.com/spages/NAVAll.txt"


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip() or default


# Default model per role and provider. Override any of them with MODEL_* in .env
# (run `python -m mfd_agent models` to see which models your key can use).
DEFAULT_MODELS = {
    # Gemini 2.5 is closed to new API keys; Pro models have no free-tier quota. These work on a free key (Dec 2026).
    "gemini": {"scout": "gemini-3.5-flash", "writer": "gemini-3.5-flash",
               # Compliance on flash-lite: free-tier gemini-3.5-flash allows only ~20 requests/day.
               "compliance": "gemini-3.5-flash-lite", "enrich": "gemini-3.5-flash-lite"},
    "anthropic": {"scout": "claude-opus-5-5", "writer": "claude-opus-5-5",
                  "compliance": "claude-sonnet-5-5", "enrich": "claude-haiku-5-5"},
}


def _default_model(role: str) -> str:
    provider = _env("LLM_PROVIDER", "gemini").lower()
    return DEFAULT_MODELS.get(provider, DEFAULT_MODELS["gemini"])[role]


@dataclass(frozen=True)
class Settings:
    distributor_name: str = field(default_factory=lambda: _env("DISTRIBUTOR_NAME", "Your Firm Name"))
    arn: str = field(default_factory=lambda: _env("ARN", "ARN-000000"))
    website: str = field(default_factory=lambda: _env("WEBSITE", "https://example.com"))
    calculator_url: str = field(default_factory=lambda: _env("CALCULATOR_URL", "https://example.com/sip-calculator"))
    whatsapp_keyword: str = field(default_factory=lambda: _env("WHATSAPP_OPTIN_KEYWORD", "SIP"))

    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "gemini").lower())
    model_scout: str = field(default_factory=lambda: _env("MODEL_SCOUT", _default_model("scout")))
    model_writer: str = field(default_factory=lambda: _env("MODEL_WRITER", _default_model("writer")))
    model_compliance: str = field(default_factory=lambda: _env("MODEL_COMPLIANCE", _default_model("compliance")))
    model_enrich: str = field(default_factory=lambda: _env("MODEL_ENRICH", _default_model("enrich")))
    enrich_batch_size: int = field(default_factory=lambda: int(_env("ENRICH_BATCH_SIZE", "15")))
    max_parallel_calls: int = field(default_factory=lambda: int(_env("MAX_PARALLEL_CALLS", "3")))

    embed_model: str = field(default_factory=lambda: _env("EMBED_MODEL", "BAAI/bge-small-en-v1.5"))
    news_ttl_days: int = field(default_factory=lambda: int(_env("NEWS_TTL_DAYS", "90")))
    recency_half_life_days: float = field(default_factory=lambda: float(_env("RECENCY_HALF_LIFE_DAYS", "7")))

    youtube_api_key: str = field(default_factory=lambda: _env("YOUTUBE_API_KEY"))
    youtube_channels: tuple[str, ...] = field(
        default_factory=lambda: tuple(c.strip() for c in _env("YOUTUBE_COMPETITOR_CHANNELS").split(",") if c.strip())
    )

    reel_language: str = field(default_factory=lambda: _env("REEL_LANGUAGE", "hinglish").lower())  # hinglish | hi | en
    max_revisions: int = 2

    @property
    def distributor_tag(self) -> str:
        return f"{self.distributor_name} | AMFI-registered Mutual Fund Distributor | {self.arn}"


settings = Settings()
DATA_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
