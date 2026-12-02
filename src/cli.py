"""Command-line interface.

    uw-agent lookup "PEMEX"                       # pretty profile
    uw-agent lookup "PEMEX" --json                # raw JSON (schema UnderwritingProfile)
    uw-agent lookup "Transportes Castillo" --state "Nuevo León"
    uw-agent batch companies.txt --output out/profiles.jsonl
    uw-agent build-db                             # (re)build the DuckDB cache
"""
from __future__ import annotations

import asyncio
import csv
import dataclasses
import json
import time
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress
from rich.table import Table

from src.config import get_settings
from src.schemas.models import UnderwritingProfile

app = typer.Typer(add_completion=False, help="Underwriting intelligence agent (Mexico P&C portfolio)")
console = Console()

ACTION_STYLE = {"APPROVE": "green", "APPROVE_WITH_CONDITIONS": "yellow", "REFER_UNDERWRITER": "dark_orange",
                "ESCALATE_COMPLIANCE": "red", "DECLINE": "bold red"}


def _agent(no_web: bool, no_llm: bool, no_cache: bool):
    from src.agent.orchestrator import UnderwritingAgent
    from src.tools.cache import NullCache

    s = get_settings()
    if no_web:
        s = dataclasses.replace(s, search_provider="none")
    if no_llm:
        s = dataclasses.replace(s, llm_provider="none")
    return UnderwritingAgent(s, cache=NullCache() if no_cache else None)


def _render(p: UnderwritingProfile) -> None:
    a = p.recommendation.action.value
    console.print(Panel.fit(
        f"[bold]{p.entity.resolved_name or p.query}[/]  ({p.entity.status.value}, {p.entity.match_method}, score {p.entity.match_score})\n"
        f"Action: [{ACTION_STYLE[a]}]{a}[/]   Confidence: {p.confidence.score} ({p.confidence.level})\n"
        f"ClientIds: {', '.join(p.entity.matched_client_ids) or '-'}", title="Underwriting profile"))
    console.print(f"[bold]Overview[/] {p.company_overview.summary}")
    console.print(f"[bold]Risk[/] {p.recommendation.narrative}")
    if p.portfolio:
        pf, cl = p.portfolio, p.claims
        t = Table(title="Internal exposure (HIGH authority)", show_header=False)
        t.add_row("Policies (active/total)", f"{pf.active_policies}/{pf.total_policies}")
        t.add_row("Premium total / active", f"MXN {pf.total_premium_mxn:,.0f} / {pf.active_premium_mxn:,.0f}")
        t.add_row("Sum insured active", f"MXN {pf.active_sum_insured_mxn:,.0f}")
        t.add_row("Relationship", f"{pf.first_policy_start} -> {pf.last_policy_end} ({pf.relationship_years} y)")
        t.add_row("Industry", ", ".join(pf.declared_industries) or "[red]not declared[/]")
        t.add_row("Coverages", ", ".join(f"{k} ({v})" for k, v in pf.coverage_types.items()))
        if cl:
            t.add_row("Claims (open/disputed)", f"{cl.claim_count} ({cl.open_claims}/{cl.disputed_claims})")
            t.add_row("Incurred / portfolio LR", f"MXN {cl.total_incurred_mxn:,.0f} / {cl.portfolio_loss_ratio}")
        console.print(t)
    if p.entity.status.value == "AMBIGUOUS":
        t = Table(title="Candidate entities (not merged)")
        for c in ("ClientId", "names", "state", "policies", "score"):
            t.add_column(c)
        for c in p.entity.candidates[:10]:
            t.add_row(c.client_id, c.names[0], c.state or "-", str(c.policies), str(c.best_score))
        console.print(t)
    if p.watchlist.flags:
        t = Table(title="Watchlist (mandatory check)")
        for c in ("id", "type", "severity", "status", "binding", "basis"):
            t.add_column(c)
        for f in p.watchlist.flags:
            t.add_row(f.watchlist_id, f.flag_type, f.severity, f.status, str(f.binding), f.match_basis)
        console.print(t)
    else:
        console.print("[green]Watchlist: no flags[/]")
    for c in p.conflicts:
        console.print(f"[magenta]CONFLICT[/] {c.field}: internal='{c.internal_claim}' vs '{c.external_claim}' -> {c.authority_winner}. {c.reasoning}")
    for m in p.missing_information:
        console.print(f"[cyan]MISSING[/] ({m.impact}) {m.field}: {m.reason}")
    console.print("[bold]Rules fired:[/]")
    for r in p.recommendation.fired_rules:
        console.print(f"  - {r}")
    for c in p.recommendation.conditions:
        console.print(f"  [yellow]condition[/] {c}")
    tr = p.trace
    console.print(f"[dim]trace {tr.run_id}: {tr.total_latency_ms} ms | web={tr.web_depth} ({tr.web_queries} queries) | "
                  f"short_circuit={tr.short_circuit} | llm={tr.llm_mode} calls={tr.llm_calls} tokens={tr.llm_tokens_in}/{tr.llm_tokens_out} | "
                  f"cache hits={tr.cache_hits} | est. cost ${tr.est_cost_usd:.5f}[/]")


@app.command()
def lookup(
    company: str = typer.Argument(..., help="Company name as typed by the underwriter"),
    client_id: str = typer.Option(None, help="Force a specific ClientId (disambiguation)"),
    state: str = typer.Option(None, help="State hint to disambiguate homonyms"),
    as_json: bool = typer.Option(False, "--json", help="Print the raw JSON profile"),
    output: Path = typer.Option(None, help="Also write the JSON profile to this file"),
    no_web: bool = typer.Option(False, help="Disable web search"),
    no_llm: bool = typer.Option(False, help="Force deterministic offline synthesis"),
    no_cache: bool = typer.Option(False, help="Bypass the SQLite cache"),
):
    """Build the underwriting profile for one company."""
    p = _agent(no_web, no_llm, no_cache).lookup(company, client_id=client_id, state=state)
    js = p.model_dump_json(indent=2)
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(js, encoding="utf-8")
    if as_json:
        print(js)
    else:
        _render(p)


def _read_items(path: Path) -> list[dict]:
    """.txt: one name per line. .csv: columns name[,client_id,state]."""
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig") as fh:
            return [{"name": r["name"].strip(), "client_id": (r.get("client_id") or "").strip() or None,
                     "state": (r.get("state") or "").strip() or None} for r in csv.DictReader(fh) if r.get("name", "").strip()]
    return [{"name": ln.strip()} for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]


@app.command()
def batch(
    input_file: Path = typer.Argument(..., exists=True, help=".txt (one name per line) or .csv (name,client_id,state)"),
    output: Path = typer.Option(Path("out/profiles.jsonl"), help="Output .jsonl (one profile per line) or .json"),
    concurrency: int = typer.Option(None, help="Parallel lookups (default BATCH_CONCURRENCY)"),
    no_web: bool = typer.Option(False), no_llm: bool = typer.Option(False), no_cache: bool = typer.Option(False),
):
    """Process many companies concurrently and write all profiles to a file."""
    agent = _agent(no_web, no_llm, no_cache)
    items = _read_items(input_file)
    t0 = time.perf_counter()
    with Progress(console=console) as prog:
        task = prog.add_task("profiling", total=len(items))
        results = asyncio.run(agent.batch(items, concurrency, on_done=lambda _: prog.advance(task)))
    output.parent.mkdir(parents=True, exist_ok=True)
    rows = [r.model_dump(mode="json") if isinstance(r, UnderwritingProfile) else r for r in results]
    if output.suffix == ".json":
        output.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        output.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    t = Table(title=f"Batch: {len(items)} companies in {time.perf_counter() - t0:.1f}s -> {output}")
    for c in ("query", "status", "action", "conf", "web", "cost $"):
        t.add_column(c)
    cost = errs = 0
    for r in results:
        if isinstance(r, UnderwritingProfile):
            cost += r.trace.est_cost_usd
            t.add_row(r.query, r.entity.status.value, r.recommendation.action.value, f"{r.confidence.score:.2f}",
                      r.trace.web_depth, f"{r.trace.est_cost_usd:.4f}")
        else:
            errs += 1
            t.add_row(r["query"], "[red]ERROR[/]", r["error"][:40], "-", "-", "-")
    console.print(t)
    console.print(f"errors={errs}  total est. cost=${cost:.4f}  avg/lookup=${cost / max(len(items), 1):.5f}")


@app.command("build-db")
def build_db():
    """Build (or validate) the local DuckDB database from data/*.csv."""
    from src.db.loader import ensure_database

    console.print(f"DuckDB ready at {ensure_database(get_settings())}")


if __name__ == "__main__":
    app()
