# DeGroBench JDSA Automated Report — `pilot`

- Prompt version: `jdsa_auto_v2_nospan` (SHA-256: `e14e730ed81770df...`)
- **Go/No-Go Gate Verdict:** **`NEEDS_FIX`**

## 1. AR-LSAT-Paired Leaderboard (4 Policies)

| Model | Method | OK% | Acc (%) | 95% CI | Recall (%) | Spec (%) | URR (%) | Self-Abst (%) | Gate-Block (%) | LLM (s) | Z3 (ms) | Cost ($) |
|---|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `deepseek-v4.1-flash-1214` | `self_review` | 95.0 | **94.7** | [86.1, 100.0] | 100.0 | 89.5 | 9.5 | 89.5 | 0.0 | 6.02 | 37.2 | $0.0482 |
| `deepseek-v4.1-flash-1214` | `grounded_self_review` | 100.0 | **97.5** | [92.5, 100.0] | 100.0 | 95.0 | 4.8 | 95.0 | 0.0 | 3.32 | 36.8 | $0.0314 |
| `deepseek-v4.1-flash-1214` | `llm_degro` | 90.0 | **100.0** | [100.0, 100.0] | 100.0 | 100.0 | 0.0 | 94.4 | 5.6 | 17.61 | 29.8 | $0.1486 |
| `deepseek-v4.1-flash-1214` | `degro_z3` | 97.5 | **100.0** | [100.0, 100.0] | 100.0 | 100.0 | 0.0 | 100.0 | 0.0 | 5.86 | 34.5 | $0.0562 |
| `qwen4-35b-a3b` | `self_review` | 85.0 | **97.1** | [90.9, 100.0] | 100.0 | 92.9 | 4.8 | 92.9 | 0.0 | 7.65 | 48.0 | $0.0278 |
| `qwen4-35b-a3b` | `grounded_self_review` | 97.5 | **97.4** | [92.1, 100.0] | 95.0 | 100.0 | 0.0 | 100.0 | 0.0 | 3.96 | 35.2 | $0.0157 |
| `qwen4-35b-a3b` | `llm_degro` | 90.0 | **100.0** | [100.0, 100.0] | 100.0 | 100.0 | 0.0 | 100.0 | 0.0 | 17.68 | 36.3 | $0.0588 |
| `qwen4-35b-a3b` | `degro_z3` | 92.5 | **97.3** | [91.7, 100.0] | 95.0 | 100.0 | 0.0 | 100.0 | 0.0 | 7.18 | 36.0 | $0.0250 |

## 2. Paired Significance (DeGro Z3 vs. Grounded Self-Review & LLM-Verifier)

| Model | Comparison | Delta (pp) | Wins / Losses | Exact p | Holm p |
|---|---|---:|---|---:|---:|
| `deepseek-v4.1-flash-1214` | DeGro(Z3) vs. Grounded Self-Review | +0.00 | 0 / 0 | 1 | 1 |
| `deepseek-v4.1-flash-1214` | DeGro(Z3) vs. LLM-Verifier | +0.00 | 0 / 0 | 1 | 1 |
| `qwen4-35b-a3b` | DeGro(Z3) vs. Grounded Self-Review | +0.00 | 1 / 1 | 1 | 1 |
| `qwen4-35b-a3b` | DeGro(Z3) vs. LLM-Verifier | -3.03 | 0 / 1 | 1 | 1 |

## 3. Mamo Complex_LP Prescriptive Optimization & Implicit-Domain Audit

| Model | n | OPTIMAL | Correct | OPTIMAL-but-WRONG | Fixed by `Int` | Non-Unique Opt | LLM (s) | Z3 (ms) | Cost ($) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `deepseek-v4.1-flash-1214` | 30 | 29 | 9 (30.0%) | 20 | **20** | 3 | 6.31 | 13.2 | $0.0385 |
| `qwen4-35b-a3b` | 30 | 30 | 20 (66.7%) | 10 | **10** | 6 | 7.17 | 21.2 | $0.0186 |

## 4. Automated Feedback & Action Items

- **`deepseek-v4.1-flash-1214` Gate Rejections (DeGro Z3):** `{}`
- **`qwen4-35b-a3b` Gate Rejections (DeGro Z3):** `{'inconsistent': 1}`
