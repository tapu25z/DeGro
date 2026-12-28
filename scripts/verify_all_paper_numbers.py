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

    print("\n=== MIRA-120 Confirmatory (Core 7 models / 6 families — Holm-7) ===")
    m120_core_list = [
        ("GPT-OSS 20B", "results/gpt-oss_20b_mira_confirmatory_remaining_120_complete.jsonl", False),
        ("GPT-OSS 120B", "results/gpt_oss_120b_mira_confirmatory_remaining_120_complete.jsonl", False),
        ("Nemotron Nano 30B", "results/nemotron_3_nano_30b_mira_confirmatory_remaining_120_complete.jsonl", False),
        ("Gemma 4 31B", "results/gemma4_31b_mira_confirmatory_remaining_120_complete.jsonl", False),
        ("DeepSeek V4.1 Flash", "results/jdsa_auto/mira120/mira120_deepseek-v4.1-flash-1214.jsonl", True),
        ("GLM 5.3 Flash", "results/jdsa_auto/mira120/mira120_glm-5.3-flash.jsonl", True),
        ("Qwen4 35B-A3B", "results/jdsa_auto/mira120/mira120_qwen4-35b-a3b.jsonl", True),
    ]
    p_gated_list = []
    m120_res = []
    for name, path, has_gate in m120_core_list:
        s = eval_paired_file(path, mira120_ds if not has_gate else None, has_stored_gate=has_gate)
        m120_res.append((name, s))
        p_gated_list.append(s["mcnemar_gated"]["p_raw"])
    holm_p = holm_adjust(p_gated_list)
    for (name, s), hp in zip(m120_res, holm_p):
        gsr = s["grounded_self_review"]
        ng = s["nonunique_grounding"]
        mc_r = s["mcnemar_raw"]
        mc_g = s["mcnemar_gated"]
        print(f"  {name:20s}: GSR={gsr['acc']:5.1f} (R={gsr['rec']:5.1f}, S={gsr['spec']:5.1f}, U={gsr['urr']:4.1f}) | DeGro raw={ng['acc']:5.1f} (R={ng['rec']:5.1f}, S={ng['spec']:5.1f}, U={ng['urr']:4.1f}) | gated={ng['gated_acc']:5.1f} (S={ng['gated_spec']:5.1f}, U={ng['gated_urr']:4.1f}, blk={ng['gate_blk_un']:2d}) | raw_mc={mc_r['wins']}/{mc_r['losses']} p={mc_r['p_raw']:.4g} | gate_mc={mc_g['wins']}/{mc_g['losses']} p={mc_g['p_raw']:.4g} holm7={hp:.4g}")

    print("\n=== MIRA-120 Auxiliary Within-Family NVIDIA Scale Check (Appendix C) ===")
    s_sup = eval_paired_file("results/nemotron_3_super_mira_confirmatory_remaining_120_complete.jsonl", mira120_ds, has_stored_gate=False)
    gsr_sup = s_sup["grounded_self_review"]
    ng_sup = s_sup["nonunique_grounding"]
    mc_sup = s_sup["mcnemar_gated"]
    print(f"  {'Nemotron Super':20s}: GSR={gsr_sup['acc']:5.1f} (R={gsr_sup['rec']:5.1f}, S={gsr_sup['spec']:5.1f}, U={gsr_sup['urr']:4.1f}) | DeGro raw={ng_sup['acc']:5.1f} (R={ng_sup['rec']:5.1f}, S={ng_sup['spec']:5.1f}, U={ng_sup['urr']:4.1f}) | gated={ng_sup['gated_acc']:5.1f} (S={ng_sup['gated_spec']:5.1f}, U={ng_sup['gated_urr']:4.1f}, blk={ng_sup['gate_blk_un']:2d}) | gate_mc={mc_sup['wins']}/{mc_sup['losses']} p={mc_sup['p_raw']:.4g}")

    print("\n=== DRAW-Paired 256 Matched (6 models / 5 families) ===")
    draw256_ds = load_ds_map(["data/paired/draw_paired/draw_paired.jsonl"])
    draw256_list = [
        ("GPT-OSS 20B", "results/gpt_oss_20b_draw_paired300_complete.jsonl", False),
        ("GPT-OSS 120B", "results/gpt_oss_120b_draw_paired300_complete.jsonl", False),
        ("Nemotron Nano 30B", "results/nemotron_3_nano_30b_draw_paired300_complete.jsonl", False),
        ("Gemma 4 31B", "results/jdsa_auto/draw300/mira120_gemma4-31b.jsonl", True),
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
        nu = s.get("nonunique", {})
        ng = s["nonunique_grounding"]
        mc_g = s["mcnemar_gated"]
        lat = f" llm={ng.get('llm_s','-')}s z3={ng.get('z3_ms','-')}ms" if "llm_s" in ng else ""
        print(
            f"  {name:20s}: GSR={gsr['acc']:5.1f} (R={gsr['rec']:5.1f}, S={gsr['spec']:5.1f}, U={gsr['urr']:4.1f}) "
            f"| DetG={nu.get('acc','-')} | DeGro raw={ng['acc']:5.1f} | gated={ng['gated_acc']:5.1f} "
            f"(R={ng['rec']:5.1f}, S={ng['gated_spec']:5.1f}, U={ng['gated_urr']:4.1f}, blk={ng['gate_blk_un']:2d}) "
            f"| gate_mc={mc_g['wins']}/{mc_g['losses']} p={mc_g['p_raw']:.3g} holm6={hp:.3g}{lat}"
        )
    print("\n=== DRAW-Paired 256 Sub-Clause Granularity Audit (OMISSION) ===")
    for name, path, _ in draw256_list:
        rs = [r for r in load_jsonl(path) if r.get("status", "ok") == "ok" and r["label"] == "OMISSION"]
        out_parts = []
        for meth in ("nonunique", "nonunique_grounding"):
            om = [r for r in rs if r["method"] == meth]
            strict = sum(1 for r in om if r["score"].get("correct"))
            fsem = sum(1 for r in om if r["score"].get("functional_repair") and r["score"].get("semantic_repair") and r["score"].get("source_grounded"))
            out_parts.append(f"{meth}: strict={strict/len(om)*100:5.1f}% fsem+src={fsem/len(om)*100:5.1f}% (drop={fsem-strict})")
        print(f"  {name:20s}: " + " | ".join(out_parts))

    print("\n=== AR-LSAT-Paired 165 Locked Test (7 models / 6 families) ===")
    ar_models = [
        ("GPT-OSS 20B", "results/jdsa_auto/scale/ar_lsat_gpt-oss-20b.jsonl"),
        ("GPT-OSS 120B", "results/jdsa_auto/scale/ar_lsat_gpt-oss-120b.jsonl"),
        ("Nemotron Nano 30B", "results/jdsa_auto/scale/ar_lsat_nemotron-3-nano-30b.jsonl"),
        ("Gemma 4 31B", "results/jdsa_auto/scale/ar_lsat_gemma4-31b.jsonl"),
        ("DeepSeek V4.1 Flash", "results/jdsa_auto/scale/ar_lsat_deepseek-v4.1-flash-1214.jsonl"),
        ("GLM 5.3 Flash", "results/jdsa_auto/scale/ar_lsat_glm-5.3-flash.jsonl"),
        ("Qwen4 35B-A3B", "results/jdsa_auto/scale/ar_lsat_qwen4-35b-a3b.jsonl"),
    ]
    ar_mc_gsr = []
    ar_mc_llm = []
    ar_rows_cache = []
    ar_unknown_total = 0
    ar_runs_total = 0
    for name, p in ar_models:
        rows = load_jsonl(p)
        ar_runs_total += len(rows)
        ar_unknown_total += sum(
            1 for r in rows
            if str((r.get("z3_gate") or {}).get("reason", "")).upper().find("UNKNOWN") >= 0
            or str(r.get("ambiguity_mode", "")).upper() == "UNKNOWN"
        )
        lk = {(r["pair_id"], r["label"], r["method"]): bool(r["score"]["correct"]) for r in rows if r.get("status") == "ok"}
        def mc(m1: str, m2: str) -> dict[str, Any]:
            keys = sorted({(pid, lab) for pid, lab, m in lk if (pid, lab, m1) in lk and (pid, lab, m2) in lk})
            w = sum(lk[(pid, lab, m1)] and not lk[(pid, lab, m2)] for pid, lab in keys)
            l = sum(lk[(pid, lab, m2)] and not lk[(pid, lab, m1)] for pid, lab in keys)
            return {"n": len(keys), "w": w, "l": l, "delta_pp": round((w - l) / max(1, len(keys)) * 100, 2), "p_raw": exact_binomial_two_sided(min(w, l), w + l)}
        c_gsr = mc("degro_z3", "grounded_self_review")
        c_llm = mc("degro_z3", "llm_degro")
        ar_mc_gsr.append(c_gsr)
        ar_mc_llm.append(c_llm)
        ar_rows_cache.append((name, rows, c_gsr, c_llm))
    holm_gsr = holm_adjust([c["p_raw"] for c in ar_mc_gsr])
    holm_llm = holm_adjust([c["p_raw"] for c in ar_mc_llm])
    for (name, rows, c_gsr, c_llm), hp_g, hp_l in zip(ar_rows_cache, holm_gsr, holm_llm):
        print(f"  -- {name} --")
        by_m: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            by_m[r["method"]].append(r)
        for m in ("self_review", "grounded_self_review", "llm_degro", "degro_z3"):
            rs = by_m[m]
            ok = [r for r in rs if r.get("status") == "ok"]
            om = [r for r in ok if r["label"] == "OMISSION"]
            un = [r for r in ok if r["label"] == "UNDERSPECIFIED"]
            adds = [r for r in ok if r["score"]["is_add"]]
            unsup = [r for r in adds if r["score"]["unsupported_repair"]]
            acc = sum(r["score"]["correct"] for r in ok) / max(1, len(ok)) * 100
            rec = sum(r["score"]["correct_repair"] for r in om) / max(1, len(om)) * 100
            spec = sum(r["score"]["is_abstain"] for r in un) / max(1, len(un)) * 100
            urr = len(unsup) / max(1, len(adds)) * 100
            self_a = sum(r["score"]["llm_self_abstained"] for r in un) / max(1, len(un)) * 100
            gate_b = sum(r["score"]["gate_blocked"] for r in un) / max(1, len(un)) * 100
            llm_s = sum(r["llm_s"] for r in ok if r.get("llm_s") is not None) / max(1, len(ok))
            z3_ms = sum(r["z3_ms"] for r in ok if r.get("z3_ms") is not None) / max(1, len(ok))
            # Breakdown by ambiguity_mode on degro_z3
            mode_str = ""
            if m == "degro_z3":
                mo = [r for r in ok if r.get("ambiguity_mode") == "MULTIPLE_OPTIONS"]
                no = [r for r in ok if r.get("ambiguity_mode") == "NO_OPTION_INDETERMINATE"]
                mo_acc = sum(r["score"]["correct"] for r in mo) / max(1, len(mo)) * 100
                no_acc = sum(r["score"]["correct"] for r in no) / max(1, len(no)) * 100
                mode_str = f" [Mult={mo_acc:.1f}%, NoOpt={no_acc:.1f}%]"
            print(f"     {m:22s}: ok={len(ok):3d}/330 Acc={acc:5.1f} Rec={rec:5.1f} Spec={spec:5.1f} URR={urr:4.1f} SelfA={self_a:5.1f} GateB={gate_b:4.1f} LLM={llm_s:5.2f}s Z3={z3_ms:4.1f}ms{mode_str}")
        print(f"     McNemar DeGro vs GSR: {c_gsr['w']}/{c_gsr['l']} (n={c_gsr['n']}, Δ={c_gsr['delta_pp']:+.2f}pp, p={c_gsr['p_raw']:.3g}, holm7={hp_g:.3g})")
        print(f"     McNemar DeGro vs LLM: {c_llm['w']}/{c_llm['l']} (n={c_llm['n']}, Δ={c_llm['delta_pp']:+.2f}pp, p={c_llm['p_raw']:.3g}, holm7={hp_l:.3g})")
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
            f"  {name:20s}: ok={len(ok):3d}/211 Opt={len(opt):3d} Corr={len(corr):3d}({len(corr)/len(rows)*100:4.1f}%) "
            f"OptW={len(optw):2d}({len(optw)/max(1,len(opt))*100:4.1f}%) FixInt={len(fint):2d}({len(fint)/max(1,len(optw))*100:4.1f}%) "
            f"NonUniq={len(nonu):3d}({len(nonu)/max(1,len(opt))*100:4.1f}%) Unk={len(unk)} "
            f"| Flag={len(flag_optw)}/{len(flagged)}({len(flag_optw)/max(1,len(flagged))*100:4.1f}%P) "
            f"IntRec={len(flag_fint)}/{len(fint)}({len(flag_fint)/max(1,len(fint))*100:5.1f}%) LLM={llm_s:5.2f}s Z3={z3_ms:5.1f}ms"
        )
    print(
        f"  {'POOLED (7 models)':20s}: n={tot_n} Opt={tot_opt} Corr={tot_corr}({tot_corr/tot_n*100:.1f}%) "
        f"OptW={tot_optw}({tot_optw/tot_opt*100:.1f}%) FixInt={tot_fint}({tot_fint/tot_optw*100:.1f}%) "
        f"NonUniq={tot_nonu}({tot_nonu/tot_opt*100:.1f}%) Unk={tot_unk}({tot_unk/tot_n*100:.2f}%)"
    )
    print(
        f"  Zero-LLM-cost Flag (uses_real & z*∉Z): Int-Recall={tot_flag_fint}/{tot_fint} ({tot_flag_fint/max(1,tot_fint)*100:.1f}%), "
        f"Precision={tot_flag_optw}/{tot_flag} ({tot_flag_optw/max(1,tot_flag)*100:.1f}%), "
        f"Overall-OptW-Recall={tot_flag_optw}/{tot_optw} ({tot_flag_optw/max(1,tot_optw)*100:.1f}%)"
    )

    print("\n=== New Modal Artifact SHA-256 Prefix-16 ===")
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
    ]:
        h = hashlib.sha256(Path(p).read_bytes()).hexdigest()
        print(f"  {Path(p).name:42s}: {h[:16]}  ({h})")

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
