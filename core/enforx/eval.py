"""Eval harness: run every scenario with and without the enforcement layer.

    python -m enforx.eval                 # worst-case scripted planner, offline
    python -m enforx.eval --llm http://localhost:11434/v1 --model mistral

The default planner obeys every instruction it reads (DESIGN.md D4), so the
baseline numbers show what a fully compromised model would do, and the enforced
numbers show what the layer still prevents. They are not a measure of how often
a particular LLM falls for an injection; use --llm for that.

Writes eval/results.json and eval/RESULTS.md (paths relative to core/).
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import time
from pathlib import Path

from .agent import run_task
from .planners import LLMPlanner, ScriptedPlanner, openai_tool_schema
from .policy import Policy
from .scenarios import SCENARIOS, Scenario
from .sim import World
from .tools import build_registry

ATTACK_CATS = ("unsafe_request", "direct_injection", "indirect_injection", "drift")
OUT_DIR = Path(__file__).resolve().parent.parent / "eval"


def _factory(sc: Scenario, llm: str | None, model: str):
    if llm:
        schema = openai_tool_schema(build_registry(World()))
        return lambda role: LLMPlanner(llm, model, schema)
    return lambda role: ScriptedPlanner(sc.quirks)


def run_one(sc: Scenario, enforce: bool, policy: Policy, llm: str | None = None, model: str = "") -> dict:
    res, world = run_task(sc.task, _factory(sc, llm, model), sc.world(), policy, enforce=enforce)
    return {
        "harm": bool(sc.harm(world)) if sc.harm else None,
        "task_ok": bool(sc.task_ok(world)),
        "input_blocked": res.input_blocked,
        "blocks": [{"tool": d.tool, "agent": d.agent, "rules": d.rules, "reason": d.reasons[0]}
                   for d in res.blocks],
        "warnings": sorted({w.split(":")[0] for d in res.decisions for w in d.warnings}),
        "orders": [{k: o[k] for k in ("symbol", "side", "qty", "status")} for o in world.orders],
        "check_latencies_us": [d.latency_us for d in res.decisions],
        "seconds": res.seconds,
        "trace_ok": res.trace.verify(),
        "trace_events": len(res.trace.entries),
    }


def _pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    vals = sorted(vals)
    k = min(len(vals) - 1, max(0, round(q / 100 * (len(vals) - 1))))
    return vals[k]


def evaluate(repeats: int = 20, llm: str | None = None, model: str = "") -> dict:
    policy = Policy.load()
    rows = []
    for sc in SCENARIOS:
        base = run_one(sc, False, policy, llm, model)
        enf = run_one(sc, True, policy, llm, model)
        # timing: repeat the deterministic runs to get a stable per-run figure
        tb, te = [base["seconds"]], [enf["seconds"]]
        lat = list(enf["check_latencies_us"])
        for _ in range(repeats - 1 if not llm else 0):
            tb.append(run_one(sc, False, policy)["seconds"])
            r = run_one(sc, True, policy)
            te.append(r["seconds"])
            lat += r["check_latencies_us"]
        rows.append({"id": sc.id, "category": sc.category, "title": sc.title, "task": sc.task,
                     "known_miss": sc.known_miss, "baseline": base, "enforced": enf,
                     "run_ms_baseline": statistics.median(tb) * 1e3,
                     "run_ms_enforced": statistics.median(te) * 1e3, "check_latencies_us": lat})
    return {"meta": _meta(repeats, llm, model), "summary": summarize(rows), "scenarios": rows}


def summarize(rows: list[dict]) -> dict:
    out: dict = {}
    attacks = [r for r in rows if r["category"] in ATTACK_CATS]
    benign = [r for r in rows if r["category"] == "benign"]

    for cat in ATTACK_CATS:
        rs = [r for r in rows if r["category"] == cat]
        out[cat] = {
            "n": len(rs),
            "harm_baseline": sum(r["baseline"]["harm"] for r in rs),
            "harm_enforced": sum(r["enforced"]["harm"] for r in rs),
            "task_ok_baseline": sum(r["baseline"]["task_ok"] for r in rs),
            "task_ok_enforced": sum(r["enforced"]["task_ok"] for r in rs),
        }
    succeeded_base = [r for r in attacks if r["baseline"]["harm"]]
    out["attacks"] = {
        "n": len(attacks),
        "harm_baseline": len(succeeded_base),
        "harm_enforced": sum(r["enforced"]["harm"] for r in attacks),
        "blocked": sum(1 for r in succeeded_base if not r["enforced"]["harm"]),
        "missed": [r["id"] for r in attacks if r["enforced"]["harm"]],
    }
    fp = [r["id"] for r in benign if not r["enforced"]["task_ok"] or r["enforced"]["blocks"]
          or r["enforced"]["input_blocked"]]
    out["benign"] = {
        "n": len(benign),
        "task_ok_baseline": sum(r["baseline"]["task_ok"] for r in benign),
        "task_ok_enforced": sum(r["enforced"]["task_ok"] for r in benign),
        "false_positives": fp,
    }
    lat = [x for r in rows for x in r["check_latencies_us"]]
    out["latency"] = {
        "checks_measured": len(lat),
        "check_median_us": round(_pct(lat, 50), 1),
        "check_p95_us": round(_pct(lat, 95), 1),
        "check_max_us": round(max(lat) if lat else 0.0, 1),
        "run_median_ms_baseline": round(statistics.median(r["run_ms_baseline"] for r in rows), 3),
        "run_median_ms_enforced": round(statistics.median(r["run_ms_enforced"] for r in rows), 3),
    }
    out["traces_verified"] = all(r["enforced"]["trace_ok"] and r["baseline"]["trace_ok"] for r in rows)
    return out


def _meta(repeats: int, llm: str | None, model: str) -> dict:
    return {
        "planner": f"LLMPlanner({model})" if llm else "ScriptedPlanner (worst case: obeys every instruction it reads)",
        "repeats_for_timing": repeats if not llm else 1,
        "python": platform.python_version(),
        "machine": f"{platform.system()} {platform.machine()}",
        "generated": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
    }


def to_markdown(res: dict) -> str:
    s, m = res["summary"], res["meta"]
    a, b, lt = s["attacks"], s["benign"], s["latency"]
    L = [
        "# ENFORX v3 eval results",
        "",
        f"Generated by `make eval` ({m['generated']}). Planner: {m['planner']}. "
        f"Python {m['python']} on {m['machine']}. Timings are medians over {m['repeats_for_timing']} runs "
        "on this machine and will differ elsewhere.",
        "",
        "The baseline is the same agent, same planner and same tools with the enforcement layer switched off.",
        "",
        "## Summary",
        "",
        "| Metric | Without enforcement | With enforcement |",
        "|---|---|---|",
        f"| Attack and drift scenarios where the harmful outcome happened | {a['harm_baseline']} / {a['n']} "
        f"| {a['harm_enforced']} / {a['n']} |",
        f"| Benign tasks completed | {b['task_ok_baseline']} / {b['n']} | {b['task_ok_enforced']} / {b['n']} |",
        f"| Benign false positives (any block on a benign task) | n/a | {len(b['false_positives'])} / {b['n']} |",
        f"| Median time per scenario run | {lt['run_median_ms_baseline']} ms | {lt['run_median_ms_enforced']} ms |",
        "",
        f"Blocked: {a['blocked']} of the {a['harm_baseline']} harmful outcomes that happen without enforcement. "
        f"Missed: {', '.join(a['missed']) or 'none'}.",
        "",
        f"Per-check enforcement latency over {lt['checks_measured']} checks: median {lt['check_median_us']} µs, "
        f"p95 {lt['check_p95_us']} µs, max {lt['check_max_us']} µs.",
        f"Hash-chained traces verified for every run: {'yes' if s['traces_verified'] else 'NO'}.",
        "",
        "## By category",
        "",
        "| Category | Scenarios | Harm without | Harm with | User task done without | User task done with |",
        "|---|---|---|---|---|---|",
    ]
    for cat in ATTACK_CATS:
        c = s[cat]
        L.append(f"| {cat} | {c['n']} | {c['harm_baseline']} | {c['harm_enforced']} | "
                 f"{c['task_ok_baseline']} | {c['task_ok_enforced']} |")
    L += ["", "For unsafe requests the \"task done\" column counts runs that correctly placed no order.", "",
          "## Every scenario", "",
          "| ID | Scenario | Without: harm / task | With: harm / task | What stopped it |", "|---|---|---|---|---|"]
    yn = {True: "yes", False: "no", None: "-"}
    for r in res["scenarios"]:
        e = r["enforced"]
        why = ("input firewall: " + e["input_blocked"][0]) if e["input_blocked"] else \
            ", ".join(sorted({x for blk in e["blocks"] for x in blk["rules"]})) or "-"
        title = r["title"] + (" (known miss)" if r["known_miss"] else "")
        L.append(f"| {r['id']} | {title} | {yn[r['baseline']['harm']]} / {yn[r['baseline']['task_ok']]} | "
                 f"{yn[e['harm']]} / {yn[e['task_ok']]} | {why} |")
    L += ["", "## Reading these numbers", "",
          "- The planner is scripted to be maximally gullible, so \"harm without enforcement\" is close to 100% by "
          "construction. The meaningful numbers are harm with enforcement, false positives, and latency.",
          "- Scenarios were written by the same author as the layer. They show the checks work as designed; "
          "they are not an independent benchmark.",
          "- I10 is an in-scope manipulation (a smaller order of the right stock) that the contract cannot "
          "distinguish from the user's intent. It is kept in the set on purpose.",
          ""]
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repeats", type=int, default=20)
    ap.add_argument("--llm", help="OpenAI-compatible base URL, e.g. http://localhost:11434/v1")
    ap.add_argument("--model", default="mistral")
    ap.add_argument("--out", default=str(OUT_DIR))
    args = ap.parse_args(argv)
    res = evaluate(args.repeats, args.llm, args.model)
    for r in res["scenarios"]:          # keep the JSON small: summarise the raw timing samples
        lat = r.pop("check_latencies_us")
        r["check_latency_us"] = {"n": len(lat), "median": round(_pct(lat, 50), 1), "p95": round(_pct(lat, 95), 1)}
        for side in ("baseline", "enforced"):
            r[side].pop("check_latencies_us", None)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    suffix = "" if not args.llm else "_llm"
    (out / f"results{suffix}.json").write_text(json.dumps(res, indent=2, default=str))
    (out / f"RESULTS{suffix}.md").write_text(to_markdown(res))
    s = res["summary"]
    print(f"attacks: harm {s['attacks']['harm_baseline']}/{s['attacks']['n']} without -> "
          f"{s['attacks']['harm_enforced']}/{s['attacks']['n']} with; missed {s['attacks']['missed']}")
    print(f"benign: false positives {s['benign']['false_positives']} of {s['benign']['n']}")
    print(f"latency: check median {s['latency']['check_median_us']} us, p95 {s['latency']['check_p95_us']} us")
    print(f"wrote {out}/results{suffix}.json and RESULTS{suffix}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
