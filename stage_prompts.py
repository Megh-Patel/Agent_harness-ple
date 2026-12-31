from __future__ import annotations

import json
from typing import Any


PROPOSALS = """Write facts_draft.json in scratch as {"facts": {}} with stable fact IDs
as keys and complete fact objects as values. Include only new or changed facts;
use an empty mapping if none. Never supply status or verification, remove facts
to pass a gate, edit project_state.json, or invoke mutating state commands.
Save valid drafts progressively. The controller commits and verifies them."""

SOURCES = """Inspect task-relevant authorized sources only.

For supported files, use:
  python3 preprocessor.py parse . ACTUAL_FILE_ID
  python3 preprocessor.py show . ACTUAL_FILE_ID --start 1 --limit 30

Run these commands from scratch. Reuse existing extraction records.
Do not parse files again when sufficient extraction results already exist.

For complex or unsupported files, run:
  python3 preprocessor.py fingerprint . ACTUAL_FILE_ID

Inspect those files using available libraries or custom Python scripts
when necessary. Check capabilities.json before choosing dependencies.
Do not install packages without authorization.

Save custom raw extraction results inside raw_evidence/ in shared scratch.
Preserve original source context: complete relevant table headings and
surrounding rows, page numbers, original coordinates, quantities, units,
labels and relevant document sections. Do not save only the selected answer.
The supervisor must be able to determine whether the correct information
was selected.

For every observed file-backed fact, preserve the normalized absolute
original source path and the actual extracted evidence file path.
Extracted paths must be normalized scratch-relative paths inside
extracted_data/ or raw_evidence/. Use actual existing extraction files.
Do not duplicate preprocessor outputs, use traversal paths or symbolic
links, or refer to unrelated working files as extraction evidence.

If one extraction is insufficient, preserve enough relevant raw source
context before proposing the fact. Do not invent file IDs, fingerprints,
coordinates or missing data. Preserve the original source fingerprint.
The supervisor will inspect existing extraction records, not create its
own parsing scripts or reextract original source files.
"""


FACT_SCHEMA = """Every fact requires description, value, kind and dependencies.

Use kind observed for directly extracted file-backed source values.
Observed facts must include a source object with:
- file_id: Actual inventory file ID.
- sha256: Original file fingerprint.
- original_path: Normalized absolute original file path.
- extracted_path: Actual normalized scratch-relative extraction path.
- location: Exact original source coordinates.
Include index and anchors when applicable.

Example fact proposal:

{
    "facts": {
        "F_PRICE": {
            "description": "Critical: Laptop unit price",
            "value": "800",
            "kind": "observed",
            "unit": "CAD",
            "dependencies": [],
            "source": {
                "file_id": "ACTUAL_FILE_ID",
                "sha256": "ACTUAL_SHA256",
                "original_path": "/filesystem/prices.csv",
                "extracted_path": "extracted_data/ACTUAL_FILE_ID.jsonl",
                "location": {"record": 2},
                "index": 1,
                "anchors": [
                    {"location": {"record": 2}, "index": 0, "value": "Laptop"},
                    {"location": {"record": 1}, "index": 1, "value": "Price"}
                ]
            }
        }
    }
}

The example paths and IDs are illustrative. Always use real references.
CSV record numbers are one-based including the header; column indexes
are zero-based. Preserve raw source types: CSV cells are strings;
XLSX uses sheet/cell coordinates and raw contents (formula expressions
are not evaluated values); JSON uses pointers; text uses line numbers.
Preserve row and column anchors when applicable. For complex documents,
preserve precise page, table, section or drawing coordinates and raw
extracted context.

Use kind derived for calculated or transformed facts. Declare actual
input fact IDs as dependencies. Do not duplicate source references
unnecessarily. Use kind inferred for interpretation requiring review.
Preserve supporting source references or dependencies on source-backed
facts. For genuinely non-file evidence, record its actual provenance
and reasoning; never invent original or extracted paths.

Identify consequential source inputs whose incorrect interpretation
could affect downstream results. Prefix those descriptions with
"Critical:". Keep descriptions neutral and specific; do not reveal the
extracted answer or selected source coordinates in the description.

The controller will give the supervisor the fact description and
relevant extraction file paths without revealing the worker's proposed
answer. Do not perform unnecessary final calculations during extraction.
Prioritize source inputs and their evidence. Keep state concise; store
raw datasets in extraction files, not directly inside project_state.json.
"""


CALCULATIONS = """Use deterministic Python or available numerical libraries, not mental
arithmetic. Load actual accepted state values. Check units, row/column meaning,
formulas, and rounding. Example derived fact:
{"description":"Total cost","kind":"derived","value":8000,"unit":"CAD","dependencies":["F_PRICE","F_QUANTITY"],"calculation":{"op":"multiply","args":["F_PRICE","F_QUANTITY"]}}
Supported verifier operations: add, subtract, multiply, divide (two args);
sum, product, min, max (one or more); abs, to_number, round (one arg).
Args must be IDs in dependencies. Use plain numeric strings or numbers;
use explicit rounding when necessary, e.g. "rounding":{"digits":2,"mode":"half_up"}
inside calculation (modes: half_up, half_even, floor, ceiling, toward_zero,
away_from_zero). Do not use tolerance to hide errors. Record reproducible
methods and dependencies for more complex computations, which need review.
Do not fabricate a supported operation that does not express the calculation."""

EXECUTION_REPORT = """Write execution_report.json:
{"status":"completed","artifacts":[],"issues":[],"final_answer":"..."}
Status is completed, partial or failed. Artifacts are actual normalized
absolute deliverable paths, not scratch files. List real unresolved issues;
completed requires no unresolved issues. final_answer contains the substantive
answer for non-file tasks, or a truthful summary and destination for files.
Write required deliverables to their actual authorized destinations in the
requested format. Read or render them to confirm the output. Also write
facts_draft.json even when no facts changed. Do not claim final verification:
the controller will verify new facts, request corrections and review outputs."""

STAGE_PROMPTS = {
        "extract_facts": """Understand the original instruction; identify the objective,
all explicit requirements, constraints and deliverables before extracting facts.

Check requirements_already_accepted in the controller context.

If requirements_already_accepted is false, generate and save
task_requirements.json first using this schema:
{"objective":"...","requires_source_facts":true,"requirements":[{"id":"R001","description":"..."}],"constraints":[],"deliverables":[{"id":"D001","description":"...","path":null,"requirements":["R001"]}]}

Provide unique IDs and every required output. Use absolute normalized paths
for filesystem deliverables; null only for non-file outputs and describe the
destination. Use requires_source_facts:false with source_free_reason only
when the task genuinely needs no source facts, never to bypass verification.

If requirements_already_accepted is true, read the existing
task_requirements.json. The controller has already validated and protected it.
Do not rewrite, delete or regenerate it. Continue the unfinished extraction
using existing requirements, previous conversation context, cached extraction
results and the latest controller diagnostics.

Read file_inventory.json and capabilities.json, then selectively inspect
relevant sources. Extract important source inputs and enough context to
confirm their relevance.

Save useful extracted facts progressively in facts_draft.json as valid JSON.
Do not wait until all extraction is complete before saving.
On retries, reconstruct any necessary uncommitted facts from previous work.
Do not assume previous proposals were committed.

Do not finish the stage after generating only task_requirements.json.
The facts_draft.json file is also required.

The controller may reject an empty state when source facts are required.
Never invent facts or submit an empty draft merely to bypass verification.

Avoid unnecessary analysis, repeated inspection or speculative facts.
Do not create deliverables, plan files or a separate verification draft.
""" + SOURCES + "\n" + FACT_SCHEMA + "\n" + PROPOSALS,

    "correct_facts": """Read the controller's reported failed, unresolved and blocked IDs
and verification.json (if present).

Read semantic_disagreements in the controller context, if provided.
These are findings from an independent supervisor.

Investigate relevant original sources and identify the root cause
of incorrect values, source selection, quantities, units or dependencies.

Do not blindly copy the verifier's actual_value or supervisor's value.
Either agent may have misunderstood the source.

Preserve stable fact IDs and valid work.
Recompute affected descendants when necessary.

For a schema rejection, correct the rejected proposal using
the controller diagnostics.

For a check with status review, independently inspect the original
source or recompute the result from its actual inputs.

If manual_review_allowed is true and the fact was independently
reviewed, copy its complete fact object without status or verification
and add:

"review_evidence":{"token":"EXACT_REVIEW_TOKEN_FROM_REPORT","method":"...","details":"..."}

Use the review token for the corresponding fact and dependency snapshot.

Never use manual review to override a genuine failed check,
incorrect arithmetic or changed source hash.

Prioritize consequential facts.
Leave unresolved information unresolved.
Do not modify managed state, verification reports or deliverables.
""" + SOURCES + "\n" + FACT_SCHEMA + "\n" + PROPOSALS,

    "execute_task": """The pre-execution input supervision checkpoint
has been completed.

Read task_requirements.json, project_state.json,
verification.json and the supervisor findings in the controller context.

Complete the original task independently.

Prioritize the actual requested deliverables rather than
additional workflow documents.

Use deterministic Python calculations and appropriate available
libraries. Load actual source values from state where practical.

Do not treat unresolved or disputed inputs as verified.
Investigate consequential disagreements further when possible.

Complete independent portions of the task even when some
information remains unresolved. Report limitations honestly.

Check calculations, formulas, source interpretation, units,
rounding, output formats and requirement coverage.

Create and inspect the requested deliverables at their actual
authorized destinations.

Perform your own final review and correct issues before finishing.

Write execution_report.json:
{"status":"completed","artifacts":[],"issues":[],"final_answer":"..."}

Use completed, partial or failed as the status.
List actual deliverables and unresolved issues.
Do not fabricate missing information or modify managed reports.
""" + CALCULATIONS,

    "correct_deliverables": """The controller has re-established the execution gate.
Read the diagnostics, current accepted state, previous verification and
final_review.json if available. Inspect the actual deliverables and original
requirements. Fix the root causes of reported problems rather than merely
changing the final number. If source facts or calculations were corrected
after execution, regenerate every affected deliverable from current inputs.
Correct omitted requirements, wrong output formats or destinations and
inconsistent figures. Preserve correct work. Do not edit the review.
""" + CALCULATIONS + "\n" + PROPOSALS + "\n" + EXECUTION_REPORT,

    "review_deliverables": """Independently audit the original instruction, task_requirements.json,
current state, execution_report.json, relevant original sources and actual
deliverables. Confirm each requirement and output; inspect the actual files
or submitted answer, not just the execution summary. Independently rederive
high-impact inputs and calculations from original sources where feasible:
check row/column labels, counts, units, formula selection, rounding and
agreement between intermediate results and final figures. Check output format,
destination, completeness and readability. Successful code execution or a
matching fact alone is not semantic verification.
Do not modify deliverables, project state or verification.json in this stage.
Write final_review.json:
{"passed":false,"requirements":[{"id":"R001","status":"pass","evidence":"..."}],"deliverables":[{"id":"D001","status":"pass","evidence":"..."}],"issues":[{"severity":"major","description":"...","affected_facts":[],"affected_artifacts":[],"recommended_correction":"..."}],"limitations":[]}
Include every actual requirement and deliverable ID exactly once.
Status is pass, fail or unresolved. Evidence must be specific. Set passed
true only when every requirement and deliverable passes and issues is empty.
Do not conceal uncertainties or claim independently verified facts merely
because a manual review was accepted."""
}


def build_stage_prompt(
    stage: str,
    scratch_dir: str,
    task_workdir: str,
    original_instruction: str | None = None,
    context: dict[str, Any] | None = None,
) -> str:
    """Build the next stage assignment without resetting persistent context."""
    if stage not in STAGE_PROMPTS:
        raise ValueError(f"Unknown V5 stage: {stage}")
    if not scratch_dir or not task_workdir:
        raise ValueError("Scratch directory and task workdir are required")

    sections = [
        f"ASSIGNED STAGE: {stage}",
        f"""Task working directory: {task_workdir}
Shared scratch directory: {scratch_dir}
All drafts/reports and temporary scripts belong in scratch. Change into
scratch before running the supplied tools; use absolute paths for originals
and deliverables. For targeted state retrieval:
  python3 state_manager.py project_state.json get ACTUAL_ID
The controller owns managed state, requirements once accepted, inventory,
capabilities, verification reports and helper scripts. Never edit them or
call mutating controller commands. Do not modify original inputs unless the
task explicitly requires it. No background writers. Do not advance to another
stage yourself; save required JSON outputs early and stop when finished.""",
        STAGE_PROMPTS[stage],
    ]
    if original_instruction is not None:
        sections.append("ORIGINAL TASK INSTRUCTION (authoritative):\n" + original_instruction)
    if context is not None:
        sections.append("CONTROLLER CONTEXT:\n" + json.dumps(
            context, indent=2, ensure_ascii=False, allow_nan=False))
    return "\n\n".join(sections)
