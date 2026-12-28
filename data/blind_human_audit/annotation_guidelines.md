# Blind Independent Double-Annotation Guidelines (DeGroBench JDSA)

- **Sample size:** 150 stratified items (50 MATH-500, 50 ALG514, 50 AR-LSAT-Paired).
- **Strict Blinding Rule:** Reviewer A (`reviewer_a.csv`) and Reviewer B (`reviewer_b.csv`) MUST annotate **independently** without viewing AI label proposals, solver verdicts, or each other's labels before scoring Cohen's $\kappa$.

## Allowed `primary_label` Values
1. `CORRECT` — Formalization faithfully represents all stated relations, domains, and requested target. (For AR-LSAT-Paired: the removed sentence cleanly corresponds to the removed constraints without breaking passage grammar/coreference.)
2. `MISSING_CONSTRAINT` — Omits an explicit or implicit condition (e.g., bound, integrality, optimality, $\sqrt{\cdot}\ge 0$, $\gcd=1$) required to determine the target.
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
