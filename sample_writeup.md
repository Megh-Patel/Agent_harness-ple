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
