"""LLM abstraction.

The agent only needs one capability from an LLM: *given a prompt, return an
instance of a Pydantic model*. Providers implement ``generate``; everything
else (caching, retries, token/cost accounting) is shared here so that swapping
Gemini for another provider is a single class.

When no API key is configured the agent uses ``OfflineLLM``, which returns
``None`` and lets callers fall back to deterministic logic. The system is fully
functional offline; the LLM adds alias reasoning and narrative quality.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TypeVar

from pydantic import BaseModel, ValidationError
from tenacity import retry, stop_after_attempt, wait_exponential

from src.config import Settings
from src.tools.cache import NullCache, SQLiteCache

T = TypeVar("T", bound=BaseModel)


@dataclass
class LLMUsage:
    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cache_hits: int = 0
    cost_usd: float = 0.0


class OfflineLLM:
    name = "offline"
    enabled = False

    def generate(self, system: str, prompt: str, schema: type[T], usage: LLMUsage) -> T | None:
        return None


class GeminiLLM:
    enabled = True

    def __init__(self, settings: Settings, cache: SQLiteCache | NullCache):
        from google import genai  # imported lazily so offline mode needs no SDK init

        self.client = genai.Client(api_key=settings.gemini_api_key)
        self.model = settings.llm_model
        self.name = f"gemini:{self.model}"
        self.price_in = settings.llm_price_in_per_m
        self.price_out = settings.llm_price_out_per_m
        self.cache = cache

    @retry(reraise=True, stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=10))
    def _call(self, system: str, prompt: str, schema: type[T]):
        from google.genai import types

        return self.client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                response_schema=schema,
                temperature=0.0,  # determinism matters more than creativity here
            ),
        )

    def generate(self, system: str, prompt: str, schema: type[T], usage: LLMUsage) -> T | None:
        key = self.cache.make_key(self.model, system, prompt, schema.model_json_schema())
        cached = self.cache.get("llm", key)
        if cached is not None:
            usage.cache_hits += 1
            return schema.model_validate(cached)
        resp = self._call(system, prompt, schema)
        meta = getattr(resp, "usage_metadata", None)
        t_in = getattr(meta, "prompt_token_count", 0) or 0
        t_out = (getattr(meta, "candidates_token_count", 0) or 0) + (getattr(meta, "thoughts_token_count", 0) or 0)
        usage.calls += 1
        usage.tokens_in += t_in
        usage.tokens_out += t_out
        usage.cost_usd += t_in / 1e6 * self.price_in + t_out / 1e6 * self.price_out
        try:
            obj = resp.parsed if isinstance(resp.parsed, schema) else schema.model_validate_json(resp.text)
        except ValidationError:
            return None  # caller falls back to deterministic output; never trust malformed JSON
        self.cache.set("llm", key, obj.model_dump(mode="json"))
        return obj


def build_llm(settings: Settings, cache) -> OfflineLLM | GeminiLLM:
    return GeminiLLM(settings, cache) if settings.llm_enabled else OfflineLLM()
