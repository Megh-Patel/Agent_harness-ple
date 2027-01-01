# Evidence-Grounded Agent Harness for Engineering Problem Solving

**Author:** Megh Patel  
**Submission commit:** 913419f87daeab617cc2de2af43603790d31d7fb

## 1. Objective

Engineering tasks require an agent to identify applicable information across spreadsheets, drawings and technical documents, perform accurate calculations, and produce usable deliverables. An incorrect early assumption can propagate through an otherwise mathematically correct solution.

This project investigates whether an existing coding agent can become more reliable through structured working memory, deterministic verification, and independent review of consequential inputs. The objective is to prevent cascading errors without imposing so much workflow overhead that the agent cannot finish the task.

I used the Pi coding agent, Python, Taskbridge, Docker and Harbor. The harness interacts with the isolated engineering environment through authorized file and execution tools. Development used Gemini 3.1 Pro Preview, Gemini 4 Argon and Gemini 3.8 Flash; Gemini 3.1 Pro Preview served as the local grading model.

## 2. Selected Architecture

The selected design (V6) combines a persistent Pi worker, a deterministic Python controller and an independent Pi supervisor. Unlike earlier variants, it does not launch a separate agent for every execution step.

The V6 architecture diagram in the Media Gallery illustrates the persistent worker, controller-managed state, verification checkpoint and targeted correction loop.

### Evidence-grounded working memory

The preprocessor inventories authorized files and discovers available parsing libraries. Common formats are processed deterministically; complex engineering documents may require task-specific inspection scripts. Parsed evidence is cached for reuse.

The worker proposes observed, derived and inferred facts in structured JSON. Observed facts retain source identifiers, file fingerprints, exact locations and extraction references. Derived facts declare their dependencies and calculation methods. The controller validates and commits proposals, owns verification status, and invalidates dependent facts when inputs change. Raw source values remain distinguishable from interpreted or calculated values.

### Deterministic and semantic verification

The Python verifier checks supported source values, file integrity, dependencies and arithmetic. It reports discrepancies or unresolved checks instead of silently replacing values. Complex interpretations may require recorded manual-review evidence, which is not equivalent to deterministic proof.

Consider a schedule listing a unit price of $200, followed by a revision increasing it to $300. A worker might select the earlier price and correctly calculate 10 × $200 = $2,000. Both the source-value lookup and arithmetic can pass, although the applicable cost is $3,000. This illustrates why matching evidence alone is insufficient.

The independent supervisor reviews selected consequential facts using neutral descriptions and controller-approved cached evidence, initially without the worker's proposed answers. It considers source relevance, units, exceptions and interpretation, rather than repeating file extraction. Python compares findings, requests targeted corrections, and re-verifies changed inputs. Once the required checkpoint passes, the persistent worker proceeds autonomously.

The supervisor checks selected inputs, not every calculation or requirement. The design therefore improves traceability and provides a mechanism for semantic review, but does not guarantee correctness.

## 3. Architectural Evolution and Experiments

All recorded development evaluations concerned one public task, `engineers-estimate-check`, which requires reconciliation of engineering estimate information and delivery of a technical memo. Scores reported here are local weighted rewards, not official leaderboard results.

### V1–V2: Autonomous baseline and hybrid tools

V1 relied on Pi's autonomous reasoning. It achieved 15 of 46 weighted points (0.326). Early observations suggested that incorrectly interpreted inputs could propagate into later calculations.

V2 introduced deterministic preprocessing, structured state, a dependency-aware execution DAG and source/arithmetic verification. Its score decreased slightly to 0.304, but observed input consumption fell 31.6%, output consumption fell 21.7%, and recorded runtime decreased from 2,428 to 804 seconds. The agent retained responsibility for invoking the tools, so workflow adherence was not guaranteed.

### V3–V4: Deterministic orchestration and recovery

V3 transferred workflow progression to Python, launching isolated Pi sessions for understanding, extraction, correction, planning and execution. Missing source metadata, invalid state records and exhausted stage budgets prevented verification. The required deliverable was never generated.

V4 introduced transactional batch commits, checkpoints, bounded retries, independent execution branches and best-effort delivery. Although a deliverable was produced, it earned only 3 of 46 weighted points. All four high-weight criteria failed. The trajectory grew from 135 to 840 recorded steps, suggesting that recovery and administrative work consumed substantial resources without improving accuracy.

### V5: Persistent worker

V5 replaced fresh subprocesses with a persistent RPC session and removed explicit step-by-step DAG execution. It retained controller-owned state, on-demand extraction and mandatory input verification.

Gemini 3.1 Pro Preview achieved 0.304. Gemini 4 Argon stopped during extraction; retry-related proposal loss and API reliability were observed issues, although their individual effects were not isolated. Gemini 3.8 Flash achieved 0.109. Deterministic verification remained unable to guarantee semantic relevance.

### V6–V6.2: Independent supervision

Initial V6 experiments introduced a second Pi session before execution. Repeated source investigation and incomplete reviews caused three zero-score runs. Restricting the supervisor to existing extraction evidence reduced duplicated work and separated independent interpretation from repeated parsing.

The successful December 29 variant checked 59 committed facts: 52 passed deterministically and seven had manual-review evidence. After targeted correction and re-review, all five selected consequential facts were corroborated. The worker achieved 0.326, matching the baseline.

V6.1 added requirement-to-evidence coverage auditing, batched reviews and separate time budgets. Both measured runs scored zero. In the second run, deterministic verification and coverage checks passed, but two unresolved fact comparisons blocked execution.

V6.2 introduced representation-aware comparison and targeted clarification. Numeric formatting, shortened quotations and unit aliases were distinguished from genuine disagreements. Eighteen synthetic supervisor and controller tests passed, but the live score fell to 0.109. The available aggregate result does not establish the precise cause.

## 4. Evaluation and Efficiency

The Evaluation Results and Score versus Runtime figures in the Media Gallery summarize all 14 measured runs on the selected development task. The latter uses runtime as a resource proxy rather than monetary cost.

### Resource consumption

The Resource Consumption figure in the Media Gallery compares total and non-cached input tokens, output tokens, and cache utilization for selected architectural versions.

The successful V6 run matched V1's score but consumed 10.18 times the cumulative input tokens, 5.40 times the output tokens and 49.3% more recorded runtime. Caching limited the increase in non-cached input to approximately 6.2%, but did not establish monetary savings. Actual provider costs were not measured; these resource metrics are proxies, not billed costs.

The simpler V2 design exhibited the lowest recorded runtime. These observations do not establish causality or a performance-cost frontier because solver models, task revisions and evaluation conditions changed during development.

## 5. Failure Analysis and Engineering Insights

The Observed Failure and Delivery Outcomes figure in the Media Gallery classifies the seven zero-score runs and seven nonzero-score runs on the selected task.

- **Semantic errors can survive verification.** Correct arithmetic on the wrong governing input remains incorrect. Provenance, surrounding context and independent interpretation are needed.
- **Omission is different from inconsistency.** A verifier can validate every recorded fact while the worker misses an entire requirement or source. Requirement coverage was introduced to address this, but its mandatory gate increased the risk of non-delivery.
- **Strict gates trade accuracy risk for completion risk.** Seven measured runs scored zero after the workflow failed to authorize or complete execution. A timeout or incomplete review should be distinguished from a confirmed factual error.
- **Representation is not necessarily disagreement.** One logged comparison contrasted a complete document note with its relevant short phrase. Another found matching monetary values but missing or inconsistent unit metadata. These situations require clarification, not automatic overwriting of valid source observations.
- **Repeated reasoning is expensive.** Fresh sessions, repeated parsing, excessive state updates and correction cycles can consume the budget intended for solving the original problem.
- **Internal success is not benchmark success.** Passing state validation, coverage checks or synthetic tests does not demonstrate correct final engineering outputs.

I therefore selected the earlier V6 design instead of the more restrictive V6.1/V6.2 variants. This preserves independent pre-execution review and provenance while avoiding an additional mandatory coverage gate. The selection reflects the system's reliability and traceability objectives, not demonstrated superiority in accuracy or efficiency. The recovered V6 source snapshot passed local compilation and interface checks but has not been benchmarked again; the reported score belongs to the historical run.

## 6. Generalizability and Limitations

The controller and evidence schemas are not designed around one engineering discipline. The separation of parsing, fact storage, verification and model reasoning allows the same architectural principles to be applied across different engineering tasks and supported models. The local experiments exercised three Gemini variants, but did not establish model-independent accuracy.

This study is exploratory: all 14 measured runs concern a single repeatedly used public development task, with no repeated controlled trials per configuration. The full 29-task development-set evaluation and failure breakdown are unavailable. Model changes, provider variability, task-repository updates and local grading limit comparisons. Infrastructure failures without measured rewards were excluded. No official hidden-set results or measured monetary costs are claimed.

Future work should test multiple tasks and repeated seeds, isolate architectural components through ablations, and compare actual delivery rates and costs. Verification should prioritize consequential inputs, distinguish uncertainty from confirmed errors, and reserve sufficient time for supported partial delivery without falsely declaring unresolved work verified.

## 7. Conclusion

The experiments demonstrated that controller-owned state, deterministic verification and targeted independent supervision can coexist with persistent agent reasoning. However, increasing architectural complexity did not consistently improve performance. The best supervised run matched the autonomous baseline at higher resource consumption.

The most important lesson is that deterministic components must support engineering problem solving rather than make internal workflow completion an end in itself. Reliable agents require correct source selection, transparent dependencies, proportional verification and enough time to produce usable deliverables.

## AI Assistance

Generative AI was used to assist with development,
documentation, and cover image creation.
Evaluation results are based on actual benchmark runs.
