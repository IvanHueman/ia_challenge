"""Runtime configuration, loaded from environment variables / `.env`.

Nothing secret is hardcoded: API keys only ever come from the environment.
Every knob that changes behaviour (thresholds, prices, providers) lives here so
that it is visible in one place and can be overridden per run.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str = "") -> str:
    # Strip inline comments that people sometimes leave in .env values.
    return os.getenv(name, default).split("#")[0].strip()


@dataclass(frozen=True)
class Settings:
    # LLM
    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "gemini").lower())
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY") or _env("GOOGLE_API_KEY"))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "gemini-2.5-flash"))
    llm_price_in_per_m: float = field(default_factory=lambda: float(_env("LLM_PRICE_IN_PER_M", "0.30")))
    llm_price_out_per_m: float = field(default_factory=lambda: float(_env("LLM_PRICE_OUT_PER_M", "2.50")))

    # Web search
    search_provider: str = field(default_factory=lambda: _env("SEARCH_PROVIDER", "auto").lower())
    tavily_api_key: str = field(default_factory=lambda: _env("TAVILY_API_KEY"))
    tavily_price_per_query: float = field(default_factory=lambda: float(_env("TAVILY_PRICE_PER_QUERY", "0.008")))
    search_max_results: int = field(default_factory=lambda: int(_env("SEARCH_MAX_RESULTS", "5")))

    # Paths / runtime
    data_dir: Path = field(default_factory=lambda: ROOT / _env("DATA_DIR", "data"))
    cache_dir: Path = field(default_factory=lambda: ROOT / _env("CACHE_DIR", ".cache"))
    batch_concurrency: int = field(default_factory=lambda: int(_env("BATCH_CONCURRENCY", "4")))
    cache_ttl_hours: int = field(default_factory=lambda: int(_env("CACHE_TTL_HOURS", "168")))
    as_of_date: date = field(
        default_factory=lambda: date.fromisoformat(_env("AS_OF_DATE")) if _env("AS_OF_DATE") else date.today()
    )

    # Entity resolution thresholds (0-100 RapidFuzz scale)
    match_threshold: float = 75.0     # minimum combined score to be a candidate at all
    ambiguity_margin: float = 4.0     # candidates within this margin of the best are "tied"

    @property
    def llm_enabled(self) -> bool:
        return self.llm_provider == "gemini" and bool(self.gemini_api_key)

    @property
    def duckdb_path(self) -> Path:
        return self.cache_dir / "portfolio.duckdb"

    @property
    def sqlite_cache_path(self) -> Path:
        return self.cache_dir / "cache.sqlite"


def get_settings() -> Settings:
    return Settings()
