"""LLM clients with one interface: `structured(...)` returns a validated Pydantic object.

- GeminiLLM  (LLM_PROVIDER=gemini, default): Google `google-genai` SDK, JSON-schema structured output.
- ClaudeLLM  (LLM_PROVIDER=anthropic): Anthropic SDK, structured outputs, prompt caching, refusal fallback.
- FakeLLM: replays fixture JSON so the whole graph can be exercised offline (`--dry-run`).
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from . import db

T = TypeVar("T", bound=BaseModel)
log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


class StructuredLLM(Protocol):
    def structured(self, *, purpose: str, model: str, system: str, user: str, schema: type[T],
                   effort: str = "medium", max_tokens: int = 16000) -> T: ...


def _log_usage(purpose: str, model: str, request_id: str | None, stop: str | None, input_tokens: int,
               output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> None:
    with db.connect() as c:
        c.execute(
            "INSERT INTO llm_calls(ts,purpose,model,request_id,stop_reason,input_tokens,output_tokens,"
            "cache_read_tokens,cache_write_tokens) VALUES (?,?,?,?,?,?,?,?,?)",
            (db.now_iso(), purpose, model, request_id, stop, input_tokens or 0, output_tokens or 0,
             cache_read or 0, cache_write or 0),
        )


# ----------------------------------------------------------------------------- Gemini
class GeminiLLM:
    """Google Gemini via `google-genai`. Reads GEMINI_API_KEY (or GOOGLE_API_KEY) from the environment."""

    # Gemini 2.5+ models count thinking tokens against max_output_tokens, so give them headroom.
    OUTPUT_HEADROOM = 2
    MAX_OUTPUT_CAP = 65536

    def __init__(self) -> None:
        import os

        from google import genai
        from google.genai import types

        if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
            raise LLMError("GEMINI_API_KEY is empty. Add your key from https://aistudio.google.com/apikey to .env")
        self.types = types
        self.client = genai.Client(
            http_options=types.HttpOptions(
                # Retries rate limits (free tier is strict) and transient server errors with backoff.
                retry_options=types.HttpRetryOptions(attempts=6, initial_delay=5.0, max_delay=90.0,
                                                     http_status_codes=[429, 500, 502, 503, 504]),
                timeout=240_000,  # ms per attempt; a hung request shouldn't stall the daily run
            )
        )

    def structured(self, *, purpose: str, model: str, system: str, user: str, schema: type[T],
                   effort: str = "medium", max_tokens: int = 16000) -> T:
        from google.genai import errors

        types = self.types
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=schema,
            max_output_tokens=min(max_tokens * self.OUTPUT_HEADROOM, self.MAX_OUTPUT_CAP),
        )
        try:
            resp = self.client.models.generate_content(model=model, contents=user, config=config)
        except errors.APIError as e:
            msg = str(getattr(e, "message", e))
            if e.code == 429 and "per day" in msg.lower():
                raise LLMError(f"{purpose}: daily free-tier quota for {model} is used up; it resets at midnight "
                               f"Pacific time (about 13:30 IST). Use another model via MODEL_* or a paid key.") from e
            raise LLMError(f"{purpose}: Gemini API error {e.code}: {msg[:300]}") from e

        u = resp.usage_metadata
        cand = resp.candidates[0] if resp.candidates else None
        finish = str(cand.finish_reason.name) if cand and cand.finish_reason else None
        if u:
            _log_usage(purpose, model, getattr(resp, "response_id", None), finish, u.prompt_token_count,
                       (u.candidates_token_count or 0) + (u.thoughts_token_count or 0), u.cached_content_token_count)

        block = getattr(resp.prompt_feedback, "block_reason", None) if resp.prompt_feedback else None
        if block:
            raise LLMError(f"{purpose}: prompt blocked by Gemini ({block})")
        if finish == "MAX_TOKENS":
            raise LLMError(f"{purpose}: hit max_output_tokens; raise max_tokens for this call")
        if finish in {"SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"}:
            raise LLMError(f"{purpose}: Gemini stopped the response ({finish})")

        if isinstance(resp.parsed, schema):
            return resp.parsed
        try:  # parsed can be None if the SDK couldn't coerce; validate the raw text ourselves.
            return schema.model_validate_json(resp.text or "")
        except ValidationError as e:
            raise LLMError(f"{purpose}: response did not match {schema.__name__}: {e.errors()[:3]}") from e


# ----------------------------------------------------------------------------- Claude
# Server-side refusal fallback is supported on Opus 5.5 / Sonnet 5.5 (not Haiku).
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudeLLM:
    def __init__(self) -> None:
        import anthropic

        self.client = anthropic.Anthropic()

    def structured(self, *, purpose: str, model: str, system: str, user: str, schema: type[T],
                   effort: str = "medium", max_tokens: int = 16000) -> T:
        # The system prompt is stable across the day's calls, so it's marked for caching.
        system_blocks = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        kwargs = dict(
            model=model,
            max_tokens=max_tokens,
            system=system_blocks,
            messages=[{"role": "user", "content": user}],
            output_format=schema,
            output_config={"effort": effort},
        )
        if model in FALLBACK_MODELS:
            resp = self.client.beta.messages.parse(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
        else:
            resp = self.client.messages.parse(**kwargs)

        u = resp.usage
        _log_usage(purpose, resp.model, getattr(resp, "_request_id", None), resp.stop_reason, u.input_tokens,
                   u.output_tokens, getattr(u, "cache_read_input_tokens", 0), getattr(u, "cache_creation_input_tokens", 0))
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            raise LLMError(f"{purpose}: model declined ({getattr(details, 'category', None)})")
        if resp.stop_reason == "max_tokens":
            raise LLMError(f"{purpose}: hit max_tokens={max_tokens}; raise the limit")
        if resp.parsed_output is None:
            raise LLMError(f"{purpose}: no structured output returned (stop_reason={resp.stop_reason})")
        return resp.parsed_output


# ----------------------------------------------------------------------------- Cache
class CachedLLM:
    """Stores every successful structured response on disk, keyed by the exact request.

    A re-run after a crash or quota error reuses finished calls instead of paying for them again.
    """

    def __init__(self, inner: StructuredLLM, cache_dir: Path) -> None:
        self.inner, self.cache_dir = inner, cache_dir
        cache_dir.mkdir(parents=True, exist_ok=True)

    def structured(self, *, purpose: str, model: str, system: str, user: str, schema: type[T],
                   effort: str = "medium", max_tokens: int = 16000) -> T:
        import hashlib

        key = hashlib.sha256("".join([model, schema.__name__, system, user]).encode("utf-8")).hexdigest()[:24]
        path = self.cache_dir / f"{purpose}_{key}.json"
        if path.exists():
            try:
                log.info("%s: reused cached response", purpose)
                return schema.model_validate_json(path.read_text(encoding="utf-8"))
            except ValidationError:
                path.unlink(missing_ok=True)
        out = self.inner.structured(purpose=purpose, model=model, system=system, user=user, schema=schema,
                                    effort=effort, max_tokens=max_tokens)
        path.write_text(out.model_dump_json(), encoding="utf-8")
        return out


# ----------------------------------------------------------------------------- Fake
class FakeLLM:
    """Returns fixture objects keyed by schema name — for offline tests and --dry-run."""

    def __init__(self, fixtures_dir: Path) -> None:
        self.fixtures_dir = fixtures_dir
        self.calls: list[str] = []

    def structured(self, *, purpose: str, model: str, system: str, user: str, schema: type[T],
                   effort: str = "medium", max_tokens: int = 16000) -> T:
        self.calls.append(purpose)
        if schema.__name__ == "EnrichmentBatch":  # echo back one fixture tag per doc_id in the prompt
            import re

            tag = json.loads((self.fixtures_dir / "ArticleEnrichment.json").read_text(encoding="utf-8"))
            ids = re.findall(r"^doc_id: (\S+)", user, re.M)
            return schema.model_validate({"items": [{**tag, "doc_id": i} for i in ids]})
        path = self.fixtures_dir / f"{schema.__name__}.json"
        from .config import STANDARD_WARNING, settings
        text = (path.read_text(encoding="utf-8")
                .replace("{DISTRIBUTOR_TAG}", settings.distributor_tag)
                .replace("{WARNING}", STANDARD_WARNING))
        return schema.model_validate(json.loads(text))


def make_llm() -> StructuredLLM:
    from .config import settings

    from .config import DATA_DIR

    if settings.llm_provider == "anthropic":
        return CachedLLM(ClaudeLLM(), DATA_DIR / "llm_cache")
    if settings.llm_provider == "gemini":
        return CachedLLM(GeminiLLM(), DATA_DIR / "llm_cache")
    raise LLMError(f"Unknown LLM_PROVIDER={settings.llm_provider!r} (use 'gemini' or 'anthropic')")
