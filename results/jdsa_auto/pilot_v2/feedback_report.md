# DeGroBench JDSA Automated Report — `pilot_v2`

- Prompt version: `jdsa_auto_v2_nospan` (SHA-256: `e14e730ed81770df...`)
- **Go/No-Go Gate Verdict:** **`PASS`**

## 1. AR-LSAT-Paired Leaderboard (4 Policies)

| Model | Method | OK% | Acc (%) | 95% CI | Recall (%) | Spec (%) | URR (%) | Self-Abst (%) | Gate-Block (%) | LLM (s) | Z3 (ms) | Cost ($) |
|---|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `deepseek-v4.1-flash-1214` | `self_review` | 100.0 | **95.0** | [87.5, 100.0] | 100.0 | 90.0 | 9.1 | 90.0 | 0.0 | 11.90 | 37.2 | $0.0534 |
| `deepseek-v4.1-flash-1214` | `grounded_self_review` | 100.0 | **97.5** | [92.5, 100.0] | 100.0 | 95.0 | 4.8 | 95.0 | 0.0 | 5.75 | 35.5 | $0.0358 |
| `deepseek-v4.1-flash-1214` | `llm_degro` | 100.0 | **95.0** | [87.5, 100.0] | 90.0 | 100.0 | 0.0 | 95.0 | 5.0 | 20.25 | 34.8 | $0.1574 |
| `deepseek-v4.1-flash-1214` | `degro_z3` | 100.0 | **100.0** | [100.0, 100.0] | 100.0 | 100.0 | 0.0 | 95.0 | 5.0 | 5.74 | 36.7 | $0.0500 |
| `glm-5.3-flash` | `self_review` | 95.0 | **86.8** | [73.0, 97.4] | 90.0 | 83.3 | 13.6 | 83.3 | 0.0 | 2.43 | 38.5 | $0.0672 |
| `glm-5.3-flash` | `grounded_self_review` | 97.5 | **82.1** | [68.4, 94.6] | 85.0 | 78.9 | 18.2 | 78.9 | 0.0 | 1.63 | 38.8 | $0.0460 |
| `glm-5.3-flash` | `llm_degro` | 97.5 | **66.7** | [56.8, 77.1] | 45.0 | 89.5 | 18.2 | 84.2 | 5.3 | 7.57 | 42.3 | $0.1194 |
| `glm-5.3-flash` | `degro_z3` | 100.0 | **92.5** | [85.0, 100.0] | 90.0 | 95.0 | 5.3 | 90.0 | 5.0 | 4.21 | 37.3 | $0.0649 |
| `qwen4-35b-a3b` | `self_review` | 100.0 | **92.5** | [85.0, 100.0] | 95.0 | 90.0 | 13.6 | 90.0 | 0.0 | 9.07 | 38.2 | $0.0308 |
| `qwen4-35b-a3b` | `grounded_self_review` | 100.0 | **95.0** | [87.5, 100.0] | 95.0 | 95.0 | 4.8 | 95.0 | 0.0 | 6.76 | 36.1 | $0.0215 |
| `qwen4-35b-a3b` | `llm_degro` | 97.5 | **92.3** | [84.2, 100.0] | 85.0 | 100.0 | 0.0 | 100.0 | 0.0 | 18.59 | 31.9 | $0.0665 |
| `qwen4-35b-a3b` | `degro_z3` | 100.0 | **97.5** | [92.5, 100.0] | 95.0 | 100.0 | 0.0 | 95.0 | 5.0 | 10.11 | 35.3 | $0.0382 |

## 2. Paired Significance (DeGro Z3 vs. Grounded Self-Review & LLM-Verifier)

| Model | Comparison | Delta (pp) | Wins / Losses | Exact p | Holm p |
|---|---|---:|---|---:|---:|
| `deepseek-v4.1-flash-1214` | DeGro(Z3) vs. Grounded Self-Review | +2.50 | 1 / 0 | 1 | 1 |
| `deepseek-v4.1-flash-1214` | DeGro(Z3) vs. LLM-Verifier | +5.00 | 2 / 0 | 0.5 | 1 |
| `glm-5.3-flash` | DeGro(Z3) vs. Grounded Self-Review | +10.26 | 5 / 1 | 0.2188 | 0.6562 |
| `glm-5.3-flash` | DeGro(Z3) vs. LLM-Verifier | +25.64 | 11 / 1 | 0.006348 | 0.01904 |
| `qwen4-35b-a3b` | DeGro(Z3) vs. Grounded Self-Review | +2.50 | 2 / 1 | 1 | 1 |
| `qwen4-35b-a3b` | DeGro(Z3) vs. LLM-Verifier | +5.13 | 2 / 0 | 0.5 | 1 |

## 4. Automated Feedback & Action Items

- **`deepseek-v4.1-flash-1214` Gate Rejections (DeGro Z3):** `{'not_unique:NO_OPTION': 1}`
- **`glm-5.3-flash` Gate Rejections (DeGro Z3):** `{'not_unique:NO_OPTION': 2}`
- **`qwen4-35b-a3b` Gate Rejections (DeGro Z3):** `{'redundant': 1, 'inconsistent': 1}`
