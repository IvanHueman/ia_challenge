"""Read-only SQL access layer. The agent never writes SQL itself; it calls these.

All aggregation (premiums, loss ratios, counts) is done here in SQL so that
every number in a profile is reproducible from the CSVs and never produced by
the LLM.
"""
from __future__ import annotations

import threading
from datetime import date

import duckdb

from src.config import Settings
from src.db.loader import ensure_database


class PortfolioDB:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._con = duckdb.connect(ensure_database(settings).as_posix(), read_only=True)
        self._local = threading.local()

    # DuckDB connections are not safe to share across threads; cursors are.
    def _cur(self) -> duckdb.DuckDBPyConnection:
        cur = getattr(self._local, "cur", None)
        if cur is None:
            cur = self._local.cur = self._con.cursor()
        return cur

    def _rows(self, sql: str, params: list | None = None) -> list[dict]:
        cur = self._cur()
        res = cur.execute(sql, params or [])
        cols = [d[0] for d in res.description]
        return [dict(zip(cols, r)) for r in res.fetchall()]

    # ---------- entity resolution support ----------
    def alias_index(self) -> list[dict]:
        return self._rows("""
            SELECT client_id, client_name, normalized_name, source, n_rows FROM aliases""")

    def portfolio_client_ids(self) -> set[str]:
        return {r["client_id"] for r in self._rows("SELECT DISTINCT client_id FROM portfolio")}

    def client_snapshots(self, client_ids: list[str]) -> list[dict]:
        """Small per-ClientId summary used to describe/disambiguate candidates."""
        if not client_ids:
            return []
        return self._rows("""
            SELECT client_id,
                   any_value(state) AS state, any_value(municipality) AS municipality,
                   count(*) AS policies, round(sum(premium), 2) AS premium_mxn,
                   max(industry) AS industry,
                   list(DISTINCT client_name) AS names
            FROM portfolio WHERE client_id IN (SELECT unnest(?)) GROUP BY client_id
            ORDER BY policies DESC""", [client_ids])

    # ---------- watchlist ----------
    def watchlist_by_ids(self, client_ids: list[str]) -> list[dict]:
        return self._rows("""SELECT * FROM watchlist WHERE client_id IN (SELECT unnest(?))
                             ORDER BY flag_date""", [client_ids])

    def watchlist_by_normalized_names(self, names: list[str]) -> list[dict]:
        return self._rows("""SELECT * FROM watchlist WHERE normalized_name IN (SELECT unnest(?))
                             ORDER BY flag_date""", [names])

    # ---------- portfolio ----------
    def portfolio_summary(self, client_ids: list[str], as_of: date) -> dict:
        agg = self._rows("""
            SELECT count(*) AS total_policies,
                   count(*) FILTER (WHERE end_date >= ?::DATE AND start_date <= ?::DATE) AS active_policies,
                   coalesce(sum(premium), 0) AS total_premium_mxn,
                   coalesce(sum(premium) FILTER (WHERE end_date >= ?::DATE AND start_date <= ?::DATE), 0) AS active_premium_mxn,
                   coalesce(sum(sum_insured), 0) AS total_sum_insured_mxn,
                   coalesce(sum(sum_insured) FILTER (WHERE end_date >= ?::DATE AND start_date <= ?::DATE), 0) AS active_sum_insured_mxn,
                   min(start_date) AS first_policy_start, max(end_date) AS last_policy_end,
                   count(*) FILTER (WHERE industry IS NULL) AS industry_null_rows
            FROM portfolio WHERE client_id IN (SELECT unnest(?))""",
            [as_of, as_of, as_of, as_of, as_of, as_of, client_ids])[0]
        agg["coverage_types"] = {r["k"]: r["n"] for r in self._rows("""
            SELECT coverage_type AS k, count(*) AS n FROM portfolio
            WHERE client_id IN (SELECT unnest(?)) GROUP BY 1 ORDER BY 2 DESC""", [client_ids])}
        agg["declared_industries"] = {r["k"]: r["n"] for r in self._rows("""
            SELECT industry AS k, count(*) AS n FROM portfolio
            WHERE client_id IN (SELECT unnest(?)) AND industry IS NOT NULL GROUP BY 1 ORDER BY 2 DESC""", [client_ids])}
        agg["locations"] = [f'{r["municipality"]}, {r["state"]}' for r in self._rows("""
            SELECT DISTINCT state, municipality FROM portfolio
            WHERE client_id IN (SELECT unnest(?)) ORDER BY 1, 2""", [client_ids])]
        agg["policies_by_year"] = {str(r["y"]): r["n"] for r in self._rows("""
            SELECT year(start_date) AS y, count(*) AS n FROM portfolio
            WHERE client_id IN (SELECT unnest(?)) GROUP BY 1 ORDER BY 1""", [client_ids])}
        return agg

    # ---------- claims ----------
    def claims_summary(self, client_ids: list[str]) -> dict:
        agg = self._rows("""
            SELECT count(*) AS claim_count,
                   count(*) FILTER (WHERE status = 'abierto') AS open_claims,
                   count(*) FILTER (WHERE status = 'en_disputa') AS disputed_claims,
                   count(*) FILTER (WHERE status = 'cerrado') AS closed_claims,
                   coalesce(sum(incurred_loss_mxn), 0) AS total_incurred_mxn,
                   coalesce(sum(reserved_mxn), 0) AS total_reserved_mxn,
                   avg(loss_ratio) AS avg_claim_loss_ratio,
                   max(loss_ratio) AS max_claim_loss_ratio,
                   min(claim_date) AS first_claim_date, max(claim_date) AS last_claim_date
            FROM claims WHERE client_id IN (SELECT unnest(?))""", [client_ids])[0]
        agg["claim_types"] = {r["k"]: r["n"] for r in self._rows("""
            SELECT claim_type AS k, count(*) AS n FROM claims
            WHERE client_id IN (SELECT unnest(?)) GROUP BY 1 ORDER BY 2 DESC LIMIT 8""", [client_ids])}
        return agg
