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



# Experiment 4 — Transactional State Management and Fault-Tolerant Agent Orchestration (V4)

## 1. Motivation

The V3 architecture introduced deterministic workflow orchestration, where a Python controller managed multiple independent LLM agent sessions. However, the evaluation resulted in a score of 0% because the workflow failed to complete verification and produce the required deliverable.

Several weaknesses were identified:

- Invalid or incomplete structured facts.
- Missing source metadata.
- Insufficient stage execution time.
- Inadequate recovery from verification failures.
- Excessively restrictive workflow completion requirements.
- Lack of a fallback delivery mechanism.

V4 was developed to address these weaknesses while retaining deterministic orchestration and dependency management.

## 2. Hypothesis

Introducing transactional state management, fault-tolerant execution, adaptive time allocation and fallback delivery would improve workflow reliability, prevent cascading errors and increase task completion rates without significantly increasing computational overhead.

## 3. Architectural Changes

### 3.1 Transactional State Management

The responsibility for modifying structured working memory was transferred from the LLM agent to the Python controller.

Instead of directly modifying the central state, the agent generated structured fact proposals. The controller validated and committed these proposals.

The implementation introduced:

- Batch fact insertion.
- Schema validation.
- State checkpoints and restoration.
- Dependency validation.
- Automatic invalidation of dependent facts.
- Controller-managed verification status.

The objective was to prevent malformed agent-generated information from corrupting the entire workflow.

### 3.2 Fault-Tolerant Execution Planning

The execution planner was extended to support:

- Persistent execution attempt counts.
- Blocked and exhausted execution states.
- Recovery from interrupted steps.
- Independent execution branches.
- Dependency-aware invalidation.
- Bounded execution retries.

This allowed independent portions of a task to continue even when other portions encountered errors.

### 3.3 Structured Verification

The verification system was extended to distinguish between:

- Verified facts.
- Failed facts.
- Blocked facts.
- Unresolved facts.

Deterministically verifiable facts could be marked as verified by the controller when the required checks passed. Facts requiring semantic interpretation could be reviewed through additional LLM reasoning.

### 3.4 Adaptive Resource Management

The controller introduced stage-specific execution budgets based on remaining task time.

Additional time was reserved for fallback deliverable generation and workflow shutdown.

The objective was to prevent individual stages from consuming the entire available execution budget.

### 3.5 Best-Effort Delivery

Unlike V3, which could terminate without producing a deliverable, V4 introduced a fallback execution stage.

If the normal workflow could not complete, the controller launched a final agent session to produce the best available deliverable using existing information and partially completed work.

This mechanism prioritized task delivery over strict workflow completion.

## 4. Evaluation Methodology

V4 was evaluated using the same development benchmark task used in the previous experiments.

The solver and local evaluation judge both used Gemini 3.1 Pro Preview.

The following metrics were recorded:

- Weighted benchmark score.
- Total input tokens.
- Cached input tokens.
- Non-cached input tokens.
- Output tokens.
- Recorded execution time.
- Deliverable completion.
- Workflow completion.

An initial evaluation attempt failed during Docker environment preparation because of a credential retrieval error. Since the solver did not execute, this attempt was excluded from the architectural performance comparison.

## 5. Experimental Results

| Metric | V1 | V2 | V3 | V4 |
|---|---:|---:|---:|---:|
| Benchmark score | 32.61% | 30.43% | 0.00% | 6.52% |
| Input tokens | 1,672,794 | 1,144,646 | 846,251 | 5,737,126 |
| Cached input tokens | 1,207,762 | 918,505 | 613,198 | 4,724,489 |
| Non-cached input tokens | 465,032 | 226,141 | 233,053 | 1,012,637 |
| Output tokens | 30,876 | 24,192 | 31,816 | 131,998 |
| Cache utilization | 72.20% | 80.25% | 72.46% | 82.35% |
| Recorded runtime (seconds) | 2,428 | 804 | 2,076 | 7,752 |

Compared with V2, V4 demonstrated:

- A 78.6% relative reduction in benchmark score.
- A 401.2% increase in total input token consumption.
- A 347.8% increase in non-cached input tokens.
- A 445.6% increase in output token consumption.
- A 9.64-fold increase in recorded runtime.

Although V4 recovered from the complete delivery failure observed in V3, it performed substantially worse than the simpler V1 and V2 architectures.

## 6. Grading Analysis

The V4 deliverable received 3 out of 46 available weighted points.

| Criterion category | Passed | Failed | Points earned |
|---|---:|---:|---:|
| High-weight criteria | 0 | 4 | 0/40 |
| Low-weight criteria | 3 | 3 | 3/6 |
| Total | 3 | 7 | 3/46 |

All four high-weight criteria failed, indicating that the architecture did not successfully resolve the most consequential task requirements.

The fallback delivery mechanism successfully produced a deliverable, but the final response explicitly reported that full workflow verification had not been completed.

This demonstrates the distinction between successful artifact generation and successful problem solving.

## 7. Execution Trajectory Analysis

The V4 execution trajectory contained 840 recorded steps, compared with 135 steps in V3.

This represents approximately a 6.22-fold increase in recorded execution activity.

The following keyword occurrences were observed in the V4 trajectory:

| Workflow component | Occurrences |
|---|---:|
| Central project state | 335 |
| State manager | 204 |
| Verifier | 72 |
| Fact proposals | 53 |
| Checkpoints | 47 |
| Plan manager | 43 |
| Verification proposals | 41 |
| Step results | 26 |
| Batch insertion | 10 |
| State restoration | 4 |

These occurrences are diagnostic indicators rather than exact tool invocation counts.

Combined with the increased runtime and token consumption, the trajectory suggests substantial workflow-management activity without a corresponding improvement in task accuracy.

## 8. Failure Analysis

### 8.1 Excessive Orchestration Overhead

The architecture introduced multiple administrative operations for individual reasoning and calculation steps.

These included fact proposal generation, state validation, transactional commits, verification, dependency updates and execution status management.

While these mechanisms were intended to improve reliability, their combined overhead appears to have reduced overall computational efficiency.

### 8.2 Context Fragmentation

The architecture relied on multiple independent agent sessions.

Each new session needed to reconstruct relevant task context from external working-memory files, previous results and source documents.

Although this approach was originally intended to reduce context consumption, the observed cumulative token usage increased significantly.

Repeated context reconstruction is a plausible contributing factor, although its precise cost was not independently measured.

### 8.3 Limitations of Deterministic Verification

A fundamental limitation was the distinction between numerical correctness and semantic correctness.

For example, consider a spreadsheet containing the following information:

| Product | Quantity | Unit price |
|---|---:|---:|
| Laptop | 10 | $800 |
| Monitor | 20 | $200 |

If an agent incorrectly selects the monitor's unit price for the laptop, deterministic verification may confirm that the recorded value matches the cited source cell.

The subsequent calculation of 10 × $200 = $2,000 is also mathematically correct.

However, the actual laptop cost is $8,000.

This illustrates how source-value verification and arithmetic validation can both succeed while the final answer remains incorrect.

The underlying problem is incorrect semantic interpretation rather than incorrect computation.

### 8.4 Correction and Recovery Overhead

Dependency invalidation, repeated verification and correction sessions were introduced to prevent cascading errors.

However, these mechanisms can generate additional execution cycles when facts remain unresolved or require repeated interpretation.

The observed execution activity suggests that recovery mechanisms may have contributed to increased computational overhead.

### 8.5 Workflow Completion Versus Task Completion

The architecture attempted to satisfy numerous internal workflow requirements before completing the task.

This introduced a potential conflict between maintaining internal state consistency and allocating sufficient resources to solving the original problem.

The activation of best-effort delivery demonstrates that the normal workflow did not successfully complete despite substantial computational expenditure.

## 9. Hypothesis Evaluation

The original V4 hypothesis was only partially supported.

The fallback mechanism improved delivery reliability relative to the observed V3 failure. However, the architecture did not improve benchmark accuracy or computational efficiency.

Transactional state management and deterministic orchestration were insufficient to address underlying semantic reasoning errors.

Consequently, the experimental results do not support adopting V4 as the primary architecture.

## 10. Key Lessons

1. Deterministic orchestration does not necessarily improve LLM reasoning accuracy.
2. Reliable state management does not guarantee correct source interpretation.
3. Multiple independent agent sessions can introduce context reconstruction overhead.
4. Verification should prioritize consequential errors rather than uniformly checking every intermediate operation.
5. Recovery mechanisms must have bounded computational costs.
6. Successful deliverable generation does not necessarily indicate successful task completion.
7. Architectural complexity should be justified through measurable improvements.

## 11. Proposed Direction for the Next Experiment

The next experiment will investigate a simplified adaptive agent architecture.

Instead of enforcing a mandatory execution graph, the primary LLM agent will retain continuous reasoning context while using specialized deterministic tools.

The proposed architecture will focus on:

- Selective retrieval of relevant source information.
- Evidence-based source interpretation.
- Batch input verification before consequential calculations.
- Reproducible deterministic calculation scripts.
- Lightweight external working memory.
- Targeted independent review.
- Bounded correction and recovery.

To prevent cascading errors, critical inputs will be verified before downstream calculations. If an incorrect input is discovered later, the relevant calculation script will be rerun rather than requiring individual state updates for every dependent result.

The objective is to preserve the reliability benefits of deterministic computation while reducing orchestration overhead.

## 12. Experimental Limitations

Only one measured trial was conducted for each architectural version on the selected development task.

Therefore, the results cannot establish the statistical significance of the observed performance differences.

Additionally:

- Multiple architectural components were modified simultaneously.
- Individual component contributions were not isolated.
- Runtime measurements may include infrastructure and evaluation overhead.
- Keyword occurrences do not represent exact execution counts.
- The local Gemini-based judge differs from the official evaluation judge.
- The precise root cause of every failed grading criterion remains unconfirmed.

Future experiments should introduce architectural changes incrementally and evaluate performance across multiple development tasks and repeated trials.

## 13. Conclusion

V4 demonstrated that increasing the reliability and complexity of an agent's internal workflow does not necessarily improve its ability to solve complex problems.

Although transactional state management and fallback execution addressed some operational weaknesses, the resulting architecture consumed substantially more computational resources while achieving lower benchmark accuracy.

The central insight from this experiment is that deterministic systems should support LLM reasoning rather than unnecessarily constrain it. Future development will prioritize semantic correctness, selective information retrieval and targeted verification over fine-grained workflow orchestration.

## V5: Persistent Agent Session with Deterministic Verification

### Objective

The objective of V5 was to reduce the communication overhead, context fragmentation, and redundant reasoning observed in V4 while retaining deterministic workflow control, structured memory, source traceability, and verification.

### Architectural Changes

Compared with V4, the following improvements were introduced:

- **Persistent Pi Session:** Replaced independent Pi subprocesses with a persistent RPC session, allowing the agent to retain conversation history across workflow stages.

- **Simplified Workflow:** Removed the explicit execution DAG and allowed Pi to independently manage task execution after passing verification.

- **On-Demand Parsing:** Generated a file inventory and parsed relevant files when required, rather than processing every available file upfront.

- **Controlled Execution:** Introduced a mandatory verification gate that restricted task execution until extracted facts satisfied controller-managed validation requirements.

- **Source Traceability:** Maintained source coordinates, file fingerprints, fact dependencies, calculation methods, and verification metadata.

- **State Integrity:** Used state fingerprints to detect unauthorized modifications after verification.

- **Retry Recovery:** Modified the controller to preserve previously validated task requirements during extraction retries.

### Workflow

1. Discover authorized source files and available parsing capabilities.
2. Initialize a persistent Pi session.
3. Identify task requirements, constraints, and expected deliverables.
4. Extract relevant information using deterministic parsers or custom scripts.
5. Store extracted facts with source coordinates and dependencies.
6. Validate extracted facts through the deterministic verifier.
7. Return failed or unresolved facts to Pi for targeted correction.
8. Authorize task execution after the verification gate passes.
9. Generate the requested deliverables using accepted facts.
10. Verify final calculations, deliverables, and requirement coverage.
11. Correct identified issues and submit the final deliverable.

### Experimental Results

| Model | Benchmark Score | Runtime |
|---|---:|---:|
| Gemini 3.1 Pro Preview | 0.304348 | 2,604 seconds |
| Gemini 4 Argon | 0.000000 | 3,163 seconds |
| Gemini 3.8 Flash | 0.108696 | 3,777 seconds |

Gemini 3.1 Pro Preview was retained as the evaluator model to maintain grading consistency.

### Observed Limitations

#### 1. Excessively Restrictive Verification Gates

The controller prevented task execution when fact extraction or verification remained incomplete. Although this reduced the risk of incorrect information propagating through downstream calculations, it also introduced the possibility of producing no deliverable.

In one evaluation, the workflow stopped during fact extraction because the required proposal file was missing. Consequently, task execution was never authorized, resulting in a score of zero.

#### 2. Retry-Related Data Loss

An implementation issue caused previously generated task requirements to be deleted when fact extraction was retried. This forced the agent to repeat completed work and increased the possibility of subsequent failures.

The controller was modified to validate and preserve task requirements independently of fact proposals, allowing subsequent retries to focus on unfinished extraction.

#### 3. External API Reliability

During Gemini 4 Argon testing, the model provider returned repeated HTTP 429 RESOURCE_EXHAUSTED errors.

These errors introduced additional retries and delays, potentially reducing the time available for task completion. However, their exact contribution to the final benchmark score could not be established.

#### 4. Limitations of Deterministic Verification

Deterministic verification can establish whether a recorded value matches its source location and whether arithmetic is consistent with recorded inputs.

However, it cannot always establish whether the agent selected the correct source, interpreted complex documents accurately, or understood the underlying domain-specific requirements.

Therefore, successful structural and numerical verification does not necessarily guarantee semantic correctness.

#### 5. Workflow Overhead

Despite removing multiple independent subprocesses and the explicit execution DAG, the architecture continued to require structured proposals, state validation, verification gates, and correction cycles.

These requirements introduced operational overhead without demonstrating improved benchmark accuracy.

### Comparison Across Architecture Versions

| Version | Model | Benchmark Score |
|---|---|---:|
| V1 | Gemini 3.1 Pro Preview | 0.326087 |
| V2 | Gemini 3.1 Pro Preview | 0.304348 |
| V3 | Gemini 3.1 Pro Preview | 0.000000 |
| V4 | Gemini 3.1 Pro Preview | 0.065217 |
| V5 | Gemini 3.1 Pro Preview | 0.304348 |
| V5 | Gemini 4 Argon | 0.000000 |
| V5 | Gemini 3.8 Flash | 0.108696 |

### Key Findings

- Increasing architectural complexity did not consistently improve benchmark performance.
- Persistent context reduces the need to reconstruct conversation history between stages, but its effect on accuracy requires further testing.
- Deterministic computation reduces arithmetic risk but cannot compensate for incorrectly interpreted inputs.
- Global verification gates can create a single point of failure.
- Retry mechanisms must preserve previously validated work.
- Model capability and API reliability are separate factors affecting agent performance.
- Verification should prioritize consequential facts and calculations rather than introduce unnecessary overhead for every operation.

### Proposed Future Improvements

- Establish a simpler baseline architecture.
- Retain persistent agent context and deterministic file parsing.
- Apply targeted verification to high-impact facts and calculations.
- Replace global verification gates with more granular dependency-aware validation where appropriate.
- Preserve useful intermediate work during retries.
- Prioritize deliverable completion while explicitly reporting unresolved uncertainties.
- Conduct controlled ablation studies to measure the contribution of individual architectural components.
- Evaluate across multiple development tasks to assess generalization.

### Conclusion

V5 demonstrated that a persistent agent session can be combined with deterministic workflow control, structured memory, and source-grounded verification.

However, the experimental results did not demonstrate an improvement over the simpler baseline architecture. The primary lesson is that deterministic components should support autonomous reasoning rather than unnecessarily restrict it.

These findings remain preliminary because evaluation was limited to a single development task, and differences in model selection, controller modifications, API reliability, and grading variability may have influenced the observed results.