# PLE — Development and Experimentation Journal

## 1. Project objective

Develop an efficient AI agent harness capable of solving complex engineering tasks by combining LLM reasoning with deterministic programming, structured information extraction, dependency-aware execution and verification.

Primary objectives:
- Improve task-solving accuracy.
- Reduce unnecessary token consumption.
- Reduce reliance on LLM-based numerical calculations.
- Improve information traceability and reliability.
- Prevent cascading errors caused by incorrect intermediate results.
- Maintain efficient execution within the available time budget.

## 2. Technology stack

- Gemini 3.1 Pro Preview through Google Cloud Vertex AI.
- Pi Coding Agent as the primary reasoning engine.
- Python for deterministic processing and workflow management.
- Taskbridge for interaction with isolated task environments.
- Docker and Harbor for benchmark evaluation.
- WSL2 as the local development environment.

## 3. Experiment 1 — Baseline agent architecture

**Evaluation date:** December 8, 2026

The initial architecture relied primarily on Pi's autonomous reasoning and tool execution, with workflow instructions supplied through a system prompt.

### Results

| Metric | Value |
|---|---:|
| Evaluation score | 32.61% |
| Weighted points | 15/46 |
| Total input tokens | 1,672,794 |
| Cached input tokens | 1,207,762 |
| Remaining input tokens | 465,032 |
| Output tokens | 30,876 |
| Recorded runtime | 2,428 seconds |

### Observations

- Autonomous agents can perform complex file inspection, reasoning and deliverable generation.
- Incorrect intermediate information may propagate into subsequent calculations.
- Successful code execution does not necessarily establish factual correctness.
- Prompt-based verification does not guarantee independent validation.
- Large cumulative context consumption creates efficiency concerns.

### Design motivation

Introduce deterministic components to improve source traceability, state management, numerical reliability and dependency-aware execution.

## 4. Experiment 2 — Hybrid agent architecture

**Evaluation date:** December 14, 2026

Introduced four deterministic Python components alongside Pi.

### Preprocessor (`preprocessor.py`)

- Automated file discovery.
- Structured extraction from supported file formats.
- Source-location tracking.
- File inventory generation.
- Runtime capability discovery.
- Source-file hashing for supported extraction paths.

### State manager (`state_manager.py`)

- Centralized structured fact storage.
- Classification of observed, derived and inferred information.
- Selective fact retrieval.
- Verification status tracking.
- Dependency tracking.
- Automatic invalidation of downstream facts when upstream facts change.

### Plan manager (`plan_manager.py`)

- Directed acyclic graph (DAG) representation of execution plans.
- Dependency-aware step readiness.
- Explicit required and produced facts.
- Step-level execution context.
- Invalidation of affected execution steps when underlying information changes.

### Verifier (`verifier.py`)

- Source-value comparison.
- Source-file integrity checks.
- Independent recomputation of supported arithmetic operations.
- Targeted and full verification.
- Detection of missing or inconsistent information.
- Distinction between deterministic verification and recorded manual review.

### Harness integration

- Automatic initialization of the temporary task workspace.
- Transfer of deterministic workflow scripts into the task environment.
- Initialization of structured state.
- Final structural diagnostics.
- Best-effort cleanup of temporary workflow artifacts.

### Evaluation results

| Metric | Baseline | Hybrid | Change |
|---|---:|---:|---:|
| Evaluation score | 32.61% | 30.43% | -2.17 pp |
| Weighted points | 15/46 | 14/46 | -1 point |
| Input tokens | 1,672,794 | 1,144,646 | -31.6% |
| Cached input | 1,207,762 | 918,505 | -23.9% |
| Remaining input | 465,032 | 226,141 | -51.4% |
| Output tokens | 30,876 | 24,192 | -21.7% |
| Recorded runtime | 2,428 s | 804 s | -66.9% |

### Key observations

- The hybrid run consumed substantially fewer input and output tokens.
- Remaining input tokens decreased by approximately 51.4%.
- Recorded runtime decreased considerably.
- Accuracy did not improve in this experiment.
- The previous evaluation experienced infrastructure and grading issues, limiting runtime comparability.
- Only one trial was conducted for each architecture.
- Token reductions cannot yet be causally attributed to the new architecture.

### Architectural limitation identified

Although deterministic workflow components were implemented, the responsibility for invoking these components remained largely with the LLM agent.

The architecture relied on prompt-based workflow guidance rather than programmatic workflow enforcement.

Preliminary trajectory inspection showed limited references to the workflow components. However, complete workflow adherence could not be established from these reference counts alone.

### Important lesson

Deterministic tools do not automatically create a deterministic workflow.

An LLM may possess the necessary tools and instructions but still bypass required stages, perform operations in an unintended order or omit verification.

## 5. Experiment 3 — Programmatically enforced workflow (proposed)

The next architectural iteration will investigate transferring workflow control from the LLM agent to a deterministic Python controller.

Proposed execution flow:

1. Understand task requirements.
2. Discover and preprocess authorized source files.
3. Extract relevant facts.
4. Verify extracted information.
5. Correct detected inconsistencies.
6. Generate and validate a dependency-aware plan.
7. Execute eligible plan steps.
8. Verify intermediate results.
9. Perform final deliverable verification.
10. Submit results.

### Design principles

- Python controls workflow transitions.
- The LLM handles interpretation, reasoning and decision-making.
- Deterministic code performs calculations and structural validation.
- Verification gates control progression between stages.
- Retries are bounded by time and resource budgets.
- Corrections invalidate dependent information and execution steps.
- Existing LLM session context should be preserved where practical.
- Workflow complexity should remain proportional to task complexity.

### Hypothesis

Programmatic workflow enforcement may improve consistency, reduce skipped verification stages and prevent cascading errors.

This hypothesis has not yet been evaluated.

## 6. Evaluation methodology

- Compare architectural iterations on identical development tasks.
- Maintain consistent solver and judge configurations where possible.
- Track weighted accuracy, input tokens, cached tokens, output tokens and runtime.
- Inspect workflow adherence and failure categories.
- Distinguish measured observations from architectural hypotheses.
- Evaluate multiple tasks and trials before drawing general conclusions.
- Avoid task-specific hardcoding and disclosure of protected benchmark content.
- Local evaluations use Gemini as the judge and should not be presented as directly equivalent to official leaderboard results.


# Experiment 3 — Deterministic Workflow Orchestration (V3)

**Experiment date:** December 15, 2026

## 1. Motivation

The previous architecture (V2) introduced deterministic preprocessing, structured state management, dependency-based planning and verification. However, workflow progression remained dependent on instructions provided to a single LLM agent.

The objective of V3 was to enforce workflow progression programmatically rather than relying entirely on prompt compliance.

## 2. Architectural Changes

V3 introduced three major components:

- **Workflow Manager:** A deterministic Python controller responsible for stage progression, verification gates, retries and execution scheduling.
- **Pi Runner:** Responsible for launching fresh Pi subprocesses with independent conversation contexts and stage-specific time budgets.
- **Stage Prompts:** Specialized instructions for task understanding, fact extraction, planning, execution, correction and final review.

The architecture retained the deterministic components introduced in V2.

Instead of maintaining one continuous conversation, individual Pi subprocesses communicated through persistent, task-local structured state.

## 3. Experimental Results

| Metric | V1 | V2 | V3 |
|---|---:|---:|---:|
| Score | 32.61% | 30.43% | 0.00% |
| Input tokens | 1,672,794 | 1,144,646 | 846,251 |
| Cached tokens | 1,207,762 | 918,505 | 613,198 |
| Non-cached input | 465,032 | 226,141 | 233,053 |
| Output tokens | 30,876 | 24,192 | 31,816 |
| Cache utilization | 72.20% | 80.25% | 72.46% |
| Runtime | 2,428s | 804s | 2,076s |

Compared with V2, V3 achieved:

- 26.1% reduction in total input tokens.
- 3.1% increase in non-cached input tokens.
- 31.5% increase in output tokens.
- 158.2% increase in recorded runtime.
- 30.43 percentage-point reduction in evaluation score.

Although stage isolation reduced cumulative input context, it did not improve overall execution efficiency or task performance.

## 4. Failure Analysis

The evaluation completed successfully, but the workflow terminated during verification without producing the required deliverable.

Investigation of execution trajectories and controller implementation identified the following problems.

### State integrity

The LLM attempted to store facts with missing source metadata and invalid status values. Structural validation rejected these records, and repeated state validation failures prevented further progression.

### Stage time allocation

Fixed stage budgets interrupted fact extraction and persistence. Some information was extracted but could not be committed to the central state before the stage deadline.

### Incomplete deterministic control

Although Python controlled workflow progression, the LLM remained responsible for invoking state management operations and could potentially modify managed state directly.

### Insufficient error recovery

The correction mechanism handled failed verification reports but did not adequately recover from exceptions raised during state validation.

### Loss of diagnostic information

Detailed command failures were reduced to generic exceptions, limiting the information available to subsequent correction stages.

### All-or-nothing execution

Mandatory verification gates prevented the workflow from progressing when validation could not be completed. No best-effort delivery mechanism was available.

## 5. Key Findings

The experiment demonstrated that:

- Deterministic workflow orchestration alone does not guarantee reliable execution.
- Fresh LLM contexts can reduce cumulative input tokens while increasing repeated reasoning and reducing cache utilization.
- Strict validation without recovery mechanisms can prevent otherwise useful partial solutions.
- State integrity is a prerequisite for reliable dependency-based execution.
- Deterministic components should own state mutations rather than relying on LLM compliance.

The central lesson from V3 is that **deterministic control must be accompanied by deterministic state ownership and robust failure recovery.**

# Experiment 4 — Transactional State and Fault-Tolerant Orchestration (Proposed V4)

## 1. Objective

Improve the reliability of V3 while retaining deterministic workflow control, structured state, dependency-aware execution and independent verification.

The proposed architecture separates probabilistic reasoning from deterministic state management more clearly.

## 2. Proposed Architectural Changes

### Controller-owned state

LLM subprocesses will generate structured proposals rather than directly modifying the central state.

Python will validate, normalize and commit proposed facts through controlled interfaces.

### Transactional state management

State updates will be validated before being committed. Invalid updates will be rejected without corrupting the existing state.

Last-known-valid checkpoints will support recovery from unexpected state corruption.

### Batch fact insertion

Instead of requiring the LLM to invoke the state manager separately for each fact, multiple facts will be submitted together.

This is intended to reduce tool calls, repetitive reasoning and interrupted state updates.

### Adaptive time allocation

Stage budgets will account for task complexity, remaining work and remaining execution time.

A dedicated time reserve will be maintained for deliverable generation and final submission.

### Structured error feedback

Validation failures will be classified and communicated to correction agents using actionable diagnostics.

Structural errors, factual mismatches, dependency failures and timeouts will be handled separately.

### Fault-tolerant execution

Unresolved facts and failed steps will be isolated where possible.

Independent steps will continue executing rather than terminating the entire workflow.

### Best-effort delivery

If complete verification cannot be achieved, the controller will attempt to generate the most complete supported deliverable possible, explicitly preserving uncertainty rather than presenting unresolved information as verified.

## 3. Evaluation Plan

V4 will first undergo synthetic integration testing covering state transactions, malformed facts, dependency invalidation, interrupted stages, recovery and partial delivery.

Subsequent benchmark evaluations will measure:

- Task accuracy.
- Deliverable completion rate.
- Total and non-cached token consumption.
- Execution time.
- Verification and correction attempts.
- State recovery success.
- Frequency of premature workflow termination.

## 4. Expected Outcome

The proposed architecture is intended to improve execution reliability without sacrificing the benefits of deterministic orchestration.

These improvements remain hypotheses until validated through integration testing and benchmark evaluation.

## Experimental Limitations

The reported results represent individual development-task evaluations rather than statistically robust comparisons across the full benchmark.

Runtime comparisons may also be affected by infrastructure and evaluation differences. Gemini was used as the local development judge, so the results should not be treated as official benchmark scores.

The exact operation responsible for introducing the invalid state in V3 has not yet been established.
