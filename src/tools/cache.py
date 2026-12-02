"""Tiny SQLite key/value cache for web-search and LLM responses.

Batch runs over hundreds of companies repeat the same web queries and the same
LLM prompts (re-runs, retries, eval loops). Caching on a hash of the full
request makes re-runs free and deterministic. Entries expire after
``CACHE_TTL_HOURS`` because news goes stale.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class SQLiteCache:
    def __init__(self, path: Path, ttl_hours: int = 168):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.ttl = ttl_hours * 3600
        self._lock = threading.Lock()
        self._con = sqlite3.connect(path.as_posix(), check_same_thread=False)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute(
            "CREATE TABLE IF NOT EXISTS cache (ns TEXT, key TEXT, value TEXT, created REAL, PRIMARY KEY (ns, key))"
        )
        self._con.commit()

    @staticmethod
    def make_key(*parts: Any) -> str:
        return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()

    def get(self, ns: str, key: str) -> Any | None:
        with self._lock:
            row = self._con.execute("SELECT value, created FROM cache WHERE ns=? AND key=?", (ns, key)).fetchone()
        if not row or (time.time() - row[1]) > self.ttl:
            return None
        return json.loads(row[0])

    def set(self, ns: str, key: str, value: Any) -> None:
        with self._lock:
            self._con.execute(
                "INSERT OR REPLACE INTO cache VALUES (?, ?, ?, ?)", (ns, key, json.dumps(value, default=str), time.time())
            )
            self._con.commit()


class NullCache:
    """Used in tests / --no-cache runs."""

    def get(self, ns: str, key: str) -> None:
        return None

    def set(self, ns: str, key: str, value: Any) -> None:
        return None

    make_key = staticmethod(SQLiteCache.make_key)
