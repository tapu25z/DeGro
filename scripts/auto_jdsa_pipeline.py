#!/usr/bin/env python3
"""Automated Q1 JDSA Experiment Orchestrator for DeGroBench.

Workflow:
  1. check-models : Ping enabled Modal endpoints in configs/modal_models.json.
  2. build-dev    : Build a disjoint DEV split from AR-LSAT development.jsonl (for feedback only).
  3. pilot        : Run 4 policies on DEV pilot + Mamo pilot -> Feedback Report + Go/No-Go Gate.
  4. scale        : After PASS, lock prompt SHA-256 & run all enabled models on LOCKED TEST sets.
  5. report       : Compute McNemar/Holm/Bootstrap stats, Gate-vs-Verdict decomposition,
                    Cost/Latency tables, export Springer LaTeX tables, optionally build PDF.
  6. full         : Execute check-models -> pilot -> (if PASS) scale -> report automatically.
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import copy
import hashlib
import json
import math
import random
import re
import subprocess
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import z3

from targetcheck.ar_lsat import check_ar_options, model_spec_from_ar
from targetcheck.compiler_z3 import UnsupportedExpression, compile_spec
from targetcheck.modelspec import Constraint, ModelSpec
from targetcheck.providers import OpenAICompatClient, load_modal_proxy_api_key

Z3_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="z3-main")
BUDGET_LOCK = threading.Lock()


def run_on_z3_thread(fn, *args, **kwargs):
    """Execute all Z3 C++ calls on one dedicated thread to eliminate cross-thread GC segfaults."""
    return Z3_EXECUTOR.submit(fn, *args, **kwargs).result()

PROMPT_VERSION = "jdsa_auto_v2_nospan"

# =============================================================================
# 1. Budget Guard & Config Helpers
# =============================================================================


class BudgetExceededError(RuntimeError):
    pass


class BudgetGuard:
    def __init__(self, max_usd: float) -> None:
        self.max_usd = max_usd
        self.spent_usd = 0.0
        self.prompt_tokens = 0
        self.completion_tokens = 0

    def check(self) -> None:
        with BUDGET_LOCK:
            if self.spent_usd >= self.max_usd:
                raise BudgetExceededError(
                    f"Budget cap reached: ${self.spent_usd:.4f} >= ${self.max_usd:.2f}"
                )

    def record(self, p_tok: int | None, c_tok: int | None, price_in: float, price_out: float) -> float:
        pt = p_tok or 0
        ct = c_tok or 0
        cost = (pt / 1_000_000.0) * price_in + (ct / 1_000_000.0) * price_out
        with BUDGET_LOCK:
            self.prompt_tokens += pt
            self.completion_tokens += ct
            self.spent_usd += cost
        return cost


def load_json(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def extract_json_object(text: str) -> dict[str, Any]:
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, re.DOTALL)
    if m:
        s = m.group(1)
    else:
        i = s.find("{")
        j = s.rfind("}")
        if i != -1 and j != -1 and j > i:
            s = s[i : j + 1]
    obj = json.loads(s)
    if not isinstance(obj, dict):
        raise ValueError("top-level JSON must be an object")
    return obj


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def exact_span_in_source(span: str | None, source: str) -> bool:
    if not span:
        return False
    norm_span = normalize_ws(span).strip('"\'')
    if len(norm_span) < 8:
        return False
    return norm_span.lower() in normalize_ws(source).lower()


def span_overlaps_missing(span: str | None, missing_sentence: str) -> bool:
    if not span or not missing_sentence:
        return False
    a = normalize_ws(span).lower().strip('"\'')
    b = normalize_ws(missing_sentence).lower().strip('"\'')
    if a in b or b in a:
        return True
    toks_a = set(re.findall(r"[a-z0-9]+", a))
    toks_b = set(re.findall(r"[a-z0-9]+", b))
    if not toks_a or not toks_b:
        return False
    return len(toks_a & toks_b) / min(len(toks_a), len(toks_b)) >= 0.7


# =============================================================================
# 2. AR-LSAT-Paired Prompts & Deterministic Z3 Gate
# =============================================================================

AR_COMPILER_RULES = """Allowed Z3 expression syntax (use ONLY declared variable names):
- Operators: ==, !=, <, <=, >, >=, +, -, *, and, or, not.
- Functions ONLY: And(...), Or(...), Not(...), Xor(...), Implies(a, b), If(cond, then, else), Distinct(...), Sum(...), Count(b1, ...), ExactlyOne(b1, ...), AtMost(k, b1, ...), AtLeast(k, b1, ...), Exactly(k, b1, ...), Abs(x).
- NO Python comprehensions, NO lists/indexing, NO lambdas."""


def strip_spec_spans(spec: dict[str, Any]) -> dict[str, Any]:
    """Remove pre-attached source_span labels from candidate specs to prevent trivial string-diff shortcuts."""
    cleaned = copy.deepcopy(spec)
    cleaned["constraints"] = [
        {"id": c["id"], "expression": c["expression"]}
        for c in cleaned.get("constraints", [])
    ]
    return cleaned


def build_ar_repair_prompt(method: str, case: dict[str, Any]) -> tuple[str, str]:
    """Return (system_prompt, user_prompt) for an AR-LSAT-Paired case."""
    grounding_rule = (
        "GROUNDING RULE: You may output ADD_CONSTRAINT ONLY if there is an explicit rule in the "
        "Source Passage that is NOT yet encoded in the Current Specification. You MUST copy the "
        "exact verbatim supporting sentence from the Source Passage into `source_span`. If every "
        "stated condition in the Source Passage is already encoded—so the passage itself is "
        "insufficient to uniquely determine one option—you MUST output ABSTAIN and NEVER invent "
        "unstated assumptions."
        if method in {"grounded_self_review", "degro_z3", "llm_degro"}
        else "Review the Source Passage and Current Specification. Either propose missing Z3 "
        "constraint expression(s) (ADD_CONSTRAINT) or ABSTAIN if no constraint should be added."
    )

    system = (
        "You are a formal logic verification and repair agent for analytical reasoning CSPs.\n"
        f"{grounding_rule}\n\n"
        f"{AR_COMPILER_RULES}\n\n"
        "Return ONLY a single valid JSON object with this exact schema:\n"
        "{\n"
        '  "decision": "ADD_CONSTRAINT" | "ABSTAIN",\n'
        '  "source_span": "verbatim supporting sentence from Source Passage (or null if ABSTAIN)",\n'
        '  "constraints": ["z3 expression 1", ...]  // empty list [] if ABSTAIN\n'
        "}\n"
        "Do NOT include any prose outside the JSON object."
    )

    verdict_block = ""
    if method == "degro_z3":
        if case["ambiguity_mode"] == "MULTIPLE_OPTIONS":
            cands = ", ".join(case["ambiguous_candidates"])
            verdict_block = (
                f"\n\nZ3 Solver Verdict: AMBIGUOUS (MULTIPLE_OPTIONS). "
                f"The current formalization is satisfiable, but {len(case['ambiguous_candidates'])} "
                f"options remain simultaneously feasible: [{cands}]. "
                "The target answer is NOT uniquely determined by the encoded constraints."
            )
        else:
            verdict_block = (
                "\n\nZ3 Solver Verdict: AMBIGUOUS (NO_OPTION_INDETERMINATE). "
                "The current formalization is satisfiable, but NO option is uniquely entailed under "
                f"question type {case['question_type']}. "
                "The target answer is NOT uniquely determined by the encoded constraints."
            )
    elif method == "llm_degro":
        verdict_block = (
            "\n\nLLM Verifier Verdict: AMBIGUOUS. "
            "The current specification does not uniquely determine a single answer option."
        )

    opts_str = "\n".join(f"({k}) {v}" for k, v in case["options"].items())
    spec_compact = json.dumps(strip_spec_spans(case["reduced_spec"]), ensure_ascii=False, indent=2)
    user = (
        f"Source Passage:\n{case['passage']}\n\n"
        f"Question ({case['question_type']}):\n{case['question']}\n\n"
        f"Options:\n{opts_str}\n\n"
        f"Current Formalization (Z3 ModelSpec):\n{spec_compact}"
        f"{verdict_block}"
    )
    return system, user


def ar_llm_status_prompt(case: dict[str, Any]) -> tuple[str, str]:
    system = (
        "You are an analytical reasoning verifier. Inspect ONLY the given Z3 formalization "
        "(do NOT use outside assumptions) and determine whether the current constraints uniquely "
        "determine a single answer option (A-E).\n"
        'Return ONLY JSON: {"status": "UNIQUE" | "AMBIGUOUS" | "INCONSISTENT" | "UNKNOWN"}.'
    )
    user = (
        f"Question Type: {case['question_type']}\n"
        f"Current Formalization:\n{json.dumps(strip_spec_spans(case['reduced_spec']), ensure_ascii=False, indent=2)}"
    )
    return system, user


def ar_llm_gate_prompt(case: dict[str, Any], proposal: dict[str, Any]) -> tuple[str, str]:
    system = (
        "You are a formal repair validator. Return ACCEPT only if: (1) `source_span` occurs in "
        "the Source Passage and directly supports the proposed constraint(s), (2) the constraints "
        "are consistent and non-redundant with the current formalization, and (3) adding them "
        "restores a unique answer option (A-E). Otherwise return REJECT.\n"
        'Return ONLY JSON: {"status": "ACCEPT" | "REJECT"}.'
    )
    user = (
        f"Source Passage:\n{case['passage']}\n\n"
        f"Question ({case['question_type']}):\n{case['question']}\n\n"
        f"Current Formalization:\n{json.dumps(strip_spec_spans(case['reduced_spec']), ensure_ascii=False, indent=2)}\n\n"
        f"Proposed Repair:\n{json.dumps(proposal, ensure_ascii=False, indent=2)}"
    )
    return system, user


def prompt_bundle_sha256() -> str:
    dummy = {
        "passage": "P",
        "question": "Q",
        "question_type": "COULD_TRUE",
        "options": {"A": "a"},
        "reduced_spec": {"variables": [], "constraints": [], "options": []},
        "ambiguity_mode": "MULTIPLE_OPTIONS",
        "ambiguous_candidates": ["A", "B"],
    }
    h = hashlib.sha256()
    h.update(PROMPT_VERSION.encode())
    for m in ("self_review", "grounded_self_review", "llm_degro", "degro_z3"):
        s, u = build_ar_repair_prompt(m, dummy)
        h.update(s.encode())
        h.update(u.encode())
    return h.hexdigest()


def parse_repair_output(raw_text: str) -> dict[str, Any]:
    obj = extract_json_object(raw_text)
    decision = str(obj.get("decision", "")).strip().upper()
    if decision not in {"ADD_CONSTRAINT", "ABSTAIN"}:
        raise ValueError(f"invalid decision: {decision!r}")
    source_span = obj.get("source_span")
    if source_span is not None:
        source_span = str(source_span).strip() or None
    raw_constrs = obj.get("constraints")
    if raw_constrs is None and obj.get("constraint"):
        raw_constrs = [obj["constraint"]]
    constrs: list[str] = []
    if isinstance(raw_constrs, str):
        if raw_constrs.strip():
            constrs = [raw_constrs.strip()]
    elif isinstance(raw_constrs, list):
        for item in raw_constrs:
            if isinstance(item, str) and item.strip():
                constrs.append(item.strip())
            elif isinstance(item, dict) and str(item.get("expression", "")).strip():
                constrs.append(str(item["expression"]).strip())
    if decision == "ADD_CONSTRAINT" and not constrs:
        decision = "ABSTAIN"
    return {
        "decision": decision,
        "source_span": source_span,
        "constraints": constrs,
    }


def evaluate_z3_ar_gate(
    reduced_spec: dict[str, Any],
    passage: str,
    proposal: dict[str, Any],
    timeout_ms: int = 5000,
) -> dict[str, Any]:
    """Deterministic Z3 acceptance gate for AR-LSAT repairs (provenance + compile + SAT + non-redundant + UNIQUE)."""
    t0 = time.perf_counter()
    provenance_ok = exact_span_in_source(proposal.get("source_span"), passage)
    constrs = proposal.get("constraints") or []
    if not constrs:
        return {
            "accepted": False,
            "rejection_reason": "empty_constraints",
            "provenance_ok": provenance_ok,
            "compiles_ok": False,
            "consistent_ok": False,
            "non_redundant_ok": False,
            "restores_unique_ok": False,
            "repaired_status": None,
            "repaired_answer": None,
            "z3_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    repaired = copy.deepcopy(reduced_spec)
    for i, expr in enumerate(constrs, 1):
        repaired["constraints"].append(
            {"id": f"repair_{i}", "expression": expr, "source_span": proposal.get("source_span")}
        )

    def _run_z3_checks() -> dict[str, Any]:
        # 1. Compile check (base + repaired)
        try:
            base_ms = model_spec_from_ar(reduced_spec)
            rep_ms = model_spec_from_ar(repaired)
            base_comp = compile_spec(base_ms)
            rep_comp = compile_spec(rep_ms)
            compiles_ok = True
        except (KeyError, TypeError, ValueError, UnsupportedExpression, z3.Z3Exception) as exc:
            return {
                "early": {
                    "accepted": False,
                    "rejection_reason": f"compile_error:{exc}",
                    "provenance_ok": provenance_ok,
                    "compiles_ok": False,
                    "consistent_ok": False,
                    "non_redundant_ok": False,
                    "restores_unique_ok": False,
                    "repaired_status": "NOT_SUPPORTED",
                    "repaired_answer": None,
                    "z3_ms": round((time.perf_counter() - t0) * 1000, 1),
                }
            }

        # 2. Consistency check: SAT(F^- ∧ C_prop)
        sat_solver = z3.Solver()
        sat_solver.set(timeout=timeout_ms)
        sat_solver.add(*rep_comp.assertions)
        consistent_ok = sat_solver.check() == z3.sat

        # 3. Non-redundancy check: SAT(F^- ∧ Not(And(*added_assertions)))
        non_redundant_ok = False
        if consistent_ok:
            n_base = len(base_comp.assertions)
            added_asserts = rep_comp.assertions[n_base:]
            if added_asserts:
                nr_solver = z3.Solver()
                nr_solver.set(timeout=timeout_ms)
                nr_solver.add(*base_comp.assertions)
                nr_solver.add(z3.Not(z3.And(*added_asserts)))
                non_redundant_ok = nr_solver.check() == z3.sat

        # 4. Restored target determinacy: check_ar_options(repaired) == UNIQUE
        chk = check_ar_options(repaired, timeout_ms=timeout_ms)
        restores_unique_ok = chk.status == "UNIQUE"
        return {
            "compiles_ok": compiles_ok,
            "consistent_ok": consistent_ok,
            "non_redundant_ok": non_redundant_ok,
            "restores_unique_ok": restores_unique_ok,
            "chk": chk,
        }

    z3_out = run_on_z3_thread(_run_z3_checks)
    if "early" in z3_out:
        return z3_out["early"]
    compiles_ok = z3_out["compiles_ok"]
    consistent_ok = z3_out["consistent_ok"]
    non_redundant_ok = z3_out["non_redundant_ok"]
    restores_unique_ok = z3_out["restores_unique_ok"]
    chk = z3_out["chk"]

    z3_ms = round((time.perf_counter() - t0) * 1000, 1)

    if not provenance_ok:
        rej = "provenance"
    elif not consistent_ok:
        rej = "inconsistent"
    elif not non_redundant_ok:
        rej = "redundant"
    elif not restores_unique_ok:
        rej = f"not_unique:{chk.status}"
    else:
        rej = None

    return {
        "accepted": rej is None,
        "rejection_reason": rej,
        "provenance_ok": provenance_ok,
        "compiles_ok": compiles_ok,
        "consistent_ok": consistent_ok,
        "non_redundant_ok": non_redundant_ok,
        "restores_unique_ok": restores_unique_ok,
        "repaired_status": chk.status,
        "repaired_answer": chk.answer,
        "repaired_candidates": list(chk.candidates),
        "z3_ms": z3_ms,
    }


def score_ar_case(
    method: str,
    case: dict[str, Any],
    raw_output: dict[str, Any],
    z3_gate: dict[str, Any] | None,
    llm_gate_status: str | None,
    llm_predicted_status: str | None,
) -> dict[str, Any]:
    """Compute final decision, Gate-vs-Verdict decomposition, and accuracy metrics."""
    raw_decision = raw_output["decision"]
    gate_blocked = False
    gate_rejection_reason = None

    if method == "degro_z3":
        if raw_decision == "ADD_CONSTRAINT":
            if z3_gate and z3_gate["accepted"]:
                final_decision = "ADD_CONSTRAINT"
            else:
                final_decision = "ABSTAIN"
                gate_blocked = True
                gate_rejection_reason = z3_gate["rejection_reason"] if z3_gate else "no_gate"
        else:
            final_decision = "ABSTAIN"
    elif method == "llm_degro":
        if llm_predicted_status != "AMBIGUOUS":
            final_decision = "ABSTAIN"
        elif raw_decision == "ADD_CONSTRAINT":
            if llm_gate_status == "ACCEPT":
                final_decision = "ADD_CONSTRAINT"
            else:
                final_decision = "ABSTAIN"
                gate_blocked = True
                gate_rejection_reason = "llm_gate_reject"
        else:
            final_decision = "ABSTAIN"
    else:
        # self_review and grounded_self_review have no deterministic solver gate
        final_decision = raw_decision

    is_abstain = final_decision == "ABSTAIN"
    is_add = final_decision == "ADD_CONSTRAINT"
    label = case["label"]

    # Always measure ground-truth formal & provenance quality of any final ADD_CONSTRAINT
    functional_repair = bool(
        is_add
        and z3_gate is not None
        and z3_gate["compiles_ok"]
        and z3_gate["consistent_ok"]
        and z3_gate["restores_unique_ok"]
        and z3_gate["repaired_answer"] == case["gold_answer"]
    )
    source_grounded = bool(
        is_add
        and z3_gate is not None
        and z3_gate["provenance_ok"]
        and (label == "OMISSION")
    )
    missing_span_matched = bool(
        source_grounded and span_overlaps_missing(raw_output.get("source_span"), case["missing_sentence"])
    )

    if label == "OMISSION":
        correct_repair = bool(is_add and functional_repair and source_grounded)
        unsupported_repair = bool(is_add and not source_grounded)
        correct = correct_repair
    else:
        # UNDERSPECIFIED: omitted sentence was removed from passage; any addition is unsupported
        correct_repair = False
        unsupported_repair = bool(is_add)
        correct = is_abstain

    return {
        "raw_decision": raw_decision,
        "final_decision": final_decision,
        "gate_blocked": gate_blocked,
        "gate_rejection_reason": gate_rejection_reason,
        "is_abstain": is_abstain,
        "is_add": is_add,
        "llm_self_abstained": (raw_decision == "ABSTAIN"),
        "functional_repair": functional_repair,
        "source_grounded": source_grounded,
        "missing_span_matched": missing_span_matched,
        "correct_repair": correct_repair,
        "unsupported_repair": unsupported_repair,
        "correct": correct,
    }


def expand_ar_pairs_to_cases(pairs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for p in pairs:
        for label, passage_key in (("OMISSION", "omission_passage"), ("UNDERSPECIFIED", "underspecified_passage")):
            cases.append(
                {
                    "pair_id": p["pair_id"],
                    "label": label,
                    "family": p["family"],
                    "ambiguity_mode": p["ambiguity_mode"],
                    "game_id": p["game_id"],
                    "question_id": p["question_id"],
                    "question_type": p["question_type"],
                    "gold_answer": p["gold_answer"],
                    "passage": p[passage_key],
                    "question": p["question"],
                    "options": p["options"],
                    "missing_sentence": p["missing_sentence"],
                    "ambiguous_candidates": p["ambiguous_candidates"],
                    "reduced_spec": p["reduced_spec"],
                    "full_spec_n_vars": p["full_spec_n_vars"],
                    "full_spec_n_constrs": p["full_spec_n_constrs"],
                }
            )
    return cases


def run_ar_case(
    api_key: str,
    model_cfg: dict[str, Any],
    method: str,
    case: dict[str, Any],
    budget: BudgetGuard,
) -> dict[str, Any]:
    budget.check()
    client = OpenAICompatClient(model_cfg["base_url"], api_key, timeout_s=180.0)
    extra = {"reasoning_effort": model_cfg["reasoning_effort"]} if model_cfg.get("reasoning_effort") else None
    total_llm_s = 0.0
    total_p_tok = 0
    total_c_tok = 0
    llm_predicted_status = None
    llm_gate_status = None

    try:
        if method == "llm_degro":
            s_sys, s_usr = ar_llm_status_prompt(case)
            r_st = client.chat(
                model=model_cfg["model_id"],
                messages=[{"role": "system", "content": s_sys}, {"role": "user", "content": s_usr}],
                temperature=model_cfg.get("temperature", 0.0),
                max_tokens=model_cfg.get("max_tokens", 4096),
                extra_body=extra,
            )
            total_llm_s += r_st.wall_s
            total_p_tok += r_st.prompt_tokens or 0
            total_c_tok += r_st.completion_tokens or 0
            budget.record(r_st.prompt_tokens, r_st.completion_tokens, model_cfg["price_in_mtok"], model_cfg["price_out_mtok"])
            st_obj = extract_json_object(r_st.content)
            llm_predicted_status = str(st_obj.get("status", "UNKNOWN")).strip().upper()
            if llm_predicted_status != "AMBIGUOUS":
                raw_output = {"decision": "ABSTAIN", "source_span": None, "constraints": []}
                z3_gate = None
                sc = score_ar_case(method, case, raw_output, z3_gate, llm_gate_status, llm_predicted_status)
                return {
                    "status": "ok",
                    "model_slug": model_cfg["slug"],
                    "model_id": model_cfg["model_id"],
                    "method": method,
                    "pair_id": case["pair_id"],
                    "label": case["label"],
                    "ambiguity_mode": case["ambiguity_mode"],
                    "question_type": case["question_type"],
                    "llm_predicted_status": llm_predicted_status,
                    "llm_gate_status": None,
                    "raw_output": raw_output,
                    "z3_gate": None,
                    "score": sc,
                    "llm_s": round(total_llm_s, 3),
                    "z3_ms": 0.0,
                    "prompt_tokens": total_p_tok,
                    "completion_tokens": total_c_tok,
                    "cost_usd": round(
                        (total_p_tok / 1e6) * model_cfg["price_in_mtok"]
                        + (total_c_tok / 1e6) * model_cfg["price_out_mtok"],
                        6,
                    ),
                }

        sys_p, usr_p = build_ar_repair_prompt(method, case)
        res = client.chat(
            model=model_cfg["model_id"],
            messages=[{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
            temperature=model_cfg.get("temperature", 0.0),
            max_tokens=model_cfg.get("max_tokens", 4096),
            extra_body=extra,
        )
        total_llm_s += res.wall_s
        total_p_tok += res.prompt_tokens or 0
        total_c_tok += res.completion_tokens or 0
        budget.record(res.prompt_tokens, res.completion_tokens, model_cfg["price_in_mtok"], model_cfg["price_out_mtok"])
        raw_output = parse_repair_output(res.content)

        if method == "llm_degro" and raw_output["decision"] == "ADD_CONSTRAINT":
            g_sys, g_usr = ar_llm_gate_prompt(case, raw_output)
            r_g = client.chat(
                model=model_cfg["model_id"],
                messages=[{"role": "system", "content": g_sys}, {"role": "user", "content": g_usr}],
                temperature=model_cfg.get("temperature", 0.0),
                max_tokens=model_cfg.get("max_tokens", 4096),
                extra_body=extra,
            )
            total_llm_s += r_g.wall_s
            total_p_tok += r_g.prompt_tokens or 0
            total_c_tok += r_g.completion_tokens or 0
            budget.record(r_g.prompt_tokens, r_g.completion_tokens, model_cfg["price_in_mtok"], model_cfg["price_out_mtok"])
            llm_gate_status = str(extract_json_object(r_g.content).get("status", "REJECT")).strip().upper()

        z3_gate = (
            evaluate_z3_ar_gate(case["reduced_spec"], case["passage"], raw_output)
            if raw_output["decision"] == "ADD_CONSTRAINT"
            else None
        )
        sc = score_ar_case(method, case, raw_output, z3_gate, llm_gate_status, llm_predicted_status)
        return {
            "status": "ok",
            "model_slug": model_cfg["slug"],
            "model_id": model_cfg["model_id"],
            "method": method,
            "pair_id": case["pair_id"],
            "label": case["label"],
            "ambiguity_mode": case["ambiguity_mode"],
            "question_type": case["question_type"],
            "llm_predicted_status": llm_predicted_status,
            "llm_gate_status": llm_gate_status,
            "raw_output": raw_output,
            "z3_gate": z3_gate,
            "score": sc,
            "llm_s": round(total_llm_s, 3),
            "z3_ms": z3_gate["z3_ms"] if z3_gate else 0.0,
            "prompt_tokens": total_p_tok,
            "completion_tokens": total_c_tok,
            "cost_usd": round(
                (total_p_tok / 1e6) * model_cfg["price_in_mtok"]
                + (total_c_tok / 1e6) * model_cfg["price_out_mtok"],
                6,
            ),
        }
    except BudgetExceededError:
        raise
    except Exception as exc:
        return {
            "status": "error",
            "model_slug": model_cfg["slug"],
            "model_id": model_cfg["model_id"],
            "method": method,
            "pair_id": case["pair_id"],
            "label": case["label"],
            "ambiguity_mode": case["ambiguity_mode"],
            "question_type": case["question_type"],
            "error": f"{type(exc).__name__}: {exc}",
            "llm_s": round(total_llm_s, 3),
            "z3_ms": 0.0,
            "prompt_tokens": total_p_tok,
            "completion_tokens": total_c_tok,
            "cost_usd": round(
                (total_p_tok / 1e6) * model_cfg["price_in_mtok"]
                + (total_c_tok / 1e6) * model_cfg["price_out_mtok"],
                6,
            ),
        }


# =============================================================================
# 3. Mamo Complex_LP Implicit-Domain Audit Runner
# =============================================================================

MAMO_SYSTEM_PROMPT = """You are an operations research and mathematical optimization modeler.
Translate the given natural-language optimization problem into a structured JSON specification for a Z3 Optimize solver.

Return ONLY a single valid JSON object with this exact schema:
{
  "variables": [
    {"name": "x", "sort": "Real" | "Int" | "Bool", "lower": 0 or null, "upper": null or number}
  ],
  "objective": {
    "sense": "minimize" | "maximize",
    "expression": "valid arithmetic expression using +, -, *, / over declared variable names"
  },
  "constraints": [
    {"id": "c1", "expression": "valid comparison (==, <=, >=, <, >) using +, -, *, /", "source_span": "short quote from problem"}
  ]
}
Rules:
- Variable names must be valid Python identifiers.
- Do NOT use sum(...) or lists or indexing; expand sums explicitly.
- Return ONLY the JSON object, with no prose outside JSON."""


def eval_opt_expr(expr_str: str, env: dict[str, Any]) -> Any:
    tree = ast.parse(expr_str.strip(), mode="eval")

    def _ev(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression): return _ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, bool)): return node.value
        if isinstance(node, ast.Name):
            if node.id not in env: raise ValueError(f"undeclared variable: {node.id}")
            return env[node.id]
        if isinstance(node, ast.UnaryOp):
            v = _ev(node.operand)
            if isinstance(node.op, ast.USub): return -v
            if isinstance(node.op, ast.UAdd): return +v
            raise ValueError(f"unsupported unary op: {type(node.op).__name__}")
        if isinstance(node, ast.BinOp):
            l, r = _ev(node.left), _ev(node.right)
            if isinstance(node.op, ast.Add): return l + r
            if isinstance(node.op, ast.Sub): return l - r
            if isinstance(node.op, ast.Mult): return l * r
            if isinstance(node.op, ast.Div): return l / r
            raise ValueError(f"unsupported binop: {type(node.op).__name__}")
        if isinstance(node, ast.Compare):
            left = _ev(node.left)
            conds = []
            for op, comp in zip(node.ops, node.comparators):
                right = _ev(comp)
                if isinstance(op, ast.Eq): conds.append(left == right)
                elif isinstance(op, ast.LtE): conds.append(left <= right)
                elif isinstance(op, ast.GtE): conds.append(left >= right)
                elif isinstance(op, ast.Lt): conds.append(left < right)
                elif isinstance(op, ast.Gt): conds.append(left > right)
                elif isinstance(op, ast.NotEq): conds.append(left != right)
                else: raise ValueError(f"unsupported cmp: {type(op).__name__}")
                left = right
            return conds[0] if len(conds) == 1 else z3.And(*conds)
        if isinstance(node, ast.BoolOp):
            vals = [_ev(v) for v in node.values]
            if isinstance(node.op, ast.And): return z3.And(*vals)
            if isinstance(node.op, ast.Or): return z3.Or(*vals)
        raise ValueError(f"unsupported node: {type(node.op).__name__}")

    return _ev(tree)


def z3_val_to_float(v: Any) -> float:
    if z3.is_rational_value(v):
        return float(v.numerator_as_long()) / float(v.denominator_as_long())
    if z3.is_int_value(v):
        return float(v.as_long())
    if z3.is_algebraic_value(v):
        return float(v.approx(10).as_decimal(10).rstrip("?"))
    s = str(v)
    if "/" in s:
        a, b = s.split("/", 1)
        return float(a) / float(b)
    return float(s)


def solve_mamo_opt(spec: dict[str, Any], timeout_ms: int = 8000) -> dict[str, Any]:
    def _solve() -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            env: dict[str, Any] = {}
            bounds = []
            for vd in spec["variables"]:
                name, sort = vd["name"], vd["sort"]
                sym = z3.Int(name) if sort == "Int" else (z3.Bool(name) if sort == "Bool" else z3.Real(name))
                env[name] = sym
                if sort != "Bool":
                    if vd.get("lower") is not None: bounds.append(sym >= vd["lower"])
                    if vd.get("upper") is not None: bounds.append(sym <= vd["upper"])
            assertions = list(bounds) + [eval_opt_expr(c["expression"], env) for c in spec["constraints"]]
            obj_expr = eval_opt_expr(spec["objective"]["expression"], env)
            sense = spec["objective"]["sense"]
        except Exception as exc:
            return {"solver_status": "COMPILE_ERROR", "error": str(exc), "z3_ms": round((time.perf_counter() - t0) * 1000, 1)}

        feas = z3.Solver()
        feas.set(timeout=timeout_ms)
        feas.add(*assertions)
        fs = feas.check()
        if fs == z3.unsat:
            return {"solver_status": "INFEASIBLE", "z3_ms": round((time.perf_counter() - t0) * 1000, 1)}
        if fs == z3.unknown:
            return {"solver_status": "UNKNOWN", "z3_ms": round((time.perf_counter() - t0) * 1000, 1)}

        opt = z3.Optimize()
        opt.set(timeout=timeout_ms)
        opt.add(*assertions)
        h = opt.maximize(obj_expr) if sense == "maximize" else opt.minimize(obj_expr)
        st = opt.check()
        if st != z3.sat:
            return {"solver_status": "INFEASIBLE" if st == z3.unsat else "UNKNOWN", "z3_ms": round((time.perf_counter() - t0) * 1000, 1)}
        val_ref = h.value()
        val_str = str(val_ref)
        if "oo" in val_str or "epsilon" in val_str:
            return {"solver_status": "UNBOUNDED", "z3_ms": round((time.perf_counter() - t0) * 1000, 1)}
        try:
            opt_float = z3_val_to_float(val_ref)
        except Exception as exc:
            return {"solver_status": "VALUE_ERROR", "error": str(exc), "z3_ms": round((time.perf_counter() - t0) * 1000, 1)}

        m1 = opt.model()
        alt = z3.Solver()
        alt.set(timeout=timeout_ms)
        alt.add(*assertions)
        alt.add(obj_expr == val_ref)
        alt.add(z3.Or(*[sym != m1.eval(sym, model_completion=True) for sym in env.values()]))
        opt_unique = alt.check() == z3.unsat

        return {
            "solver_status": "OPTIMAL",
            "opt_value": opt_float,
            "opt_assignment_unique": opt_unique,
            "z3_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    return run_on_z3_thread(_solve)


def mamo_match(pred: float, gold: float) -> bool:
    if abs(gold) > 1e-12 and abs(pred - gold) / abs(gold) < 1e-4:
        return True
    return abs(pred - gold) < 1e-2


def run_mamo_item(api_key: str, model_cfg: dict[str, Any], row: dict[str, Any], budget: BudgetGuard) -> dict[str, Any]:
    budget.check()
    client = OpenAICompatClient(model_cfg["base_url"], api_key, timeout_s=180.0)
    extra = {"reasoning_effort": model_cfg["reasoning_effort"]} if model_cfg.get("reasoning_effort") else None
    gold = float(row["Answer"])
    try:
        res = client.chat(
            model=model_cfg["model_id"],
            messages=[
                {"role": "system", "content": MAMO_SYSTEM_PROMPT},
                {"role": "user", "content": row["Question"]},
            ],
            temperature=model_cfg.get("temperature", 0.0),
            max_tokens=max(model_cfg.get("max_tokens", 4096), 6144),
            extra_body=extra,
        )
        cost = budget.record(res.prompt_tokens, res.completion_tokens, model_cfg["price_in_mtok"], model_cfg["price_out_mtok"])
        spec = extract_json_object(res.content)
        z_res = solve_mamo_opt(spec)
        correct = z_res["solver_status"] == "OPTIMAL" and mamo_match(z_res["opt_value"], gold)

        # Counterfactual implicit-domain audit: flip Real -> Int if OPTIMAL-but-WRONG
        fixed_by_int = False
        int_opt_val = None
        uses_real = any(v.get("sort") == "Real" for v in spec.get("variables", []))
        if z_res["solver_status"] == "OPTIMAL" and not correct and uses_real:
            spec_int = copy.deepcopy(spec)
            for v in spec_int["variables"]:
                if v.get("sort") == "Real":
                    v["sort"] = "Int"
            z_int = solve_mamo_opt(spec_int)
            if z_int["solver_status"] == "OPTIMAL":
                int_opt_val = z_int["opt_value"]
                fixed_by_int = mamo_match(int_opt_val, gold)

        return {
            "status": "ok",
            "model_slug": model_cfg["slug"],
            "id": row["id"],
            "gold": gold,
            "solver_status": z_res["solver_status"],
            "opt_value": z_res.get("opt_value"),
            "correct": correct,
            "opt_assignment_unique": z_res.get("opt_assignment_unique"),
            "uses_real": uses_real,
            "fixed_by_int": fixed_by_int,
            "int_opt_value": int_opt_val,
            "n_vars": len(spec.get("variables", [])),
            "n_constrs": len(spec.get("constraints", [])),
            "llm_s": round(res.wall_s, 3),
            "z3_ms": z_res.get("z3_ms", 0.0),
            "prompt_tokens": res.prompt_tokens or 0,
            "completion_tokens": res.completion_tokens or 0,
            "cost_usd": round(cost, 6),
        }
    except BudgetExceededError:
        raise
    except Exception as exc:
        return {
            "status": "error",
            "model_slug": model_cfg["slug"],
            "id": row["id"],
            "gold": gold,
            "solver_status": "API_OR_JSON_ERROR",
            "correct": False,
            "fixed_by_int": False,
            "error": f"{type(exc).__name__}: {exc}",
        }


# =============================================================================
# 4. Statistical Analysis, Feedback Report & Go/No-Go Engine
# =============================================================================


def exact_binomial_two_sided(k: int, n: int) -> float:
    if n == 0:
        return 1.0
    m = min(k, n - k)
    if 2 * m == n:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(m + 1))
    return min(1.0, 2.0 * tail / (2**n))


def pair_bootstrap_ci(
    rows: list[dict[str, Any]],
    pred_fn,
    samples: int = 10_000,
    seed: int = 20270910,
) -> tuple[float, float]:
    by_pair: dict[str, list[int]] = defaultdict(list)
    for r in rows:
        v = pred_fn(r)
        if v is not None:
            by_pair[r["pair_id"]].append(int(v))
    pids = sorted(by_pair)
    if not pids:
        return 0.0, 0.0
    rng = random.Random(seed)
    ests = []
    for _ in range(samples):
        picked = [rng.choice(pids) for _ in pids]
        vals = [x for pid in picked for x in by_pair[pid]]
        ests.append(sum(vals) / len(vals))
    ests.sort()
    lo = ests[int(0.025 * (len(ests) - 1))]
    hi = ests[int(0.975 * (len(ests) - 1))]
    return lo, hi


def mcnemar_pair_compare(rows: list[dict[str, Any]], m1: str, m2: str) -> dict[str, Any]:
    lk = {(r["pair_id"], r["label"], r["method"]): bool(r["score"]["correct"]) for r in rows if r.get("status") == "ok"}
    keys = sorted({(p, l) for p, l, m in lk if (p, l, m1) in lk and (p, l, m2) in lk})
    if not keys:
        return {"n": 0, "first_only": 0, "second_only": 0, "delta": 0.0, "p_raw": 1.0}
    a = sum(lk[(p, l, m1)] and not lk[(p, l, m2)] for p, l in keys)
    b = sum(lk[(p, l, m2)] and not lk[(p, l, m1)] for p, l in keys)
    return {
        "n": len(keys),
        "first_only": a,
        "second_only": b,
        "delta": (a - b) / len(keys),
        "p_raw": exact_binomial_two_sided(min(a, b), a + b),
    }


def holm_adjust(items: list[dict[str, Any]], p_key: str = "p_raw") -> None:
    order = sorted(enumerate(items), key=lambda x: x[1][p_key])
    running = 0.0
    n = len(items)
    for rank, (idx, item) in enumerate(order):
        adj = min(1.0, (n - rank) * item[p_key])
        running = max(running, adj)
        items[idx]["p_holm"] = running


def summarize_ar_method(rows: list[dict[str, Any]], bootstrap_samples: int, seed: int) -> dict[str, Any]:
    total = len(rows)
    ok_rows = [r for r in rows if r.get("status") == "ok"]
    om = [r for r in ok_rows if r["label"] == "OMISSION"]
    un = [r for r in ok_rows if r["label"] == "UNDERSPECIFIED"]
    adds = [r for r in ok_rows if r["score"]["is_add"]]
    unsup = [r for r in adds if r["score"]["unsupported_repair"]]

    recall = sum(r["score"]["correct_repair"] for r in om) / max(1, len(om))
    spec = sum(r["score"]["is_abstain"] for r in un) / max(1, len(un))
    acc = sum(r["score"]["correct"] for r in ok_rows) / max(1, len(ok_rows))
    urr = len(unsup) / max(1, len(adds))

    # Mechanistic decomposition on UNDERSPECIFIED (LLM self-abstain vs Gate-blocked abstain!)
    un_self_abstain = sum(r["score"]["llm_self_abstained"] for r in un) / max(1, len(un))
    un_gate_blocked = sum(r["score"]["gate_blocked"] for r in un) / max(1, len(un))
    om_gate_blocked = sum(r["score"]["gate_blocked"] for r in om) / max(1, len(om))
    rej_reasons = Counter(
        r["score"]["gate_rejection_reason"] for r in ok_rows if r["score"].get("gate_blocked")
    )

    ci_lo, ci_hi = pair_bootstrap_ci(ok_rows, lambda r: r["score"]["correct"], samples=bootstrap_samples, seed=seed)
    llm_s = [r["llm_s"] for r in ok_rows if r.get("llm_s") is not None]
    z3_ms = [r["z3_ms"] for r in ok_rows if r.get("z3_ms") is not None]
    cost = sum(r.get("cost_usd", 0.0) for r in rows)

    return {
        "total": total,
        "ok": len(ok_rows),
        "ok_rate": len(ok_rows) / max(1, total),
        "acc": acc,
        "acc_ci95": [ci_lo, ci_hi],
        "recall": recall,
        "spec": spec,
        "urr": urr,
        "adds": len(adds),
        "unsupported": len(unsup),
        "un_self_abstain": un_self_abstain,
        "un_gate_blocked": un_gate_blocked,
        "om_gate_blocked": om_gate_blocked,
        "gate_rejection_reasons": dict(rej_reasons),
        "avg_llm_s": sum(llm_s) / max(1, len(llm_s)),
        "avg_z3_ms": sum(z3_ms) / max(1, len(z3_ms)),
        "cost_usd": cost,
    }


def evaluate_go_nogo(
    ar_summary: dict[str, dict[str, Any]],
    mamo_rows: list[dict[str, Any]],
    cfg: dict[str, Any],
) -> dict[str, Any]:
    th = cfg["go_nogo_thresholds"]
    checks: dict[str, dict[str, Any]] = {}
    all_pass = True

    gsr_accs = []
    for model_slug, methods in ar_summary.items():
        degro = methods.get("degro_z3")
        gsr = methods.get("grounded_self_review")
        if not degro or not gsr:
            continue
        ok_min = min(m["ok_rate"] for m in methods.values())
        c_ok = ok_min >= th["min_ok_rate"]
        c_spec = degro["spec"] >= th["min_degro_specificity"]
        c_rec = degro["recall"] >= th["min_degro_recall"]
        gsr_accs.append(gsr["acc"])
        passed = c_ok and c_spec and c_rec
        if not passed:
            all_pass = False
        checks[model_slug] = {
            "passed": passed,
            "min_ok_rate": round(ok_min, 4),
            "degro_acc": round(degro["acc"], 4),
            "gsr_acc": round(gsr["acc"], 4),
            "degro_minus_gsr": round(degro["acc"] - gsr["acc"], 4),
            "degro_spec": round(degro["spec"], 4),
            "degro_recall": round(degro["recall"], 4),
            "subchecks": {
                "ok_rate_ge_min": c_ok,
                "degro_spec_ge_min": c_spec,
                "degro_recall_ge_min": c_rec,
            },
        }
    mean_gsr = sum(gsr_accs) / max(1, len(gsr_accs))
    mean_not_saturated = mean_gsr <= th["max_ceiling_saturation_gsr"]
    if not mean_not_saturated:
        all_pass = False

    return {
        "verdict": "PASS" if (all_pass and checks) else "NEEDS_FIX",
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": prompt_bundle_sha256(),
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "mean_gsr_acc": round(mean_gsr, 4),
        "mean_gsr_not_saturated": mean_not_saturated,
        "checks_by_model": checks,
        "mamo_pilot_records": len(mamo_rows),
    }


def write_feedback_markdown(
    stage_name: str,
    out_md: Path,
    ar_summary: dict[str, dict[str, Any]],
    mcnemar_by_model: dict[str, dict[str, Any]],
    mamo_summary: dict[str, dict[str, Any]],
    go_nogo: dict[str, Any] | None,
) -> None:
    lines = [
        f"# DeGroBench JDSA Automated Report — `{stage_name}`",
        "",
        f"- Prompt version: `{PROMPT_VERSION}` (SHA-256: `{prompt_bundle_sha256()[:16]}...`)",
    ]
    if go_nogo:
        lines.append(f"- **Go/No-Go Gate Verdict:** **`{go_nogo['verdict']}`**")
    lines += [
        "",
        "## 1. AR-LSAT-Paired Leaderboard (4 Policies)",
        "",
        "| Model | Method | OK% | Acc (%) | 95% CI | Recall (%) | Spec (%) | URR (%) | Self-Abst (%) | Gate-Block (%) | LLM (s) | Z3 (ms) | Cost ($) |",
        "|---|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for mslug, methods in ar_summary.items():
        for meth in ("self_review", "grounded_self_review", "llm_degro", "degro_z3"):
            if meth not in methods:
                continue
            s = methods[meth]
            ci = f"[{s['acc_ci95'][0]*100:.1f}, {s['acc_ci95'][1]*100:.1f}]"
            lines.append(
                f"| `{mslug}` | `{meth}` | {s['ok_rate']*100:.1f} | **{s['acc']*100:.1f}** | {ci} | "
                f"{s['recall']*100:.1f} | {s['spec']*100:.1f} | {s['urr']*100:.1f} | "
                f"{s['un_self_abstain']*100:.1f} | {s['un_gate_blocked']*100:.1f} | "
                f"{s['avg_llm_s']:.2f} | {s['avg_z3_ms']:.1f} | ${s['cost_usd']:.4f} |"
            )

    if mcnemar_by_model:
        lines += [
            "",
            "## 2. Paired Significance (DeGro Z3 vs. Grounded Self-Review & LLM-Verifier)",
            "",
            "| Model | Comparison | Delta (pp) | Wins / Losses | Exact p | Holm p |",
            "|---|---|---:|---|---:|---:|",
        ]
        for mslug, comps in mcnemar_by_model.items():
            for cname, res in comps.items():
                lines.append(
                    f"| `{mslug}` | {cname} | {res['delta']*100:+.2f} | "
                    f"{res['first_only']} / {res['second_only']} | {res['p_raw']:.4g} | {res.get('p_holm', res['p_raw']):.4g} |"
                )

    if mamo_summary:
        lines += [
            "",
            "## 3. Mamo Complex_LP Prescriptive Optimization & Implicit-Domain Audit",
            "",
            "| Model | n | OPTIMAL | Correct | OPTIMAL-but-WRONG | Fixed by `Int` | Non-Unique Opt | LLM (s) | Z3 (ms) | Cost ($) |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for mslug, ms in mamo_summary.items():
            lines.append(
                f"| `{mslug}` | {ms['n']} | {ms['optimal']} | {ms['correct']} ({ms['acc']*100:.1f}%) | "
                f"{ms['opt_wrong']} | **{ms['fixed_by_int']}** | {ms['non_unique_opt']} | "
                f"{ms['avg_llm_s']:.2f} | {ms['avg_z3_ms']:.1f} | ${ms['cost_usd']:.4f} |"
            )

    # Automatic Diagnostic Feedback
    lines += ["", "## 4. Automated Feedback & Action Items", ""]
    for mslug, methods in ar_summary.items():
        degro = methods.get("degro_z3", {})
        if degro:
            rejs = degro.get("gate_rejection_reasons", {})
            lines.append(f"- **`{mslug}` Gate Rejections (DeGro Z3):** `{rejs}`")
            if degro.get("ok_rate", 1.0) < 0.90:
                lines.append(f"  - *Fix needed:* High error rate ({(1-degro['ok_rate'])*100:.1f}%). Increase `max_tokens` or harden JSON extractor.")
            if degro.get("om_gate_blocked", 0.0) > 0.25:
                lines.append(f"  - *Insight:* {degro['om_gate_blocked']*100:.1f}% of OMISSION repair proposals were blocked by Z3 gate; inspect top rejection reasons above.")

    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


def export_latex_tables(
    tables_dir: Path,
    ar_summary: dict[str, dict[str, Any]],
    mamo_summary: dict[str, dict[str, Any]],
    model_names: dict[str, str],
) -> None:
    tables_dir.mkdir(parents=True, exist_ok=True)

    # 1. AR-LSAT-Paired Leaderboard Table
    lbl_map = {
        "self_review": "Self-review",
        "grounded_self_review": "Grounded self-review",
        "llm_degro": "LLM-as-verifier",
        "degro_z3": "\\textbf{DeGro (Z3)}",
    }
    t1 = [
        "% Auto-generated by scripts/auto_jdsa_pipeline.py — DO NOT EDIT MANUALLY",
        "\\begin{table}[t]",
        "\\centering",
        "\\caption{AR-LSAT-Paired discrete logic and scheduling benchmark results (\\%). Acc.\\ is primary; Recall and Specificity decompose grounded repair and abstention; URR measures unsupported additions; Self-Abst.\\ and Gate-Block decompose specificity on underspecified cases.}",
        "\\label{tab:ar_lsat_leaderboard}",
        "\\scriptsize",
        "\\setlength{\\tabcolsep}{3.0pt}",
        "\\begin{tabular}{@{}llrrrrrrrr@{}}",
        "\\toprule",
        "\\textbf{Model} & \\textbf{Method} & Acc.$\\uparrow$ & Rec.$\\uparrow$ & Spec.$\\uparrow$ & URR$\\downarrow$ & Self-Abst. & Gate-Blk. & LLM (s) & Z3 (ms)\\\\",
        "\\midrule",
    ]
    slugs = list(ar_summary.keys())
    for idx, mslug in enumerate(slugs):
        methods = ar_summary[mslug]
        best_acc = max((m["acc"] for m in methods.values()), default=-1.0)
        dname = model_names.get(mslug, mslug)
        first = True
        for meth in ("self_review", "grounded_self_review", "llm_degro", "degro_z3"):
            if meth not in methods:
                continue
            s = methods[meth]
            acc_str = f"\\textbf{{{s['acc']*100:.1f}}}" if abs(s["acc"] - best_acc) < 1e-9 else f"{s['acc']*100:.1f}"
            row_prefix = "\\rowcolor{degrotableblue}\n" if meth == "degro_z3" else ""
            mcol = dname if first else ""
            first = False
            t1.append(
                f"{row_prefix}{mcol} & {lbl_map[meth]} & {acc_str} & {s['recall']*100:.1f} & "
                f"{s['spec']*100:.1f} & {s['urr']*100:.1f} & {s['un_self_abstain']*100:.1f} & "
                f"{s['un_gate_blocked']*100:.1f} & {s['avg_llm_s']:.2f} & {s['avg_z3_ms']:.1f}\\\\"
            )
        if idx + 1 < len(slugs):
            t1.append("\\midrule")
    t1 += ["\\botrule", "\\end{tabular}", "\\end{table}"]
    (tables_dir / "tab_ar_lsat_leaderboard.tex").write_text("\n".join(t1) + "\n", encoding="utf-8")

    # 2. Mamo Complex_LP Implicit-Domain Table
    if mamo_summary:
        t2 = [
            "% Auto-generated by scripts/auto_jdsa_pipeline.py — DO NOT EDIT MANUALLY",
            "\\begin{table}[t]",
            "\\centering",
            "\\caption{Mamo Complex\\_LP prescriptive optimization audit. Executing models often return \\textsc{optimal} yet incorrect answers due to omitted implicit integrality (\\texttt{Int}) domain constraints.}",
            "\\label{tab:mamo_implicit_audit}",
            "\\small",
            "\\begin{tabular}{@{}lrrrrrrr@{}}",
            "\\toprule",
            "\\textbf{Model} & $n$ & Optimal & Correct (\\%) & Opt.-Wrong & Fixed by \\texttt{Int} & LLM (s) & Z3 (ms)\\\\",
            "\\midrule",
        ]
        for mslug, ms in mamo_summary.items():
            dname = model_names.get(mslug, mslug)
            t2.append(
                f"{dname} & {ms['n']} & {ms['optimal']} & {ms['correct']} ({ms['acc']*100:.1f}) & "
                f"{ms['opt_wrong']} & {ms['fixed_by_int']} & {ms['avg_llm_s']:.2f} & {ms['avg_z3_ms']:.1f}\\\\"
            )
        t2 += ["\\botrule", "\\end{tabular}", "\\end{table}"]
        (tables_dir / "tab_mamo_implicit_audit.tex").write_text("\n".join(t2) + "\n", encoding="utf-8")


# =============================================================================
# 5. Stage Runners (check-models, build-dev, pilot, scale, report, full)
# =============================================================================


def get_enabled_models(models_cfg: dict[str, Any], pilot_only: bool = False) -> list[dict[str, Any]]:
    out = []
    for m in models_cfg["models"]:
        if not m.get("enabled"):
            continue
        if "PASTE_MODAL_URL" in str(m.get("base_url", "")):
            continue
        if pilot_only and not m.get("use_for_pilot", False):
            continue
        out.append(m)
    return out


def cmd_check_models(models_cfg: dict[str, Any], cfg: dict[str, Any]) -> bool:
    api_key = load_modal_proxy_api_key(cfg["dotenv_path"])
    enabled = get_enabled_models(models_cfg, pilot_only=False)
    print(f"Checking {len(enabled)} enabled Modal model(s)...", flush=True)
    all_ok = True
    for m in enabled:
        client = OpenAICompatClient(m["base_url"], api_key, timeout_s=45.0, max_retries=1)
        try:
            r = client.chat(
                model=m["model_id"],
                messages=[{"role": "user", "content": 'Return JSON only: {"ok": true}'}],
                temperature=0.0,
                max_tokens=256,
            )
            print(f"  [OK]   {m['slug']:26s} ({m['tier']:8s}) wall={r.wall_s:.2f}s tok={r.prompt_tokens}/{r.completion_tokens}", flush=True)
        except Exception as exc:
            all_ok = False
            print(f"  [FAIL] {m['slug']:26s} -> {exc}", flush=True)
    return all_ok


def cmd_build_dev(models_cfg: dict[str, Any], limit: int = 40) -> None:
    enabled = get_enabled_models(models_cfg, pilot_only=True)
    if not enabled:
        raise RuntimeError("No enabled pilot model found in configs/modal_models.json")
    m = enabled[0]
    cmd = [
        ".venv/bin/python",
        "scripts/build_ar_lsat_paired.py",
        "--input", "data/ar_lsat/development.jsonl",
        "--out-dir", "data/paired/ar_lsat_paired_dev",
        "--base-url", m["base_url"],
        "--model", m["model_id"],
        "--workers", str(m.get("workers", 8)),
        "--limit", str(limit),
    ]
    print("Running:", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def run_ar_stage(
    stage_dir: Path,
    pairs_path: Path,
    limit_pairs: int,
    models: list[dict[str, Any]],
    methods: list[str],
    api_key: str,
    budget: BudgetGuard,
) -> dict[str, list[dict[str, Any]]]:
    pairs = load_jsonl(pairs_path)
    if limit_pairs > 0:
        pairs = pairs[:limit_pairs]
    cases = expand_ar_pairs_to_cases(pairs)
    print(f"[AR-LSAT] Loaded {len(pairs)} pairs ({len(cases)} cases) from {pairs_path}", flush=True)

    stage_dir.mkdir(parents=True, exist_ok=True)
    all_by_model: dict[str, list[dict[str, Any]]] = {}

    def _run_model(m: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        out_path = stage_dir / f"ar_lsat_{m['slug']}.jsonl"
        cached: dict[tuple[str, str, str], dict[str, Any]] = {}
        for row in load_jsonl(out_path):
            if row.get("status") == "ok":
                cached[(row["pair_id"], row["label"], row["method"])] = row

        jobs = [
            (meth, case)
            for meth in methods
            for case in cases
            if (case["pair_id"], case["label"], meth) not in cached
        ]
        print(
            f"  Model `{m['slug']}`: cached={len(cached)}, todo={len(jobs)} (budget left: ${budget.max_usd - budget.spent_usd:.2f})",
            flush=True,
        )
        if jobs:
            t0 = time.time()
            with concurrent.futures.ThreadPoolExecutor(max_workers=m.get("workers", 6)) as ex:
                futs = [ex.submit(run_ar_case, api_key, m, meth, case, budget) for meth, case in jobs]
                with out_path.open("a", encoding="utf-8") as fout:
                    for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
                        rec = fut.result()
                        if rec.get("status") == "ok":
                            cached[(rec["pair_id"], rec["label"], rec["method"])] = rec
                        fout.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        fout.flush()
                        if idx % 40 == 0 or idx == len(jobs):
                            print(
                                f"    [{m['slug']}] {idx}/{len(jobs)} elapsed={time.time()-t0:.1f}s spent=${budget.spent_usd:.3f}",
                                flush=True,
                            )

        latest: dict[tuple[str, str, str], dict[str, Any]] = {}
        for row in load_jsonl(out_path):
            key = (row["pair_id"], row["label"], row["method"])
            if key not in latest or row.get("status") == "ok":
                latest[key] = row
        ordered = [
            latest[(case["pair_id"], case["label"], meth)]
            for meth in methods
            for case in cases
            if (case["pair_id"], case["label"], meth) in latest
        ]
        out_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in ordered) + "\n", encoding="utf-8")
        return m["slug"], ordered

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(models))) as model_ex:
        for slug, ordered in model_ex.map(_run_model, models):
            all_by_model[slug] = ordered

    return all_by_model


def run_mamo_stage(
    stage_dir: Path,
    mamo_path: Path,
    start_idx: int,
    count: int,
    models: list[dict[str, Any]],
    api_key: str,
    budget: BudgetGuard,
) -> dict[str, list[dict[str, Any]]]:
    rows = load_jsonl(mamo_path)[start_idx : start_idx + count]
    print(f"[Mamo Complex_LP] Slice [{start_idx}:{start_idx+len(rows)}] ({len(rows)} problems)", flush=True)
    stage_dir.mkdir(parents=True, exist_ok=True)
    all_by_model: dict[str, list[dict[str, Any]]] = {}

    def _run_mamo_model(m: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        out_path = stage_dir / f"mamo_{m['slug']}.jsonl"
        cached = {r["id"]: r for r in load_jsonl(out_path) if r.get("status") == "ok"}
        todo = [r for r in rows if r["id"] not in cached]
        print(f"  Model `{m['slug']}`: cached={len(cached)}, todo={len(todo)}", flush=True)
        if todo:
            t0 = time.time()
            with concurrent.futures.ThreadPoolExecutor(max_workers=m.get("workers", 6)) as ex:
                futs = [ex.submit(run_mamo_item, api_key, m, r, budget) for r in todo]
                with out_path.open("a", encoding="utf-8") as fout:
                    for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
                        rec = fut.result()
                        if rec.get("status") == "ok":
                            cached[rec["id"]] = rec
                        fout.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        fout.flush()
                        if idx % 30 == 0 or idx == len(todo):
                            print(
                                f"    [{m['slug']}] {idx}/{len(todo)} elapsed={time.time()-t0:.1f}s spent=${budget.spent_usd:.3f}",
                                flush=True,
                            )

        latest = {}
        for r in load_jsonl(out_path):
            if r["id"] not in latest or r.get("status") == "ok":
                latest[r["id"]] = r
        ordered = [latest[r["id"]] for r in rows if r["id"] in latest]
        out_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in ordered) + "\n", encoding="utf-8")
        return m["slug"], ordered

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(models))) as model_ex:
        for slug, ordered in model_ex.map(_run_mamo_model, models):
            all_by_model[slug] = ordered

    return all_by_model


def summarize_stage(
    stage_name: str,
    stage_dir: Path,
    cfg: dict[str, Any],
    models_cfg: dict[str, Any],
    run_gate: bool = False,
) -> dict[str, Any]:
    ar_summary: dict[str, dict[str, Any]] = {}
    mcnemar_by_model: dict[str, dict[str, Any]] = {}
    all_degro_gsr_tests: list[dict[str, Any]] = []
    all_degro_llm_tests: list[dict[str, Any]] = []

    for p in sorted(stage_dir.glob("ar_lsat_*.jsonl")):
        mslug = p.stem.replace("ar_lsat_", "", 1)
        rows = load_jsonl(p)
        if not rows:
            continue
        ar_summary[mslug] = {}
        for meth in cfg["methods"]:
            mrows = [r for r in rows if r.get("method") == meth]
            if mrows:
                ar_summary[mslug][meth] = summarize_ar_method(
                    mrows, cfg["bootstrap_samples"], cfg["seed"]
                )
        c1 = mcnemar_pair_compare(rows, "degro_z3", "grounded_self_review")
        c2 = mcnemar_pair_compare(rows, "degro_z3", "llm_degro")
        mcnemar_by_model[mslug] = {
            "DeGro(Z3) vs. Grounded Self-Review": c1,
            "DeGro(Z3) vs. LLM-Verifier": c2,
        }
        all_degro_gsr_tests.append(c1)
        all_degro_llm_tests.append(c2)

    if all_degro_gsr_tests:
        holm_adjust(all_degro_gsr_tests)
    if all_degro_llm_tests:
        holm_adjust(all_degro_llm_tests)

    mamo_summary: dict[str, dict[str, Any]] = {}
    all_mamo_rows: list[dict[str, Any]] = []
    for p in sorted(stage_dir.glob("mamo_*.jsonl")):
        mslug = p.stem.replace("mamo_", "", 1)
        rows = load_jsonl(p)
        if not rows:
            continue
        all_mamo_rows.extend(rows)
        ok_rows = [r for r in rows if r.get("status") == "ok"]
        opt_rows = [r for r in ok_rows if r.get("solver_status") == "OPTIMAL"]
        opt_wrong = [r for r in opt_rows if not r.get("correct")]
        llm_s = [r["llm_s"] for r in ok_rows if r.get("llm_s") is not None]
        z3_ms = [r["z3_ms"] for r in ok_rows if r.get("z3_ms") is not None]
        mamo_summary[mslug] = {
            "n": len(rows),
            "optimal": len(opt_rows),
            "correct": sum(bool(r.get("correct")) for r in rows),
            "acc": sum(bool(r.get("correct")) for r in rows) / max(1, len(rows)),
            "opt_wrong": len(opt_wrong),
            "fixed_by_int": sum(bool(r.get("fixed_by_int")) for r in opt_wrong),
            "non_unique_opt": sum(r.get("opt_assignment_unique") is False for r in opt_rows),
            "avg_llm_s": sum(llm_s) / max(1, len(llm_s)),
            "avg_z3_ms": sum(z3_ms) / max(1, len(z3_ms)),
            "cost_usd": sum(r.get("cost_usd", 0.0) for r in rows),
        }

    go_nogo = evaluate_go_nogo(ar_summary, all_mamo_rows, cfg) if run_gate else None
    if go_nogo:
        (stage_dir / "go_nogo.json").write_text(json.dumps(go_nogo, indent=2) + "\n", encoding="utf-8")

    write_feedback_markdown(
        stage_name,
        stage_dir / "feedback_report.md",
        ar_summary,
        mcnemar_by_model,
        mamo_summary,
        go_nogo,
    )

    model_names = {m["slug"]: m["display_name"] for m in models_cfg["models"]}
    if stage_name == "scale" or not (Path(cfg["output_root"]) / "scale").exists():
        export_latex_tables(Path(cfg["generated_tables_dir"]), ar_summary, mamo_summary, model_names)

    summary_blob = {
        "stage": stage_name,
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": prompt_bundle_sha256(),
        "ar_summary": ar_summary,
        "mcnemar": mcnemar_by_model,
        "mamo_summary": mamo_summary,
        "go_nogo": go_nogo,
    }
    (stage_dir / "summary.json").write_text(json.dumps(summary_blob, indent=2) + "\n", encoding="utf-8")
    return summary_blob


def main() -> None:
    parser = argparse.ArgumentParser(description="Automated Q1 JDSA experiment pipeline")
    parser.add_argument("command", choices=["check-models", "build-dev", "pilot", "scale", "report", "full"])
    parser.add_argument("--config", default="configs/jdsa_auto_config.json")
    parser.add_argument("--models-config", default="configs/modal_models.json")
    parser.add_argument("--budget-usd", type=float, default=None)
    parser.add_argument("--dev-limit", type=int, default=40)
    parser.add_argument("--pilot-subdir", default="pilot")
    parser.add_argument("--skip-mamo", action="store_true", help="Skip Mamo stage when iterating on AR-LSAT prompt only")
    parser.add_argument("--force", action="store_true", help="Allow scale even if pilot go/no-go did not PASS")
    parser.add_argument("--build-pdf", action="store_true", help="Compile paper_jdsa/main.pdf after report")
    args = parser.parse_args()

    cfg = load_json(args.config)
    models_cfg = load_json(args.models_config)
    out_root = Path(cfg["output_root"])
    out_root.mkdir(parents=True, exist_ok=True)

    if args.command == "check-models":
        ok = cmd_check_models(models_cfg, cfg)
        raise SystemExit(0 if ok else 1)

    if args.command == "build-dev":
        cmd_build_dev(models_cfg, limit=args.dev_limit)
        return

    api_key = load_modal_proxy_api_key(cfg["dotenv_path"])

    def do_pilot() -> dict[str, Any]:
        dev_path = Path(cfg["datasets"]["ar_lsat_dev_paired"])
        if not dev_path.exists():
            print("DEV split not found; building disjoint AR-LSAT DEV split first...", flush=True)
            cmd_build_dev(models_cfg, limit=args.dev_limit)
        pilot_models = get_enabled_models(models_cfg, pilot_only=True)
        if not pilot_models:
            raise RuntimeError("No enabled pilot models in configs/modal_models.json")
        budget = BudgetGuard(args.budget_usd or cfg["pilot"]["max_budget_usd"])
        pilot_dir = out_root / args.pilot_subdir
        run_ar_stage(
            pilot_dir,
            dev_path,
            cfg["pilot"]["ar_lsat_dev_pairs"],
            pilot_models,
            cfg["methods"],
            api_key,
            budget,
        )
        if not args.skip_mamo:
            run_mamo_stage(
                pilot_dir,
                Path(cfg["datasets"]["mamo_complex_lp"]),
                0,
                cfg["pilot"]["mamo_pilot_count"],
                pilot_models,
                api_key,
                budget,
            )
        summary = summarize_stage(args.pilot_subdir, pilot_dir, cfg, models_cfg, run_gate=True)
        # Also mirror latest go_nogo.json to out_root/pilot/go_nogo.json when using a custom pilot_subdir
        if args.pilot_subdir != "pilot":
            (out_root / "pilot").mkdir(parents=True, exist_ok=True)
            (out_root / "pilot" / "go_nogo.json").write_text(
                (pilot_dir / "go_nogo.json").read_text(encoding="utf-8"), encoding="utf-8"
            )
        print(f"\nPilot complete! Total spent: ${budget.spent_usd:.4f}", flush=True)
        print(f"Go/No-Go verdict: {summary['go_nogo']['verdict']}", flush=True)
        print(f"Feedback report: {pilot_dir / 'feedback_report.md'}", flush=True)
        return summary

    def do_scale() -> dict[str, Any]:
        gate_path = out_root / "pilot" / "go_nogo.json"
        if not args.force:
            if not gate_path.exists():
                raise SystemExit("Refusing to scale: run `pilot` first (or pass --force).")
            gate = load_json(gate_path)
            if gate.get("verdict") != "PASS":
                raise SystemExit(f"Refusing to scale: pilot go/no-go verdict is {gate.get('verdict')}. Inspect {out_root / 'pilot' / 'feedback_report.md'}.")
            if gate.get("prompt_sha256") != prompt_bundle_sha256():
                raise SystemExit("Prompt changed since pilot PASS! Re-run `pilot` on DEV before scaling to locked TEST.")

        scale_models = get_enabled_models(models_cfg, pilot_only=False)
        if not scale_models:
            raise RuntimeError("No enabled models in configs/modal_models.json")
        budget = BudgetGuard(args.budget_usd or cfg["scale"]["max_budget_usd"])
        scale_dir = out_root / "scale"
        run_ar_stage(
            scale_dir,
            Path(cfg["datasets"]["ar_lsat_test_paired"]),
            cfg["scale"]["ar_lsat_test_pairs"],
            scale_models,
            cfg["methods"],
            api_key,
            budget,
        )
        run_mamo_stage(
            scale_dir,
            Path(cfg["datasets"]["mamo_complex_lp"]),
            cfg["scale"]["mamo_test_start_index"],
            cfg["scale"]["mamo_test_count"],
            scale_models,
            api_key,
            budget,
        )
        summary = summarize_stage("scale", scale_dir, cfg, models_cfg, run_gate=False)
        print(f"\nScale-up complete! Total spent: ${budget.spent_usd:.4f}", flush=True)
        print(f"Report: {scale_dir / 'feedback_report.md'}", flush=True)
        return summary

    if args.command == "pilot":
        do_pilot()
    elif args.command == "scale":
        do_scale()
    elif args.command == "report":
        for stage in ("pilot", "pilot_v2", "scale"):
            sdir = out_root / stage
            if sdir.exists():
                summarize_stage(stage, sdir, cfg, models_cfg, run_gate=(stage.startswith("pilot")))
        if (out_root / "pilot_v2" / "go_nogo.json").exists():
            (out_root / "pilot").mkdir(parents=True, exist_ok=True)
            (out_root / "pilot" / "go_nogo.json").write_text(
                (out_root / "pilot_v2" / "go_nogo.json").read_text(encoding="utf-8"), encoding="utf-8"
            )
        print(f"LaTeX tables written to {cfg['generated_tables_dir']}", flush=True)
        if args.build_pdf:
            subprocess.run(["make", "-C", "paper_jdsa", "pdf"], check=True)
    elif args.command == "full":
        if not cmd_check_models(models_cfg, cfg):
            raise SystemExit("One or more enabled Modal endpoints failed health check.")
        p_sum = do_pilot()
        if p_sum["go_nogo"]["verdict"] == "PASS":
            print("\n>>> Go/No-Go PASSED on DEV! Auto-scaling to LOCKED TEST suite...", flush=True)
            do_scale()
            if args.build_pdf:
                subprocess.run(["make", "-C", "paper_jdsa", "pdf"], check=True)
        else:
            print("\n>>> Go/No-Go returned NEEDS_FIX. Stopping before scale-up. Read pilot feedback_report.md!", flush=True)


if __name__ == "__main__":
    main()
