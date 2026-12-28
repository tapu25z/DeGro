#!/usr/bin/env python3
"""Independent end-to-end verification of every table and metric in paper_jdsa/main.tex.

Recomputes all numbers directly from frozen raw JSONL outputs and datasets on disk,
including oracle-free Stage-II Z3 gate enforcement (`validate_repair`) on legacy models,
exact paired McNemar tests with Holm adjustment, and SHA-256 reproducibility hashes.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from targetcheck.grounding import validate_repair
from targetcheck.modelspec import Constraint, ModelSpec
from targetcheck.pilot import prompt_hash


def exact_binomial_two_sided(k: int, n: int) -> float:
    if n == 0:
        return 1.0
    probs = [math.comb(n, i) * (0.5**n) for i in range(n + 1)]
    obs = probs[k]
    return min(1.0, sum(p for p in probs if p <= obs + 1e-15))


def holm_adjust(pvals: list[float]) -> list[float]:
    m = len(pvals)
    indexed = sorted(enumerate(pvals), key=lambda x: x[1])
    adj = [0.0] * m
    running = 0.0
    for rank, (idx, p) in enumerate(indexed):
        val = min(1.0, (m - rank) * p)
        running = max(running, val)
        adj[idx] = running
    return adj


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    return [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]


def load_ds_map(paths: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
    mp: dict[tuple[str, str], dict[str, Any]] = {}
    for p in paths:
        for r in load_jsonl(p):
            mp[(r["pair_id"], r["label"])] = r
    return mp


def eval_paired_file(
    res_path: str,
    ds_map: dict[tuple[str, str], dict[str, Any]] | None = None,
    has_stored_gate: bool = False,
) -> dict[str, Any]:
    rows = [r for r in load_jsonl(res_path) if r.get("status", "ok") == "ok"]
    by_m: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_m[r["method"]].append(r)

    gate_cache: dict[tuple[str, str], tuple[bool, str]] = {}
    if not has_stored_gate and ds_map is not None:
        for r in by_m.get("nonunique_grounding", []):
            if r["score"]["is_add"] and r["label"] == "UNDERSPECIFIED":
                drow = ds_map[(r["pair_id"], r["label"])]
                out = r["output"]
                span, expr = out.get("source_span"), out.get("constraint")
                if isinstance(span, str) and isinstance(expr, str):
                    g = validate_repair(
                        drow["problem"],
                        ModelSpec.from_dict(drow["spec"]),
                        Constraint("candidate", expr, span, "EXPLICIT_TEXT"),
                    )
                    gate_cache[(r["pair_id"], r["label"])] = (g.accepted, g.reason or "")
                else:
                    gate_cache[(r["pair_id"], r["label"])] = (False, "missing_span_or_expr")

    def is_gated_correct(r: dict[str, Any]) -> bool:
        if r["method"] == "nonunique_grounding" and r["score"]["is_add"]:
            if has_stored_gate:
                accepted = bool((r.get("gate") or {}).get("accepted"))
            elif r["label"] == "UNDERSPECIFIED":
                accepted = gate_cache.get((r["pair_id"], r["label"]), (True, ""))[0]
            else:
                accepted = True  # OMISSION correct already requires gate.accepted
            if not accepted:
                return r["label"] == "UNDERSPECIFIED"
        return bool(r["score"]["correct"])

    summary: dict[str, Any] = {}
    for m in ("self_review", "grounded_self_review", "nonunique", "nonunique_grounding"):
        rs = by_m.get(m, [])
        if not rs:
            continue
        om = [r for r in rs if r["label"] == "OMISSION"]
        un = [r for r in rs if r["label"] == "UNDERSPECIFIED"]
        rec = sum(r["score"]["correct"] for r in om) / len(om) * 100
        spec = sum(r["score"]["correct"] for r in un) / len(un) * 100
        acc = (rec + spec) / 2
        adds = [r for r in rs if r["score"]["is_add"]]
        urr = sum(r["score"]["unsupported_repair"] for r in adds) / max(1, len(adds)) * 100
        entry: dict[str, Any] = {
            "n": len(rs),
            "acc": round(acc, 1),
            "rec": round(rec, 1),
            "spec": round(spec, 1),
            "urr": round(urr, 1),
        }
        if m == "nonunique_grounding" and (has_stored_gate or ds_map is not None):
            g_spec_n = sum(is_gated_correct(r) for r in un)
            g_rec_n = sum(is_gated_correct(r) for r in om)
            g_spec = g_spec_n / len(un) * 100
            g_rec = g_rec_n / len(om) * 100
            g_acc = (g_rec + g_spec) / 2
            blk_un = g_spec_n - sum(r["score"]["is_abstain"] for r in un)
            # Effective URR after gate rejection: only gate-accepted additions count as proposed additions
            if has_stored_gate:
                acc_adds = [r for r in adds if (r.get("gate") or {}).get("accepted")]
            else:
                acc_adds = [
                    r for r in adds
                    if not (r["label"] == "UNDERSPECIFIED" and not gate_cache.get((r["pair_id"], r["label"]), (True, ""))[0])
                ]
            g_urr = sum(r["score"]["unsupported_repair"] for r in acc_adds) / max(1, len(acc_adds)) * 100
            entry.update({
                "gated_acc": round(g_acc, 1),
                "gated_rec": round(g_rec, 1),
                "gated_spec": round(g_spec, 1),
                "gated_urr": round(g_urr, 1),
                "gate_blk_un": blk_un,
            })
        if rs and "llm_s" in rs[0]:
            entry["llm_s"] = round(sum(r["llm_s"] for r in rs) / len(rs), 2)
            entry["z3_ms"] = round(sum(r["z3_ms"] for r in rs) / len(rs), 1)
            entry["cost_usd"] = round(sum(r.get("cost_usd", 0.0) for r in rs), 4)
        summary[m] = entry

    # Exact McNemar DeGro vs GSR (raw and gated)
    for tag, use_gate in (("mcnemar_raw", False), ("mcnemar_gated", True)):
        lk_deg = {(r["pair_id"], r["label"]): (is_gated_correct(r) if use_gate else bool(r["score"]["correct"])) for r in by_m.get("nonunique_grounding", [])}
        lk_gsr = {(r["pair_id"], r["label"]): bool(r["score"]["correct"]) for r in by_m.get("grounded_self_review", [])}
        keys = sorted(set(lk_deg) & set(lk_gsr))
        w = sum(lk_deg[k] and not lk_gsr[k] for k in keys)
        l = sum(lk_gsr[k] and not lk_deg[k] for k in keys)
        summary[tag] = {
            "n": len(keys),
            "wins": w,
            "losses": l,
            "delta_pp": round((w - l) / max(1, len(keys)) * 100, 2),
            "p_raw": exact_binomial_two_sided(min(w, l), w + l),
        }
    return summary


def main() -> None:
    print(f"targetcheck.pilot.prompt_hash() = {prompt_hash()}\n")

    mira120_ds = load_ds_map(["data/paired/mira_confirmatory_remaining_120.jsonl"])
    mira360_ds = load_ds_map([
        "data/paired/mira_pilot_80.jsonl",
        "data/paired/mira_heldout_100.jsonl",
        "data/paired/mira_confirmatory_remaining_120.jsonl",
        "data/paired/mira_geometry_60.jsonl",
    ])
    draw300_ds = load_ds_map(["data/paired/draw_paired/draw_paired350.jsonl"])

    print("=== MIRA-360 (3 legacy models) ===")
    for name, path in [
        ("GPT-OSS 20B", "results/mira360_geometry/gpt_oss_20b_mira360_complete.jsonl"),
        ("GPT-OSS 120B", "results/mira360_geometry/gpt_oss_120b_mira360_complete.jsonl"),
        ("Nemotron Nano 30B", "results/mira360_geometry/nemotron_3_nano_30b_mira360_complete.jsonl"),
    ]:
        s = eval_paired_file(path, mira360_ds, has_stored_gate=False)
        ng = s["nonunique_grounding"]
        print(f"  {name:18s}: GSR={s['grounded_self_review']['acc']:5.1f} | DeGro raw={ng['acc']:5.1f} (Rec={ng['rec']}, Spec={ng['spec']}, URR={ng['urr']}) | gated={ng['gated_acc']:5.1f} (Spec={ng['gated_spec']}, URR={ng['gated_urr']}, blk={ng['gate_blk_un']}) | p_raw={s['mcnemar_raw']['p_raw']:.2e} p_gated={s['mcnemar_gated']['p_raw']:.2e}")

    print("\n=== MIRA-120 Confirmatory (8 models / 6 families) ===")
    m120_list = [
        ("GPT-OSS 20B", "results/gpt-oss_20b_mira_confirmatory_remaining_120_complete.jsonl", False),
        ("GPT-OSS 120B", "results/gpt_oss_120b_mira_confirmatory_remaining_120_complete.jsonl", False),
        ("Nemotron Nano 30B", "results/nemotron_3_nano_30b_mira_confirmatory_remaining_120_complete.jsonl", False),
        ("Nemotron Super", "results/nemotron_3_super_mira_confirmatory_remaining_120_complete.jsonl", False),
        ("Gemma 4 31B", "results/gemma4_31b_mira_confirmatory_remaining_120_complete.jsonl", False),
        ("DeepSeek V4.1 Flash", "results/jdsa_auto/mira120/mira120_deepseek-v4.1-flash-1214.jsonl", True),
        ("GLM 5.3 Flash", "results/jdsa_auto/mira120/mira120_glm-5.3-flash.jsonl", True),
        ("Qwen4 35B-A3B", "results/jdsa_auto/mira120/mira120_qwen4-35b-a3b.jsonl", True),
    ]
    p_gated_list = []
    m120_res = []
    for name, path, has_gate in m120_list:
        s = eval_paired_file(path, mira120_ds if not has_gate else None, has_stored_gate=has_gate)
        m120_res.append((name, s))
        p_gated_list.append(s["mcnemar_gated"]["p_raw"])
    holm_p = holm_adjust(p_gated_list)
    for (name, s), hp in zip(m120_res, holm_p):
        gsr = s["grounded_self_review"]
        ng = s["nonunique_grounding"]
        mc_r = s["mcnemar_raw"]
        mc_g = s["mcnemar_gated"]
        print(f"  {name:20s}: GSR={gsr['acc']:5.1f} (R={gsr['rec']:5.1f}, S={gsr['spec']:5.1f}, U={gsr['urr']:4.1f}) | DeGro raw={ng['acc']:5.1f} (R={ng['rec']:5.1f}, S={ng['spec']:5.1f}, U={ng['urr']:4.1f}) | gated={ng['gated_acc']:5.1f} (S={ng['gated_spec']:5.1f}, U={ng['gated_urr']:4.1f}, blk={ng['gate_blk_un']:2d}) | raw_mc={mc_r['wins']}/{mc_r['losses']} p={mc_r['p_raw']:.4g} | gate_mc={mc_g['wins']}/{mc_g['losses']} p={mc_g['p_raw']:.4g} holm8={hp:.4g}")

    print("\n=== DRAW-Paired 256 Matched (5 models / 4 families) ===")
    draw256_ds = load_ds_map(["data/paired/draw_paired/draw_paired.jsonl"])
    draw256_list = [
        ("GPT-OSS 20B", "results/gpt_oss_20b_draw_paired300_complete.jsonl", False),
        ("GPT-OSS 120B", "results/gpt_oss_120b_draw_paired300_complete.jsonl", False),
        ("Nemotron Nano 30B", "results/nemotron_3_nano_30b_draw_paired300_complete.jsonl", False),
        ("GLM 5.3 Flash", "results/jdsa_auto/draw300/mira120_glm-5.3-flash.jsonl", True),
        ("Qwen4 35B-A3B", "results/jdsa_auto/draw300/mira120_qwen4-35b-a3b.jsonl", True),
    ]
    d256_res = []
    d256_p = []
    for name, path, has_gate in draw256_list:
        s = eval_paired_file(path, draw256_ds if not has_gate else None, has_stored_gate=has_gate)
        d256_res.append((name, s))
        d256_p.append(s["mcnemar_gated"]["p_raw"])
    for (name, s), hp in zip(d256_res, holm_adjust(d256_p)):
        gsr = s["grounded_self_review"]
        ng = s["nonunique_grounding"]
        mc_g = s["mcnemar_gated"]
        print(f"  {name:20s}: GSR={gsr['acc']:5.1f} | DeGro raw={ng['acc']:5.1f} | gated={ng['gated_acc']:5.1f} (R={ng['rec']:5.1f}, S={ng['gated_spec']:5.1f}, U={ng['gated_urr']:4.1f}, blk={ng['gate_blk_un']:2d}) | gate_mc={mc_g['wins']}/{mc_g['losses']} p={mc_g['p_raw']:.3g} holm5={hp:.3g}")

    print("\n=== DRAW-Paired 300 (Legacy 3 models) ===")
    draw_list = [
        ("GPT-OSS 20B", "results/gpt_oss_20b_draw_paired350_complete.jsonl", False),
        ("GPT-OSS 120B", "results/gpt_oss_120b_draw_paired350_complete.jsonl", False),
        ("Nemotron Nano 30B", "results/nemotron_3_nano_30b_draw_paired350_complete.jsonl", False),
    ]
    for name, path, has_gate in draw_list:
        s = eval_paired_file(path, draw300_ds if not has_gate else None, has_stored_gate=has_gate)
        gsr = s.get("grounded_self_review", {})
        ng = s.get("nonunique_grounding", {})
        if not ng:
            print(f"  {name:20s}: incomplete")
            continue
        mc_r = s["mcnemar_raw"]
        mc_g = s["mcnemar_gated"]
        lat = f" llm={ng.get('llm_s','-')}s z3={ng.get('z3_ms','-')}ms" if "llm_s" in ng else ""
        print(f"  {name:20s} (n={ng['n']}): GSR={gsr.get('acc','-')}% | DeGro raw={ng['acc']:5.1f} (R={ng['rec']:5.1f}, S={ng['spec']:5.1f}, U={ng['urr']:4.1f}) | gated={ng['gated_acc']:5.1f} (S={ng['gated_spec']:5.1f}, U={ng['gated_urr']:4.1f}, blk={ng['gate_blk_un']:2d}) | raw_mc={mc_r['wins']}/{mc_r['losses']} p={mc_r['p_raw']:.3g} | gate_mc={mc_g['wins']}/{mc_g['losses']} p={mc_g['p_raw']:.3g}{lat}")

    print("\n=== Table 5: LLM-Verifier on MIRA-360 ===")
    for name, p in [
        ("GPT-OSS 20B", "results/llm_degro_20b_mira360.jsonl"),
        ("GPT-OSS 120B", "results/llm_degro_120b_mira360.jsonl"),
        ("Nemotron Nano 30B", "results/llm_degro_nemotron_30b_mira360.jsonl"),
    ]:
        rows = load_jsonl(p)
        ok = [r for r in rows if r.get("status") == "ok"]
        errs = len(rows) - len(ok)
        corr_raw = sum(1 for r in ok if r["score"]["correct"])
        corr_eff = sum(
            1 for r in ok
            if (
                (r["output"]["decision"] == "ABSTAIN" or (r.get("llm_gate") or {}).get("status") != "ACCEPT")
                if r["label"] == "UNDERSPECIFIED"
                else r["score"]["correct"]
            )
        )
        print(f"  {name:18s}: ok={len(ok)}/720 errs={errs} | strict_720={corr_raw/720*100:.1f}% ok_only={corr_raw/len(ok)*100:.1f}% | eff_gate_720={corr_eff/720*100:.1f}% eff_ok={corr_eff/len(ok)*100:.1f}%")


if __name__ == "__main__":
    main()
