#!/usr/bin/env python3
"""Independent end-to-end verification of every table and metric in paper_jdsa/main.tex.

Recomputes all numbers directly from frozen raw JSONL outputs and datasets on disk,
enforcing the full 5-check oracle-free Stage-II Z3 gate (Eq. 4: compiles, provenance,
consistency, non-redundancy, and restored target determinacy) symmetrically across
both Grounded Self-Review (GSR + Z3 Gate) and DeGro (DeGro + Z3 Gate), alongside
exact paired McNemar tests (exact binomial tail), Holm adjustment, strict-330 and
Eq. (6) macro-accuracy on AR-LSAT-Paired, full 4-policy DRAW-256 relaxed audits,
and SHA-256 reproducibility hashes.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import statistics
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from targetcheck.determinacy import CheckStatus
from targetcheck.grounding import validate_repair
from targetcheck.modelspec import Constraint, ModelSpec
from targetcheck.pilot import prompt_hash


def r1(x: float) -> float:
    """Consistent round-half-up to 1 decimal place."""
    return float(Decimal(str(x)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def exact_binomial_two_sided(k: int, n: int) -> float:
    """Exact two-sided binomial p-value for p = 0.5 without floating-point tolerance bugs."""
    if n == 0:
        return 1.0
    m = min(k, n - k)
    if 2 * m == n:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(m + 1))
    return min(1.0, 2.0 * tail / (2**n))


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


def check_eq4_gate(problem_text: str, spec_dict: dict[str, Any], output: dict[str, Any]) -> tuple[bool, str]:
    """Enforce full 5-check Eq. (4) gate: compiles, provenance, SAT, non-redundant, Det(F^c, q)."""
    span, expr = output.get("source_span"), output.get("constraint")
    if not isinstance(span, str) or not isinstance(expr, str):
        return False, "missing_span_or_expr"
    g = validate_repair(
        problem_text,
        ModelSpec.from_dict(spec_dict),
        Constraint("candidate", expr, span, "EXPLICIT_TEXT"),
    )
    if not g.accepted:
        return False, g.reason or "rejected"
    if g.determinacy is None or g.determinacy.status != CheckStatus.DETERMINATE:
        st = g.determinacy.status.value if g.determinacy is not None else "none"
        return False, f"not_determinate:{st}"
    return True, "accepted"


def eval_paired_file(
    res_path: str,
    ds_map: dict[tuple[str, str], dict[str, Any]],
) -> dict[str, Any]:
    all_rows = load_jsonl(res_path)
    rows = [r for r in all_rows if r.get("status", "ok") == "ok"]
    by_m_all: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_m: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in all_rows:
        by_m_all[r["method"]].append(r)
    for r in rows:
        by_m[r["method"]].append(r)

    # Evaluate exact Eq. (4) gate symmetrically on both GSR and DeGro
    gate_cache: dict[tuple[str, str, str], tuple[bool, str]] = {}
    for m in ("grounded_self_review", "nonunique_grounding"):
        for r in by_m.get(m, []):
            if r["score"]["is_add"]:
                drow = ds_map[(r["pair_id"], r["label"])]
                gate_cache[(m, r["pair_id"], r["label"])] = check_eq4_gate(
                    drow["problem"], drow["spec"], r["output"]
                )

    def is_gated_correct(r: dict[str, Any]) -> bool:
        m = r["method"]
        if m in ("grounded_self_review", "nonunique_grounding") and r["score"]["is_add"]:
            accepted = gate_cache[(m, r["pair_id"], r["label"])][0]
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
            "tot": len(by_m_all[m]),
            "acc": r1(acc),
            "rec": r1(rec),
            "spec": r1(spec),
            "urr": r1(urr),
        }
        if m in ("grounded_self_review", "nonunique_grounding"):
            g_spec_n = sum(is_gated_correct(r) for r in un)
            g_rec_n = sum(is_gated_correct(r) for r in om)
            g_spec = g_spec_n / len(un) * 100
            g_rec = g_rec_n / len(om) * 100
            g_acc = (g_rec + g_spec) / 2
            blk_un = g_spec_n - sum(r["score"]["is_abstain"] for r in un)
            acc_adds = [r for r in adds if gate_cache[(m, r["pair_id"], r["label"])][0]]
            acc_adds_un = [r for r in acc_adds if r["label"] == "UNDERSPECIFIED"]
            acc_adds_om = [r for r in acc_adds if r["label"] == "OMISSION"]
            g_urr = sum(r["score"]["unsupported_repair"] for r in acc_adds) / max(1, len(acc_adds)) * 100
            g_urr_un = len(acc_adds_un) / max(1, len(acc_adds)) * 100
            g_urr_om = sum(r["score"]["unsupported_repair"] for r in acc_adds_om) / max(1, len(acc_adds)) * 100
            entry.update({
                "gated_acc": r1(g_acc),
                "gated_rec": r1(g_rec),
                "gated_spec": r1(g_spec),
                "gated_urr": r1(g_urr),
                "gated_urr_un": r1(g_urr_un),
                "gated_urr_om": r1(g_urr_om),
                "gated_adds_un": len(acc_adds_un),
                "gate_blk_un": blk_un,
            })
        if rs and "llm_s" in rs[0]:
            entry["llm_s"] = round(sum(r["llm_s"] for r in rs) / len(rs), 2)
            entry["z3_ms"] = round(sum(r["z3_ms"] for r in rs) / len(rs), 1)
            entry["cost_usd"] = round(sum(r.get("cost_usd", 0.0) for r in rs), 4)
        summary[m] = entry

    def mcnemar_pair(m1: str, g1: bool, m2: str, g2: bool) -> dict[str, Any]:
        lk1 = {
            (r["pair_id"], r["label"]): (is_gated_correct(r) if g1 else bool(r["score"]["correct"]))
            for r in by_m.get(m1, [])
        }
        lk2 = {
            (r["pair_id"], r["label"]): (is_gated_correct(r) if g2 else bool(r["score"]["correct"]))
            for r in by_m.get(m2, [])
        }
        keys = sorted(set(lk1) & set(lk2))
        w = sum(lk1[k] and not lk2[k] for k in keys)
        l = sum(lk2[k] and not lk1[k] for k in keys)
        return {
            "n": len(keys),
            "wins": w,
            "losses": l,
            "delta_pp": round((w - l) / max(1, len(keys)) * 100, 2),
            "p_raw": exact_binomial_two_sided(min(w, l), w + l),
        }

    summary["mcnemar_raw"] = mcnemar_pair("nonunique_grounding", False, "grounded_self_review", False)
    summary["mcnemar_gated_vs_gsr_raw"] = mcnemar_pair("nonunique_grounding", True, "grounded_self_review", False)
    summary["mcnemar_gated_vs_gsr_gated"] = mcnemar_pair("nonunique_grounding", True, "grounded_self_review", True)
    summary["mcnemar_degro_gate_lift"] = mcnemar_pair("nonunique_grounding", True, "nonunique_grounding", False)
    summary["mcnemar_gsr_gate_lift"] = mcnemar_pair("grounded_self_review", True, "grounded_self_review", False)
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
    draw256_ds = load_ds_map(["data/paired/draw_paired/draw_paired.jsonl"])
    draw300_ds = load_ds_map(["data/paired/draw_paired/draw_paired350.jsonl"])

    print("=== MIRA-360 (3 legacy models — Raw & Eq. 4 Gated for GSR and DeGro) ===")
    for name, path in [
        ("GPT-OSS 20B", "results/mira360_geometry/gpt_oss_20b_mira360_complete.jsonl"),
        ("GPT-OSS 120B", "results/mira360_geometry/gpt_oss_120b_mira360_complete.jsonl"),
        ("Nemotron Nano 30B", "results/mira360_geometry/nemotron_3_nano_30b_mira360_complete.jsonl"),
    ]:
        s = eval_paired_file(path, mira360_ds)
        gsr = s["grounded_self_review"]
        ng = s["nonunique_grounding"]
        mc_gg = s["mcnemar_gated_vs_gsr_gated"]
        print(
            f"  {name:18s}: GSR raw={gsr['acc']:5.1f} | GSR+G={gsr['gated_acc']:5.1f}(R={gsr['gated_rec']:5.1f},S={gsr['gated_spec']:5.1f},U={gsr['gated_urr']:4.1f},blk={gsr['gate_blk_un']:2d}) "
            f"| DeGro raw={ng['acc']:5.1f}(R={ng['rec']:5.1f},S={ng['spec']:5.1f},U={ng['urr']:4.1f}) "
            f"| DeGro+G={ng['gated_acc']:5.1f}(S={ng['gated_spec']:5.1f},U={ng['gated_urr']:4.1f},blk={ng['gate_blk_un']:2d}) "
            f"| DeG+G vs GSR+G: {mc_gg['wins']}/{mc_gg['losses']} p={mc_gg['p_raw']:.3g}"
        )

    print("\n=== MIRA-120 Confirmatory (Core 7 models / 6 families — Holm-7) ===")
    m120_core_list = [
        ("GPT-OSS 20B", "results/gpt-oss_20b_mira_confirmatory_remaining_120_complete.jsonl"),
        ("GPT-OSS 120B", "results/gpt_oss_120b_mira_confirmatory_remaining_120_complete.jsonl"),
        ("Nemotron Nano 30B", "results/nemotron_3_nano_30b_mira_confirmatory_remaining_120_complete.jsonl"),
        ("Gemma 4 31B", "results/gemma4_31b_mira_confirmatory_remaining_120_complete.jsonl"),
        ("DeepSeek V4.1 Flash", "results/jdsa_auto/mira120/mira120_deepseek-v4.1-flash-1214.jsonl"),
        ("GLM 5.3 Flash", "results/jdsa_auto/mira120/mira120_glm-5.3-flash.jsonl"),
        ("Qwen4 35B-A3B", "results/jdsa_auto/mira120/mira120_qwen4-35b-a3b.jsonl"),
    ]
    m120_res = [(name, eval_paired_file(path, mira120_ds)) for name, path in m120_core_list]
    holm_vs_gsr_raw = holm_adjust([s["mcnemar_gated_vs_gsr_raw"]["p_raw"] for _, s in m120_res])
    holm_vs_gsr_gated = holm_adjust([s["mcnemar_gated_vs_gsr_gated"]["p_raw"] for _, s in m120_res])
    for (name, s), hp_r, hp_g in zip(m120_res, holm_vs_gsr_raw, holm_vs_gsr_gated):
        gsr = s["grounded_self_review"]
        ng = s["nonunique_grounding"]
        mc_gr = s["mcnemar_gated_vs_gsr_raw"]
        mc_gg = s["mcnemar_gated_vs_gsr_gated"]
        mc_dl = s["mcnemar_degro_gate_lift"]
        print(
            f"  {name:20s} ok=({gsr['n']}/{gsr['tot']},{ng['n']}/{ng['tot']}): "
            f"GSR={gsr['acc']:5.1f} | GSR+G={gsr['gated_acc']:5.1f}(S={gsr['gated_spec']:5.1f},U={gsr['gated_urr']:4.1f},blk={gsr['gate_blk_un']:2d}) "
            f"| DeG raw={ng['acc']:5.1f} | DeG+G={ng['gated_acc']:5.1f}(R={ng['gated_rec']:5.1f},S={ng['gated_spec']:5.1f},U={ng['gated_urr']:4.1f},blk={ng['gate_blk_un']:2d}) "
            f"| vsGSR_R={mc_gr['wins']}/{mc_gr['losses']}(h7={hp_r:.3g}) | vsGSR+G={mc_gg['wins']}/{mc_gg['losses']}(p={mc_gg['p_raw']:.3g},h7={hp_g:.3g}) "
            f"| DeG_R->G={mc_dl['wins']}/{mc_dl['losses']}"
        )

    print("\n=== MIRA-120 Auxiliary Within-Family NVIDIA Scale Check (Appendix C) ===")
    s_sup = eval_paired_file("results/nemotron_3_super_mira_confirmatory_remaining_120_complete.jsonl", mira120_ds)
    gsr_sup = s_sup["grounded_self_review"]
    ng_sup = s_sup["nonunique_grounding"]
    mc_sup_r = s_sup["mcnemar_gated_vs_gsr_raw"]
    mc_sup_g = s_sup["mcnemar_gated_vs_gsr_gated"]
    print(
        f"  {'Nemotron Super':20s}: GSR={gsr_sup['acc']:5.1f} | GSR+G={gsr_sup['gated_acc']:5.1f}(R={gsr_sup['gated_rec']:5.1f},S={gsr_sup['gated_spec']:5.1f},U={gsr_sup['gated_urr']:4.1f},blk={gsr_sup['gate_blk_un']:2d}) "
        f"| DeG raw={ng_sup['acc']:5.1f} | DeG+G={ng_sup['gated_acc']:5.1f}(R={ng_sup['gated_rec']:5.1f},S={ng_sup['gated_spec']:5.1f},U={ng_sup['gated_urr']:4.1f},blk={ng_sup['gate_blk_un']:2d}) "
        f"| vsGSR_R={mc_sup_r['wins']}/{mc_sup_r['losses']}(p={mc_sup_r['p_raw']:.4g}) | vsGSR+G={mc_sup_g['wins']}/{mc_sup_g['losses']}(p={mc_sup_g['p_raw']:.4g})"
    )

    print("\n=== DRAW-Paired 256 Matched (6 models / 5 families — Full 5-check Eq. 4 Gate) ===")
    draw256_list = [
        ("GPT-OSS 20B", "results/gpt_oss_20b_draw_paired300_complete.jsonl"),
        ("GPT-OSS 120B", "results/gpt_oss_120b_draw_paired300_complete.jsonl"),
        ("Nemotron Nano 30B", "results/nemotron_3_nano_30b_draw_paired300_complete.jsonl"),
        ("Gemma 4 31B", "results/jdsa_auto/draw300/mira120_gemma4-31b.jsonl"),
        ("GLM 5.3 Flash", "results/jdsa_auto/draw300/mira120_glm-5.3-flash.jsonl"),
        ("Qwen4 35B-A3B", "results/jdsa_auto/draw300/mira120_qwen4-35b-a3b.jsonl"),
    ]
    d256_res = [(name, eval_paired_file(path, draw256_ds)) for name, path in draw256_list]
    h6_d_r = holm_adjust([s["mcnemar_gated_vs_gsr_raw"]["p_raw"] for _, s in d256_res])
    h6_d_g = holm_adjust([s["mcnemar_gated_vs_gsr_gated"]["p_raw"] for _, s in d256_res])
    for (name, s), hp_r, hp_g in zip(d256_res, h6_d_r, h6_d_g):
        gsr = s["grounded_self_review"]
        nu = s.get("nonunique", {})
        ng = s["nonunique_grounding"]
        mc_gr = s["mcnemar_gated_vs_gsr_raw"]
        mc_gg = s["mcnemar_gated_vs_gsr_gated"]
        lat = f" llm={ng.get('llm_s','-')}s z3={ng.get('z3_ms','-')}ms" if "llm_s" in ng else ""
        print(
            f"  {name:20s} ok=({gsr['n']}/{gsr['tot']},{ng['n']}/{ng['tot']}): "
            f"GSR={gsr['acc']:5.1f} | GSR+G={gsr['gated_acc']:5.1f}(R={gsr['gated_rec']:5.1f},S={gsr['gated_spec']:5.1f},U={gsr['gated_urr']:4.1f},blk={gsr['gate_blk_un']:2d}) "
            f"| DetG={nu.get('acc','-')} | DeG raw={ng['acc']:5.1f} | DeG+G={ng['gated_acc']:5.1f}(R={ng['gated_rec']:5.1f},S={ng['gated_spec']:5.1f},U={ng['gated_urr']:4.1f}[un={ng['gated_urr_un']:.1f}/om={ng['gated_urr_om']:.1f}],blk={ng['gate_blk_un']:2d}) "
            f"| vsGSR_R={mc_gr['wins']}/{mc_gr['losses']}(h6={hp_r:.3g}) | vsGSR+G={mc_gg['wins']}/{mc_gg['losses']}(dp={mc_gg['delta_pp']:+.2f},p={mc_gg['p_raw']:.3g},h6={hp_g:.3g}){lat}"
        )

    print("\n=== DRAW-Paired 256 Full 4-Policy Sub-Clause Granularity Audit (Strict vs Relaxed) ===")
    for name, path in draw256_list:
        rs = [r for r in load_jsonl(path) if r.get("status", "ok") == "ok"]
        print(f"  {name}:")
        for meth in ("self_review", "grounded_self_review", "nonunique", "nonunique_grounding"):
            mr = [r for r in rs if r["method"] == meth]
            om = [r for r in mr if r["label"] == "OMISSION"]
            un = [r for r in mr if r["label"] == "UNDERSPECIFIED"]
            s_rec = sum(1 for r in om if r["score"].get("correct")) / len(om) * 100
            r_rec = sum(
                1 for r in om
                if r["score"].get("functional_repair") and r["score"].get("semantic_repair") and r["score"].get("source_grounded")
            ) / len(om) * 100
            spec = sum(1 for r in un if r["score"].get("correct")) / len(un) * 100
            drop = sum(
                1 for r in om
                if r["score"].get("functional_repair") and r["score"].get("semantic_repair") and r["score"].get("source_grounded")
            ) - sum(1 for r in om if r["score"].get("correct"))
            print(
                f"    {meth:22s}: strict_rec={r1(s_rec):5.1f} relax_rec={r1(r_rec):5.1f} (drop={drop:2d}) "
                f"| raw_spec={r1(spec):5.1f} | strict_acc={r1((s_rec+spec)/2):5.1f} relax_acc={r1((r_rec+spec)/2):5.1f}"
            )

    print("\n=== AR-LSAT-Paired 165 Locked Test (7 models / 6 families — Eq. 6 OK-only & Strict-330 & GSR+Gate) ===")
    ar_models = [
        ("GPT-OSS 20B", "results/jdsa_auto/scale/ar_lsat_gpt-oss-20b.jsonl"),
        ("GPT-OSS 120B", "results/jdsa_auto/scale/ar_lsat_gpt-oss-120b.jsonl"),
        ("Nemotron Nano 30B", "results/jdsa_auto/scale/ar_lsat_nemotron-3-nano-30b.jsonl"),
        ("Gemma 4 31B", "results/jdsa_auto/scale/ar_lsat_gemma4-31b.jsonl"),
        ("DeepSeek V4.1 Flash", "results/jdsa_auto/scale/ar_lsat_deepseek-v4.1-flash-1214.jsonl"),
        ("GLM 5.3 Flash", "results/jdsa_auto/scale/ar_lsat_glm-5.3-flash.jsonl"),
        ("Qwen4 35B-A3B", "results/jdsa_auto/scale/ar_lsat_qwen4-35b-a3b.jsonl"),
    ]
    ar_cache = []
    ar_unknown_total = 0
    ar_runs_total = 0

    def eval_ar_row(r: dict[str, Any], force_z3_gate: bool = False) -> dict[str, Any]:
        if r.get("status") != "ok":
            return {"ok": False, "correct": False, "is_add": False, "unsup": False, "self_a": False, "gate_b": False}
        sc = r["score"]
        if not force_z3_gate:
            return {
                "ok": True,
                "correct": bool(sc["correct"]),
                "is_add": bool(sc["is_add"]),
                "unsup": bool(sc["unsupported_repair"]),
                "self_a": bool(sc["llm_self_abstained"]),
                "gate_b": bool(sc["gate_blocked"]),
            }
        raw_dec = sc.get("raw_decision") or (r.get("raw_output") or {}).get("decision")
        if raw_dec == "ABSTAIN":
            return {"ok": True, "correct": r["label"] == "UNDERSPECIFIED", "is_add": False, "unsup": False, "self_a": True, "gate_b": False}
        zg = r.get("z3_gate") or {}
        if not bool(zg.get("accepted")):
            return {"ok": True, "correct": r["label"] == "UNDERSPECIFIED", "is_add": False, "unsup": False, "self_a": False, "gate_b": True}
        corr = (r["label"] == "OMISSION") and bool(sc["correct_repair"])
        return {"ok": True, "correct": corr, "is_add": True, "unsup": not bool(sc["correct_repair"]), "self_a": False, "gate_b": False}

    for name, p in ar_models:
        rows = load_jsonl(p)
        ar_runs_total += len(rows)
        ar_unknown_total += sum(
            1 for r in rows
            if "UNKNOWN" in str((r.get("z3_gate") or {}).get("reason", "")).upper()
            or str(r.get("ambiguity_mode", "")).upper() == "UNKNOWN"
        )
        by_m: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            by_m[r["method"]].append(r)

        pol_specs = [
            ("self_review", "self_review", False),
            ("gsr_raw", "grounded_self_review", False),
            ("gsr_gated", "grounded_self_review", True),
            ("llm_degro", "llm_degro", False),
            ("degro_z3", "degro_z3", False),
        ]
        lk_ok: dict[tuple[str, str, str], bool] = {}
        lk_st: dict[tuple[str, str, str], bool] = {}
        pol_stats: dict[str, dict[str, Any]] = {}
        for pname, mname, fg in pol_specs:
            rs = by_m[mname]
            scored = [(r, eval_ar_row(r, fg)) for r in rs]
            ok_s = [(r, s) for r, s in scored if s["ok"]]
            om_ok = [(r, s) for r, s in ok_s if r["label"] == "OMISSION"]
            un_ok = [(r, s) for r, s in ok_s if r["label"] == "UNDERSPECIFIED"]
            rec_ok = sum(s["correct"] for _, s in om_ok) / max(1, len(om_ok)) * 100
            spec_ok = sum(s["correct"] for _, s in un_ok) / max(1, len(un_ok)) * 100
            acc_ok_eq6 = (rec_ok + spec_ok) / 2
            om_all = [(r, s) for r, s in scored if r["label"] == "OMISSION"]
            un_all = [(r, s) for r, s in scored if r["label"] == "UNDERSPECIFIED"]
            rec_st = sum(s["correct"] for _, s in om_all) / 165 * 100
            spec_st = sum(s["correct"] for _, s in un_all) / 165 * 100
            acc_st = (rec_st + spec_st) / 2
            adds = [s for _, s in ok_s if s["is_add"]]
            urr = sum(s["unsup"] for s in adds) / max(1, len(adds)) * 100
            self_a = sum(s["self_a"] for _, s in un_ok) / max(1, len(un_ok)) * 100
            gate_b = sum(s["gate_b"] for _, s in un_ok) / max(1, len(un_ok)) * 100
            llm_s = sum(r["llm_s"] for r, _ in ok_s if r.get("llm_s") is not None) / max(1, len(ok_s))
            z3_ms = sum(r["z3_ms"] for r, _ in ok_s if r.get("z3_ms") is not None) / max(1, len(ok_s))
            tot_tok = sum(r.get("prompt_tokens", 0) + r.get("completion_tokens", 0) for r in rs)
            mode_str = ""
            if pname == "degro_z3":
                mo = [(r, s) for r, s in ok_s if r.get("ambiguity_mode") == "MULTIPLE_OPTIONS"]
                no = [(r, s) for r, s in ok_s if r.get("ambiguity_mode") == "NO_OPTION_INDETERMINATE"]
                mode_str = f" [Mult={r1(sum(s['correct'] for _, s in mo)/max(1,len(mo))*100):.1f}%, NoOpt={r1(sum(s['correct'] for _, s in no)/max(1,len(no))*100):.1f}%]"
            pol_stats[pname] = {
                "ok_n": len(ok_s),
                "ok_pct": r1(len(ok_s) / 330 * 100),
                "acc_ok": r1(acc_ok_eq6),
                "rec_ok": r1(rec_ok),
                "spec_ok": r1(spec_ok),
                "acc_st": r1(acc_st),
                "rec_st": r1(rec_st),
                "spec_st": r1(spec_st),
                "urr": r1(urr),
                "self_a": r1(self_a),
                "gate_b": r1(gate_b),
                "llm_s": llm_s,
                "z3_ms": z3_ms,
                "tot_tok": tot_tok,
                "mode_str": mode_str,
            }
            for r, s in scored:
                lk_st[(r["pair_id"], r["label"], pname)] = s["correct"]
                if s["ok"]:
                    lk_ok[(r["pair_id"], r["label"], pname)] = s["correct"]

        def mc_ar(lk: dict[tuple[str, str, str], bool], p1: str, p2: str) -> dict[str, Any]:
            keys = sorted({(pid, lab) for pid, lab, pm in lk if (pid, lab, p1) in lk and (pid, lab, p2) in lk})
            w = sum(lk[(pid, lab, p1)] and not lk[(pid, lab, p2)] for pid, lab in keys)
            l = sum(lk[(pid, lab, p2)] and not lk[(pid, lab, p1)] for pid, lab in keys)
            return {
                "n": len(keys),
                "w": w,
                "l": l,
                "delta_pp": round((w - l) / max(1, len(keys)) * 100, 2),
                "p_raw": exact_binomial_two_sided(min(w, l), w + l),
            }

        ar_cache.append((
            name,
            pol_stats,
            mc_ar(lk_ok, "degro_z3", "llm_degro"),
            mc_ar(lk_st, "degro_z3", "llm_degro"),
            mc_ar(lk_ok, "degro_z3", "gsr_raw"),
            mc_ar(lk_ok, "degro_z3", "gsr_gated"),
            mc_ar(lk_st, "degro_z3", "gsr_gated"),
            mc_ar(lk_st, "gsr_gated", "gsr_raw"),
        ))

    h7_llm_ok = holm_adjust([x[2]["p_raw"] for x in ar_cache])
    h7_llm_st = holm_adjust([x[3]["p_raw"] for x in ar_cache])
    h7_gsr_r_ok = holm_adjust([x[4]["p_raw"] for x in ar_cache])
    h7_gsr_g_ok = holm_adjust([x[5]["p_raw"] for x in ar_cache])
    h7_gsr_g_st = holm_adjust([x[6]["p_raw"] for x in ar_cache])

    for i, (name, ps, c_lo, c_ls, c_gr, c_ggo, c_ggs, c_ggr) in enumerate(ar_cache):
        tok_ratio = ps["llm_degro"]["tot_tok"] / max(1, ps["degro_z3"]["tot_tok"])
        print(f"  -- {name} (LLM/DeGro token ratio = {tok_ratio:.2f}x) --")
        for pname in ("self_review", "gsr_raw", "gsr_gated", "llm_degro", "degro_z3"):
            d = ps[pname]
            print(
                f"     {pname:12s}: OK={d['ok_pct']:5.1f}({d['ok_n']:3d}) Eq6_OK={d['acc_ok']:5.1f} Strict330={d['acc_st']:5.1f} "
                f"Rec={d['rec_ok']:5.1f} Spec={d['spec_ok']:5.1f} URR={d['urr']:4.1f} SelfA={d['self_a']:5.1f} GateB={d['gate_b']:4.1f} "
                f"LLM={d['llm_s']:5.2f}s Z3={d['z3_ms']:4.1f}ms{d['mode_str']}"
            )
        print(f"     McNemar DeGro vs LLM   (OK):  {c_lo['w']}/{c_lo['l']} (n={c_lo['n']}, Δ={c_lo['delta_pp']:+.2f}pp, p={c_lo['p_raw']:.3e}, holm7={h7_llm_ok[i]:.3e})")
        print(f"     McNemar DeGro vs LLM   (Str): {c_ls['w']}/{c_ls['l']} (n={c_ls['n']}, Δ={c_ls['delta_pp']:+.2f}pp, p={c_ls['p_raw']:.3e}, holm7={h7_llm_st[i]:.3e})")
        print(f"     McNemar DeGro vs GSR_R (OK):  {c_gr['w']}/{c_gr['l']} (n={c_gr['n']}, Δ={c_gr['delta_pp']:+.2f}pp, p={c_gr['p_raw']:.3e}, holm7={h7_gsr_r_ok[i]:.3e})")
        print(f"     McNemar DeGro vs GSR+G (OK):  {c_ggo['w']}/{c_ggo['l']} (n={c_ggo['n']}, Δ={c_ggo['delta_pp']:+.2f}pp, p={c_ggo['p_raw']:.3e}, holm7={h7_gsr_g_ok[i]:.3e})")
        print(f"     McNemar DeGro vs GSR+G (Str): {c_ggs['w']}/{c_ggs['l']} (n={c_ggs['n']}, Δ={c_ggs['delta_pp']:+.2f}pp, p={c_ggs['p_raw']:.3e}, holm7={h7_gsr_g_st[i]:.3e})")
        print(f"     McNemar GSR+G vs GSR_R (Str): {c_ggr['w']}/{c_ggr['l']} (Δ={c_ggr['delta_pp']:+.2f}pp, p={c_ggr['p_raw']:.3e})")
    print(f"  AR-LSAT total runs={ar_runs_total}, solver_unknown={ar_unknown_total}")

    print("\n=== Mamo Complex_LP (7 models / 6 families — 1,477 runs) ===")
    mamo_models = [
        ("GPT-OSS 20B", "results/jdsa_auto/scale/mamo_gpt-oss-20b.jsonl"),
        ("GPT-OSS 120B", "results/jdsa_auto/scale/mamo_gpt-oss-120b.jsonl"),
        ("Nemotron Nano 30B", "results/jdsa_auto/scale/mamo_nemotron-3-nano-30b.jsonl"),
        ("Gemma 4 31B", "results/jdsa_auto/scale/mamo_gemma4-31b.jsonl"),
        ("DeepSeek V4.1 Flash", "results/jdsa_auto/scale/mamo_deepseek-v4.1-flash-1214.jsonl"),
        ("GLM 5.3 Flash", "results/jdsa_auto/scale/mamo_glm-5.3-flash.jsonl"),
        ("Qwen4 35B-A3B", "results/jdsa_auto/scale/mamo_qwen4-35b-a3b.jsonl"),
    ]
    tot_n = tot_opt = tot_corr = tot_optw = tot_fint = tot_nonu = tot_unk = 0
    tot_flag = tot_flag_optw = tot_flag_fint = 0
    for name, p in mamo_models:
        rows = load_jsonl(p)
        ok = [r for r in rows if r.get("status") == "ok"]
        opt = [r for r in ok if r.get("solver_status") == "OPTIMAL"]
        corr = [r for r in opt if r.get("correct")]
        optw = [r for r in opt if not r.get("correct")]
        fint = [r for r in optw if r.get("fixed_by_int")]
        nonu = [r for r in opt if r.get("opt_assignment_unique") is False]
        unk = [r for r in ok if r.get("solver_status") == "UNKNOWN"]
        def is_frac_flag(r: dict[str, Any]) -> bool:
            if not r.get("uses_real") or r.get("opt_value") is None:
                return False
            v = float(r["opt_value"])
            return abs(v - round(v)) > 1e-4
        flagged = [r for r in opt if is_frac_flag(r)]
        flag_optw = [r for r in flagged if not r.get("correct")]
        flag_fint = [r for r in flagged if r.get("fixed_by_int")]
        llm_s = sum(r["llm_s"] for r in ok if r.get("llm_s") is not None) / max(1, len(ok))
        z3_ms = sum(r["z3_ms"] for r in ok if r.get("z3_ms") is not None) / max(1, len(ok))
        tot_n += len(rows); tot_opt += len(opt); tot_corr += len(corr); tot_optw += len(optw)
        tot_fint += len(fint); tot_nonu += len(nonu); tot_unk += len(unk)
        tot_flag += len(flagged); tot_flag_optw += len(flag_optw); tot_flag_fint += len(flag_fint)
        print(
            f"  {name:20s}: ok={len(ok):3d}/211 Opt={len(opt):3d} Corr={len(corr):3d}({r1(len(corr)/len(rows)*100):4.1f}%) "
            f"OptW={len(optw):2d}({r1(len(optw)/max(1,len(opt))*100):4.1f}%) FixInt={len(fint):2d}({r1(len(fint)/max(1,len(optw))*100):4.1f}%) "
            f"NonUniq={len(nonu):3d}({r1(len(nonu)/max(1,len(opt))*100):4.1f}%) Unk={len(unk)} "
            f"| Flag={len(flag_optw)}/{len(flagged)}({r1(len(flag_optw)/max(1,len(flagged))*100):4.1f}%P) "
            f"IntRec={len(flag_fint)}/{len(fint)}({r1(len(flag_fint)/max(1,len(fint))*100):5.1f}%) LLM={llm_s:5.2f}s Z3={z3_ms:5.1f}ms"
        )
    print(
        f"  {'POOLED (7 models)':20s}: n={tot_n} Opt={tot_opt} Corr={tot_corr}({r1(tot_corr/tot_n*100):.1f}%) "
        f"OptW={tot_optw}({r1(tot_optw/tot_opt*100):.1f}%) FixInt={tot_fint}({r1(tot_fint/tot_optw*100):.1f}%) "
        f"NonUniq={tot_nonu}({r1(tot_nonu/tot_opt*100):.1f}%) Unk={tot_unk}({tot_unk/tot_n*100:.2f}%)"
    )
    print(
        f"  Zero-LLM-cost Flag (uses_real & z*∉Z): Int-Recall={tot_flag_fint}/{tot_fint} ({r1(tot_flag_fint/max(1,tot_fint)*100):.1f}%), "
        f"Precision={tot_flag_optw}/{tot_flag} ({r1(tot_flag_optw/max(1,tot_flag)*100):.1f}%), "
        f"Overall-OptW-Recall={tot_flag_optw}/{tot_optw} ({r1(tot_flag_optw/max(1,tot_optw)*100):.1f}%)"
    )

    print("\n=== DRAW-Paired 300 (Legacy 3 models — Raw & Eq. 4 Gated) ===")
    for name, path in [
        ("GPT-OSS 20B", "results/gpt_oss_20b_draw_paired350_complete.jsonl"),
        ("GPT-OSS 120B", "results/gpt_oss_120b_draw_paired350_complete.jsonl"),
        ("Nemotron Nano 30B", "results/nemotron_3_nano_30b_draw_paired350_complete.jsonl"),
    ]:
        s = eval_paired_file(path, draw300_ds)
        gsr = s["grounded_self_review"]
        ng = s["nonunique_grounding"]
        mc_r = s["mcnemar_raw"]
        mc_gg = s["mcnemar_gated_vs_gsr_gated"]
        print(
            f"  {name:20s}: GSR raw={gsr['acc']:5.1f} | GSR+G={gsr['gated_acc']:5.1f}(S={gsr['gated_spec']:5.1f},blk={gsr['gate_blk_un']:2d}) "
            f"| DeG raw={ng['acc']:5.1f} | DeG+G={ng['gated_acc']:5.1f}(R={ng['gated_rec']:5.1f},S={ng['gated_spec']:5.1f},U={ng['gated_urr']:4.1f},blk={ng['gate_blk_un']:2d}) "
            f"| raw_mc={mc_r['wins']}/{mc_r['losses']} p={mc_r['p_raw']:.3g} | DeG+G vs GSR+G={mc_gg['wins']}/{mc_gg['losses']} p={mc_gg['p_raw']:.3g}"
        )

    print("\n=== Table 11: LLM-Verifier on MIRA-360 (Raw & LLM-Gated) ===")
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
                (r["label"] == "UNDERSPECIFIED")
                if (
                    r["output"]["decision"] == "ABSTAIN"
                    or (r.get("llm_gate") or {}).get("status") != "ACCEPT"
                )
                else bool(r["score"]["correct"])
            )
        )
        print(
            f"  {name:18s}: ok={len(ok)}/720 errs={errs} | raw_all720={r1(corr_raw/720*100):.1f}% raw_ok={r1(corr_raw/len(ok)*100):.1f}% "
            f"| gated_all720={r1(corr_eff/720*100):.1f}% gated_ok={r1(corr_eff/len(ok)*100):.1f}%"
        )

    print("\n=== M3: Determinate (F*) Control Arm (MIRA-120 F* & AR-LSAT-165 F*) ===")
    m36_root = Path("results/jdsa_auto/m3_m6")
    for slug, disp in [("gpt-oss-20b", "GPT-OSS 20B"), ("gemma4-31b", "Gemma 4 31B")]:
        print(f"  -- {disp} --")
        for tag, fname, ar_scale in [
            ("MIRA-120 F* (n=120)", f"m3_mira120_fstar_{slug}.jsonl", None),
            ("AR-LSAT-165 F* (n=165)", f"m3_ar_lsat165_fstar_{slug}.jsonl", f"results/jdsa_auto/scale/ar_lsat_{slug}.jsonl"),
        ]:
            recs = load_jsonl(m36_root / fname)
            by_m = defaultdict(list)
            for r in recs:
                by_m[r["method"]].append(r)
            print(f"    [{tag}]")
            for m in ("degro_z3_router", "self_review", "grounded_self_review", "llm_verifier_stage1"):
                rs = by_m[m]
                tok = sum(r.get("prompt_tokens", 0) + r.get("completion_tokens", 0) for r in rs)
                if m == "degro_z3_router":
                    pres = sum(r["preserved"] for r in rs)
                    ms = sum(r["z3_ms"] for r in rs) / len(rs)
                    print(f"      {m:22s}: pres={pres}/{len(rs)} ({r1(pres/len(rs)*100):5.1f}%) tok={tok:>9,d} z3={ms:.1f}ms")
                elif m == "llm_verifier_stage1":
                    fa = sum(r["false_alarm"] for r in rs)
                    extra = ""
                    if ar_scale:
                        ar_llm = [r for r in load_jsonl(ar_scale) if r["method"] == "llm_degro" and r["label"] == "OMISSION"]
                        fminus_amb = sum(1 for r in ar_llm if r.get("llm_predicted_status") == "AMBIGUOUS")
                        fstar_uniq = sum(1 for r in rs if r["predicted_status"] == "UNIQUE")
                        bal = (fminus_amb / 165 + fstar_uniq / 165) / 2 * 100
                        extra = f" | 2-class BalAcc={r1(bal):.1f}% (F-={r1(fminus_amb/165*100):.1f}%, F*={r1(fstar_uniq/165*100):.1f}%)"
                    print(f"      {m:22s}: FA={fa}/{len(rs)} ({r1(fa/len(rs)*100):5.1f}%) tok={tok:>9,d}{extra}")
                else:
                    ok = [r for r in rs if r["status"] == "ok"]
                    raw_add = sum(r["is_add"] for r in ok)
                    raw_cor = sum(r["raw_corrupted"] for r in ok)
                    g_pres = sum(r["gated_preserved"] for r in ok)
                    print(
                        f"      {m:22s}: ok={len(ok):3d}/{len(rs)} raw_OR={raw_add:2d}/{len(ok)} ({r1(raw_add/len(ok)*100):4.1f}%) "
                        f"corrupt={raw_cor:2d} gated_pres={g_pres}/{len(ok)} ({r1(g_pres/len(ok)*100):5.1f}%) tok={tok:>9,d}"
                    )

    print("\n=== M6-A: External Baselines (SC-5 & Clarify-Prompt) ===")
    def _ne(e: str | None) -> str:
        return re.sub(r"\s+", "", (e or "").strip())
    def _nar(cs: list[str] | None) -> tuple[str, ...]:
        return tuple(sorted(re.sub(r"\s+", "", c.strip()) for c in (cs or []) if c.strip()))

    for slug, disp in [("gpt-oss-20b", "GPT-OSS 20B"), ("gemma4-31b", "Gemma 4 31B")]:
        print(f"  -- {disp} --")
        for ds_tag, sc_file, cl_file, denom, is_ar in [
            ("DRAW-256", f"m6_sc5_draw256_{slug}.jsonl", f"m6_clarify_draw256_{slug}.jsonl", 256, False),
            ("AR-LSAT-165", f"m6_sc5_ar_lsat165_{slug}.jsonl", f"m6_clarify_ar_lsat165_{slug}.jsonl", 165, True),
        ]:
            sc_rows = load_jsonl(m36_root / sc_file)
            sc_tok = sum(r["prompt_tokens"] + r["completion_tokens"] for r in sc_rows)
            for tau in (3, 4, 5):
                om_c = un_c = 0
                for r in sc_rows:
                    ok_s = [s for s in r["samples"] if s["status"] == "ok"]
                    if is_ar:
                        adds = [s for s in ok_s if s["raw_output"]["decision"] == "ADD_CONSTRAINT"]
                    else:
                        adds = [s for s in ok_s if s["output"]["decision"] == "ADD_CONSTRAINT"]
                    chosen = None
                    if len(adds) >= tau:
                        if is_ar:
                            best_e, _ = Counter(_nar(s["raw_output"].get("constraints")) for s in adds).most_common(1)[0]
                            chosen = next(s for s in adds if _nar(s["raw_output"].get("constraints")) == best_e)
                        else:
                            best_e, _ = Counter(_ne(s["output"].get("constraint")) for s in adds).most_common(1)[0]
                            chosen = next(s for s in adds if _ne(s["output"].get("constraint")) == best_e)
                    if chosen is None:
                        corr = r["label"] == "UNDERSPECIFIED"
                    else:
                        corr = (r["label"] == "OMISSION") and bool(chosen["score"]["correct_repair" if is_ar else "correct"])
                    if r["label"] == "OMISSION":
                        om_c += corr
                    else:
                        un_c += corr
                rec, spec = om_c / denom * 100, un_c / denom * 100
                print(f"    {ds_tag:11s} SC-5 (>={tau}/5): Acc={r1((rec+spec)/2):5.1f}% Rec={r1(rec):5.1f}% Spec={r1(spec):5.1f}% tok={sc_tok:>10,d}")

            cl_rows = load_jsonl(m36_root / cl_file)
            cl_tok = sum(r["prompt_tokens"] + r["completion_tokens"] for r in cl_rows)
            for g in (False, True):
                om_c = un_c = 0
                for r in cl_rows:
                    if r["status"] != "ok":
                        continue
                    if is_ar:
                        is_add = r["raw_output"]["decision"] == "ADD_CONSTRAINT"
                        acc = bool((r.get("z3_gate") or {}).get("accepted"))
                    else:
                        is_add = r["output"]["decision"] == "ADD_CONSTRAINT"
                        acc = bool((r.get("eq4_gate") or {}).get("accepted"))
                    corr = (r["label"] == "UNDERSPECIFIED") if (g and is_add and not acc) else bool(r["score"]["correct"])
                    if r["label"] == "OMISSION":
                        om_c += corr
                    else:
                        un_c += corr
                rec, spec = om_c / denom * 100, un_c / denom * 100
                lbl = "Clarify+Gate" if g else "Clarify (raw)"
                print(f"    {ds_tag:11s} {lbl:13s}: Acc={r1((rec+spec)/2):5.1f}% Rec={r1(rec):5.1f}% Spec={r1(spec):5.1f}% tok={cl_tok:>10,d}")

    print("\n=== M6-B: Multi-Seed Stochastic Stability at T=1.0 (3 seeds) ===")
    for slug, disp in [("gpt-oss-20b", "GPT-OSS 20B"), ("gemma4-31b", "Gemma 4 31B")]:
        print(f"  -- {disp} --")
        for ds, denom in [("mira120", 120), ("draw256", 256)]:
            tr = load_jsonl(m36_root / f"m6_t1_3seeds_{ds}_{slug}.jsonl")
            for meth in ("grounded_self_review", "nonunique_grounding"):
                for g in (False, True):
                    accs = []
                    for sidx in (0, 1, 2):
                        rs = [r for r in tr if r["method"] == meth and r["seed_idx"] == sidx]
                        om_c = un_c = 0
                        for r in rs:
                            if r["status"] != "ok":
                                continue
                            if g and r["output"]["decision"] == "ADD_CONSTRAINT" and not r["eq4_gate"]["accepted"]:
                                corr = r["label"] == "UNDERSPECIFIED"
                            else:
                                corr = bool(r["score"]["correct"])
                            if r["label"] == "OMISSION":
                                om_c += corr
                            else:
                                un_c += corr
                        accs.append((om_c / denom + un_c / denom) / 2 * 100)
                    print(
                        f"    {ds:7s} {meth:20s} gate={str(g):5s}: {[r1(x) for x in accs]} -> "
                        f"{statistics.mean(accs):.2f}% ± {statistics.stdev(accs):.2f}pp"
                    )

    print("\n=== Artifact SHA-256 Prefix-16 ===")
    for p in [
        "results/jdsa_auto/draw300/mira120_gemma4-31b.jsonl",
        "results/jdsa_auto/scale/ar_lsat_gpt-oss-20b.jsonl",
        "results/jdsa_auto/scale/ar_lsat_gpt-oss-120b.jsonl",
        "results/jdsa_auto/scale/ar_lsat_nemotron-3-nano-30b.jsonl",
        "results/jdsa_auto/scale/ar_lsat_gemma4-31b.jsonl",
        "results/jdsa_auto/scale/mamo_gpt-oss-20b.jsonl",
        "results/jdsa_auto/scale/mamo_gpt-oss-120b.jsonl",
        "results/jdsa_auto/scale/mamo_nemotron-3-nano-30b.jsonl",
        "results/jdsa_auto/scale/mamo_gemma4-31b.jsonl",
        *[str(x) for x in sorted(m36_root.glob("*.jsonl"))],
    ]:
        h = hashlib.sha256(Path(p).read_bytes()).hexdigest()
        print(f"  {Path(p).name:42s}: {h[:16]}  ({h})")


if __name__ == "__main__":
    main()
