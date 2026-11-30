import argparse
import json
import os
from pathlib import Path
from typing import Optional
from pydantic import BaseModel, Field
from google import genai
from google.genai import types


class RequirementCheck(BaseModel):
    """Structured result returned by Gemini when checking task requirements against execution outputs."""

    passed: bool = Field(description="True if all task requirements in problem.txt appear satisfied.")
    summary: str = Field(description="Concise explanation of what passed or what is missing.")
    missing_items: list[str] = Field(
        default_factory=list,
        description="List of specific requirements or outputs that are incomplete or unclear.",
    )


def get_client() -> genai.Client:
    """Initialize and return a Google GenAI client using GEMINI_API_KEY if set, otherwise Vertex AI ADC."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if api_key:
        return genai.Client(api_key=api_key)

    project = (
        os.environ.get("GOOGLE_CLOUD_PROJECT")
        or os.environ.get("GCLOUD_PROJECT")
        or os.environ.get("GOOGLE_CLOUD_QUOTA_PROJECT")
    )
    if not project:
        raise RuntimeError(
            "Set GEMINI_API_KEY or GOOGLE_CLOUD_PROJECT before running LLM verification (or pass --skip-llm)."
        )

    location = os.environ.get("GOOGLE_CLOUD_LOCATION", "global")
    return genai.Client(vertexai=True, project=project, location=location)


def check_execution_log(plan_data: dict, log_data: list[dict]) -> list[str]:
    """Verify that every step in plan.json has a completed entry and no failed attempts in execution_log.json."""
    issues: list[str] = []
    planned_steps = plan_data.get("steps", [])
    planned_ids = [s["id"] for s in planned_steps if "id" in s]

    log_by_step: dict[str, list[dict]] = {}
    for entry in log_data:
        step_id = entry.get("step_id")
        if step_id:
            log_by_step.setdefault(step_id, []).append(entry)

    for step_id in planned_ids:
        entries = log_by_step.get(step_id, [])
        if not entries:
            issues.append(f"Step '{step_id}' has no entries in execution_log.json.")
            continue

        latest = entries[-1]
        if latest.get("status") != "completed":
            issues.append(
                f"Step '{step_id}' ended with status '{latest.get('status')}' instead of 'completed'."
            )

    return issues


def check_workspace_artifacts(workspace: Path, log_data: list[dict]) -> list[str]:
    """Check that core workspace files and any files written during execution exist and are non-empty."""
    issues: list[str] = []

    if not (workspace / "submission.yaml").exists():
        issues.append("Missing required workspace file: submission.yaml.")

    for entry in log_data:
        action = entry.get("action") or {}
        if action.get("action_type") == "write_file" and action.get("filename"):
            artifact_path = (workspace / action["filename"]).resolve()
            if not artifact_path.exists():
                issues.append(f"Expected written artifact '{action['filename']}' is missing.")
            elif artifact_path.stat().st_size == 0:
                issues.append(f"Written artifact '{action['filename']}' is empty (0 bytes).")

    return issues


def check_task_requirements_with_llm(
    workspace: Path,
    plan_data: dict,
    log_data: list[dict],
    model: Optional[str] = None,
) -> RequirementCheck:
    """Use Gemini to verify whether the execution outputs satisfy all requirements in problem.txt."""
    problem_path = workspace / "problem.txt"
    problem_text = (
        problem_path.read_text(encoding="utf-8")
        if problem_path.exists()
        else "(problem.txt not found in workspace)"
    )

    condensed_log = [
        {
            "step_id": item.get("step_id"),
            "status": item.get("status"),
            "output": item.get("output"),
        }
        for item in log_data
    ]

    prompt = f"""
You are a strict verification judge for an engineering task harness.
Check whether the completed execution outputs satisfy the task requirements in problem.txt.

PROBLEM SPECIFICATION:
{problem_text}

PLAN STEPS:
{json.dumps(plan_data.get("steps", []), indent=2)}

EXECUTION OUTPUTS:
{json.dumps(condensed_log, indent=2)}
"""
    client = get_client()
    model_name = model or os.environ.get("GEMINI_MODEL") or "gemini-3.8-flash"

    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=RequirementCheck,
            temperature=0.0,
        ),
    )
    return RequirementCheck.model_validate_json(response.text)


def verify_workspace(workspace: Path, skip_llm: bool = False) -> dict:
    """Run deterministic and optional LLM checks on a workspace, write verification_report.json, and return summary."""
    plan_path = workspace / "plan.json"
    log_path = workspace / "execution_log.json"

    if not plan_path.exists():
        raise FileNotFoundError(f"Missing {plan_path}. Run planner.py first.")
    if not log_path.exists():
        raise FileNotFoundError(f"Missing {log_path}. Run executor.py first.")

    plan_data = json.loads(plan_path.read_text(encoding="utf-8"))
    log_data = json.loads(log_path.read_text(encoding="utf-8"))

    log_issues = check_execution_log(plan_data, log_data)
    artifact_issues = check_workspace_artifacts(workspace, log_data)
    all_issues = log_issues + artifact_issues

    llm_result: Optional[dict] = None
    if not skip_llm:
        check = check_task_requirements_with_llm(workspace, plan_data, log_data)
        llm_result = check.model_dump()
        if not check.passed:
            all_issues.append(f"Requirement check failed: {check.summary}")
            for item in check.missing_items:
                all_issues.append(f"Missing item: {item}")

    report = {
        "passed": len(all_issues) == 0,
        "deterministic_issues": log_issues + artifact_issues,
        "llm_requirement_check": llm_result,
        "all_issues": all_issues,
    }

    report_path = workspace / "verification_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(f"\nVerification report saved to: {report_path}")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Verify execution results in a workspace.")
    parser.add_argument(
        "--state",
        required=True,
        help="Path to workspace folder containing plan.json and execution_log.json",
    )
    parser.add_argument(
        "--skip-llm",
        action="store_true",
        help="Run only deterministic log and artifact checks without calling Gemini.",
    )
    args = parser.parse_args()

    result = verify_workspace(Path(args.state), skip_llm=args.skip_llm)
    raise SystemExit(0 if result["passed"] else 1)