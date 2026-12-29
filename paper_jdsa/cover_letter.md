Dear Editor-in-Chief and Editorial Board of the *International Journal of Data Science and Analytics*,

We submit our manuscript **"Repair or Abstain? A Benchmark for Target Determinacy in Solver-Backed LLM Reasoning"** for consideration as a regular article in the *International Journal of Data Science and Analytics*.

Language models are increasingly used to translate problems into constraints for a solver, in applications that range from scheduling to resource planning. A solver can run without error on a translation that leaves out part of the problem, and then return one of several answers that the constraints allow. The right response depends on the source text. If the missing information is there, the system should recover it. If it is not, the system should abstain.

The manuscript introduces DeGroBench, a benchmark that tests both responses. Each item pairs one incomplete formalization with two versions of its source text, only one of which supports the missing constraint. The paired items cover algebra and logic puzzles. Companion studies examine formalizations that models write themselves, mainly for linear optimization. We also provide DeGro, a solver-based pipeline that serves as a reference method.

We evaluate seven language models and report three main findings:

- Checking each proposed repair with the solver makes models abstain more reliably in nearly every setting, without losing correct repairs.
- Telling the model that its formalization is ambiguous helps on natural algebra problems but can hurt on logic puzzles, so the reference method is not the best method everywhere.
- In 1,477 runs on optimization problems, 31.8% of the solutions reported as optimal are wrong. More than a third of these errors come from treating whole-number quantities as continuous.

We believe the work suits the journal because it concerns the reliability of analytical and optimization models built with language models, and because the data, model outputs and code are released for reuse. The manuscript states the limits of the benchmark, including the curation of its data, the coverage of the experiments and the absence of an independent annotation study.

### Declarations
- This manuscript is original, has not been published previously, and is not under consideration for publication elsewhere.
- All authors have approved the manuscript and agree with its submission to the *International Journal of Data Science and Analytics*.
- The authors declare no competing financial or non-financial interests.
- AI-assisted tools helped write prototype code and the code used to run the experiments, and were used for the restructuring and rewriting of the text. This use is disclosed in the manuscript. The human authors take full responsibility for the methodology, code, experiments, analyses, and claims.

Thank you very much for your time and consideration. We look forward to your editorial evaluation.

Sincerely,

**Kiet Van Nguyen** (Corresponding Author)  
Tay Bui, Son Nguyen Thanh  
Faculty of Information Science and Engineering  
University of Information Technology, Vietnam National University Ho Chi Minh City, Vietnam  
Email: kietnv@uit.edu.vn
