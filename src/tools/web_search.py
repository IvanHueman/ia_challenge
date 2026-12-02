"""Web search providers behind one interface.

* Tavily (paid, best quality) when ``TAVILY_API_KEY`` is set
* DuckDuckGo via the ``ddgs`` package (free) as the out-of-the-box fallback
* ``none`` disables the web entirely (offline / reproducible evals)

Every call goes through the SQLite cache and is retried with exponential
backoff. A provider failure never fails the lookup: it is reported in the
profile (``web.error``) and lowers confidence.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.config import Settings


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str


class SearchError(RuntimeError):
    pass


class SearchProvider(Protocol):
    name: str
    cost_per_query: float

    def search(self, query: str, max_results: int) -> list[SearchResult]: ...


_retry = retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    retry=retry_if_exception_type((httpx.HTTPError, SearchError, TimeoutError)),
)


class TavilySearch:
    name = "tavily"

    def __init__(self, api_key: str, cost_per_query: float):
        self.api_key = api_key
        self.cost_per_query = cost_per_query

    @_retry
    def search(self, query: str, max_results: int) -> list[SearchResult]:
        r = httpx.post(
            "https://api.tavily.com/search",
            json={"query": query, "max_results": max_results, "search_depth": "basic"},
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=20,
        )
        if r.status_code == 429 or r.status_code >= 500:
            raise SearchError(f"tavily HTTP {r.status_code}")
        r.raise_for_status()
        return [SearchResult(x.get("title", ""), x.get("url", ""), x.get("content", "")[:500])
                for x in r.json().get("results", [])]


class DuckDuckGoSearch:
    name = "duckduckgo"
    cost_per_query = 0.0

    @_retry
    def search(self, query: str, max_results: int) -> list[SearchResult]:
        try:
            from ddgs import DDGS
        except ImportError:  # older package name
            from duckduckgo_search import DDGS  # type: ignore
        try:
            rows = DDGS(timeout=15).text(query, region="mx-es", max_results=max_results) or []
        except Exception as e:  # ddgs raises its own exception types (rate limits etc.)
            raise SearchError(f"duckduckgo: {e}") from e
        return [SearchResult(x.get("title", ""), x.get("href", ""), (x.get("body") or "")[:500]) for x in rows]


class NoSearch:
    name = "none"
    cost_per_query = 0.0

    def search(self, query: str, max_results: int) -> list[SearchResult]:
        raise SearchError("web search disabled (SEARCH_PROVIDER=none)")


def build_search_provider(settings: Settings) -> SearchProvider:
    p = settings.search_provider
    if p == "none":
        return NoSearch()
    if p == "tavily" or (p == "auto" and settings.tavily_api_key):
        if not settings.tavily_api_key:
            raise ValueError("SEARCH_PROVIDER=tavily requires TAVILY_API_KEY")
        return TavilySearch(settings.tavily_api_key, settings.tavily_price_per_query)
    return DuckDuckGoSearch()
