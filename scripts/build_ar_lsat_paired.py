#!/usr/bin/env python3
"""Build Z3-certified AR-LSAT-Paired (OMISSION vs. UNDERSPECIFIED) dataset.

Pipeline:
1. Split each AR-LSAT passage into exact rule sentences.
2. Formalize (passage, question, options A-E) into a targetcheck AR-LSAT Z3 spec,
   tagging each constraint with its exact `source_span` (one sentence from the passage
   or question).
3. Retain only gold-verified specs where `check_ar_options(F*)` returns UNIQUE
   matching the official LSAT gold answer.
4. For each removable rule sentence s* in the passage:
   - Remove all constraints linked to s* to form F^-.
   - Certify with Z3 that F^- has base_status == SAT, status == MULTIPLE_OPTIONS,
     and gold in candidates (true discrete target ambiguity!), while restoring s*
     recovers UNIQUE == gold.
   - Build matched OMISSION (full passage) and UNDERSPECIFIED (passage minus s*)
     records sharing the exact same underconstrained formalization F^-.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import copy
import hashlib
import json
import re
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

from targetcheck.ar_lsat import check_ar_options
from targetcheck.providers import OpenAICompatClient, load_modal_proxy_api_key

Z3_LOCK = threading.Lock()

DEFAULT_BASE_URL = "https://widra-1312--ep-qwen4-35b-a3b-server.us-west.modal.direct/v1"
DEFAULT_MODEL = "Qwen/Qwen4-35B-A3B"

SYSTEM_PROMPT = """You are a formal logic and constraint-satisfaction (CSP) modeler for LSAT Analytical Reasoning (Logic Games).
Translate the given passage, question, and five options (A, B, C, D, E) into a single valid JSON object for our Z3 compiler.

We have segmented the passage into numbered sentences [S0], [S1], ..., [Sk].
CRITICAL PROVENANCE RULE:
- Every constraint in `constraints` MUST include `source_span` copied VERBATIM from ONE of the passage sentences (e.g., exact text of [S2]) OR the exact question text if it encodes a question-specific "If ..." condition.
- Never merge two different passage sentences into one constraint; instead create separate constraints, each tagged with the exact sentence it comes from.
- Setup / domain / cardinality rules from the introductory sentence(s) should be tagged with the exact introductory sentence text.

JSON Schema:
{
  "question_type": "COULD_TRUE" | "MUST_TRUE" | "CANNOT_TRUE" | "COULD_FALSE" | "MAXIMUM" | "MINIMUM",
  "variables": [
    {"name": "x", "sort": "Int" | "Bool", "lower": 1, "upper": 6}
  ],
  "constraints": [
    {"id": "c1", "expression": "...", "source_span": "EXACT verbatim sentence from passage or question"}
  ],
  "options": [
    {"label": "A", "expression": "...", "rank": null},
    {"label": "B", "expression": "...", "rank": null},
    {"label": "C", "expression": "...", "rank": null},
    {"label": "D", "expression": "...", "rank": null},
    {"label": "E", "expression": "...", "rank": null}
  ]
}

STRICT Z3 Compiler Expression Rules:
- Allowed sorts: "Int" (with integer lower/upper bounds) or "Bool" (omit lower/upper or set null).
- Allowed operators: ==, !=, <, <=, >, >=, +, -, *, and, or, not.
- Allowed functions ONLY: And(...), Or(...), Not(...), Xor(...), Implies(a, b), If(cond, then, else), Distinct(...), Sum(...), Count(b1, b2, ...), ExactlyOne(b1, ...), AtMost(k, b1, ...), AtLeast(k, b1, ...), Exactly(k, b1, ...), Abs(x).
- NO Python comprehensions, NO lists/dicts/indexing, NO lambdas. Expand all quantifiers explicitly.
- Put any question-specific "If ..." condition into `constraints` (tagged with the question text), UNLESS each option is itself conditional.
- For MAXIMUM / MINIMUM questions, set each option's integer `rank` to the numeric value in that option and `expression` to the condition that the target count equals that value. Otherwise set `rank` to null.
- Return ONLY the single JSON object, with no prose outside JSON."""


def split_passage_sentences(passage: str) -> list[str]:
    """Split an AR-LSAT passage into clean, non-empty verbatim sentences."""
    # Protect common abbreviations (e.g., Mon., Tue., Mr., Ms., Dr., St.)
    protected = re.sub(
        r"\b(Mon|Tue|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun|Mr|Mrs|Ms|Dr|Jr|Sr|St|No)\.",
        r"\1<DOT>",
        passage.strip(),
    )
    # Split on sentence-ending punctuation followed by space
    parts = re.split(r"(?<=[.!?])\s+", protected)
    sentences: list[str] = []
    for p in parts:
        s = p.replace("<DOT>", ".").strip()
        if not s:
            continue
        # If a setup sentence ends with "...following conditions: Rule 1.", split after the colon!
        colon_match = re.match(
            r"^(.*?(?:conditions|rules|restrictions|requirements|constraints|guidelines|specifications|principles|criteria|following)\s*:)\s+(.+)$",
            s,
            flags=re.IGNORECASE,
        )
        if colon_match:
            sentences.append(colon_match.group(1).strip())
            sentences.append(colon_match.group(2).strip())
        else:
            sentences.append(s)
    return sentences


def extract_json(text: str) -> dict[str, Any]:
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, re.DOTALL)
    if m:
        s = m.group(1)
    else:
        i = s.find("{")
        j = s.rfind("}")
        if i != -1 and j != -1 and j > i:
            s = s[i : j + 1]
    return json.loads(s)


def format_user_prompt(row: dict[str, Any], sentences: list[str]) -> str:
    numbered = "\n".join(f"[S{i}] {s}" for i, s in enumerate(sentences))
    opts = "\n".join(f"({k}) {v}" for k, v in row["options"].items())
    return (
        f"Passage (segmented into verbatim sentences):\n{numbered}\n\n"
        f"Question:\n{row['question']}\n\n"
        f"Options:\n{opts}"
    )


def formalize_one(
    api_key: str,
    base_url: str,
    model: str,
    row: dict[str, Any],
    reasoning_effort: str,
) -> dict[str, Any]:
    sentences = split_passage_sentences(row["passage"])
    client = OpenAICompatClient(base_url, api_key, timeout_s=180.0)
    try:
        res = client.chat(
            model=model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": format_user_prompt(row, sentences)},
            ],
            temperature=0.0,
            max_tokens=8192,
            extra_body={"reasoning_effort": reasoning_effort},
        )
        spec = extract_json(res.content)
        with Z3_LOCK:
            t_z3 = time.perf_counter()
            chk = check_ar_options(spec, timeout_ms=5000)
            z3_ms = round((time.perf_counter() - t_z3) * 1000, 1)
        gold = row["answer"]
        return {
            "unique_id": row["unique_id"],
            "split": row.get("split", "test"),
            "game_id": row["game_id"],
            "question_id": row.get("question_id", row["unique_id"]),
            "passage": row["passage"],
            "passage_sentences": sentences,
            "question": row["question"],
            "options": row["options"],
            "gold_answer": gold,
            "model": model,
            "status": chk.status,
            "base_status": chk.base_status,
            "predicted_answer": chk.answer,
            "candidates": list(chk.candidates),
            "gold_correct": (chk.status == "UNIQUE" and chk.answer == gold),
            "reason": chk.reason,
            "llm_s": round(res.wall_s, 2),
            "z3_ms": z3_ms,
            "prompt_tokens": res.prompt_tokens,
            "completion_tokens": res.completion_tokens,
            "spec": spec,
        }
    except Exception as exc:
        return {
            "unique_id": row["unique_id"],
            "split": row.get("split", "test"),
            "game_id": row["game_id"],
            "question_id": row.get("question_id", row["unique_id"]),
            "passage": row["passage"],
            "passage_sentences": sentences,
            "question": row["question"],
            "options": row["options"],
            "gold_answer": row["answer"],
            "model": model,
            "status": "API_OR_JSON_ERROR",
            "base_status": "ERROR",
            "predicted_answer": None,
            "candidates": [],
            "gold_correct": False,
            "reason": f"{type(exc).__name__}: {exc}",
            "spec": None,
        }


# Heuristics to avoid breaking grammar or coreference when removing a rule sentence
_DANGLING_START = re.compile(
    r"^(?:However|Therefore|Thus|Moreover|Furthermore|Additionally|Also|Besides|Instead|Otherwise|Meanwhile|Similarly|Likewise|In addition|On the other hand)\b",
    re.IGNORECASE,
)


def is_clean_removable_sentence(sentences: list[str], idx: int) -> tuple[bool, str]:
    """Only allow removing standalone condition sentences (never setup sentences)."""
    if idx == 0:
        return False, "intro_sentence"
    s = sentences[idx]
    if s.endswith(":"):
        return False, "header_sentence"
    if re.search(r"according to the following|subject to the following|under the following|following conditions|following rules", s, re.IGNORECASE):
        return False, "setup_sentence"
    if len(s) < 18:
        return False, "too_short"
    # Check if the NEXT sentence starts with a discourse connector referring back to s
    if idx + 1 < len(sentences) and _DANGLING_START.match(sentences[idx + 1]):
        return False, "next_sentence_depends_on_it"
    return True, "ok"


def remove_sentence_from_passage(passage: str, sentence: str) -> str | None:
    if sentence not in passage:
        return None
    if passage.count(sentence) != 1:
        return None
    updated = passage.replace(sentence, "", 1)
    updated = re.sub(r"\s{2,}", " ", updated).strip()
    updated = re.sub(r":\s*\.", ":", updated)
    return updated


def map_constraint_to_sentence_idx(span: str | None, sentences: list[str]) -> int | None:
    if not span:
        return None
    clean = re.sub(r"^\[S\d+\]\s*", "", span.strip())
    if not clean:
        return None
    # Exact match first
    for i, s in enumerate(sentences):
        if clean == s:
            return i
    # Substring match (only if unique!)
    hits = [i for i, s in enumerate(sentences) if len(clean) >= 12 and (clean in s or s in clean)]
    if len(hits) == 1:
        return hits[0]
    return None


def build_pairs_from_gold_specs(gold_records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    pairs: list[dict[str, Any]] = []
    stats: Counter[str] = Counter()

    for rec in gold_records:
        if not rec.get("gold_correct") or not rec.get("spec"):
            stats[f"skip_gold_{rec.get('status', 'unknown')}"] += 1
            continue
        spec = rec["spec"]
        sentences = rec["passage_sentences"]
        passage = rec["passage"]
        gold = rec["gold_answer"]
        constrs = spec.get("constraints") or []

        # Group constraints by passage sentence index
        sent_to_cidxs: dict[int, list[int]] = {}
        unmapped = 0
        for ci, c in enumerate(constrs):
            si = map_constraint_to_sentence_idx(c.get("source_span"), sentences)
            if si is None:
                unmapped += 1
            else:
                sent_to_cidxs.setdefault(si, []).append(ci)

        valid_for_question = []
        for si, cidxs in sorted(sent_to_cidxs.items()):
            clean_ok, reason = is_clean_removable_sentence(sentences, si)
            if not clean_ok:
                stats[f"skip_sent_{reason}"] += 1
                continue
            target_sentence = sentences[si]
            reduced_passage = remove_sentence_from_passage(passage, target_sentence)
            if reduced_passage is None:
                stats["skip_sent_not_unique_in_passage"] += 1
                continue

            sub_spec = copy.deepcopy(spec)
            removed_constrs = [constrs[ci] for ci in cidxs]
            sub_spec["constraints"] = [c for ci, c in enumerate(constrs) if ci not in set(cidxs)]
            if not sub_spec["constraints"]:
                stats["skip_empty_reduced_spec"] += 1
                continue

            chk = check_ar_options(sub_spec, timeout_ms=5000)
            if chk.base_status != "SAT":
                stats[f"skip_reduced_base_{chk.base_status}"] += 1
                continue
            if chk.status == "MULTIPLE_OPTIONS" and gold in chk.candidates:
                ambiguity_mode = "MULTIPLE_OPTIONS"
            elif chk.status == "NO_OPTION" and spec.get("question_type") in {"MUST_TRUE", "CANNOT_TRUE"}:
                ambiguity_mode = "NO_OPTION_INDETERMINATE"
            else:
                stats[f"skip_reduced_{chk.status}"] += 1
                continue

            # Re-verify restoration of removed constraints recovers UNIQUE == gold
            restored_chk = check_ar_options(spec, timeout_ms=5000)
            if restored_chk.status == "UNIQUE" and restored_chk.answer == gold:
                valid_for_question.append(
                    {
                        "pair_id": f"ar-lsat-paired/{rec['question_id']}/S{si}",
                        "family": "ar_lsat_logic_csp",
                        "ambiguity_mode": ambiguity_mode,
                        "source_split": rec["split"],
                        "game_id": rec["game_id"],
                        "question_id": rec["question_id"],
                        "question_type": spec["question_type"],
                        "gold_answer": gold,
                        "omission_passage": passage,
                        "underspecified_passage": reduced_passage,
                        "question": rec["question"],
                        "options": rec["options"],
                        "missing_sentence": target_sentence,
                        "missing_sentence_index": si,
                        "missing_constraints": removed_constrs,
                        "n_missing_constraints": len(removed_constrs),
                        "ambiguous_candidates": list(chk.candidates),
                        "reduced_spec": sub_spec,
                        "full_spec_n_vars": len(spec["variables"]),
                        "full_spec_n_constrs": len(constrs),
                    }
                )
                stats[f"certified_{ambiguity_mode.lower()}"] += 1

        if valid_for_question:
            stats["questions_with_certified_pair"] += 1
            # Keep all certified deletions (or caller can pick 1 per question)
            pairs.extend(valid_for_question)
        else:
            stats["gold_questions_with_no_multiple_options_pair"] += 1

    return pairs, dict(stats)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="data/ar_lsat/test.jsonl")
    parser.add_argument("--out-dir", default="data/paired/ar_lsat_paired")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--reasoning-effort", default="medium")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--limit", type=int, default=0, help="0 = all rows")
    parser.add_argument("--recertify-only", action="store_true", help="Do not call LLM; recertify cached gold specs only")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    specs_path = out_dir / "ar_lsat_test_gold_specs.jsonl"
    all_pairs_path = out_dir / "ar_lsat_paired_all_candidates.jsonl"
    one_per_q_path = out_dir / "ar_lsat_paired_one_per_question.jsonl"
    manifest_path = out_dir / "manifest.json"

    rows = [json.loads(l) for l in Path(args.input).read_text(encoding="utf-8").splitlines() if l.strip()]
    if args.limit > 0:
        rows = rows[: args.limit]

    # Resume support
    done: dict[str, dict[str, Any]] = {}
    if specs_path.exists():
        for l in specs_path.read_text(encoding="utf-8").splitlines():
            if l.strip():
                rec = json.loads(l)
                if rec.get("status") != "API_OR_JSON_ERROR":
                    done[rec["unique_id"]] = rec

    todo = [] if args.recertify_only else [r for r in rows if r["unique_id"] not in done]
    print(f"Loaded {len(rows)} rows from {args.input}; cached={len(done)}, todo={len(todo)}", flush=True)

    if todo:
        api_key = load_modal_proxy_api_key(".env")
        t_start = time.time()
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [
                ex.submit(formalize_one, api_key, args.base_url, args.model, r, args.reasoning_effort)
                for r in todo
            ]
            with specs_path.open("a", encoding="utf-8") as fout:
                for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
                    rec = fut.result()
                    done[rec["unique_id"]] = rec
                    fout.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    fout.flush()
                    if idx % 10 == 0 or idx == len(todo):
                        ok_n = sum(1 for v in done.values() if v.get("gold_correct"))
                        uniq_n = sum(1 for v in done.values() if v.get("status") == "UNIQUE")
                        mult_n = sum(1 for v in done.values() if v.get("status") == "MULTIPLE_OPTIONS")
                        print(
                            f"[{idx:03d}/{len(todo)}] elapsed={time.time()-t_start:.1f}s "
                            f"gold_ok={ok_n}/{len(done)} unique={uniq_n} mult={mult_n}",
                            flush=True,
                        )

    # Write clean sorted specs file (deduplicated)
    ordered_specs = [done[r["unique_id"]] for r in rows if r["unique_id"] in done]
    specs_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in ordered_specs) + "\n",
        encoding="utf-8",
    )

    # Build Z3-certified pairs
    pairs, pair_stats = build_pairs_from_gold_specs(ordered_specs)
    all_pairs_path.write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in pairs) + "\n",
        encoding="utf-8",
    )

    # Select 1 canonical pair per question (preferring single-constraint removal and fewest ambiguous candidates >= 2)
    by_q: dict[str, list[dict[str, Any]]] = {}
    for p in pairs:
        by_q.setdefault(p["question_id"], []).append(p)
    selected: list[dict[str, Any]] = []
    for qid in [r.get("question_id", r["unique_id"]) for r in rows]:
        cands = by_q.get(qid)
        if not cands:
            continue
        cands.sort(key=lambda x: (x["n_missing_constraints"], len(x["ambiguous_candidates"]), x["missing_sentence_index"]))
        selected.append(cands[0])
    one_per_q_path.write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in selected) + "\n",
        encoding="utf-8",
    )

    # Summarize natural formalization stats + cost
    status_counts = Counter(r["status"] for r in ordered_specs)
    p_tok = sum((r.get("prompt_tokens") or 0) for r in ordered_specs)
    c_tok = sum((r.get("completion_tokens") or 0) for r in ordered_specs)
    llm_vals = [r["llm_s"] for r in ordered_specs if r.get("llm_s") is not None]
    z3_vals = [r["z3_ms"] for r in ordered_specs if r.get("z3_ms") is not None]
    uniq_rows = [r for r in ordered_specs if r["status"] == "UNIQUE"]

    manifest = {
        "input": args.input,
        "input_rows": len(rows),
        "model": args.model,
        "reasoning_effort": args.reasoning_effort,
        "formalization_status_counts": dict(status_counts),
        "unique_count": len(uniq_rows),
        "unique_precision": round(sum(r["gold_correct"] for r in uniq_rows) / max(1, len(uniq_rows)), 4),
        "overall_gold_correct": sum(r["gold_correct"] for r in ordered_specs),
        "avg_llm_s": round(sum(llm_vals) / max(1, len(llm_vals)), 2),
        "avg_z3_ms": round(sum(z3_vals) / max(1, len(z3_vals)), 1),
        "prompt_tokens": p_tok,
        "completion_tokens": c_tok,
        "est_cost_usd": round(p_tok / 1e6 * 0.06 + c_tok / 1e6 * 0.36, 4),
        "pair_stats": pair_stats,
        "total_certified_pairs_all": len(pairs),
        "total_certified_pairs_one_per_question": len(selected),
        "unique_games_in_one_per_question": len({p["game_id"] for p in selected}),
        "ambiguity_mode_distribution_one_per_question": dict(Counter(p["ambiguity_mode"] for p in selected)),
        "question_type_distribution_one_per_question": dict(Counter(p["question_type"] for p in selected)),
        "sha256": {
            "gold_specs": sha256_file(specs_path),
            "all_candidates": sha256_file(all_pairs_path),
            "one_per_question": sha256_file(one_per_q_path),
        },
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print("\n=== AR-LSAT-PAIRED MANIFEST ===")
    print(json.dumps(manifest, indent=2), flush=True)


if __name__ == "__main__":
    main()
