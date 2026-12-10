"""GeminiLLM behaviour against a stubbed google-genai client (no network, no key needed)."""
import os
from types import SimpleNamespace

import pytest


from google.genai import _transformers, types  # noqa: E402

from mfd_agent import db  # noqa: E402
from mfd_agent.llm import GeminiLLM, LLMError  # noqa: E402
from mfd_agent.schemas import (  # noqa: E402
    ArticleEnrichment, BlogPost, Carousel, ComplianceJudgement, EnrichmentBatch, ReelScript, ScoutReport,
)

db.init_db()


@pytest.mark.parametrize("model", [ScoutReport, ReelScript, Carousel, BlogPost, ComplianceJudgement, EnrichmentBatch])
def test_schemas_convert_for_gemini(model):
    assert _transformers.t_schema(SimpleNamespace(vertexai=False), model) is not None


def _resp(text="", parsed=None, finish="STOP", block=None):
    return SimpleNamespace(
        text=text, parsed=parsed, response_id="r1",
        candidates=[SimpleNamespace(finish_reason=SimpleNamespace(name=finish))],
        prompt_feedback=SimpleNamespace(block_reason=block) if block else None,
        usage_metadata=SimpleNamespace(prompt_token_count=100, candidates_token_count=50,
                                       thoughts_token_count=20, cached_content_token_count=0),
    )


class StubModels:
    def __init__(self, resp):
        self.resp, self.kwargs = resp, None

    def generate_content(self, **kwargs):
        self.kwargs = kwargs
        return self.resp


@pytest.fixture(autouse=True)
def fake_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-used")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)


def test_missing_key_gives_clear_error(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        GeminiLLM()


def make(resp):
    llm = GeminiLLM()
    llm.client = SimpleNamespace(models=StubModels(resp))
    return llm


ENR = ArticleEnrichment(summary="s", event_type="macro", fund_categories=["debt"], sentiment="neutral",
                        investor_relevance=0.5, keywords=["rbi"])


def call(llm, schema=ArticleEnrichment):
    return llm.structured(purpose="t", model="gemini-test", system="sys", user="u", schema=schema, max_tokens=1000)


def test_returns_parsed_object_and_sends_schema():
    llm = make(_resp(parsed=ENR))
    assert call(llm) == ENR
    cfg = llm.client.models.kwargs["config"]
    assert isinstance(cfg, types.GenerateContentConfig)
    assert cfg.response_schema is ArticleEnrichment and cfg.system_instruction == "sys"
    assert cfg.max_output_tokens == 2000  # headroom for thinking tokens


def test_falls_back_to_validating_text():
    assert call(make(_resp(text=ENR.model_dump_json(), parsed=None))) == ENR


@pytest.mark.parametrize("finish", ["MAX_TOKENS", "SAFETY", "RECITATION"])
def test_bad_finish_reasons_raise(finish):
    with pytest.raises(LLMError):
        call(make(_resp(text=ENR.model_dump_json(), parsed=ENR, finish=finish)))


def test_blocked_prompt_raises():
    with pytest.raises(LLMError, match="blocked"):
        call(make(_resp(block="SAFETY")))


def test_invalid_json_raises():
    with pytest.raises(LLMError, match="did not match"):
        call(make(_resp(text='{"summary": 1}', parsed=None)))
