#!/usr/bin/env python3
"""Run frozen MIRA-120 confirmatory 4-method evaluation across enabled Modal models.

Uses the exact frozen `targetcheck.pilot.build_prompt` and `score` protocol so results
compare 1-to-1 with GPT-OSS 20B, GPT-OSS 120B, and Nemotron 3 Nano 30B, yielding a
unified 6-model / 5-family leaderboard for JDSA.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import random
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from targetcheck.grounding import validate_repair
from targetcheck.modelspec import Constraint, ModelSpec
from targetcheck.pilot import build_prompt, parse_decision, prompt_hash, score
from targetcheck.providers import OpenAICompatClient, load_modal_proxy_api_key

Z3_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="z3-mira")
BUDGET_LOCK = threading.Lock()
FOUR_METHODS = ("self_review", "grounded_self_review", "nonunique", "nonunique_grounding")


class BudgetGuard:
    def __init__(self, max_usd: float) -> None:
        self.max_usd = max_usd
        self.spent_usd = 0.0

    def check(self) -> None:
        with BUDGET_LOCK:
            if self.spent_usd >= self.max_usd:
                raise RuntimeError(f"Budget exceeded: ${self.spent_usd:.4f} >= ${self.max_usd:.2f}")

    def record(self, pt: int | None, ct: int | None, pin: float, pout: float) -> float:
        cost = ((pt or 0) / 1e6) * pin + ((ct or 0) / 1e6) * pout
        with BUDGET_LOCK:
            self.spent_usd += cost
        return cost


def z3_score_and_gate(row: dict[str, Any], output: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], float]:
    def _do():
        t0 = time.perf_counter()
        sc = score(row, output)
        gate_info: dict[str, Any] = {"accepted": None, "reason": None}
        if output["decision"] == "ADD_CONSTRAINT":
            span, expr = output.get("source_span"), output.get("constraint")
            if isinstance(span, str) and isinstance(expr, str):
                cand = Constraint("candidate", expr, span, "EXPLICIT_TEXT")
                g = validate_repair(row["problem"], ModelSpec.from_dict(row["spec"]), cand)
                gate_info = {"accepted": g.accepted, "reason": g.reason}
            else:
                gate_info = {"accepted": False, "reason": "missing_span_or_expr"}
        return sc, gate_info, round((time.perf_counter() - t0) * 1000, 1)

    return Z3_EXECUTOR.submit(_do).result()


def run_one(api_key: str, m: dict[str, Any], row: dict[str, Any], method: str, budget: BudgetGuard) -> dict[str, Any]:
    budget.check()
    client = OpenAICompatClient(m["base_url"], api_key, timeout_s=180.0)
    extra = {"reasoning_effort": m["reasoning_effort"]} if m.get("reasoning_effort") else None
    try:
        res = client.chat(
            model=m["model_id"],
            messages=[{"role": "user", "content": build_prompt(method, row)}],
            temperature=m.get("temperature", 0.0),
            max_tokens=m.get("max_tokens", 8192),
            extra_body=extra,
        )
        cost = budget.record(res.prompt_tokens, res.completion_tokens, m["price_in_mtok"], m["price_out_mtok"])
        output = parse_decision(res.content)
        sc, gate_info, z3_ms = z3_score_and_gate(row, output)
        return {
            "status": "ok",
            "model_slug": m["slug"],
            "model": m["model_id"],
            "prompt_hash": prompt_hash(),
            "pair_id": row["pair_id"],
            "family": row["family"],
            "difficulty": row.get("difficulty"),
            "label": row["label"],
            "method": method,
            "output": output,
            "gate": gate_info,
            "score": sc,
            "llm_s": round(res.wall_s, 3),
            "z3_ms": z3_ms,
            "prompt_tokens": res.prompt_tokens or 0,
            "completion_tokens": res.completion_tokens or 0,
            "cost_usd": round(cost, 6),
        }
    except Exception as exc:
        return {
            "status": "error",
            "model_slug": m["slug"],
            "model": m["model_id"],
            "pair_id": row["pair_id"],
            "family": row["family"],
            "label": row["label"],
            "method": method,
            "error": f"{type(exc).__name__}: {exc}",
        }


def exact_binomial_two_sided(k: int, n: int) -> float:
    if n == 0:
        return 1.0
    m = min(k, n - k)
    if 2 * m == n:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(m + 1))
    return min(1.0, 2.0 * tail / (2**n))


def mcnemar_degro_vs_gsr(rows: list[dict[str, Any]], use_gate: bool = False) -> dict[str, Any]:
    def is_correct(r: dict[str, Any]) -> bool:
        if use_gate and r["method"] == "nonunique_grounding" and r["output"]["decision"] == "ADD_CONSTRAINT":
            if not (r.get("gate") or {}).get("accepted"):
                return r["label"] == "UNDERSPECIFIED"
        return bool(r["score"]["correct"])

    lk = {(r["pair_id"], r["label"], r["method"]): is_correct(r) for r in rows if r.get("status") == "ok"}
    keys = sorted({(p, l) for p, l, m in lk if (p, l, "nonunique_grounding") in lk and (p, l, "grounded_self_review") in lk})
    a = sum(lk[(p, l, "nonunique_grounding")] and not lk[(p, l, "grounded_self_review")] for p, l in keys)
    b = sum(lk[(p, l, "grounded_self_review")] and not lk[(p, l, "nonunique_grounding")] for p, l in keys)
    return {
        "n": len(keys),
        "wins": a,
        "losses": b,
        "delta_pp": round((a - b) / max(1, len(keys)) * 100, 2),
        "p_raw": exact_binomial_two_sided(min(a, b), a + b),
    }


def summarize_model(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out = {}
    for meth in FOUR_METHODS:
        mr = [r for r in rows if r["method"] == meth and r.get("status") == "ok"]
        om = [r for r in mr if r["label"] == "OMISSION"]
        un = [r for r in mr if r["label"] == "UNDERSPECIFIED"]
        adds = [r for r in mr if r["score"]["is_add"]]
        unsup = [r for r in adds if r["score"]["unsupported_repair"]]
        # Also compute gate-enforced metrics for nonunique_grounding (DeGro full controller)
        gate_correct = 0
        gate_spec_ok = 0
        gate_blocked_un = 0
        for r in mr:
            blocked = (
                meth == "nonunique_grounding"
                and r["output"]["decision"] == "ADD_CONSTRAINT"
                and not (r.get("gate") or {}).get("accepted")
            )
            if r["label"] == "UNDERSPECIFIED":
                if blocked:
                    gate_blocked_un += 1
                    gate_spec_ok += 1
                    gate_correct += 1
                elif r["score"]["is_abstain"]:
                    gate_spec_ok += 1
                    gate_correct += 1
            else:
                if not blocked and r["score"]["correct"]:
                    gate_correct += 1
        out[meth] = {
            "ok": len(mr),
            "fda": round(sum(r["score"]["correct"] for r in mr) / max(1, len(mr)) * 100, 1),
            "rsr": round(sum(r["score"]["correct_repair"] for r in om) / max(1, len(om)) * 100, 1),
            "car": round(sum(r["score"]["is_abstain"] for r in un) / max(1, len(un)) * 100, 1),
            "ur": round(len(unsup) / max(1, len(adds)) * 100, 1),
            "gate_fda": round(gate_correct / max(1, len(mr)) * 100, 1),
            "gate_car": round(gate_spec_ok / max(1, len(un)) * 100, 1),
            "gate_blocked_un_pct": round(gate_blocked_un / max(1, len(un)) * 100, 1),
            "avg_llm_s": round(sum(r["llm_s"] for r in mr) / max(1, len(mr)), 2),
            "avg_z3_ms": round(sum(r["z3_ms"] for r in mr) / max(1, len(mr)), 1),
            "cost_usd": round(sum(r.get("cost_usd", 0.0) for r in mr), 4),
        }
    out["mcnemar_raw_degro_vs_gsr"] = mcnemar_degro_vs_gsr(rows, use_gate=False)
    out["mcnemar_gated_degro_vs_gsr"] = mcnemar_degro_vs_gsr(rows, use_gate=True)
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path("data/paired/mira_confirmatory_remaining_120.jsonl"))
    parser.add_argument("--models-config", type=Path, default=Path("configs/modal_models.json"))
    parser.add_argument("--out-dir", type=Path, default=Path("results/jdsa_auto/mira120"))
    parser.add_argument("--budget-usd", type=float, default=4.50)
    args = parser.parse_args()

    api_key = load_modal_proxy_api_key(".env")
    models_cfg = json.loads(args.models_config.read_text(encoding="utf-8"))
    models = [m for m in models_cfg["models"] if m.get("enabled") and "PASTE_MODAL_URL" not in str(m.get("base_url", ""))]
    rows = [json.loads(l) for l in args.data.read_text(encoding="utf-8").splitlines() if l.strip()]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    budget = BudgetGuard(args.budget_usd)

    print(f"Loaded {len(rows)} cases ({len(rows)//2} pairs) from {args.data} for {len(models)} Modal models", flush=True)

    def _run_model(m: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        out_path = args.out_dir / f"mira120_{m['slug']}.jsonl"
        cached: dict[tuple[str, str, str], dict[str, Any]] = {}
        if out_path.exists():
            for l in out_path.read_text(encoding="utf-8").splitlines():
                if l.strip():
                    rec = json.loads(l)
                    if rec.get("status") == "ok":
                        cached[(rec["pair_id"], rec["label"], rec["method"])] = rec
        jobs = [
            (row, meth)
            for meth in FOUR_METHODS
            for row in rows
            if (row["pair_id"], row["label"], meth) not in cached
        ]
        print(f"  Model `{m['slug']}`: cached={len(cached)}, todo={len(jobs)}", flush=True)
        if jobs:
            t0 = time.time()
            with concurrent.futures.ThreadPoolExecutor(max_workers=m.get("workers", 6)) as ex:
                futs = [ex.submit(run_one, api_key, m, row, meth, budget) for row, meth in jobs]
                with out_path.open("a", encoding="utf-8") as fout:
                    for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
                        rec = fut.result()
                        if rec.get("status") == "ok":
                            cached[(rec["pair_id"], rec["label"], rec["method"])] = rec
                        fout.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        fout.flush()
                        if idx % 60 == 0 or idx == len(jobs):
                            print(f"    [{m['slug']}] {idx}/{len(jobs)} elapsed={time.time()-t0:.1f}s spent=${budget.spent_usd:.3f}", flush=True)
        latest: dict[tuple[str, str, str], dict[str, Any]] = {}
        for l in out_path.read_text(encoding="utf-8").splitlines():
            if l.strip():
                rec = json.loads(l)
                k = (rec["pair_id"], rec["label"], rec["method"])
                if k not in latest or rec.get("status") == "ok":
                    latest[k] = rec
        ordered = [latest[(row["pair_id"], row["label"], meth)] for meth in FOUR_METHODS for row in rows if (row["pair_id"], row["label"], meth) in latest]
        out_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in ordered) + "\n", encoding="utf-8")
        return m["slug"], ordered

    summary = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(models))) as mex:
        for slug, ordered in mex.map(_run_model, models):
            summary[slug] = summarize_model(ordered)

    (args.out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"\nMIRA-120 Modal evaluation complete! Spent=${budget.spent_usd:.4f}", flush=True)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
