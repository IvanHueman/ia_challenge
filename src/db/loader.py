"""Builds the local DuckDB database from the three CSV files.

The DB is cached on disk (``.cache/portfolio.duckdb``) and rebuilt only when it
is missing or when any source CSV changed (size+mtime fingerprint). Building it
does all the expensive cleaning once, so per-lookup queries are cheap:

* BOM-safe CSV parsing with explicit types (dates are ``dd/mm/yyyy``)
* ``normalized_name`` precomputed with the same Python function used at query time
* an ``aliases`` table: every distinct (ClientId, raw name) seen in any table,
  which is the search space for entity resolution
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import duckdb

from src.config import Settings
from src.resolution.normalize import normalize_name

_BUILD_LOCK = threading.Lock()
SOURCES = {
    "portfolio": "portfolio_mexico.csv",
    "claims": "claims.csv",
    "watchlist": "watchlist.csv",
}


def _fingerprint(data_dir: Path) -> str:
    parts = {}
    for name in SOURCES.values():
        st = (data_dir / name).stat()
        parts[name] = [st.st_size, int(st.st_mtime)]
    return json.dumps(parts, sort_keys=True)


def _build(con: duckdb.DuckDBPyConnection, data_dir: Path, fingerprint: str) -> None:
    # Normalization runs in Python (same function as query time) over the distinct
    # raw names only (~5k), then is joined in via a lookup table / macro.
    raw = set()
    for f in SOURCES.values():
        path = (data_dir / f).as_posix()
        raw |= {r[0] for r in con.execute(
            f"SELECT DISTINCT trim(client_name) FROM read_csv('{path}', all_varchar=true, header=true)"
        ).fetchall() if r[0]}
    con.execute("CREATE OR REPLACE TABLE name_map(raw VARCHAR PRIMARY KEY, norm VARCHAR)")
    con.executemany("INSERT INTO name_map VALUES (?, ?)", [(n, normalize_name(n)) for n in sorted(raw)])
    con.execute("CREATE OR REPLACE MACRO norm(x) AS (SELECT norm FROM name_map WHERE raw = trim(x))")
    p = (data_dir / SOURCES["portfolio"]).as_posix()
    c = (data_dir / SOURCES["claims"]).as_posix()
    w = (data_dir / SOURCES["watchlist"]).as_posix()
    # all_varchar + explicit casts: we control parsing instead of trusting sniffing.
    con.execute(f"""
        CREATE OR REPLACE TABLE portfolio AS
        SELECT policy_id, trim(client_name) AS client_name, trim(ClientId) AS client_id,
               state, municipality, coverage_type, NULLIF(trim(industry), '') AS industry,
               CAST(premium AS DOUBLE) AS premium, CAST(sum_insured AS DOUBLE) AS sum_insured,
               strptime(policy_start_date, '%d/%m/%Y')::DATE AS start_date,
               strptime(policy_end_date, '%d/%m/%Y')::DATE AS end_date,
               norm(client_name) AS normalized_name
        FROM read_csv('{p}', all_varchar=true, header=true)""")
    con.execute(f"""
        CREATE OR REPLACE TABLE claims AS
        SELECT claim_id, policy_id, trim(ClientId) AS client_id, trim(client_name) AS client_name,
               state, coverage_type, claim_type,
               strptime(claim_date, '%d/%m/%Y')::DATE AS claim_date,
               CAST(incurred_loss_mxn AS DOUBLE) AS incurred_loss_mxn,
               CAST(reserved_mxn AS DOUBLE) AS reserved_mxn,
               CAST(loss_ratio AS DOUBLE) AS loss_ratio, status,
               norm(client_name) AS normalized_name
        FROM read_csv('{c}', all_varchar=true, header=true)""")
    con.execute(f"""
        CREATE OR REPLACE TABLE watchlist AS
        SELECT watchlist_id, trim(client_name) AS client_name, trim(ClientId) AS client_id,
               flag_type, severity,
               strptime(flag_date, '%d/%m/%Y')::DATE AS flag_date,
               CASE WHEN resolved_date IS NULL OR trim(resolved_date) = '' THEN NULL
                    ELSE strptime(resolved_date, '%d/%m/%Y')::DATE END AS resolved_date,
               status, notes,
               norm(client_name) AS normalized_name
        FROM read_csv('{w}', all_varchar=true, header=true)""")
    # Search space for entity resolution: every (id, name) pair from every table.
    con.execute("""
        CREATE OR REPLACE TABLE aliases AS
        SELECT client_id, client_name, normalized_name, source, count(*) AS n_rows FROM (
            SELECT client_id, client_name, normalized_name, 'portfolio' AS source FROM portfolio
            UNION ALL SELECT client_id, client_name, normalized_name, 'claims' FROM claims
            UNION ALL SELECT client_id, client_name, normalized_name, 'watchlist' FROM watchlist
        ) GROUP BY ALL""")
    for t, col in [("portfolio", "client_id"), ("claims", "client_id"), ("watchlist", "client_id")]:
        con.execute(f"CREATE INDEX IF NOT EXISTS idx_{t}_{col} ON {t}({col})")
    con.execute("CREATE OR REPLACE TABLE _meta AS SELECT ? AS fingerprint", [fingerprint])


def ensure_database(settings: Settings) -> Path:
    """Create or refresh the DuckDB file; returns its path."""
    settings.cache_dir.mkdir(parents=True, exist_ok=True)
    path = settings.duckdb_path
    fp = _fingerprint(settings.data_dir)
    with _BUILD_LOCK:
        if path.exists():
            try:
                with duckdb.connect(path.as_posix(), read_only=True) as con:
                    if con.execute("SELECT fingerprint FROM _meta").fetchone()[0] == fp:
                        return path
            except duckdb.Error:
                pass  # corrupt or old schema -> rebuild
            path.unlink(missing_ok=True)
        tmp = path.with_suffix(".building")
        tmp.unlink(missing_ok=True)
        with duckdb.connect(tmp.as_posix()) as con:
            _build(con, settings.data_dir, fp)
        tmp.rename(path)  # atomic swap: concurrent readers never see a half-built DB
    return path
