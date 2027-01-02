# Autonomous Engineering Agents: A Study of Verification, Accuracy and Efficiency

**Author:** Megh Patel

## 1. Objective

Engineering tasks require agents to interpret technical drawings, spreadsheets and documents, perform numerical calculations, and generate usable deliverables. An incorrectly interpreted source value can propagate through an otherwise mathematically correct solution.

This project investigates whether deterministic tools, structured working memory and independent supervision improve an autonomous coding agent's ability to solve engineering problems. The objective is to reduce cascading errors without sacrificing execution efficiency or task completion.

The project uses the Pi coding agent, Python, Taskbridge, Docker and Harbor. Development experiments used Gemini 3.1 Pro Preview, Gemini 4 Argon and Gemini 3.8 Flash. Gemini 3.1 Pro Preview served as the local grading model.

**Principal result:** The original autonomous baseline achieved the joint-highest observed score of 0.326 while using substantially fewer computational resources than the successful supervised experiment. More elaborate verification architectures did not demonstrate a consistent performance improvement.

## 2. Baseline Architecture and Evaluation

The initial V1 architecture relied on Pi's autonomous reasoning and tool execution. The agent interpreted the task, inspected authorized source files, wrote and executed scripts when necessary, performed calculations, and produced the requested deliverables. Workflow decisions were guided by prompts rather than a separate deterministic controller.

On the public development task `engineers-estimate-check`, which requires reconciling engineering estimates and producing a technical memo, the baseline using Gemini 3.1 Pro Preview achieved:

- **Score:** 0.326 (15 of 46 weighted points).
- **Runtime:** 2,428 seconds.
- **Total input tokens:** approximately 1.673 million.
- **Non-cached input tokens:** approximately 465,000.
- **Output tokens:** approximately 30,900.

The baseline demonstrated that an autonomous coding agent could perform engineering-oriented file inspection, computation and document generation. However, it remained vulnerable to incorrect source interpretation, omitted requirements and cascading calculation errors.

These limitations motivated the development of multiple experimental architectures.

## 3. Experimental Architectures

### V2 — Hybrid deterministic tools

V2 introduced deterministic preprocessing, structured fact storage, dependency-aware planning and source/arithmetic verification. Python handled supported computations and data processing, while Pi retained responsibility for determining workflow progression.

The score decreased slightly to 0.304, but runtime fell to 804 seconds, approximately one-third of the baseline runtime. Total input tokens decreased by approximately 31.6%, and output tokens decreased by approximately 21.7%.

This was the most promising efficiency result among the tested alternatives. Its limitation was that prompt-based instructions could not guarantee that the agent would invoke verification at the appropriate time.

### V3 — Controlled stage execution

V3 transferred workflow progression to a Python controller. Separate Pi subprocesses performed task understanding, extraction, correction, planning and execution.

The objective was to enforce mandatory verification before subsequent stages could begin. However, missing source metadata, invalid fact records and exhausted stage budgets prevented execution. The run scored zero after 2,076 seconds.

The experiment demonstrated that enforcing workflow stages does not guarantee task completion, especially when independent sessions must reconstruct context and satisfy rigid output schemas.

### V4 — Transactional state and recovery

V4 introduced transactional batch commits, checkpoints, bounded retries, dependency invalidation and best-effort delivery. These changes were intended to preserve valid work and recover from unsuccessful verification.

The agent produced a deliverable, but the score was only 0.065 (3 of 46 weighted points) after 7,752 seconds. All four high-weight grading criteria failed.

The recorded trajectory increased from 135 steps in V3 to 840 in V4. Recovery mechanisms improved the ability to preserve intermediate work, but the additional overhead did not translate into stronger engineering results.

### V5 — Persistent worker

V5 replaced isolated subprocesses with a persistent Pi RPC session. It removed explicit step-by-step DAG execution while retaining controller-owned state, on-demand extraction and mandatory verification.

The Gemini 3.1 Pro Preview run achieved 0.304. Gemini 4 Argon stopped during extraction and scored zero, while Gemini 3.8 Flash achieved 0.109. Model availability and provider reliability also affected development, although their effects were not isolated.

The architecture reduced the need to reconstruct conversation history. Nonetheless, deterministic verification could not reliably establish whether an extracted value was the correct value for the original task.

### V6 — Independent input supervision

V6 investigated whether a second agent could reduce semantic errors before calculations began. The experimental design combined a persistent Pi worker, a deterministic Python controller and an independent Pi supervisor.

The worker recorded source-backed facts with file identifiers, fingerprints, exact locations and references to cached extraction evidence. Derived facts declared dependencies and calculation methods. Python validated proposals, managed verification status and invalidated dependent facts when inputs changed.

Deterministic source matching alone cannot establish semantic correctness. For example, if a unit price is listed as $200 and subsequently revised to $300, selecting the earlier value could produce a mathematically correct but substantively incorrect calculation. The supervisor was introduced to investigate such source-selection problems.

The independent supervisor reviewed selected consequential facts using relevant extracted evidence, initially without seeing the worker's proposed answers. It assessed source relevance, context, units and qualifications. The controller compared findings and requested targeted corrections before authorizing autonomous execution.

The V6 Architecture figure in the Media Gallery illustrates this experimental workflow.

Initial versions suffered from duplicated source investigation, timeouts and incomplete approval, producing three zero-score runs. Restricting the supervisor to cached evidence reduced repeated extraction.

On December 29, a V6 run using Gemini 3.8 Flash achieved 0.326. Of 59 committed facts, 52 passed deterministic checks and seven had recorded manual-review evidence. All five selected consequential facts were eventually corroborated.

Although this matched the baseline's score, it did not improve its observed computational efficiency.

### V6.1–V6.2 — Coverage and reconciliation experiments

V6.1 extended supervision to requirement-level evidence coverage and batched reviews. Both measured runs scored zero. In one case, deterministic verification and coverage checks passed, but two unresolved fact comparisons still prevented execution.

V6.2 attempted to distinguish formatting differences, unit aliases and shortened source quotations from genuine factual disagreement. Eighteen synthetic supervisor and controller tests passed, but the live evaluation produced a score of 0.109 after 5,721 seconds. The precise cause of the lower score was not established.

A subsequent attempt to reproduce the earlier V6 success using recovered historical source files also scored zero. Both supervisor calls completed, and the deterministic verification gate passed. However, three comparisons contrasted raw Excel formula strings with calculated numeric results, while a fourth compared an identical count with missing unit information. Only one of the five selected facts was corroborated.

The controller therefore refused to authorize execution. These comparisons did not establish that the underlying calculated values were incorrect; they exposed a mismatch between evidence representations and the approval rules. The historical V6 score was not consistently reproducible, and the recovered code was not independently confirmed to be byte-for-byte identical to the original build.

## 4. Evaluation and Resource Efficiency

The Evaluation Results, Resource Consumption and Score versus Runtime figures in the Media Gallery summarize the 14 originally documented benchmark runs. The subsequent failed reproduction attempt is discussed separately in Section 3 and is not included in those figures.

Three configurations stand out:

- **V1 autonomous baseline:** joint-highest observed score of 0.326, with the lower runtime and token consumption among the two tied highest-scoring runs.
- **V2 hybrid architecture:** fastest observed runtime, achieving a near-best score of 0.304 in 804 seconds.
- **V6 supervised architecture:** matched the baseline's score in one run but required 3,624 seconds, approximately 17.030 million cumulative input tokens and 166,800 output tokens.

Compared with V1, the successful V6 run required approximately 49.3% more runtime, 10.18 times the cumulative input tokens and 5.40 times the output tokens. Non-cached input increased by approximately 6.2%, reflecting substantial context caching.

These are resource-consumption proxies, not measured monetary costs. Because the successful baseline and supervised runs used different solver models, the comparison does not isolate the causal effect of supervision.

Based on the observed results, I consider the autonomous baseline the strongest overall configuration among the tied highest-scoring runs. V2 presents an attractive alternative when runtime efficiency is prioritized. The supervised implementation is retained as an experiment, not presented as an improvement over the baseline.

## 5. Lessons Learned

The experiments revealed several limitations of structured agent orchestration:

- **Semantic relevance differs from numerical correctness.** Matching an extracted value to a source does not prove that the source is applicable to the task.
- **Strict verification creates completion risk.** Unresolved comparisons and incomplete reviews can block all execution, even when some valid work could be delivered.
- **Representation differences require clarification.** Raw formulas, calculated results, raw quotations and interpreted values must be distinguished rather than compared indiscriminately.
- **Omission differs from inconsistency.** A verifier may approve every recorded fact while missing information that the worker never extracted.
- **Complex orchestration consumes resources.** Additional state updates, repeated reasoning and correction stages can reduce the time available for the actual task.
- **Synthetic validation differs from benchmark performance.** Correct controller behavior in unit tests does not establish the accuracy of a final engineering deliverable.

The Observed Failure and Delivery Outcomes figure illustrates the original 14 measured runs. It highlights how verification failures sometimes translated into complete non-delivery.

## 6. Limitations and Future Work

The experiments repeatedly used one public development task. The full development set was not evaluated, and controlled repeated trials were not completed for every configuration. Solver models, task-repository revisions and provider behavior varied over time. Infrastructure failures without measured rewards were excluded.

Consequently, these results are exploratory. No official leaderboard performance, hidden-set generalization, reliably reproducible score or measured monetary cost is claimed.

Future work should evaluate multiple tasks under fixed model and task revisions, repeat trials, and isolate the contribution of each architectural component. Selective verification of high-impact inputs, explicit handling of uncertainty, and enough time for supported partial delivery are promising directions.

## 7. Conclusion

The project explored increasingly sophisticated methods for controlling engineering agents, from deterministic tools to persistent sessions and independent supervision.

The original autonomous baseline remained the strongest observed balance of accuracy and resource efficiency among the highest-scoring runs. The lightweight hybrid approach achieved a near-best score considerably faster. More complex architectures improved the mechanisms available for traceability and verification but introduced additional failure modes and did not demonstrate consistent benchmark improvement.

The central finding is that architectural complexity is not a substitute for effective reasoning and task completion. Verification should support an agent's ability to solve the problem, rather than become an end in itself.

## Project Links

**Source repository:** https://github.com/Megh-Patel/Agent_harness-ple.git


The repository preserves the experimental implementation. The historical benchmark results describe the corresponding evaluated configurations; the linked experimental code is not necessarily the exact image that produced the reported scores.

## AI Assistance

Generative AI assisted with implementation, debugging, documentation and cover image creation. Reported evaluation outcomes are based on actual benchmark runs, and hypothetical examples are used only to illustrate architectural limitations.
