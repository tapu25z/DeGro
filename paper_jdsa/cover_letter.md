Dear Editor-in-Chief and Editorial Board of the *International Journal of Data Science and Analytics*,

We are pleased to submit our original research manuscript entitled **"DeGro and DeGroBench: Target Determinacy Verification, Grounded Repair, and Multi-Domain Auditing for Executable Analytical Reasoning"** for consideration as a regular research article in the *International Journal of Data Science and Analytics* (JDSA).

### Motivation and Fit with JDSA Scope
Large language models (LLMs) are increasingly deployed as natural-language front ends to symbolic solvers and optimization engines for quantitative reasoning, scheduling, and prescriptive analytics. While existing verification pipelines catch syntax or runtime crashes, an executable specification can still run cleanly and return a plausible numerical or logical decision while omitting source constraints or implicit domain restrictions. In data-driven decision support and analytical modeling, silently completing underconstrained models with unsupported assumptions creates a serious reliability hazard.

Our manuscript addresses this gap from a data-centric, trustworthy-AI perspective aligned directly with JDSA's scope in analytical modeling, optimization, knowledge discovery, and reliable AI systems:

1. **Neuro-Symbolic Verification & Grounded Routing (`DeGro`):** We formalize *target determinacy*—whether all feasible assignments of an encoded specification agree on the requested target—and pair two-copy SMT verification (Z3) with a source-grounded repair-or-abstain controller backed by deterministic acceptance gates.
2. **Multi-Domain Diagnostic Benchmark Suite (`DeGroBench`):** We evaluate reliability across three complementary quantitative domains:
   - *Algebraic systems:* MIRA-360 (360 pairs), DRAW-Paired (300 author-reviewed natural algebra word-problem pairs, plus a matched 5-model / 4-family DRAW-256 cohort), and an **8-model / 6-family locked MIRA-120 confirmatory comparison** (OpenAI, NVIDIA, Google, DeepSeek, Zhipu, Qwen) where DeGro's full gated controller attains $100.0\%$ specificity across all eight models.
   - *Discrete logic & scheduling CSPs:* **AR-LSAT-Paired** (165 Z3-certified locked test pairs across 39 scheduling/logic games, plus a disjoint 25-pair development split), demonstrating that Z3 verification outperforms an LLM-as-verifier baseline across all three tested model families (up to $+21.7$ percentage points, Holm $p = 1.6\times 10^{-15}$) while running $2.4$--$3.0\times$ faster and $2.0$--$2.9\times$ cheaper, with Z3 adding only $\sim 40$\,ms.
   - *Prescriptive optimization & boundary analysis:* A 633-run audit across all 211 problems of **Mamo Complex\_LP** revealing that $32.4\%$ of solver-executed `OPTIMAL` solutions are incorrect, with $43.4\%$ of these errors ($64.3\%$ on DeepSeek V4.1 Flash) caused solely by omitted implicit integrality (`Int`) domain constraints—and showing that a zero-cost Z3 fractional-optimum check achieves $100\%$ recall on integrality-fixable errors at $88.1\%$ precision. A complementary **NL4Opt** deletion study characterizes the exact geometric boundary ($89.7\%$ shifted-optimum vs. $10.3\%$ unbounded) of linear programming.
3. **Mechanistic & Reproducibility Rigor:** We report pair-cluster bootstrap 95\% confidence intervals, exact paired McNemar tests with Holm adjustment, solver inconclusiveness rates ($\leq 1.8\%$) and runtime overhead ($9$--$241$\,ms, often reducing wall-clock LLM latency), mechanistic decomposition of Stage~I verdicts versus Stage~II deterministic gate rejections (including *exact-substring conservatism* on paraphrased word problems and *span-citation laundering* under verdict pressure), and full frozen SHA-256 artifact provenance with an independent audit script (`scripts/verify_all_paper_numbers.py`) at `https://github.com/tapu25z/DeGro`.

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
