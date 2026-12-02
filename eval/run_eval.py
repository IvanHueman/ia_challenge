"""Evaluation harness.

    uv run python eval/run_eval.py                 # offline: no web, no LLM (reproducible, $0)
    uv run python eval/run_eval.py --web           # + live web (DuckDuckGo/Tavily)
    uv run python eval/run_eval.py --llm --web     # full online mode (needs GEMINI_API_KEY)

Three suites:
  A. Golden set (eval/golden_dataset.json): hand-verified ground truth for entity
     ids, binding watchlist flags, short-circuit, conflicts and recommended action.
  B. Entity-resolution stress test: N real portfolio names perturbed with seeded
     noise (casing, accents, suffix formats, typos, dropped words); ground truth
     is the ClientId the name came from.
  C. Reliability: determinism (2 runs), schema validity, error rate, batch
     throughput, latency percentiles and cost per lookup (measured + projected).

Writes eval/results/report_<mode>.json and .md (mode = offline | web | web_llm).
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import random
import statistics
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.agent.orchestrator import UnderwritingAgent  # noqa: E402
from src.agent.synthesizer import SYSTEM, evidence_lines  # noqa: E402
from src.config import Settings  # noqa: E402
from src.resolution.normalize import normalize_name, strip_accents  # noqa: E402
from src.schemas.models import ACTION_SEVERITY, RecommendedAction, UnderwritingProfile  # noqa: E402
from src.tools.cache import NullCache  # noqa: E402

OUT = ROOT / "eval" / "results"


def pct(xs, p):
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


# ----------------------------------------------------------------------------- A. golden
def eval_golden(agent: UnderwritingAgent, cases: list[dict]) -> tuple[list[dict], list[UnderwritingProfile]]:
    rows, profiles = [], []
    for c in cases:
        e = c["expected"]
        t0 = time.perf_counter()
        try:
            p = agent.lookup(c["query"], state=c.get("state"), client_id=c.get("client_id"))
            UnderwritingProfile.model_validate_json(p.model_dump_json())  # schema round-trip
        except Exception as ex:
            rows.append({"id": c["id"], "query": c["query"], "error": f"{type(ex).__name__}: {ex}"})
            continue
        profiles.append(p)
        got_ids = set(p.entity.matched_client_ids)
        binding = sorted(f.watchlist_id for f in p.watchlist.flags if f.binding)
        r = {"id": c["id"], "query": c["query"], "category": c["category"],
             "status_ok": p.entity.status.value == e["status"],
             "got_status": p.entity.status.value, "got_ids": sorted(got_ids),
             "got_action": p.recommendation.action.value, "exp_action": e.get("action"),
             "confidence": p.confidence.score, "latency_ms": p.trace.total_latency_ms,
             "short_circuit": p.trace.short_circuit, "web_depth": p.trace.web_depth,
             "cost_usd": p.trace.est_cost_usd, "wall_ms": round((time.perf_counter() - t0) * 1000, 1)}
        ids_ok = True
        if "client_ids" in e:
            ids_ok &= got_ids == set(e["client_ids"])
        if "client_ids_include" in e:
            # for ambiguous cases ids live in the accepted candidates list
            accepted = {x.client_id for x in p.entity.candidates if x.accepted} | got_ids
            ids_ok &= set(e["client_ids_include"]) <= accepted
        if "client_ids_exclude" in e:
            ids_ok &= not (set(e["client_ids_exclude"]) & got_ids)
        r["ids_ok"] = ids_ok
        if "action" in e:
            r["action_ok"] = p.recommendation.action.value == e["action"]
            r["under_escalated"] = ACTION_SEVERITY[p.recommendation.action] < ACTION_SEVERITY[RecommendedAction(e["action"])]
        r["sc_ok"] = p.trace.short_circuit == e.get("short_circuit", False)
        if "binding_flags" in e:
            exp, got = set(e["binding_flags"]), set(binding)
            r["flags_tp"], r["flags_fp"], r["flags_fn"] = len(exp & got), len(got - exp), len(exp - got)
        if "conflict_fields_contain" in e:
            fields = " ".join(x.field for x in p.conflicts)
            r["conflicts_expected"] = len(e["conflict_fields_contain"])
            r["conflicts_found"] = sum(s in fields for s in e["conflict_fields_contain"])
        r["n_conflicts"] = len(p.conflicts)
        rows.append(r)
    return rows, profiles


def summarize_golden(rows: list[dict]) -> dict:
    ok = [r for r in rows if "error" not in r]
    acts = [r for r in ok if "action_ok" in r]
    tp = sum(r.get("flags_tp", 0) for r in ok)
    fp = sum(r.get("flags_fp", 0) for r in ok)
    fn = sum(r.get("flags_fn", 0) for r in ok)
    ce = sum(r.get("conflicts_expected", 0) for r in ok)
    cf = sum(r.get("conflicts_found", 0) for r in ok)
    correct = [r["confidence"] for r in ok if r["status_ok"] and r["ids_ok"] and r.get("action_ok", True)]
    wrong = [r["confidence"] for r in ok if not (r["status_ok"] and r["ids_ok"] and r.get("action_ok", True))]
    return {
        "cases": len(rows), "errors": len(rows) - len(ok),
        "entity_status_accuracy": round(sum(r["status_ok"] for r in ok) / max(len(ok), 1), 3),
        "entity_id_accuracy": round(sum(r["ids_ok"] for r in ok) / max(len(ok), 1), 3),
        "action_accuracy": round(sum(r["action_ok"] for r in acts) / max(len(acts), 1), 3),
        "under_escalations": sum(r["under_escalated"] for r in acts),
        "short_circuit_accuracy": round(sum(r["sc_ok"] for r in ok) / max(len(ok), 1), 3),
        "watchlist_flag_precision": round(tp / max(tp + fp, 1), 3),
        "watchlist_flag_recall": round(tp / max(tp + fn, 1), 3),
        "expected_conflict_recall": round(cf / max(ce, 1), 3),
        "mean_confidence_correct": round(statistics.mean(correct), 3) if correct else None,
        "mean_confidence_incorrect": round(statistics.mean(wrong), 3) if wrong else None,
        "latency_ms_p50": pct([r["latency_ms"] for r in ok], 50),
        "latency_ms_p95": pct([r["latency_ms"] for r in ok], 95),
        "web_depth_distribution": dict(Counter(r["web_depth"] for r in ok)),
        "cost_usd_total": round(sum(r["cost_usd"] for r in ok), 6),
    }


# ----------------------------------------------------------------------------- B. stress
SUFFIX_SWAPS = [("S.A. de C.V.", "SA de CV"), ("S.A. de C.V.", "SACV"), ("S.A.P.I. de C.V.", "SAPI"),
                ("S. de R.L. de C.V.", "S de RL de CV"), ("S.C.", "SC"), ("S.A.B. de C.V.", "SAB")]


def perturb(name: str, rng: random.Random) -> tuple[str, str]:
    kind = rng.choice(["identity", "upper", "no_accents", "suffix_format", "drop_suffix", "typo", "lower_no_punct"])
    if kind == "upper":
        return name.upper(), kind
    if kind == "no_accents":
        return strip_accents(name), kind
    if kind == "suffix_format":
        for a, b in SUFFIX_SWAPS:
            if name.endswith(a):
                return name[: -len(a)] + b, kind
        return name, "identity"
    if kind == "drop_suffix":
        return normalize_name(name).title(), kind
    if kind == "lower_no_punct":
        return strip_accents(name).lower().replace(".", "").replace(",", ""), kind
    if kind == "typo":
        words = name.split()
        # typo in the longest word (usually the distinctive one)
        i = max(range(len(words)), key=lambda k: len(words[k]))
        w = words[i]
        if len(w) > 4:
            j = rng.randrange(1, len(w) - 1)
            w = rng.choice([w[:j] + w[j + 1:], w[:j] + w[j + 1] + w[j] + w[j + 2:], w[:j] + w[j] + w[j:]])
            words[i] = w
        return " ".join(words), kind
    return name, "identity"


def eval_stress(agent: UnderwritingAgent, n: int, seed: int) -> dict:
    rng = random.Random(seed)
    idx = agent.matcher.idx
    ids = sorted(agent.portfolio_ids)
    sample = rng.sample(ids, n)
    out = Counter()
    by_kind: dict[str, Counter] = {}
    examples_wrong = []
    with_hint, hint_kind, hint_wrong = Counter(), {}, []
    shared = sum(1 for c in ids if len({x for n in idx.norms_by_id[c] for x in idx.by_norm[n] if x in agent.portfolio_ids}) > 1)
    for cid in sample:
        raw = rng.choice(sorted(idx.names_by_id[cid]))
        q, kind = perturb(raw, rng)
        # Ground truth for *ambiguity*: is the true name shared by other portfolio ids?
        homonym = len({c for c in idx.by_norm[normalize_name(raw)] if c in agent.portfolio_ids}) > 1
        m = agent.matcher.match(q)
        accepted = set(m.accepted_ids)
        # Second pass: what an underwriter usually also knows -> the client's state.
        mh = agent.matcher.match(q, state_hint=agent.matcher._state.get(cid))
        hint_res = ("resolved_correct" if mh.status == "RESOLVED" and cid in mh.accepted_ids else
                    "ambiguous_contains_truth" if mh.status == "AMBIGUOUS" and cid in mh.accepted_ids else
                    "resolved_wrong" if mh.status == "RESOLVED" else "missed")
        with_hint[hint_res] += 1
        hint_kind.setdefault(kind, Counter())[hint_res] += 1
        if hint_res in ("resolved_wrong", "missed"):
            hint_wrong.append({"query": q, "truth": cid, "state": agent.matcher._state.get(cid), "got": mh.accepted_ids[:5]})
        if m.status == "RESOLVED" and cid in accepted:
            res = "resolved_correct"
        elif m.status == "AMBIGUOUS" and cid in accepted:
            res = "ambiguous_contains_truth" if homonym else "ambiguous_contains_truth_unneeded"
        elif m.status == "RESOLVED":
            res = "resolved_wrong"
            examples_wrong.append({"query": q, "truth": cid, "got": m.accepted_ids})
        elif m.status == "AMBIGUOUS":
            res = "ambiguous_missing_truth"
            examples_wrong.append({"query": q, "truth": cid, "got": m.accepted_ids[:5]})
        else:
            res = "not_found"
            examples_wrong.append({"query": q, "truth": cid, "got": []})
        out[res] += 1
        by_kind.setdefault(kind, Counter())[res] += 1
    good = out["resolved_correct"] + out["ambiguous_contains_truth"]
    return {
        "n": n, "seed": seed, "outcomes": dict(out),
        "truth_recall": round((good + out["ambiguous_contains_truth_unneeded"]) / n, 3),
        "correct_rate": round(good / n, 3),
        "false_resolution_rate": round(out["resolved_wrong"] / n, 3),
        "by_perturbation": {k: {"n": sum(v.values()), "correct": round((v["resolved_correct"] + v["ambiguous_contains_truth"]) / sum(v.values()), 3),
                                "wrong_or_missed": sum(v[x] for x in ("resolved_wrong", "ambiguous_missing_truth", "not_found"))}
                            for k, v in sorted(by_kind.items())},
        "examples_wrong": examples_wrong[:15],
        "portfolio_ids_sharing_a_name_with_another_id": f"{shared}/{len(ids)} ({shared / len(ids):.1%})",
        "with_state_hint": {
            "outcomes": dict(with_hint),
            "exact_resolution_rate": round(with_hint["resolved_correct"] / n, 3),
            "false_resolution_rate": round(with_hint["resolved_wrong"] / n, 3),
            "missed_rate": round(with_hint["missed"] / n, 3),
            "by_perturbation": {k: {"n": sum(v.values()), "exact": round(v["resolved_correct"] / sum(v.values()), 3),
                                    "wrong": v["resolved_wrong"], "missed": v["missed"]} for k, v in sorted(hint_kind.items())},
            "examples_wrong": hint_wrong[:15],
        },
    }


# ----------------------------------------------------------------------------- C. reliability + cost
def projected_cost(profiles: list[UnderwritingProfile], s: Settings) -> dict:
    """Projection for online mode: Tavily per query + Gemini tokens (chars/4 heuristic,
    or measured tokens when the run used the LLM)."""
    rows = []
    for p in profiles:
        if p.trace.llm_calls:
            t_in, t_out = p.trace.llm_tokens_in, p.trace.llm_tokens_out
        else:
            prompt = SYSTEM + "\n".join(evidence_lines(p.entity, p.watchlist, p.portfolio, p.claims, p.web))
            # Deep web lookups would add ~5 snippets/query of ~120 tokens each in online mode.
            planned_q = {"skipped": 0, "light": 1, "deep": 2.5}[p.trace.web_depth] if p.web.depth_reason.find("disabled") < 0 else \
                (2.5 if "deep" in p.web.depth_reason else 1)
            t_in = len(prompt) // 4 + int(planned_q * 5 * 120)
            t_out = 450
            if p.entity.match_method in ("acronym",) or p.entity.status.value == "AMBIGUOUS":
                t_in += 600; t_out += 150  # tie-break call
        q = p.trace.web_queries or ({"skipped": 0, "light": 1, "deep": 2.5}.get(p.trace.web_depth, 0)
                                    if "disabled" not in p.web.depth_reason else (2.5 if "deep" in p.web.depth_reason else 1))
        llm = t_in / 1e6 * s.llm_price_in_per_m + t_out / 1e6 * s.llm_price_out_per_m
        rows.append({"tokens_in": t_in, "tokens_out": t_out, "web_queries": q, "llm_usd": llm,
                     "tavily_usd": q * s.tavily_price_per_query})
    n = max(len(rows), 1)
    llm = sum(r["llm_usd"] for r in rows) / n
    tav = sum(r["tavily_usd"] for r in rows) / n
    return {"avg_tokens_in": round(sum(r["tokens_in"] for r in rows) / n), "avg_tokens_out": round(sum(r["tokens_out"] for r in rows) / n),
            "avg_web_queries": round(sum(r["web_queries"] for r in rows) / n, 2),
            "avg_llm_usd": round(llm, 5), "avg_tavily_usd": round(tav, 5), "avg_total_usd_tavily": round(llm + tav, 5),
            "avg_total_usd_duckduckgo": round(llm, 5), "per_1000_lookups_tavily_usd": round((llm + tav) * 1000, 2),
            "note": "Cache hits cost $0; the short-circuit and ambiguity rules remove web cost for those lookups."}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", action="store_true", help="enable live web search")
    ap.add_argument("--llm", action="store_true", help="enable the LLM (needs GEMINI_API_KEY)")
    ap.add_argument("--stress-n", type=int, default=500)
    ap.add_argument("--batch-n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    golden = json.loads((ROOT / "eval" / "golden_dataset.json").read_text(encoding="utf-8"))
    s = dataclasses.replace(Settings(), as_of_date=date.fromisoformat(golden["as_of_date"]),
                            search_provider=Settings().search_provider if args.web else "none",
                            llm_provider=Settings().llm_provider if args.llm else "none")
    t_init = time.perf_counter()
    agent = UnderwritingAgent(s, cache=NullCache())  # no cache: measure real work
    init_s = round(time.perf_counter() - t_init, 2)
    mode = f"web={'on:' + agent.search.name if args.web else 'off'}, llm={'on' if getattr(agent.llm, 'enabled', False) else 'off'}"
    print(f"mode: {mode}; agent init {init_s}s")

    rows, profiles = eval_golden(agent, golden["cases"])
    gsum = summarize_golden(rows)
    rows2, _ = eval_golden(agent, golden["cases"])
    same = sum(1 for a, b in zip(rows, rows2) if a.get("got_action") == b.get("got_action")
               and a.get("got_ids") == b.get("got_ids") and a.get("confidence") == b.get("confidence"))
    stress = eval_stress(agent, args.stress_n, args.seed)

    # batch throughput on real names (offline web unless --web)
    rng = random.Random(args.seed + 1)
    names = rng.sample(sorted({n for c in agent.portfolio_ids for n in agent.matcher.idx.names_by_id[c]}), args.batch_n)
    t0 = time.perf_counter()
    res = asyncio.run(agent.batch([{"name": n} for n in names], concurrency=s.batch_concurrency))
    bt = time.perf_counter() - t0
    berr = sum(1 for r in res if not isinstance(r, UnderwritingProfile))
    bprof = [r for r in res if isinstance(r, UnderwritingProfile)]
    stage_lat: dict[str, list[float]] = {}
    for p in bprof:
        for st in p.trace.steps:
            stage_lat.setdefault(st.step, []).append(st.latency_ms)

    report = {
        "mode": mode, "as_of_date": golden["as_of_date"], "agent_init_seconds": init_s,
        "golden": gsum, "golden_cases": rows,
        "determinism": {"identical_runs": same, "of": len(rows)},
        "entity_resolution_stress": stress,
        "batch": {"n": len(names), "concurrency": s.batch_concurrency, "seconds": round(bt, 2),
                  "lookups_per_second": round(len(names) / bt, 1), "errors": berr,
                  "status_distribution": dict(Counter(p.entity.status.value for p in bprof)),
                  "action_distribution": dict(Counter(p.recommendation.action.value for p in bprof)),
                  "short_circuits": sum(p.trace.short_circuit for p in bprof),
                  "stage_latency_ms_p50": {k: pct(v, 50) for k, v in sorted(stage_lat.items())},
                  "stage_latency_ms_p95": {k: pct(v, 95) for k, v in sorted(stage_lat.items())}},
        "cost": {"measured_avg_usd_per_lookup": round(sum(p.trace.est_cost_usd for p in profiles) / max(len(profiles), 1), 6),
                 "projected_online": projected_cost(profiles + bprof, s)},
    }
    OUT.mkdir(parents=True, exist_ok=True)
    tag = ("web" if args.web else "offline") + ("_llm" if args.llm else "")
    (OUT / f"report_{tag}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    md = [f"# Evaluation run ({mode})", "", "## Golden set", "", "| metric | value |", "|---|---|"]
    md += [f"| {k} | {v} |" for k, v in gsum.items()]
    md += ["", f"Determinism: {same}/{len(rows)} identical across two runs", "",
           "| id | query | status | action (got / expected) | conf | SC | web | ok |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if "error" in r:
            md.append(f"| {r['id']} | {r['query']} | ERROR | {r['error']} | | | | ❌ |")
            continue
        good = r["status_ok"] and r["ids_ok"] and r.get("action_ok", True) and r["sc_ok"] and not r.get("flags_fn") and not r.get("flags_fp")
        md.append(f"| {r['id']} | {r['query']} | {r['got_status']} | {r['got_action']} / {r['exp_action']} | {r['confidence']} | "
                  f"{r['short_circuit']} | {r['web_depth']} | {'✅' if good else '❌'} |")
    md += ["", "## Entity-resolution stress test", "", f"n={stress['n']} seed={stress['seed']} outcomes={stress['outcomes']}", "",
           f"- truth recall (true id among accepted): **{stress['truth_recall']}**",
           f"- correct (resolved to truth, or ambiguous only when the name is genuinely shared): **{stress['correct_rate']}**",
           f"- false resolution (confidently wrong id): **{stress['false_resolution_rate']}**", "",
           "| perturbation | n | correct | wrong/missed |", "|---|---|---|---|"]
    md += [f"| {k} | {v['n']} | {v['correct']} | {v['wrong_or_missed']} |" for k, v in stress["by_perturbation"].items()]
    h = stress["with_state_hint"]
    md += ["", f"Homonym prevalence: {stress['portfolio_ids_sharing_a_name_with_another_id']} portfolio ClientIds share a normalized name.", "",
           f"With the client's state as hint: exact={h['exact_resolution_rate']} false={h['false_resolution_rate']} missed={h['missed_rate']} outcomes={h['outcomes']}", "",
           "| perturbation | n | exact | wrong | missed |", "|---|---|---|---|---|"]
    md += [f"| {k} | {v['n']} | {v['exact']} | {v['wrong']} | {v['missed']} |" for k, v in h["by_perturbation"].items()]
    md += ["", "## Batch / reliability", "", "```json", json.dumps(report["batch"], indent=2, ensure_ascii=False), "```",
           "", "## Cost", "", "```json", json.dumps(report["cost"], indent=2), "```"]
    (OUT / f"report_{tag}.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md[:40]))
    print(json.dumps({"stress": {k: stress[k] for k in ("truth_recall", "correct_rate", "false_resolution_rate", "portfolio_ids_sharing_a_name_with_another_id")},
                      "stress_hint": {k: v for k, v in stress["with_state_hint"].items() if k != "examples_wrong"},
                      "batch": {k: report["batch"][k] for k in ("lookups_per_second", "errors")}, "cost": report["cost"]}, indent=2))


if __name__ == "__main__":
    main()
