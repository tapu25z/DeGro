# DeGroBench JDSA Automated Report — `scale`

- Prompt version: `jdsa_auto_v2_nospan` (SHA-256: `e14e730ed81770df...`)

## 1. AR-LSAT-Paired Leaderboard (4 Policies)

| Model | Method | OK% | Acc (%) | 95% CI | Recall (%) | Spec (%) | URR (%) | Self-Abst (%) | Gate-Block (%) | LLM (s) | Z3 (ms) | Cost ($) |
|---|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `deepseek-v4.1-flash-1214` | `self_review` | 97.3 | **93.8** | [91.0, 96.3] | 99.4 | 87.8 | 10.9 | 87.8 | 0.0 | 5.47 | 40.9 | $0.4428 |
| `deepseek-v4.1-flash-1214` | `grounded_self_review` | 100.0 | **95.2** | [92.7, 97.3] | 99.4 | 90.9 | 8.9 | 90.9 | 0.0 | 3.90 | 41.0 | $0.2990 |
| `deepseek-v4.1-flash-1214` | `llm_degro` | 98.5 | **94.2** | [91.4, 96.6] | 95.7 | 92.5 | 7.1 | 90.7 | 1.9 | 18.26 | 39.1 | $1.3454 |
| `deepseek-v4.1-flash-1214` | `degro_z3` | 98.8 | **96.0** | [93.9, 97.9] | 100.0 | 91.9 | 7.3 | 90.7 | 1.2 | 6.17 | 41.4 | $0.4682 |
| `glm-5.3-flash` | `self_review` | 99.1 | **85.6** | [81.8, 89.3] | 93.9 | 77.2 | 19.6 | 77.2 | 0.0 | 2.13 | 44.3 | $0.3587 |
| `glm-5.3-flash` | `grounded_self_review` | 99.1 | **89.0** | [85.7, 92.1] | 90.3 | 87.7 | 12.6 | 87.7 | 0.0 | 1.80 | 39.2 | $0.3451 |
| `glm-5.3-flash` | `llm_degro` | 99.4 | **72.3** | [68.0, 76.5] | 50.6 | 93.9 | 10.8 | 89.0 | 4.9 | 7.27 | 32.7 | $0.9613 |
| `glm-5.3-flash` | `degro_z3` | 98.5 | **93.5** | [90.9, 96.0] | 95.2 | 91.9 | 7.6 | 88.8 | 3.1 | 3.00 | 39.8 | $0.4556 |
| `qwen4-35b-a3b` | `self_review` | 89.7 | **91.9** | [88.9, 94.8] | 97.6 | 84.8 | 10.9 | 84.8 | 0.0 | 6.64 | 45.7 | $0.2853 |
| `qwen4-35b-a3b` | `grounded_self_review` | 98.2 | **96.9** | [95.0, 98.8] | 99.4 | 94.3 | 5.2 | 94.3 | 0.0 | 6.41 | 39.2 | $0.1681 |
| `qwen4-35b-a3b` | `llm_degro` | 96.1 | **93.4** | [90.6, 95.9] | 93.6 | 93.2 | 7.0 | 92.5 | 0.6 | 20.69 | 37.1 | $0.5400 |
| `qwen4-35b-a3b` | `degro_z3` | 95.2 | **94.9** | [92.4, 97.1] | 98.8 | 90.7 | 8.0 | 90.7 | 0.0 | 7.91 | 42.1 | $0.2690 |

## 2. Paired Significance (DeGro Z3 vs. Grounded Self-Review & LLM-Verifier)

| Model | Comparison | Delta (pp) | Wins / Losses | Exact p | Holm p |
|---|---|---:|---|---:|---:|
| `deepseek-v4.1-flash-1214` | DeGro(Z3) vs. Grounded Self-Review | +0.61 | 5 / 3 | 0.7266 | 0.7266 |
| `deepseek-v4.1-flash-1214` | DeGro(Z3) vs. LLM-Verifier | +1.87 | 8 / 2 | 0.1094 | 0.2188 |
| `glm-5.3-flash` | DeGro(Z3) vs. Grounded Self-Review | +4.32 | 18 / 4 | 0.004344 | 0.01303 |
| `glm-5.3-flash` | DeGro(Z3) vs. LLM-Verifier | +21.67 | 75 / 5 | 5.397e-16 | 1.619e-15 |
| `qwen4-35b-a3b` | DeGro(Z3) vs. Grounded Self-Review | -2.24 | 2 / 9 | 0.06543 | 0.1309 |
| `qwen4-35b-a3b` | DeGro(Z3) vs. LLM-Verifier | +1.64 | 10 / 5 | 0.3018 | 0.3018 |

## 3. Mamo Complex_LP Prescriptive Optimization & Implicit-Domain Audit

| Model | n | OPTIMAL | Correct | OPTIMAL-but-WRONG | Fixed by `Int` | Non-Unique Opt | LLM (s) | Z3 (ms) | Cost ($) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `deepseek-v4.1-flash-1214` | 211 | 187 | 145 (68.7%) | 42 | **27** | 102 | 15.76 | 240.9 | $0.6244 |
| `glm-5.3-flash` | 211 | 159 | 75 (35.5%) | 84 | **33** | 81 | 4.42 | 41.9 | $0.5491 |
| `qwen4-35b-a3b` | 211 | 166 | 126 (59.7%) | 40 | **12** | 99 | 12.45 | 154.5 | $0.2208 |

## 4. Automated Feedback & Action Items

- **`deepseek-v4.1-flash-1214` Gate Rejections (DeGro Z3):** `{'not_unique:NO_OPTION': 2}`
- **`glm-5.3-flash` Gate Rejections (DeGro Z3):** `{'not_unique:MULTIPLE_OPTIONS': 2, 'redundant': 2, 'inconsistent': 1, 'provenance': 1, 'not_unique:NO_OPTION': 1}`
- **`qwen4-35b-a3b` Gate Rejections (DeGro Z3):** `{'not_unique:MULTIPLE_OPTIONS': 1}`
