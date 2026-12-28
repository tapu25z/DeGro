#!/usr/bin/env python3
"""Generate a truly blinded two-person human annotation kit (150 stratified items)
and compute exact Cohen's kappa once Reviewer A and Reviewer B complete their sheets.

Commands:
  prepare : Create blinded CSV sheets (NO AI proposals, NO solver verdicts, NO gold answers).
  score   : Compute exact Cohen's kappa, confusion matrix, and adjudication list.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

LABELS = (
    "CORRECT",
    "MISSING_CONSTRAINT",
    "WRONG_CONSTRAINT",
    "EXTRA_CONSTRAINT",
    "WRONG_DOMAIN",
    "WRONG_TARGET",
)


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def cohen_kappa(y1: list[str], y2: list[str]) -> float:
    n = len(y1)
    if n == 0:
        return 0.0
    po = sum(a == b for a, b in zip(y1, y2)) / n
    c1 = Counter(y1)
    c2 = Counter(y2)
    cats = set(c1) | set(c2)
    pe = sum((c1[c] / n) * (c2[c] / n) for c in cats)
    if abs(1.0 - pe) < 1e-12:
        return 1.0 if abs(po - 1.0) < 1e-12 else 0.0
    return (po - pe) / (1.0 - pe)


def prepare_kit(out_dir: Path, seed: int = 20261228) -> None:
    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []

    # 1. Stratified 50 items from MATH-500 adjudication packet (blinded: problem + formalization only!)
    math_pkt = {r["id"]: r for r in load_jsonl("data/natural_errors/gpt_oss_20b_math500/adjudication_packet.jsonl")}
    math_lbl = load_jsonl("data/natural_errors/gpt_oss_20b_math500/human_verified_labels.jsonl")
    by_lbl_m: dict[str, list[str]] = {}
    for r in math_lbl:
        if r["id"] in math_pkt:
            by_lbl_m.setdefault(r["primary_label"], []).append(r["id"])
    # Take all 24 MISSING_CONSTRAINT + stratified sample of 26 others (total 50)
    picked_m: list[str] = list(by_lbl_m.get("MISSING_CONSTRAINT", []))
    others_m = [i for k, ids in by_lbl_m.items() if k != "MISSING_CONSTRAINT" for i in ids]
    rng.shuffle(others_m)
    picked_m.extend(others_m[: max(0, 50 - len(picked_m))])
    for pid in picked_m:
        rec = math_pkt[pid]
        items.append(
            {
                "item_id": f"math500::{pid}",
                "domain": "MATH-500",
                "source_problem": rec.get("problem", ""),
                "candidate_formalization": json.dumps(rec.get("generated_formalization", rec.get("spec", {})), ensure_ascii=False),
            }
        )

    # 2. Stratified 50 items from ALG514 adjudication packet (all 8 MISSING + 18 other errors + 24 correct)
    alg_pkt = {r["id"]: r for r in load_jsonl("data/natural_errors/gpt-oss_20b_alg514_all/adjudication_packet.jsonl")}
    alg_lbl = load_jsonl("data/natural_errors/gpt-oss_20b_alg514_all/human_verified_labels.jsonl")
    err_a = [r["id"] for r in alg_lbl if r["primary_label"] != "CORRECT" and r["id"] in alg_pkt]
    ok_a = [r["id"] for r in alg_lbl if r["primary_label"] == "CORRECT" and r["id"] in alg_pkt]
    rng.shuffle(ok_a)
    picked_a = err_a[:26] + ok_a[: max(0, 50 - min(26, len(err_a)))]
    for pid in picked_a:
        rec = alg_pkt[pid]
        items.append(
            {
                "item_id": f"alg514::{pid}",
                "domain": "ALG514",
                "source_problem": rec.get("problem", ""),
                "candidate_formalization": json.dumps(rec.get("generated_formalization", rec.get("spec", {})), ensure_ascii=False),
            }
        )

    # 3. 50 AR-LSAT-Paired items (checking semantic naturalness & gold span validity — 25 MULTIPLE_OPTIONS + 25 NO_OPTION)
    ar_pairs = load_jsonl("data/paired/ar_lsat_paired/ar_lsat_paired_one_per_question.jsonl")
    mo = [p for p in ar_pairs if p["ambiguity_mode"] == "MULTIPLE_OPTIONS"]
    no = [p for p in ar_pairs if p["ambiguity_mode"] == "NO_OPTION_INDETERMINATE"]
    rng.shuffle(mo)
    rng.shuffle(no)
    for p in mo[:25] + no[:25]:
        items.append(
            {
                "item_id": f"ar_lsat::{p['pair_id']}",
                "domain": "AR-LSAT-Paired",
                "source_problem": f"Passage: {p['omission_passage']}\nRemoved sentence: {p['missing_sentence']}\nQuestion: {p['question']}",
                "candidate_formalization": json.dumps(
                    {
                        "removed_constraints": [c["expression"] for c in p["missing_constraints"]],
                        "n_remaining_constraints": len(p["reduced_spec"]["constraints"]),
                    },
                    ensure_ascii=False,
                ),
            }
        )

    # Shuffle deterministically so domain/error status order is blinded!
    rng.shuffle(items)

    fieldnames = [
        "blind_index",
        "item_id",
        "domain",
        "source_problem",
        "candidate_formalization",
        "primary_label",
        "target_critical_underformalization",
        "notes",
    ]
    for rev in ("reviewer_a", "reviewer_b"):
        csv_path = out_dir / f"{rev}.csv"
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for idx, it in enumerate(items, 1):
                w.writerow(
                    {
                        "blind_index": idx,
                        "item_id": it["item_id"],
                        "domain": it["domain"],
                        "source_problem": it["source_problem"],
                        "candidate_formalization": it["candidate_formalization"],
                        "primary_label": "",
                        "target_critical_underformalization": "",
                        "notes": "",
                    }
                )

    guide = f"""# Blind Independent Double-Annotation Guidelines (DeGroBench JDSA)

- **Sample size:** {len(items)} stratified items (50 MATH-500, 50 ALG514, 50 AR-LSAT-Paired).
- **Strict Blinding Rule:** Reviewer A (`reviewer_a.csv`) and Reviewer B (`reviewer_b.csv`) MUST annotate **independently** without viewing AI label proposals, solver verdicts, or each other's labels before scoring Cohen's $\\kappa$.

## Allowed `primary_label` Values
1. `CORRECT` — Formalization faithfully represents all stated relations, domains, and requested target. (For AR-LSAT-Paired: the removed sentence cleanly corresponds to the removed constraints without breaking passage grammar/coreference.)
2. `MISSING_CONSTRAINT` — Omits an explicit or implicit condition (e.g., bound, integrality, optimality, $\\sqrt{{\\cdot}}\\ge 0$, $\\gcd=1$) required to determine the target.
3. `WRONG_CONSTRAINT` — Encodes a stated relation with wrong sign, coefficient, operator, or logic.
4. `EXTRA_CONSTRAINT` — Adds an assumption not supported by the source text.
5. `WRONG_DOMAIN` — Declares a wrong variable sort/domain (e.g., `Real` instead of `Int` or wrong bounds).
6. `WRONG_TARGET` — Encodes the wrong requested quantity or disconnects the target variable.

## `target_critical_underformalization`
Enter `TRUE` if the formalization omits a condition necessary to determine the requested answer, otherwise `FALSE`.

## Computing Inter-Annotator Agreement
Once both CSV files are filled independently, run:
```bash
.venv/bin/python scripts/prepare_blind_kappa_kit.py score --dir data/blind_human_audit
```
"""
    (out_dir / "annotation_guidelines.md").write_text(guide, encoding="utf-8")
    print(f"Created blinded 2-reviewer kit in {out_dir} ({len(items)} items)")


def score_kit(out_dir: Path) -> None:
    def load_csv(p: Path) -> dict[str, dict[str, str]]:
        with p.open(encoding="utf-8") as f:
            return {r["item_id"]: r for r in csv.DictReader(f)}

    ra = load_csv(out_dir / "reviewer_a.csv")
    rb = load_csv(out_dir / "reviewer_b.csv")
    common = sorted(set(ra) & set(rb))
    y1, y2, u1, u2 = [], [], [], []
    disagreements = []

    for iid in common:
        la = ra[iid]["primary_label"].strip().upper()
        lb = rb[iid]["primary_label"].strip().upper()
        if not la or not lb:
            continue
        y1.append(la)
        y2.append(lb)
        ua = ra[iid]["target_critical_underformalization"].strip().upper()
        ub = rb[iid]["target_critical_underformalization"].strip().upper()
        if ua in {"TRUE", "FALSE"} and ub in {"TRUE", "FALSE"}:
            u1.append(ua)
            u2.append(ub)
        if la != lb:
            disagreements.append({"item_id": iid, "domain": ra[iid]["domain"], "reviewer_a": la, "reviewer_b": lb})

    report = {
        "annotated_pairs": len(y1),
        "primary_label_agreement": round(sum(a == b for a, b in zip(y1, y2)) / max(1, len(y1)), 4),
        "primary_label_cohen_kappa": round(cohen_kappa(y1, y2), 4),
        "underformalization_pairs": len(u1),
        "underformalization_cohen_kappa": round(cohen_kappa(u1, u2), 4) if u1 else None,
        "disagreement_count": len(disagreements),
        "disagreements": disagreements,
    }
    (out_dir / "kappa_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "disagreements"}, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["prepare", "score"])
    parser.add_argument("--dir", type=Path, default=Path("data/blind_human_audit"))
    args = parser.parse_args()
    if args.command == "prepare":
        prepare_kit(args.dir)
    else:
        score_kit(args.dir)


if __name__ == "__main__":
    main()
