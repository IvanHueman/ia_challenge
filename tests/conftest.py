"""Shared fixtures. Tests run fully offline: no LLM, fake web provider, no cache."""
from __future__ import annotations

import dataclasses
from datetime import date

import pytest

from src.agent.orchestrator import UnderwritingAgent
from src.config import Settings
from src.tools.cache import NullCache
from src.tools.web_search import SearchResult


class FakeSearch:
    """Deterministic web provider: returns canned results keyed by substring."""
    name = "fake"
    cost_per_query = 0.001

    def __init__(self, responses: dict[str, list[SearchResult]] | None = None):
        self.responses = responses or {}
        self.calls: list[str] = []

    def search(self, query: str, max_results: int):
        self.calls.append(query)
        for key, res in self.responses.items():
            if key.lower() in query.lower():
                return res
        return []


@pytest.fixture(scope="session")
def settings() -> Settings:
    return dataclasses.replace(Settings(), llm_provider="none", as_of_date=date(2026, 12, 2))


@pytest.fixture()
def fake_search() -> FakeSearch:
    return FakeSearch()


@pytest.fixture()
def agent(settings, fake_search) -> UnderwritingAgent:
    return UnderwritingAgent(settings, search=fake_search, cache=NullCache())


@pytest.fixture(scope="session")
def matcher(settings):
    return UnderwritingAgent(settings, search=FakeSearch(), cache=NullCache()).matcher
