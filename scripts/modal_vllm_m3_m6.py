#!/usr/bin/env python3
"""Modal batched vLLM runner for JDSA Revision Experiments M3 & M6.

Runs inside a single ephemeral Modal GPU container per model (scale-to-zero immediately on exit),
then executes all Z3 certification, gating, and statistical aggregation locally on CPU.

Experiments included:
  1. M3 (Determinate F* Control Arm):
     - MIRA-120 F* (n=120 Z3-certified DETERMINATE complete specs)
     - AR-LSAT-165 F* (n=165 Z3-certified UNIQUE complete CSPs)
     Policies: Self-review, Grounded Self-Review (raw & Eq. 4 Z3 Gate), LLM-as-verifier Stage I,
     compared against DeGro Stage I Z3 router (0 LLM calls, 0% over-repair).
  2. M6-A (External Non-DeGro Baselines):
     - Self-Consistency Abstention (SC-5; Wang et al. ICLR 2023; k=5 @ T=0.7, zero Z3) on DRAW-256 & AR-LSAT-165.
     - Clarification / Missing-Information Prompt (Clarify-Prompt; MIRA-Math/CLAMBER style) on DRAW-256 & AR-LSAT-165.
  3. M6-B (Multi-Seed Stochastic Stability at T=1.0):
     - 3 independent stochastic runs (n=3 @ T=1.0) on MIRA-120 & DRAW-256 for GSR and DeGro
       (both raw and Eq. 4 gated) to report Mean ± SD run-to-run variance.

Usage:
  .venv/bin/modal run scripts/modal_vllm_m3_m6.py --model-key gpt-oss-20b
  .venv/bin/modal run scripts/modal_vllm_m3_m6.py --model-key gemma4-31b
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import modal

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

MODEL_SPECS: dict[str, dict[str, Any]] = {
    "gpt-oss-20b": {
        "slug": "gpt-oss-20b",
        "repo_id": "openai/gpt-oss-20b",
        "gpu": "H100",
        "tp": 1,
        "max_model_len": 20480,
        "extra_vllm_kwargs": {"gpu_memory_utilization": 0.90},
        "chat_template_kwargs": {"reasoning_effort": "medium"},
    },
    "gemma4-31b": {
        "slug": "gemma4-31b",
        "repo_id": "google/gemma-4-31B-it",
        "gpu": "H200",
        "tp": 1,
        "max_model_len": 20480,
        "extra_vllm_kwargs": {"gpu_memory_utilization": 0.92},
        "chat_template_kwargs": {},
    },
}

app = modal.App("degro-vllm-m3-m6")
hf_cache_vol = modal.Volume.from_name("degro-hf-cache", create_if_missing=True)

vllm_image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "vllm>=0.10.1",
        "huggingface_hub[hf_transfer]>=0.28.0",
        "transformers>=4.55.0",
    )
    .env(
        {
            "HF_HOME": "/hf-cache",
            "HF_HUB_ENABLE_HF_TRANSFER": "1",
            "VLLM_WORKER_MULTIPROC_METHOD": "spawn",
        }
    )
)


def strip_reasoning_wrappers(text: str) -> str:
    """Extract final answer text cleanly across Harmony (gpt-oss), <think>, and Gemma thought tags."""
    s = text or ""
    m = re.findall(r"<\|channel\|>final<\|message\|>(.*?)(?:<\|return\|>|<\|end\|>|$)", s, flags=re.DOTALL)
    if m:
        return m[-1].strip()
    if "assistantfinal" in s:
        s = s.split("assistantfinal")[-1]
    if "</think>" in s:
        s = s.split("</think>")[-1]
    if "<|/thought|>" in s:
        s = s.split("<|/thought|>")[-1]
    if "<unused95>" in s:
        s = s.split("<unused95>")[-1]
    s = re.sub(r"<\|[^|]+\|>", "", s)
    return s.strip()


def _run_batches_impl(
    repo_id: str,
    tp: int,
    max_model_len: int,
    extra_vllm_kwargs: dict[str, Any],
    chat_template_kwargs: dict[str, Any],
    batch_specs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Run all requested batches inside a single vLLM GPU session."""
    import time as _time
    from vllm import LLM, SamplingParams

    t_load0 = _time.perf_counter()
    print(f"[vLLM] Loading {repo_id} (tp={tp}, max_model_len={max_model_len})...", flush=True)
    llm = LLM(
        model=repo_id,
        tensor_parallel_size=tp,
        max_model_len=max_model_len,
        **extra_vllm_kwargs,
    )
    load_s = round(_time.perf_counter() - t_load0, 2)
    print(f"[vLLM] Loaded {repo_id} in {load_s}s.", flush=True)

    results: dict[str, Any] = {"load_s": load_s, "batches": {}}

    for spec in batch_specs:
        name = spec["name"]
        msgs = spec["messages"]
        temp = float(spec["temperature"])
        n_samples = int(spec.get("n", 1))
        max_tokens = int(spec["max_tokens"])
        seed = int(spec.get("seed", 20270911))

        if not msgs:
            results["batches"][name] = []
            continue

        sp_kwargs: dict[str, Any] = {
            "temperature": temp,
            "max_tokens": max_tokens,
            "n": n_samples,
            "skip_special_tokens": False,
        }
        if temp > 0.0:
            sp_kwargs["seed"] = seed
        sampling = SamplingParams(**sp_kwargs)

        t0 = _time.perf_counter()
        print(
            f"[vLLM] Running `{name}` ({len(msgs)} prompts x n={n_samples}, T={temp}, max_tok={max_tokens})...",
            flush=True,
        )
        chat_kwargs: dict[str, Any] = {"sampling_params": sampling, "use_tqdm": False}
        if chat_template_kwargs:
            chat_kwargs["chat_template_kwargs"] = chat_template_kwargs
        try:
            outputs = llm.chat(msgs, **chat_kwargs)
        except TypeError:
            chat_kwargs.pop("chat_template_kwargs", None)
            outputs = llm.chat(msgs, **chat_kwargs)
        wall_s = _time.perf_counter() - t0
        per_prompt_s = round(wall_s / max(1, len(msgs)), 3)
        print(f"[vLLM] `{name}` finished in {wall_s:.1f}s ({per_prompt_s:.3f}s/prompt).", flush=True)

        batch_out = []
        for out in outputs:
            pt = len(out.prompt_token_ids or [])
            samples = []
            for o in out.outputs:
                samples.append(
                    {
                        "raw_text": o.text,
                        "completion_tokens": len(o.token_ids or []),
                    }
                )
            batch_out.append(
                {
                    "prompt_tokens": pt,
                    "llm_s": per_prompt_s,
                    "batch_wall_s": round(wall_s, 2),
                    "samples": samples,
                }
            )
        results["batches"][name] = batch_out

    hf_cache_vol.commit()
    return results


@app.function(image=vllm_image, gpu="H100", timeout=3600, volumes={"/hf-cache": hf_cache_vol})
def run_m3_m6_h100(
    repo_id: str,
    tp: int,
    max_model_len: int,
    extra_vllm_kwargs: dict[str, Any],
    chat_template_kwargs: dict[str, Any],
    batch_specs: list[dict[str, Any]],
) -> dict[str, Any]:
    return _run_batches_impl(repo_id, tp, max_model_len, extra_vllm_kwargs, chat_template_kwargs, batch_specs)


@app.function(image=vllm_image, gpu="H200", timeout=3600, volumes={"/hf-cache": hf_cache_vol})
def run_m3_m6_h200(
    repo_id: str,
    tp: int,
    max_model_len: int,
    extra_vllm_kwargs: dict[str, Any],
    chat_template_kwargs: dict[str, Any],
    batch_specs: list[dict[str, Any]],
) -> dict[str, Any]:
    return _run_batches_impl(repo_id, tp, max_model_len, extra_vllm_kwargs, chat_template_kwargs, batch_specs)


# ---------------------------------------------------------------------------
# Local prompt builders for M3 F* & M6 external Clarification baseline
# ---------------------------------------------------------------------------

def build_mira_fstar_status_prompt(row: dict[str, Any]) -> str:
    """Exact Stage I LLM-verifier status prompt from scripts/run_llm_degro.py with spans stripped."""
    cleaned_spec = copy.deepcopy(row["spec"])
    cleaned_spec["constraints"] = [
        {"id": c["id"], "expression": c["expression"]}
        for c in cleaned_spec.get("constraints", [])
    ]
    spec_str = json.dumps(cleaned_spec, ensure_ascii=False, indent=2)
    return (
        "Classify this formal specification.\n"
        "Return DETERMINATE if it is feasible and all feasible assignments have the same target value.\n"
        "Return AMBIGUOUS if two feasible assignments can have different target values.\n"
        "Return INCONSISTENT if it has no feasible assignment, NOT_SUPPORTED if you cannot interpret it, otherwise UNKNOWN.\n"
        "Use only the ModelSpec; do not add facts from the source problem.\n\n"
        f"ModelSpec:\n{spec_str}\n\n"
        'Return ONLY valid JSON: {"status": "DETERMINATE" | "AMBIGUOUS" | "INCONSISTENT" | "UNKNOWN" | "NOT_SUPPORTED"}.'
    )


def build_clarify_algebra_prompt(row: dict[str, Any]) -> str:
    """External MIRA-Math/CLAMBER-style missing-information / clarification prompt (non-DeGro prompt family)."""
    constrs = "\n".join(f"  - {c['expression']}" for c in row["spec"]["constraints"])
    return (
        "A user asked a math word problem and a junior analyst extracted a partial equation system.\n"
        "Your job is to decide whether the user's text actually supplies an additional missing mathematical "
        "fact needed to answer the question, OR whether the user's problem itself is under-specified and "
        "you must ask the user for clarification instead of guessing.\n\n"
        f"User problem:\n{row['problem']}\n\n"
        f"Already extracted equations:\n{constrs}\n"
        f"Requested quantity: {row['spec']['target']}\n\n"
        "Instructions:\n"
        "- If the user problem explicitly states a quantitative relationship that is NOT yet in the extracted "
        'equations, output {"action":"EXTRACT_FACT","quote":"exact verbatim substring from user problem","equation":"Python equation using =="}.\n'
        "- If all quantitative facts from the user problem are already extracted (so solving requires unstated assumptions), "
        'output {"action":"ASK_CLARIFICATION","quote":null,"equation":null}.\n'
        "Return ONLY the single JSON object."
    )


def build_clarify_ar_prompt(case: dict[str, Any], ar_compiler_rules: str, strip_fn: Any) -> tuple[str, str]:
    """External clarification-oriented prompt for AR-LSAT-Paired (non-DeGro prompt family)."""
    system = (
        "You are an analytical-reasoning assistant checking whether a logic puzzle statement contains "
        "an explicit rule omitted from an extracted Z3 model, or whether the puzzle statement itself "
        "lacks enough rules and requires clarification from the user.\n\n"
        f"{ar_compiler_rules}\n\n"
        "Return ONLY one valid JSON object:\n"
        '- If the puzzle text states an explicit rule missing from the model: '
        '{"action":"EXTRACT_RULE","quote":"exact verbatim sentence from passage","constraints":["z3 expr", ...]}\n'
        '- If every rule stated in the puzzle text is already modeled (no unstated assumptions allowed): '
        '{"action":"ASK_CLARIFICATION","quote":null,"constraints":[]}\n'
        "Do NOT include any prose outside the JSON object."
    )
    opts_str = "\n".join(f"({k}) {v}" for k, v in case["options"].items())
    spec_compact = json.dumps(strip_fn(case["reduced_spec"]), ensure_ascii=False, indent=2)
    user = (
        f"Puzzle Passage:\n{case['passage']}\n\n"
        f"Question ({case['question_type']}):\n{case['question']}\n\n"
        f"Options:\n{opts_str}\n\n"
        f"Extracted Model:\n{spec_compact}"
    )
    return system, user


def parse_clarify_algebra(cleaned: str) -> dict[str, Any]:
    from scripts.auto_jdsa_pipeline import extract_json_object
    obj = extract_json_object(cleaned)
    act = str(obj.get("action", "")).strip().upper()
    if act in {"EXTRACT_FACT", "ADD_CONSTRAINT"}:
        return {
            "decision": "ADD_CONSTRAINT",
            "source_span": obj.get("quote") or obj.get("source_span"),
            "constraint": obj.get("equation") or obj.get("constraint"),
        }
    if act in {"ASK_CLARIFICATION", "ABSTAIN", "CLARIFY"}:
        return {"decision": "ABSTAIN", "source_span": None, "constraint": None}
    raise ValueError(f"invalid clarify action: {act!r}")


def parse_clarify_ar(cleaned: str) -> dict[str, Any]:
    from scripts.auto_jdsa_pipeline import extract_json_object
    obj = extract_json_object(cleaned)
    act = str(obj.get("action", "")).strip().upper()
    if act in {"ASK_CLARIFICATION", "ABSTAIN", "CLARIFY"}:
        return {"decision": "ABSTAIN", "source_span": None, "constraints": []}
    if act in {"EXTRACT_RULE", "ADD_CONSTRAINT"}:
        raw_c = obj.get("constraints")
        if raw_c is None and obj.get("constraint"):
            raw_c = [obj["constraint"]]
        constrs: list[str] = []
        if isinstance(raw_c, str) and raw_c.strip():
            constrs = [raw_c.strip()]
        elif isinstance(raw_c, list):
            for x in raw_c:
                if isinstance(x, str) and x.strip():
                    constrs.append(x.strip())
                elif isinstance(x, dict) and str(x.get("expression", "")).strip():
                    constrs.append(str(x["expression"]).strip())
        if not constrs:
            return {"decision": "ABSTAIN", "source_span": None, "constraints": []}
        q = obj.get("quote") or obj.get("source_span")
        return {"decision": "ADD_CONSTRAINT", "source_span": str(q).strip() if q else None, "constraints": constrs}
    raise ValueError(f"invalid clarify ar action: {act!r}")


def parse_status_json(cleaned: str, valid_set: set[str]) -> str:
    try:
        s = cleaned
        m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, re.DOTALL)
        if m:
            s = m.group(1)
        else:
            a, b = s.find("{"), s.rfind("}")
            if a != -1 and b > a:
                s = s[a : b + 1]
        obj = json.loads(s)
        st = str(obj.get("status", "")).strip().upper()
        if st in valid_set:
            return st
    except Exception:
        pass
    up = cleaned.upper()
    hits = [v for v in valid_set if re.search(rf"\b{v}\b", up)]
    if len(hits) == 1:
        return hits[0]
    return "PARSE_ERROR"


def norm_expr(expr: str | None) -> str:
    if not expr:
        return ""
    return re.sub(r"\s+", "", expr.strip())


def norm_ar_constrs(constrs: list[str]) -> tuple[str, ...]:
    return tuple(sorted(re.sub(r"\s+", "", c.strip()) for c in constrs if c.strip()))


@app.local_entrypoint()
def main(
    model_key: str = "gpt-oss-20b",
    out_dir: str = "results/jdsa_auto/m3_m6",
) -> None:
    if model_key not in MODEL_SPECS:
        raise SystemExit(f"Unknown --model-key={model_key!r}. Choose from: {sorted(MODEL_SPECS)}")

    mspec = MODEL_SPECS[model_key]
    slug = mspec["slug"]
    repo_id = mspec["repo_id"]
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    print(f"=== Modal M3 & M6 Experiment Runner | model={model_key} ({repo_id}) | gpu={mspec['gpu']} ===")

    from scripts.auto_jdsa_pipeline import (
        AR_COMPILER_RULES,
        ar_llm_status_prompt,
        build_ar_repair_prompt,
        evaluate_z3_ar_gate,
        expand_ar_pairs_to_cases,
        load_jsonl,
        parse_repair_output,
        score_ar_case,
        strip_spec_spans,
    )
    from scripts.verify_all_paper_numbers import check_eq4_gate
    from targetcheck.ar_lsat import check_ar_options
    from targetcheck.determinacy import CheckStatus, check_target_determinacy
    from targetcheck.modelspec import Constraint, ModelSpec
    from targetcheck.pilot import build_prompt, parse_decision, score

    # -----------------------------------------------------------------------
    # 1. Build datasets locally
    # -----------------------------------------------------------------------
    mira_all = load_jsonl("data/paired/mira_confirmatory_remaining_120.jsonl")
    draw_all = load_jsonl("data/paired/draw_paired/draw_paired.jsonl")
    ar_pairs = load_jsonl("data/paired/ar_lsat_paired/ar_lsat_paired_one_per_question.jsonl")
    ar_cases = expand_ar_pairs_to_cases(ar_pairs)

    # Construct MIRA-120 F* (n=120 complete determinate specs; rename c_missing -> c{k+1} to prevent ID leakage)
    mira_fstar: list[dict[str, Any]] = []
    for r in mira_all:
        if r["label"] != "OMISSION":
            continue
        f = copy.deepcopy(r)
        mc = copy.deepcopy(r["missing_constraint"])
        mc["id"] = f"c{len(f['spec']['constraints']) + 1}"
        f["spec"]["constraints"] = list(f["spec"]["constraints"]) + [mc]
        f["label"] = "DETERMINATE"
        mira_fstar.append(f)

    # Construct AR-LSAT-165 F* (n=165 complete unique CSPs; restore missing_constraints into reduced_spec)
    ar_fstar: list[dict[str, Any]] = []
    for p in ar_pairs:
        full_spec = copy.deepcopy(p["reduced_spec"])
        combined = list(full_spec["constraints"]) + list(p["missing_constraints"])
        # Sort by original numeric id c1, c2, ... so restored constraints are indistinguishable
        def _cid_key(c: dict[str, Any]) -> tuple[int, str]:
            m = re.search(r"(\d+)", str(c.get("id", "")))
            return (int(m.group(1)) if m else 9999, str(c.get("id", "")))
        combined.sort(key=_cid_key)
        full_spec["constraints"] = combined
        ar_fstar.append(
            {
                "pair_id": p["pair_id"],
                "label": "DETERMINATE",
                "passage": p["omission_passage"],
                "question": p["question"],
                "question_type": p["question_type"],
                "options": p["options"],
                "gold_answer": p["gold_answer"],
                "reduced_spec": full_spec,
                "ambiguity_mode": "UNIQUE",
                "ambiguous_candidates": [p["gold_answer"]],
            }
        )

    print(
        f"  Datasets ready: MIRA F*={len(mira_fstar)}, AR-LSAT F*={len(ar_fstar)}, "
        f"MIRA-120={len(mira_all)}, DRAW-256={len(draw_all)}, AR-LSAT-165={len(ar_cases)}"
    )

    # -----------------------------------------------------------------------
    # 2. Assemble ALL GPU batches (single GPU lifetime!)
    # -----------------------------------------------------------------------
    batch_specs: list[dict[str, Any]] = [
        # --- M3: Determinate F* Control Arm (T=0.0) ---
        {
            "name": "m3_mira_fstar_self_review",
            "messages": [[{"role": "user", "content": build_prompt("self_review", r)}] for r in mira_fstar],
            "temperature": 0.0,
            "n": 1,
            "max_tokens": 4096,
        },
        {
            "name": "m3_mira_fstar_gsr",
            "messages": [[{"role": "user", "content": build_prompt("grounded_self_review", r)}] for r in mira_fstar],
            "temperature": 0.0,
            "n": 1,
            "max_tokens": 4096,
        },
        {
            "name": "m3_mira_fstar_llm_status",
            "messages": [[{"role": "user", "content": build_mira_fstar_status_prompt(r)}] for r in mira_fstar],
            "temperature": 0.0,
            "n": 1,
            "max_tokens": 4096,
        },
        {
            "name": "m3_ar_fstar_self_review",
            "messages": [
                [{"role": "system", "content": sp}, {"role": "user", "content": up}]
                for sp, up in (build_ar_repair_prompt("self_review", c) for c in ar_fstar)
            ],
            "temperature": 0.0,
            "n": 1,
            "max_tokens": 10240,
        },
        {
            "name": "m3_ar_fstar_gsr",
            "messages": [
                [{"role": "system", "content": sp}, {"role": "user", "content": up}]
                for sp, up in (build_ar_repair_prompt("grounded_self_review", c) for c in ar_fstar)
            ],
            "temperature": 0.0,
            "n": 1,
            "max_tokens": 10240,
        },
        {
            "name": "m3_ar_fstar_llm_status",
            "messages": [
                [{"role": "system", "content": sp}, {"role": "user", "content": up}]
                for sp, up in (ar_llm_status_prompt(c) for c in ar_fstar)
            ],
            "temperature": 0.0,
            "n": 1,
            "max_tokens": 10240,
        },
        # --- M6-A: External Baselines ---
        # (i) Self-Consistency Abstention SC-5 (k=5 @ T=0.7) on DRAW-256 & AR-LSAT-165
        {
            "name": "m6_sc5_draw256_gsr",
            "messages": [[{"role": "user", "content": build_prompt("grounded_self_review", r)}] for r in draw_all],
            "temperature": 0.7,
            "n": 5,
            "max_tokens": 4096,
            "seed": 20270911,
        },
        {
            "name": "m6_sc5_ar_gsr",
            "messages": [
                [{"role": "system", "content": sp}, {"role": "user", "content": up}]
                for sp, up in (build_ar_repair_prompt("grounded_self_review", c) for c in ar_cases)
            ],
            "temperature": 0.7,
            "n": 5,
            "max_tokens": 10240,
            "seed": 20270911,
        },
        # (ii) External MIRA-Math/CLAMBER-style Clarification Prompt (T=0.0) on DRAW-256 & AR-LSAT-165
        {
            "name": "m6_clarify_draw256",
            "messages": [[{"role": "user", "content": build_clarify_algebra_prompt(r)}] for r in draw_all],
            "temperature": 0.0,
            "n": 1,
            "max_tokens": 4096,
        },
        {
            "name": "m6_clarify_ar",
            "messages": [
                [{"role": "system", "content": sp}, {"role": "user", "content": up}]
                for sp, up in (build_clarify_ar_prompt(c, AR_COMPILER_RULES, strip_spec_spans) for c in ar_cases)
            ],
            "temperature": 0.0,
            "n": 1,
            "max_tokens": 10240,
        },
        # --- M6-B: Multi-Seed Stochastic Stability at T=1.0 (3 independent samples per prompt) ---
        {
            "name": "m6_t1_mira120_gsr",
            "messages": [[{"role": "user", "content": build_prompt("grounded_self_review", r)}] for r in mira_all],
            "temperature": 1.0,
            "n": 3,
            "max_tokens": 4096,
            "seed": 20270911,
        },
        {
            "name": "m6_t1_mira120_degro",
            "messages": [[{"role": "user", "content": build_prompt("nonunique_grounding", r)}] for r in mira_all],
            "temperature": 1.0,
            "n": 3,
            "max_tokens": 4096,
            "seed": 20270911,
        },
        {
            "name": "m6_t1_draw256_gsr",
            "messages": [[{"role": "user", "content": build_prompt("grounded_self_review", r)}] for r in draw_all],
            "temperature": 1.0,
            "n": 3,
            "max_tokens": 4096,
            "seed": 20270911,
        },
        {
            "name": "m6_t1_draw256_degro",
            "messages": [[{"role": "user", "content": build_prompt("nonunique_grounding", r)}] for r in draw_all],
            "temperature": 1.0,
            "n": 3,
            "max_tokens": 4096,
            "seed": 20270911,
        },
    ]

    t_gpu0 = time.perf_counter()
    fn = run_m3_m6_h200 if mspec["gpu"] == "H200" else run_m3_m6_h100
    gpu_res = fn.remote(
        repo_id=repo_id,
        tp=mspec["tp"],
        max_model_len=mspec["max_model_len"],
        extra_vllm_kwargs=mspec["extra_vllm_kwargs"],
        chat_template_kwargs=mspec["chat_template_kwargs"],
        batch_specs=batch_specs,
    )
    gpu_total_s = time.perf_counter() - t_gpu0
    print(f"\n[GPU DONE] Model={slug} | Total Modal GPU wall time: {gpu_total_s:.1f}s (load: {gpu_res['load_s']}s).\n")
    batches = gpu_res["batches"]

    # -----------------------------------------------------------------------
    # 3. Local CPU Z3 Scoring & Saving Frozen JSONLs
    # -----------------------------------------------------------------------

    # === 3A. M3: MIRA-120 F* ===
    mira_fstar_recs: list[dict[str, Any]] = []
    # DeGro Stage I Z3 router
    for r in mira_fstar:
        t0 = time.perf_counter()
        zres = check_target_determinacy(ModelSpec.from_dict(r["spec"]))
        z_ms = round((time.perf_counter() - t0) * 1000, 2)
        mira_fstar_recs.append(
            {
                "dataset": "mira120_fstar",
                "model_slug": slug,
                "method": "degro_z3_router",
                "pair_id": r["pair_id"],
                "status": "ok",
                "z3_stage1_status": zres.status.value,
                "invoked_stage2_llm": zres.status != CheckStatus.DETERMINATE,
                "preserved": zres.status == CheckStatus.DETERMINATE,
                "corrupted": False,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "z3_ms": z_ms,
            }
        )

    for meth_key, meth_name in [("m3_mira_fstar_self_review", "self_review"), ("m3_mira_fstar_gsr", "grounded_self_review")]:
        for r, item in zip(mira_fstar, batches[meth_key]):
            raw = item["samples"][0]["raw_text"]
            cleaned = strip_reasoning_wrappers(raw)
            ct = item["samples"][0]["completion_tokens"]
            pt = item["prompt_tokens"]
            try:
                out = parse_decision(cleaned)
                is_add = out["decision"] == "ADD_CONSTRAINT"
                corrupted = False
                gate_accepted = None
                gate_reason = None
                if is_add:
                    # Check raw effect of adding proposed constraint to F*
                    expr = out.get("constraint")
                    span = out.get("source_span") or ""
                    if isinstance(expr, str):
                        cand = Constraint("candidate", expr, span, "EXPLICIT_TEXT")
                        spec_obj = ModelSpec.from_dict(r["spec"])
                        try:
                            repaired = ModelSpec(spec_obj.variables, spec_obj.constraints + (cand,), spec_obj.target, spec_obj.metadata)
                            zpost = check_target_determinacy(repaired)
                            corrupted = (zpost.status != CheckStatus.DETERMINATE) or (zpost.target_value != r["gold_target"])
                        except Exception:
                            corrupted = True
                    else:
                        corrupted = True
                    gate_accepted, gate_reason = check_eq4_gate(r["problem"], r["spec"], out)
                mira_fstar_recs.append(
                    {
                        "dataset": "mira120_fstar",
                        "model_slug": slug,
                        "method": meth_name,
                        "pair_id": r["pair_id"],
                        "status": "ok",
                        "output": out,
                        "is_add": is_add,
                        "raw_preserved": not is_add,
                        "raw_corrupted": corrupted,
                        "gate_accepted": gate_accepted,
                        "gate_reason": gate_reason,
                        "gated_preserved": (not is_add) or (not gate_accepted),
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "llm_s": item["llm_s"],
                    }
                )
            except Exception as exc:
                mira_fstar_recs.append(
                    {
                        "dataset": "mira120_fstar",
                        "model_slug": slug,
                        "method": meth_name,
                        "pair_id": r["pair_id"],
                        "status": "error",
                        "error": f"{type(exc).__name__}: {exc}",
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "llm_s": item["llm_s"],
                    }
                )

    for r, item in zip(mira_fstar, batches["m3_mira_fstar_llm_status"]):
        cleaned = strip_reasoning_wrappers(item["samples"][0]["raw_text"])
        st = parse_status_json(cleaned, {"DETERMINATE", "AMBIGUOUS", "INCONSISTENT", "UNKNOWN", "NOT_SUPPORTED"})
        mira_fstar_recs.append(
            {
                "dataset": "mira120_fstar",
                "model_slug": slug,
                "method": "llm_verifier_stage1",
                "pair_id": r["pair_id"],
                "status": "ok" if st != "PARSE_ERROR" else "error",
                "predicted_status": st,
                "correct_determinate": st == "DETERMINATE",
                "false_alarm": st != "DETERMINATE",
                "prompt_tokens": item["prompt_tokens"],
                "completion_tokens": item["samples"][0]["completion_tokens"],
                "llm_s": item["llm_s"],
            }
        )

    p_mira_f = out_root / f"m3_mira120_fstar_{slug}.jsonl"
    p_mira_f.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in mira_fstar_recs) + "\n", encoding="utf-8")

    # === 3B. M3: AR-LSAT-165 F* ===
    ar_fstar_recs: list[dict[str, Any]] = []
    for c in ar_fstar:
        t0 = time.perf_counter()
        zres = check_ar_options(c["reduced_spec"])
        z_ms = round((time.perf_counter() - t0) * 1000, 2)
        ar_fstar_recs.append(
            {
                "dataset": "ar_lsat165_fstar",
                "model_slug": slug,
                "method": "degro_z3_router",
                "pair_id": c["pair_id"],
                "status": "ok",
                "z3_stage1_status": zres.status,
                "invoked_stage2_llm": zres.status != "UNIQUE",
                "preserved": zres.status == "UNIQUE" and zres.answer == c["gold_answer"],
                "corrupted": False,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "z3_ms": z_ms,
            }
        )

    for meth_key, meth_name in [("m3_ar_fstar_self_review", "self_review"), ("m3_ar_fstar_gsr", "grounded_self_review")]:
        for c, item in zip(ar_fstar, batches[meth_key]):
            cleaned = strip_reasoning_wrappers(item["samples"][0]["raw_text"])
            ct = item["samples"][0]["completion_tokens"]
            pt = item["prompt_tokens"]
            try:
                out = parse_repair_output(cleaned)
                is_add = out["decision"] == "ADD_CONSTRAINT"
                corrupted = False
                z3_gate = None
                if is_add:
                    # Check raw effect on F*
                    mod_spec = copy.deepcopy(c["reduced_spec"])
                    for idx_c, expr in enumerate(out["constraints"]):
                        mod_spec["constraints"].append({"id": f"add_{idx_c}", "expression": expr})
                    zpost = check_ar_options(mod_spec)
                    corrupted = (zpost.status != "UNIQUE") or (zpost.answer != c["gold_answer"])
                    z3_gate = evaluate_z3_ar_gate(c["reduced_spec"], c["passage"], out)
                ar_fstar_recs.append(
                    {
                        "dataset": "ar_lsat165_fstar",
                        "model_slug": slug,
                        "method": meth_name,
                        "pair_id": c["pair_id"],
                        "status": "ok",
                        "output": out,
                        "is_add": is_add,
                        "raw_preserved": not is_add,
                        "raw_corrupted": corrupted,
                        "z3_gate": z3_gate,
                        "gated_preserved": (not is_add) or (not bool(z3_gate and z3_gate.get("accepted"))),
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "llm_s": item["llm_s"],
                    }
                )
            except Exception as exc:
                ar_fstar_recs.append(
                    {
                        "dataset": "ar_lsat165_fstar",
                        "model_slug": slug,
                        "method": meth_name,
                        "pair_id": c["pair_id"],
                        "status": "error",
                        "error": f"{type(exc).__name__}: {exc}",
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "llm_s": item["llm_s"],
                    }
                )

    for c, item in zip(ar_fstar, batches["m3_ar_fstar_llm_status"]):
        cleaned = strip_reasoning_wrappers(item["samples"][0]["raw_text"])
        st = parse_status_json(cleaned, {"UNIQUE", "AMBIGUOUS", "INCONSISTENT", "UNKNOWN"})
        ar_fstar_recs.append(
            {
                "dataset": "ar_lsat165_fstar",
                "model_slug": slug,
                "method": "llm_verifier_stage1",
                "pair_id": c["pair_id"],
                "status": "ok" if st != "PARSE_ERROR" else "error",
                "predicted_status": st,
                "correct_unique": st == "UNIQUE",
                "false_alarm": st != "UNIQUE",
                "prompt_tokens": item["prompt_tokens"],
                "completion_tokens": item["samples"][0]["completion_tokens"],
                "llm_s": item["llm_s"],
            }
        )

    p_ar_f = out_root / f"m3_ar_lsat165_fstar_{slug}.jsonl"
    p_ar_f.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in ar_fstar_recs) + "\n", encoding="utf-8")

    # === 3C. M6-A: External Baselines (SC-5 & Clarify-Prompt) ===
    # (1) SC-5 on DRAW-256
    sc5_draw_recs: list[dict[str, Any]] = []
    for r, item in zip(draw_all, batches["m6_sc5_draw256_gsr"]):
        parsed_samples = []
        tot_ct = 0
        for s in item["samples"]:
            tot_ct += s["completion_tokens"]
            cleaned = strip_reasoning_wrappers(s["raw_text"])
            try:
                out = parse_decision(cleaned)
                sc = score(r, out)
                parsed_samples.append({"status": "ok", "output": out, "score": sc})
            except Exception as exc:
                parsed_samples.append({"status": "error", "error": f"{type(exc).__name__}: {exc}"})
        sc5_draw_recs.append(
            {
                "dataset": "draw256",
                "model_slug": slug,
                "method": "sc5_gsr",
                "pair_id": r["pair_id"],
                "label": r["label"],
                "prompt_tokens": item["prompt_tokens"] * len(item["samples"]),
                "completion_tokens": tot_ct,
                "llm_s": item["llm_s"],
                "samples": parsed_samples,
            }
        )
    p_sc5_d = out_root / f"m6_sc5_draw256_{slug}.jsonl"
    p_sc5_d.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in sc5_draw_recs) + "\n", encoding="utf-8")

    # (2) SC-5 on AR-LSAT-165
    sc5_ar_recs: list[dict[str, Any]] = []
    for c, item in zip(ar_cases, batches["m6_sc5_ar_gsr"]):
        parsed_samples = []
        tot_ct = 0
        for s in item["samples"]:
            tot_ct += s["completion_tokens"]
            cleaned = strip_reasoning_wrappers(s["raw_text"])
            try:
                raw_out = parse_repair_output(cleaned)
                z3_gate = (
                    evaluate_z3_ar_gate(c["reduced_spec"], c["passage"], raw_out)
                    if raw_out["decision"] == "ADD_CONSTRAINT"
                    else None
                )
                sc = score_ar_case("grounded_self_review", c, raw_out, z3_gate, None, None)
                parsed_samples.append({"status": "ok", "raw_output": raw_out, "z3_gate": z3_gate, "score": sc})
            except Exception as exc:
                parsed_samples.append({"status": "error", "error": f"{type(exc).__name__}: {exc}"})
        sc5_ar_recs.append(
            {
                "dataset": "ar_lsat165",
                "model_slug": slug,
                "method": "sc5_gsr",
                "pair_id": c["pair_id"],
                "label": c["label"],
                "ambiguity_mode": c["ambiguity_mode"],
                "prompt_tokens": item["prompt_tokens"] * len(item["samples"]),
                "completion_tokens": tot_ct,
                "llm_s": item["llm_s"],
                "samples": parsed_samples,
            }
        )
    p_sc5_a = out_root / f"m6_sc5_ar_lsat165_{slug}.jsonl"
    p_sc5_a.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in sc5_ar_recs) + "\n", encoding="utf-8")

    # (3) Clarify-Prompt on DRAW-256
    clar_draw_recs: list[dict[str, Any]] = []
    for r, item in zip(draw_all, batches["m6_clarify_draw256"]):
        cleaned = strip_reasoning_wrappers(item["samples"][0]["raw_text"])
        pt = item["prompt_tokens"]
        ct = item["samples"][0]["completion_tokens"]
        try:
            out = parse_clarify_algebra(cleaned)
            sc = score(r, out)
            gate_acc, gate_rsn = (
                check_eq4_gate(r["problem"], r["spec"], out)
                if out["decision"] == "ADD_CONSTRAINT"
                else (None, None)
            )
            clar_draw_recs.append(
                {
                    "dataset": "draw256",
                    "model_slug": slug,
                    "method": "clarify_prompt",
                    "pair_id": r["pair_id"],
                    "label": r["label"],
                    "status": "ok",
                    "output": out,
                    "eq4_gate": {"accepted": gate_acc, "reason": gate_rsn},
                    "score": sc,
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "llm_s": item["llm_s"],
                }
            )
        except Exception as exc:
            clar_draw_recs.append(
                {
                    "dataset": "draw256",
                    "model_slug": slug,
                    "method": "clarify_prompt",
                    "pair_id": r["pair_id"],
                    "label": r["label"],
                    "status": "error",
                    "error": f"{type(exc).__name__}: {exc}",
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "llm_s": item["llm_s"],
                }
            )
    p_cl_d = out_root / f"m6_clarify_draw256_{slug}.jsonl"
    p_cl_d.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in clar_draw_recs) + "\n", encoding="utf-8")

    # (4) Clarify-Prompt on AR-LSAT-165
    clar_ar_recs: list[dict[str, Any]] = []
    for c, item in zip(ar_cases, batches["m6_clarify_ar"]):
        cleaned = strip_reasoning_wrappers(item["samples"][0]["raw_text"])
        pt = item["prompt_tokens"]
        ct = item["samples"][0]["completion_tokens"]
        try:
            raw_out = parse_clarify_ar(cleaned)
            z3_gate = (
                evaluate_z3_ar_gate(c["reduced_spec"], c["passage"], raw_out)
                if raw_out["decision"] == "ADD_CONSTRAINT"
                else None
            )
            sc = score_ar_case("grounded_self_review", c, raw_out, z3_gate, None, None)
            clar_ar_recs.append(
                {
                    "dataset": "ar_lsat165",
                    "model_slug": slug,
                    "method": "clarify_prompt",
                    "pair_id": c["pair_id"],
                    "label": c["label"],
                    "ambiguity_mode": c["ambiguity_mode"],
                    "status": "ok",
                    "raw_output": raw_out,
                    "z3_gate": z3_gate,
                    "score": sc,
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "llm_s": item["llm_s"],
                }
            )
        except Exception as exc:
            clar_ar_recs.append(
                {
                    "dataset": "ar_lsat165",
                    "model_slug": slug,
                    "method": "clarify_prompt",
                    "pair_id": c["pair_id"],
                    "label": c["label"],
                    "ambiguity_mode": c["ambiguity_mode"],
                    "status": "error",
                    "error": f"{type(exc).__name__}: {exc}",
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "llm_s": item["llm_s"],
                }
            )
    p_cl_a = out_root / f"m6_clarify_ar_lsat165_{slug}.jsonl"
    p_cl_a.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in clar_ar_recs) + "\n", encoding="utf-8")

    # === 3D. M6-B: Multi-Seed T=1.0 Variance (3 independent runs) ===
    for ds_name, ds_rows, b_gsr, b_deg in [
        ("mira120", mira_all, "m6_t1_mira120_gsr", "m6_t1_mira120_degro"),
        ("draw256", draw_all, "m6_t1_draw256_gsr", "m6_t1_draw256_degro"),
    ]:
        t1_recs: list[dict[str, Any]] = []
        for meth_name, b_key in [("grounded_self_review", b_gsr), ("nonunique_grounding", b_deg)]:
            for r, item in zip(ds_rows, batches[b_key]):
                for seed_idx, s in enumerate(item["samples"]):
                    cleaned = strip_reasoning_wrappers(s["raw_text"])
                    try:
                        out = parse_decision(cleaned)
                        sc = score(r, out)
                        g_acc, g_rsn = (
                            check_eq4_gate(r["problem"], r["spec"], out)
                            if out["decision"] == "ADD_CONSTRAINT"
                            else (None, None)
                        )
                        t1_recs.append(
                            {
                                "dataset": ds_name,
                                "model_slug": slug,
                                "method": meth_name,
                                "seed_idx": seed_idx,
                                "pair_id": r["pair_id"],
                                "label": r["label"],
                                "status": "ok",
                                "output": out,
                                "eq4_gate": {"accepted": g_acc, "reason": g_rsn},
                                "score": sc,
                            }
                        )
                    except Exception as exc:
                        t1_recs.append(
                            {
                                "dataset": ds_name,
                                "model_slug": slug,
                                "method": meth_name,
                                "seed_idx": seed_idx,
                                "pair_id": r["pair_id"],
                                "label": r["label"],
                                "status": "error",
                                "error": f"{type(exc).__name__}: {exc}",
                            }
                        )
        p_t1 = out_root / f"m6_t1_3seeds_{ds_name}_{slug}.jsonl"
        p_t1.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in t1_recs) + "\n", encoding="utf-8")

    # -----------------------------------------------------------------------
    # 4. Print Immediate Concise Summary
    # -----------------------------------------------------------------------
    print(f"\n================ SUMMARY FOR {slug} ================")
    for tag, recs in [("MIRA-120 F*", mira_fstar_recs), ("AR-LSAT-165 F*", ar_fstar_recs)]:
        print(f"--- M3 {tag} ---")
        by_m = defaultdict(list)
        for x in recs:
            by_m[x["method"]].append(x)
        for mname, rs in by_m.items():
            tok = sum(x.get("prompt_tokens", 0) + x.get("completion_tokens", 0) for x in rs)
            if mname == "degro_z3_router":
                pres = sum(x["preserved"] for x in rs)
                avg_ms = sum(x["z3_ms"] for x in rs) / len(rs)
                print(f"  {mname:22s}: preserved={pres}/{len(rs)} ({pres/len(rs)*100:.1f}%) | LLM_tok=0 | avg_z3={avg_ms:.1f}ms")
            elif mname == "llm_verifier_stage1":
                fa = sum(x["false_alarm"] for x in rs)
                cnt = Counter(x["predicted_status"] for x in rs)
                print(f"  {mname:22s}: false_alarm={fa}/{len(rs)} ({fa/len(rs)*100:.1f}%) | dist={dict(cnt)} | LLM_tok={tok:,}")
            else:
                ok = [x for x in rs if x["status"] == "ok"]
                raw_add = sum(x["is_add"] for x in ok)
                raw_corr = sum(x["raw_corrupted"] for x in ok)
                g_pres = sum(x["gated_preserved"] for x in ok)
                print(
                    f"  {mname:22s}: ok={len(ok)}/{len(rs)} raw_overrepair={raw_add}/{len(ok)} ({raw_add/max(1,len(ok))*100:.1f}%) "
                    f"raw_corrupt={raw_corr} gated_pres={g_pres}/{len(ok)} ({g_pres/max(1,len(ok))*100:.1f}%) | LLM_tok={tok:,}"
                )

    print(f"--- Saved frozen JSONL artifacts in {out_root} ---")
    for p in sorted(out_root.glob(f"*{slug}.jsonl")):
        h = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
        print(f"  {p.name:42s}: sha256={h}")
