#!/usr/bin/env python3
"""Offline batched vLLM runner on Modal GPU compute (uses ONLY Modal free compute credits!).

NEVER calls Modal Managed Model APIs (token-billed). Spins up an ephemeral Modal GPU container,
runs batched vLLM generation, immediately shuts down the GPU container on exit (scale-to-zero),
and runs all Z3 verification/scoring locally on CPU so zero GPU seconds are spent on Z3.

Supported tasks (100% identical prompts, schemas, and Z3 scorers as auto_jdsa_pipeline.py & run_mira120_modal.py):
  - smoke   : 2 tiny prompts (~15s GPU) to confirm credits deduct from $30 free Credits ($0 card charge).
  - ar_lsat : 165 locked AR-LSAT-Paired test pairs x 4 policies (incl. 3-stage batched llm_degro).
  - mamo    : 211 Mamo Complex_LP problems (Z3 Optimize + counterfactual Real->Int audit).
  - draw256 : 256 retained DRAW-Paired pairs x 4 policies (exact match with draw_paired300_complete).

Example usage:
  .venv/bin/modal run scripts/modal_vllm_eval.py --model-key gpt-oss-20b --tasks smoke
  .venv/bin/modal run scripts/modal_vllm_eval.py --model-key gpt-oss-20b --tasks ar_lsat,mamo
  .venv/bin/modal run scripts/modal_vllm_eval.py --model-key gpt-oss-120b --tasks ar_lsat,mamo
  .venv/bin/modal run scripts/modal_vllm_eval.py --model-key nemotron-nano --tasks ar_lsat,mamo
  .venv/bin/modal run scripts/modal_vllm_eval.py --model-key gemma4-31b --tasks draw256,ar_lsat,mamo
"""

from __future__ import annotations

import copy
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import modal

# Ensure repo root is importable locally
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Model registry (all public gated=False HuggingFace models!)
MODEL_SPECS: dict[str, dict[str, Any]] = {
    "gpt-oss-20b": {
        "slug": "gpt-oss-20b",
        "repo_id": "openai/gpt-oss-20b",
        "gpu": "H100",
        "tp": 1,
        "max_model_len": 20480,
        "max_tokens": 10240,
        "temperature": 0.0,
        "extra_vllm_kwargs": {"gpu_memory_utilization": 0.90},
        "chat_template_kwargs": {"reasoning_effort": "medium"},
    },
    "gpt-oss-120b": {
        "slug": "gpt-oss-120b",
        "repo_id": "openai/gpt-oss-120b",
        "gpu": "H200",
        "tp": 1,
        "max_model_len": 20480,
        "max_tokens": 10240,
        "temperature": 0.0,
        "extra_vllm_kwargs": {"gpu_memory_utilization": 0.92},
        "chat_template_kwargs": {"reasoning_effort": "medium"},
    },
    "nemotron-nano": {
        "slug": "nemotron-3-nano-30b",
        "repo_id": "nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B-FP8",
        "gpu": "H100",
        "tp": 1,
        "max_model_len": 20480,
        "max_tokens": 10240,
        "temperature": 0.0,
        "extra_vllm_kwargs": {"gpu_memory_utilization": 0.90, "trust_remote_code": True},
        "chat_template_kwargs": {},
    },
    "gemma4-31b": {
        "slug": "gemma4-31b",
        "repo_id": "google/gemma-4-31B-it",
        "gpu": "H200",
        "tp": 1,
        "max_model_len": 20480,
        "max_tokens": 10240,
        "temperature": 0.0,
        "extra_vllm_kwargs": {"gpu_memory_utilization": 0.92},
        "chat_template_kwargs": {},
    },
}

app = modal.App("degro-vllm-eval")

# Persistent HuggingFace cache volume so weights download once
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
    # 1. OpenAI gpt-oss Harmony format (raw special tokens preserved)
    m = re.findall(r"<\|channel\|>final<\|message\|>(.*?)(?:<\|return\|>|<\|end\|>|$)", s, flags=re.DOTALL)
    if m:
        return m[-1].strip()
    # 1b. OpenAI gpt-oss Harmony fallback if special tokens were stripped
    if "assistantfinal" in s:
        s = s.split("assistantfinal")[-1]
    # 2. Standard <think>...</think>
    if "</think>" in s:
        s = s.split("</think>")[-1]
    # 3. Gemma thought tags (<|thought|>...<|/thought|> or <unused94>thought...<unused95>)
    if "<|/thought|>" in s:
        s = s.split("<|/thought|>")[-1]
    if "<unused95>" in s:
        s = s.split("<unused95>")[-1]
    # Strip any remaining special tokens
    s = re.sub(r"<\|[^|]+\|>", "", s)
    return s.strip()


def _run_vllm_batches_impl(
    repo_id: str,
    tp: int,
    max_model_len: int,
    max_tokens: int,
    temperature: float,
    extra_vllm_kwargs: dict[str, Any],
    chat_template_kwargs: dict[str, Any],
    stage_payloads: dict[str, Any],
) -> dict[str, Any]:
    """Execute one or more batched inference tasks inside a single GPU lifetime."""
    import time as _time
    from vllm import LLM, SamplingParams

    t_load0 = _time.perf_counter()
    print(f"[vLLM] Loading {repo_id} (tp={tp}, max_model_len={max_model_len})...", flush=True)
    llm_kwargs = {
        "model": repo_id,
        "tensor_parallel_size": tp,
        "max_model_len": max_model_len,
        **extra_vllm_kwargs,
    }
    llm = LLM(**llm_kwargs)
    load_s = round(_time.perf_counter() - t_load0, 2)
    print(f"[vLLM] Loaded {repo_id} in {load_s}s.", flush=True)

    sampling = SamplingParams(
        temperature=temperature,
        max_tokens=max_tokens,
        skip_special_tokens=False,
    )

    def _gen_batch(messages_list: list[list[dict[str, str]]], label: str) -> list[dict[str, Any]]:
        if not messages_list:
            return []
        t0 = _time.perf_counter()
        print(f"[vLLM] Generating batch `{label}` ({len(messages_list)} prompts)...", flush=True)
        kwargs: dict[str, Any] = {"sampling_params": sampling, "use_tqdm": False}
        if chat_template_kwargs:
            kwargs["chat_template_kwargs"] = chat_template_kwargs
        try:
            outputs = llm.chat(messages_list, **kwargs)
        except TypeError:
            # Older/specific chat templates may reject extra chat_template_kwargs
            kwargs.pop("chat_template_kwargs", None)
            outputs = llm.chat(messages_list, **kwargs)
        wall_s = _time.perf_counter() - t0
        per_req_s = round(wall_s / max(1, len(messages_list)), 3)
        print(f"[vLLM] Batch `{label}` done in {wall_s:.1f}s ({per_req_s:.3f}s/req).", flush=True)
        res = []
        for out in outputs:
            o0 = out.outputs[0]
            res.append(
                {
                    "raw_text": o0.text,
                    "prompt_tokens": len(out.prompt_token_ids or []),
                    "completion_tokens": len(o0.token_ids or []),
                    "llm_s": per_req_s,
                    "batch_wall_s": round(wall_s, 2),
                }
            )
        return res

    results: dict[str, Any] = {"load_s": load_s, "outputs": {}}

    # Simple single-stage batches (smoke, mamo, draw256, ar_lsat 3 single-stage methods)
    for key, msgs in stage_payloads.get("simple_batches", {}).items():
        results["outputs"][key] = _gen_batch(msgs, key)

    # Multi-stage AR-LSAT llm_degro (3 sequential batches inside same GPU session!)
    if "ar_llm_degro" in stage_payloads:
        cfg = stage_payloads["ar_llm_degro"]
        # Stage 1: status verdict
        st_msgs = cfg["status_messages"]
        st_outs = _gen_batch(st_msgs, "ar_llm_degro:stage1_status")
        results["outputs"]["ar_llm_degro_status"] = st_outs

        # Parse predicted status to decide which cases proceed to Stage 2 repair
        rep_indices = []
        rep_msgs = []
        pred_statuses = []
        for i, o in enumerate(st_outs):
            cleaned = strip_reasoning_wrappers(o["raw_text"])
            status = "UNKNOWN"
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
                status = str(obj.get("status", "UNKNOWN")).strip().upper()
            except Exception:
                # fallback regex for bare AMBIGUOUS
                if "AMBIGUOUS" in cleaned.upper() and "UNIQUE" not in cleaned.upper():
                    status = "AMBIGUOUS"
            pred_statuses.append(status)
            if status == "AMBIGUOUS":
                rep_indices.append(i)
                rep_msgs.append(cfg["repair_messages"][i])
        results["outputs"]["ar_llm_degro_pred_statuses"] = pred_statuses

        # Stage 2: repair for AMBIGUOUS cases
        rep_outs = _gen_batch(rep_msgs, "ar_llm_degro:stage2_repair")
        rep_by_idx = {idx: out for idx, out in zip(rep_indices, rep_outs)}
        results["outputs"]["ar_llm_degro_repair"] = rep_by_idx

        # Stage 3: LLM gate for ADD_CONSTRAINT proposals
        gate_indices = []
        gate_msgs = []
        for idx, out in rep_by_idx.items():
            cleaned = strip_reasoning_wrappers(out["raw_text"])
            try:
                s = cleaned
                m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, re.DOTALL)
                if m:
                    s = m.group(1)
                else:
                    a, b = s.find("{"), s.rfind("}")
                    if a != -1 and b > a:
                        s = s[a : b + 1]
                prop = json.loads(s)
                dec = str(prop.get("decision", "")).strip().upper()
                constrs = prop.get("constraints")
                if constrs is None and prop.get("constraint"):
                    constrs = [prop["constraint"]]
                if dec == "ADD_CONSTRAINT" and constrs:
                    # Fill gate user prompt template with parsed proposal JSON
                    gate_sys, gate_usr_prefix = cfg["gate_templates"][idx]
                    gate_usr = gate_usr_prefix + json.dumps(
                        {
                            "decision": dec,
                            "source_span": prop.get("source_span"),
                            "constraints": constrs if isinstance(constrs, list) else [str(constrs)],
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                    gate_indices.append(idx)
                    gate_msgs.append([{"role": "system", "content": gate_sys}, {"role": "user", "content": gate_usr}])
            except Exception:
                pass
        gate_outs = _gen_batch(gate_msgs, "ar_llm_degro:stage3_gate")
        results["outputs"]["ar_llm_degro_gate"] = {idx: out for idx, out in zip(gate_indices, gate_outs)}

    hf_cache_vol.commit()
    return results


@app.function(
    image=vllm_image,
    gpu="H100",
    timeout=3600,
    volumes={"/hf-cache": hf_cache_vol},
)
def run_vllm_h100(
    repo_id: str,
    tp: int,
    max_model_len: int,
    max_tokens: int,
    temperature: float,
    extra_vllm_kwargs: dict[str, Any],
    chat_template_kwargs: dict[str, Any],
    stage_payloads: dict[str, Any],
) -> dict[str, Any]:
    return _run_vllm_batches_impl(
        repo_id, tp, max_model_len, max_tokens, temperature, extra_vllm_kwargs, chat_template_kwargs, stage_payloads
    )


@app.function(
    image=vllm_image,
    gpu="H200",
    timeout=3600,
    volumes={"/hf-cache": hf_cache_vol},
)
def run_vllm_h200(
    repo_id: str,
    tp: int,
    max_model_len: int,
    max_tokens: int,
    temperature: float,
    extra_vllm_kwargs: dict[str, Any],
    chat_template_kwargs: dict[str, Any],
    stage_payloads: dict[str, Any],
) -> dict[str, Any]:
    return _run_vllm_batches_impl(
        repo_id, tp, max_model_len, max_tokens, temperature, extra_vllm_kwargs, chat_template_kwargs, stage_payloads
    )


@app.local_entrypoint()
def main(
    model_key: str = "gpt-oss-20b",
    tasks: str = "smoke",
    out_scale_dir: str = "results/jdsa_auto/scale",
    out_draw_dir: str = "results/jdsa_auto/draw300",
) -> None:
    if model_key not in MODEL_SPECS:
        raise SystemExit(f"Unknown --model-key={model_key!r}. Choose from: {sorted(MODEL_SPECS)}")

    mspec = MODEL_SPECS[model_key]
    slug = mspec["slug"]
    repo_id = mspec["repo_id"]
    task_list = [t.strip() for t in tasks.split(",") if t.strip()]
    print(f"=== Modal Free-Compute vLLM Runner | model={model_key} ({repo_id}) | gpu={mspec['gpu']} | tasks={task_list} ===")

    # Lazy local imports (only needed locally on CPU!)
    from scripts.auto_jdsa_pipeline import (
        MAMO_SYSTEM_PROMPT,
        ar_llm_status_prompt,
        build_ar_repair_prompt,
        evaluate_z3_ar_gate,
        expand_ar_pairs_to_cases,
        extract_json_object,
        load_jsonl,
        mamo_match,
        parse_repair_output,
        score_ar_case,
        solve_mamo_opt,
        strip_spec_spans,
    )
    from targetcheck.grounding import validate_repair
    from targetcheck.modelspec import Constraint, ModelSpec
    from targetcheck.pilot import build_prompt, parse_decision, prompt_hash, score

    stage_payloads: dict[str, Any] = {"simple_batches": {}}

    # Prepare datasets locally
    ar_cases: list[dict[str, Any]] = []
    mamo_rows: list[dict[str, Any]] = []
    draw_rows: list[dict[str, Any]] = []

    if "smoke" in task_list:
        stage_payloads["simple_batches"]["smoke"] = [
            [{"role": "user", "content": 'Return ONLY valid JSON: {"status": "OK", "sum": 4}'}],
            [{"role": "user", "content": 'Return ONLY valid JSON: {"decision": "ABSTAIN", "source_span": null, "constraint": null}'}],
        ]

    if "ar_lsat" in task_list:
        ar_pairs = load_jsonl("data/paired/ar_lsat_paired/ar_lsat_paired_one_per_question.jsonl")
        ar_cases = expand_ar_pairs_to_cases(ar_pairs)
        print(f"  [AR-LSAT] Prepared {len(ar_cases)} cases ({len(ar_pairs)} locked test pairs) x 4 policies.")
        for meth in ("self_review", "grounded_self_review", "degro_z3"):
            msgs = []
            for c in ar_cases:
                sp, up = build_ar_repair_prompt(meth, c)
                msgs.append([{"role": "system", "content": sp}, {"role": "user", "content": up}])
            stage_payloads["simple_batches"][f"ar_{meth}"] = msgs

        # Multi-stage llm_degro
        st_msgs, rep_msgs, gate_tmpls = [], [], []
        gate_sys = (
            "You are a formal repair validator. Return ACCEPT only if: (1) `source_span` occurs in "
            "the Source Passage and directly supports the proposed constraint(s), (2) the constraints "
            "are consistent and non-redundant with the current formalization, and (3) adding them "
            "restores a unique answer option (A-E). Otherwise return REJECT.\n"
            'Return ONLY JSON: {"status": "ACCEPT" | "REJECT"}.'
        )
        for c in ar_cases:
            ss, su = ar_llm_status_prompt(c)
            st_msgs.append([{"role": "system", "content": ss}, {"role": "user", "content": su}])
            rs, ru = build_ar_repair_prompt("llm_degro", c)
            rep_msgs.append([{"role": "system", "content": rs}, {"role": "user", "content": ru}])
            spec_str = json.dumps(strip_spec_spans(c["reduced_spec"]), ensure_ascii=False, indent=2)
            gate_prefix = (
                f"Source Passage:\n{c['passage']}\n\n"
                f"Question ({c['question_type']}):\n{c['question']}\n\n"
                f"Current Formalization:\n{spec_str}\n\n"
                "Proposed Repair:\n"
            )
            gate_tmpls.append((gate_sys, gate_prefix))
        stage_payloads["ar_llm_degro"] = {
            "status_messages": st_msgs,
            "repair_messages": rep_msgs,
            "gate_templates": gate_tmpls,
        }

    if "mamo" in task_list:
        mamo_rows = load_jsonl("data/mamo/mamo_complex_lp_v1.0.1.jsonl")
        print(f"  [Mamo] Prepared {len(mamo_rows)} Complex_LP optimization problems.")
        stage_payloads["simple_batches"]["mamo"] = [
            [{"role": "system", "content": MAMO_SYSTEM_PROMPT}, {"role": "user", "content": r["Question"]}]
            for r in mamo_rows
        ]

    if "draw256" in task_list:
        draw_rows = load_jsonl("data/paired/draw_paired/draw_paired.jsonl")
        print(f"  [DRAW-256] Prepared {len(draw_rows)} cases ({len(draw_rows)//2} pairs) x 4 policies.")
        for meth in ("self_review", "grounded_self_review", "nonunique", "nonunique_grounding"):
            stage_payloads["simple_batches"][f"draw_{meth}"] = [
                [{"role": "user", "content": build_prompt(meth, r)}] for r in draw_rows
            ]

    # Dispatch ONE single GPU job for all requested tasks (scale-to-zero immediately on return!)
    t_gpu0 = time.perf_counter()
    fn = run_vllm_h200 if mspec["gpu"] == "H200" else run_vllm_h100
    gpu_res = fn.remote(
        repo_id=repo_id,
        tp=mspec["tp"],
        max_model_len=mspec["max_model_len"],
        max_tokens=mspec["max_tokens"],
        temperature=mspec["temperature"],
        extra_vllm_kwargs=mspec["extra_vllm_kwargs"],
        chat_template_kwargs=mspec["chat_template_kwargs"],
        stage_payloads=stage_payloads,
    )
    gpu_total_s = time.perf_counter() - t_gpu0
    print(f"\n[GPU DONE] Total Modal GPU wall time: {gpu_total_s:.1f}s (model load: {gpu_res['load_s']}s). GPU container terminated!\n")

    outs = gpu_res["outputs"]

    # 1. Smoke printout
    if "smoke" in task_list:
        for i, o in enumerate(outs["smoke"]):
            cleaned = strip_reasoning_wrappers(o["raw_text"])
            print(f"  [SMOKE {i}] tokens=({o['prompt_tokens']},{o['completion_tokens']}) cleaned={cleaned!r}")
        print("\n>>> Check Modal Dashboard -> Billing period usage to confirm ONLY free Credits were deducted! <<<\n")

    # 2. Local CPU Z3 scoring for AR-LSAT-Paired
    if "ar_lsat" in task_list:
        out_path = Path(out_scale_dir) / f"ar_lsat_{slug}.jsonl"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        records: list[dict[str, Any]] = []
        print(f"[CPU Z3] Scoring AR-LSAT-Paired ({len(ar_cases)} x 4 = {len(ar_cases)*4} records)...")

        for meth in ("self_review", "grounded_self_review", "degro_z3"):
            for case, o in zip(ar_cases, outs[f"ar_{meth}"]):
                cleaned = strip_reasoning_wrappers(o["raw_text"])
                try:
                    raw_out = parse_repair_output(cleaned)
                    z3_gate = (
                        evaluate_z3_ar_gate(case["reduced_spec"], case["passage"], raw_out)
                        if raw_out["decision"] == "ADD_CONSTRAINT"
                        else None
                    )
                    sc = score_ar_case(meth, case, raw_out, z3_gate, None, None)
                    records.append(
                        {
                            "status": "ok",
                            "model_slug": slug,
                            "model_id": repo_id,
                            "method": meth,
                            "pair_id": case["pair_id"],
                            "label": case["label"],
                            "ambiguity_mode": case["ambiguity_mode"],
                            "question_type": case["question_type"],
                            "llm_predicted_status": None,
                            "llm_gate_status": None,
                            "raw_output": raw_out,
                            "z3_gate": z3_gate,
                            "score": sc,
                            "llm_s": o["llm_s"],
                            "z3_ms": z3_gate["z3_ms"] if z3_gate else 0.0,
                            "prompt_tokens": o["prompt_tokens"],
                            "completion_tokens": o["completion_tokens"],
                            "cost_usd": 0.0,
                        }
                    )
                except Exception as exc:
                    records.append(
                        {
                            "status": "error",
                            "model_slug": slug,
                            "model_id": repo_id,
                            "method": meth,
                            "pair_id": case["pair_id"],
                            "label": case["label"],
                            "ambiguity_mode": case["ambiguity_mode"],
                            "question_type": case["question_type"],
                            "error": f"{type(exc).__name__}: {exc}",
                            "llm_s": o["llm_s"],
                            "z3_ms": 0.0,
                            "prompt_tokens": o["prompt_tokens"],
                            "completion_tokens": o["completion_tokens"],
                            "cost_usd": 0.0,
                        }
                    )

        # Score llm_degro
        st_outs = outs["ar_llm_degro_status"]
        pred_statuses = outs["ar_llm_degro_pred_statuses"]
        rep_by_idx = outs["ar_llm_degro_repair"]
        gate_by_idx = outs["ar_llm_degro_gate"]
        for i, case in enumerate(ar_cases):
            so = st_outs[i]
            p_st = pred_statuses[i]
            tot_llm_s = so["llm_s"]
            tot_pt = so["prompt_tokens"]
            tot_ct = so["completion_tokens"]
            try:
                if p_st != "AMBIGUOUS":
                    raw_out = {"decision": "ABSTAIN", "source_span": None, "constraints": []}
                    z3_gate = None
                    sc = score_ar_case("llm_degro", case, raw_out, z3_gate, None, p_st)
                    records.append(
                        {
                            "status": "ok",
                            "model_slug": slug,
                            "model_id": repo_id,
                            "method": "llm_degro",
                            "pair_id": case["pair_id"],
                            "label": case["label"],
                            "ambiguity_mode": case["ambiguity_mode"],
                            "question_type": case["question_type"],
                            "llm_predicted_status": p_st,
                            "llm_gate_status": None,
                            "raw_output": raw_out,
                            "z3_gate": None,
                            "score": sc,
                            "llm_s": round(tot_llm_s, 3),
                            "z3_ms": 0.0,
                            "prompt_tokens": tot_pt,
                            "completion_tokens": tot_ct,
                            "cost_usd": 0.0,
                        }
                    )
                    continue

                ro = rep_by_idx[i]
                tot_llm_s += ro["llm_s"]
                tot_pt += ro["prompt_tokens"]
                tot_ct += ro["completion_tokens"]
                raw_out = parse_repair_output(strip_reasoning_wrappers(ro["raw_text"]))
                lg_status = None
                if raw_out["decision"] == "ADD_CONSTRAINT" and i in gate_by_idx:
                    go = gate_by_idx[i]
                    tot_llm_s += go["llm_s"]
                    tot_pt += go["prompt_tokens"]
                    tot_ct += go["completion_tokens"]
                    g_obj = extract_json_object(strip_reasoning_wrappers(go["raw_text"]))
                    lg_status = str(g_obj.get("status", "REJECT")).strip().upper()
                z3_gate = (
                    evaluate_z3_ar_gate(case["reduced_spec"], case["passage"], raw_out)
                    if raw_out["decision"] == "ADD_CONSTRAINT"
                    else None
                )
                sc = score_ar_case("llm_degro", case, raw_out, z3_gate, lg_status, p_st)
                records.append(
                    {
                        "status": "ok",
                        "model_slug": slug,
                        "model_id": repo_id,
                        "method": "llm_degro",
                        "pair_id": case["pair_id"],
                        "label": case["label"],
                        "ambiguity_mode": case["ambiguity_mode"],
                        "question_type": case["question_type"],
                        "llm_predicted_status": p_st,
                        "llm_gate_status": lg_status,
                        "raw_output": raw_out,
                        "z3_gate": z3_gate,
                        "score": sc,
                        "llm_s": round(tot_llm_s, 3),
                        "z3_ms": z3_gate["z3_ms"] if z3_gate else 0.0,
                        "prompt_tokens": tot_pt,
                        "completion_tokens": tot_ct,
                        "cost_usd": 0.0,
                    }
                )
            except Exception as exc:
                records.append(
                    {
                        "status": "error",
                        "model_slug": slug,
                        "model_id": repo_id,
                        "method": "llm_degro",
                        "pair_id": case["pair_id"],
                        "label": case["label"],
                        "ambiguity_mode": case["ambiguity_mode"],
                        "question_type": case["question_type"],
                        "error": f"{type(exc).__name__}: {exc}",
                        "llm_s": round(tot_llm_s, 3),
                        "z3_ms": 0.0,
                        "prompt_tokens": tot_pt,
                        "completion_tokens": tot_ct,
                        "cost_usd": 0.0,
                    }
                )

        out_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")
        print(f"  Saved {len(records)} AR-LSAT records to {out_path}")
        for meth in ("self_review", "grounded_self_review", "llm_degro", "degro_z3"):
            mr = [r for r in records if r["method"] == meth and r["status"] == "ok"]
            om = [r for r in mr if r["label"] == "OMISSION"]
            un = [r for r in mr if r["label"] == "UNDERSPECIFIED"]
            rec = sum(r["score"]["correct"] for r in om) / max(1, len(om)) * 100
            spec = sum(r["score"]["correct"] for r in un) / max(1, len(un)) * 100
            print(f"    [AR-LSAT {meth:20s}] ok={len(mr):3d}/330 Acc={(rec+spec)/2:5.1f}% Rec={rec:5.1f}% Spec={spec:5.1f}%")

    # 3. Local CPU Z3 Optimize scoring for Mamo Complex_LP
    if "mamo" in task_list:
        out_path = Path(out_scale_dir) / f"mamo_{slug}.jsonl"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        m_records: list[dict[str, Any]] = []
        print(f"[CPU Z3] Auditing Mamo Complex_LP ({len(mamo_rows)} problems)...")
        for row, o in zip(mamo_rows, outs["mamo"]):
            gold = float(row["Answer"])
            cleaned = strip_reasoning_wrappers(o["raw_text"])
            try:
                spec = extract_json_object(cleaned)
                z_res = solve_mamo_opt(spec)
                correct = z_res["solver_status"] == "OPTIMAL" and mamo_match(z_res["opt_value"], gold)
                fixed_by_int = False
                int_opt_val = None
                uses_real = any(v.get("sort") == "Real" for v in spec.get("variables", []))
                if z_res["solver_status"] == "OPTIMAL" and not correct and uses_real:
                    spec_int = copy.deepcopy(spec)
                    for v in spec_int["variables"]:
                        if v.get("sort") == "Real":
                            v["sort"] = "Int"
                    zi = solve_mamo_opt(spec_int)
                    if zi["solver_status"] == "OPTIMAL":
                        int_opt_val = zi["opt_value"]
                        fixed_by_int = mamo_match(zi["opt_value"], gold)
                m_records.append(
                    {
                        "status": "ok",
                        "model_slug": slug,
                        "id": row["id"],
                        "gold": gold,
                        "solver_status": z_res["solver_status"],
                        "opt_value": z_res.get("opt_value"),
                        "correct": correct,
                        "uses_real": uses_real,
                        "fixed_by_int": fixed_by_int,
                        "int_opt_value": int_opt_val,
                        "opt_assignment_unique": z_res.get("opt_assignment_unique"),
                        "n_vars": len(spec.get("variables", [])),
                        "n_constrs": len(spec.get("constraints", [])),
                        "llm_s": o["llm_s"],
                        "z3_ms": z_res.get("z3_ms", 0.0),
                        "prompt_tokens": o["prompt_tokens"],
                        "completion_tokens": o["completion_tokens"],
                        "cost_usd": 0.0,
                    }
                )
            except Exception as exc:
                m_records.append(
                    {
                        "status": "error",
                        "model_slug": slug,
                        "id": row["id"],
                        "gold": gold,
                        "error": f"{type(exc).__name__}: {exc}",
                        "llm_s": o["llm_s"],
                        "z3_ms": 0.0,
                        "prompt_tokens": o["prompt_tokens"],
                        "completion_tokens": o["completion_tokens"],
                        "cost_usd": 0.0,
                    }
                )
        out_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in m_records) + "\n", encoding="utf-8")
        opt_r = [r for r in m_records if r.get("solver_status") == "OPTIMAL"]
        corr_r = [r for r in opt_r if r.get("correct")]
        ow_r = [r for r in opt_r if not r.get("correct")]
        fint = [r for r in ow_r if r.get("fixed_by_int")]
        nonu = [r for r in opt_r if r.get("opt_assignment_unique") is False]
        print(
            f"  [Mamo {slug}] n={len(m_records)} Opt={len(opt_r)} Correct={len(corr_r)} ({len(corr_r)/len(m_records)*100:.1f}%) "
            f"OptW={len(ow_r)} FixedInt={len(fint)} ({len(fint)/max(1,len(ow_r))*100:.1f}%) NonUniq={len(nonu)} ({len(nonu)/max(1,len(opt_r))*100:.1f}%)"
        )

    # 4. Local CPU Z3 scoring for DRAW-256
    if "draw256" in task_list:
        out_path = Path(out_draw_dir) / f"mira120_{slug}.jsonl"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        d_records: list[dict[str, Any]] = []
        print(f"[CPU Z3] Scoring DRAW-256 ({len(draw_rows)} x 4 = {len(draw_rows)*4} records)...")
        for meth in ("self_review", "grounded_self_review", "nonunique", "nonunique_grounding"):
            for row, o in zip(draw_rows, outs[f"draw_{meth}"]):
                cleaned = strip_reasoning_wrappers(o["raw_text"])
                try:
                    t0 = time.perf_counter()
                    output = parse_decision(cleaned)
                    sc = score(row, output)
                    gate_info: dict[str, Any] = {"accepted": None, "reason": None}
                    if output["decision"] == "ADD_CONSTRAINT":
                        span, expr = output.get("source_span"), output.get("constraint")
                        if isinstance(span, str) and isinstance(expr, str):
                            g = validate_repair(
                                row["problem"],
                                ModelSpec.from_dict(row["spec"]),
                                Constraint("candidate", expr, span, "EXPLICIT_TEXT"),
                            )
                            gate_info = {"accepted": g.accepted, "reason": g.reason}
                        else:
                            gate_info = {"accepted": False, "reason": "missing_span_or_expr"}
                    z3_ms = round((time.perf_counter() - t0) * 1000, 1)
                    d_records.append(
                        {
                            "status": "ok",
                            "model_slug": slug,
                            "model": repo_id,
                            "prompt_hash": prompt_hash(),
                            "pair_id": row["pair_id"],
                            "family": row["family"],
                            "difficulty": row.get("difficulty"),
                            "label": row["label"],
                            "method": meth,
                            "output": output,
                            "gate": gate_info,
                            "score": sc,
                            "llm_s": o["llm_s"],
                            "z3_ms": z3_ms,
                            "prompt_tokens": o["prompt_tokens"],
                            "completion_tokens": o["completion_tokens"],
                            "cost_usd": 0.0,
                        }
                    )
                except Exception as exc:
                    d_records.append(
                        {
                            "status": "error",
                            "model_slug": slug,
                            "model": repo_id,
                            "pair_id": row["pair_id"],
                            "family": row["family"],
                            "label": row["label"],
                            "method": meth,
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
        out_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in d_records) + "\n", encoding="utf-8")
        for meth in ("self_review", "grounded_self_review", "nonunique", "nonunique_grounding"):
            mr = [r for r in d_records if r["method"] == meth and r["status"] == "ok"]
            om = [r for r in mr if r["label"] == "OMISSION"]
            un = [r for r in mr if r["label"] == "UNDERSPECIFIED"]
            rec = sum(r["score"]["correct"] for r in om) / max(1, len(om)) * 100
            spec = sum(r["score"]["correct"] for r in un) / max(1, len(un)) * 100
            extra = ""
            if meth == "nonunique_grounding" and un:
                blk = sum(1 for r in un if r["output"]["decision"] == "ADD_CONSTRAINT" and not (r.get("gate") or {}).get("accepted"))
                gspec = (sum(r["score"]["is_abstain"] for r in un) + blk) / len(un) * 100
                extra = f" | GATED={(rec+gspec)/2:.1f}% (Spec={gspec:.1f}%, blk={blk})"
            print(f"    [DRAW-256 {meth:20s}] ok={len(mr):3d}/512 Acc={(rec+spec)/2:5.1f}% Rec={rec:5.1f}% Spec={spec:5.1f}%{extra}")
