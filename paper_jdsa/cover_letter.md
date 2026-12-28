Dear Editor-in-Chief and Editorial Board of the *International Journal of Data Science and Analytics*,

We are pleased to submit our original research manuscript entitled **"Target Determinacy and Grounded Repair: A Multi-Domain Benchmark and Neuro-Symbolic Framework"** for consideration as a regular research article in the *International Journal of Data Science and Analytics* (JDSA).

### Motivation and Fit with JDSA Scope
Large language models (LLMs) are increasingly deployed as natural-language front ends to symbolic solvers and optimization engines for quantitative reasoning, scheduling, and prescriptive analytics. While existing verification pipelines catch syntax or runtime crashes, an executable specification can still run cleanly and return a plausible numerical or logical decision while omitting source constraints or implicit domain restrictions. In data-driven decision support and analytical modeling, silently completing underconstrained models with unsupported assumptions creates a serious reliability hazard.

Our manuscript addresses this gap from a data-centric, trustworthy-AI perspective aligned directly with JDSA's scope in analytical modeling, optimization, knowledge discovery, and reliable AI systems:

1. **Neuro-Symbolic Verification & Grounded Routing (`DeGro`):** We formalize *target determinacy*—whether all feasible assignments of an encoded specification agree on the requested target—and pair two-copy SMT verification (Z3) with a source-grounded repair-or-abstain controller backed by deterministic acceptance gates.
2. **Multi-Domain Diagnostic Benchmark Suite (`DeGroBench`):** We evaluate reliability across a dense **7-model, 6-family core matrix** ($27/28$ cells populated, $96.4\%$ coverage) spanning three core quantitative domains---complemented by a human-verified single-model open-ended math case study (MATH-500 and ALG514) and an auxiliary within-family NVIDIA scale check (Nemotron Super) in Appendix~C:
   - *Algebraic systems:* MIRA-360 (360 pairs), DRAW-Paired (300 quality-curated natural algebra word-problem pairs, plus a matched **6-model / 5-family** DRAW-256 cohort where DeGro (gated) beats GSR on all six models), and a **7-model / 6-family frozen MIRA-120 confirmatory comparison** (OpenAI, NVIDIA, Google, DeepSeek, Zhipu, Qwen) where DeGro's full gated controller attains $100.0\%$ specificity across all seven core models (and $100.0\%$ on auxiliary Nemotron Super).
   - *Discrete logic & scheduling CSPs:* **AR-LSAT-Paired** (165 Z3-certified frozen test pairs across 39 scheduling/logic games, 9,240 evaluations across **7 models / 6 families**, plus a disjoint 25-pair development split), demonstrating that Z3 verification outperforms an LLM-as-verifier baseline on all seven models (up to $+24.8$ percentage points, Holm $p = 5.7\times 10^{-15}$; five of seven Holm-significant) while consuming $1.34$--$2.96\times$ fewer tokens, with Z3 adding only $20$--$42$\,ms and $0.0\%$ solver unknowns.
   - *Prescriptive optimization & boundary analysis:* A **7-model / 6-family, 1,477-run audit** across all 211 problems of **Mamo Complex\_LP** revealing that $31.8\%$ of solver-executed `OPTIMAL` solutions are incorrect, with $36.6\%$ of these errors (up to $64.3\%$ on DeepSeek V4.1 Flash and $48.4\%$ on Gemma 4 31B) caused solely by omitted implicit integrality (`Int`) domain constraints—and showing that a zero-LLM-cost Z3 fractional-optimum check achieves $100.0\%$ recall ($130/130$) on integrality-fixable errors across every tested model at $85.3\%$ pooled precision, while $56.1\%$ of optimal models admit non-unique optimal plans. A complementary **NL4Opt** deletion study characterizes the exact geometric boundary ($89.7\%$ shifted-optimum vs. $10.3\%$ unbounded) of linear programming.
3. **Mechanistic & Reproducibility Rigor:** We report pair-cluster bootstrap 95\% confidence intervals, exact paired McNemar tests with Holm adjustment, solver inconclusiveness rates ($\leq 1.8\%$; $0.0\%$ on AR-LSAT-Paired and $0.88\%$ on Mamo Complex\_LP) and runtime overhead ($3.5$--$241$\,ms, often reducing sequential wall-clock LLM latency), mechanistic decomposition of Stage~I verdicts versus Stage~II deterministic gate rejections (including a quantitative sub-clause span-granularity audit on DRAW-256 showing DeGro recovers more semantically valid repairs on five of six models, and verbatim qualitative case studies of span-citation laundering and implicit-integrality errors), structured Threats to Validity and practitioner deployment guidelines, and full frozen SHA-256 artifact provenance with an independent audit script (`scripts/verify_all_paper_numbers.py`) at `https://github.com/tapu25z/DeGro`.

### Declarations
- This manuscript is original, has not been published previously, and is not under consideration for publication elsewhere.
- All authors have approved the manuscript and agree with its submission to the *International Journal of Data Science and Analytics*.
- The authors declare no competing financial or non-financial interests.
- AI-assisted coding and editing tools used during prototype scaffolding and formatting are explicitly disclosed in the manuscript's Declarations section; all human authors take full responsibility for the methodology, code, experiments, analyses, and claims.

Thank you very much for your time and consideration. We look forward to your editorial evaluation.

Sincerely,

**Tay Bui** (Corresponding Author)  
Son Nguyen Thanh, Kiet Van Nguyen  
Faculty of Information Science and Engineering  
University of Information Technology, Vietnam National University Ho Chi Minh City, Vietnam  
Email: `24521589@gm.uit.edu.vn`
