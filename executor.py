import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Literal, Optional
from pydantic import BaseModel, Field
from google import genai
from google.genai import types


class StepAction(BaseModel):
    """Structured action schema returned by model for a single plan step."""

    action_type: Literal["run_python", "write_file"] = Field(
        description="Use 'run_python' to inspect data, compute metrics, or generate files via Python. Use 'write_file' to directly write a text/YAML/JSON file."
    )
    reasoning: str = Field(description="Brief explanation of what this action does.")
    filename: str = Field(
        description="Target file path relative to the workspace (e.g., 'step_2_script.py' or 'submission.yaml')."
    )
    content: str = Field(
        description="Full Python code (if run_python) or exact file content (if write_file)."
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
            "Set GEMINI_API_KEY or GOOGLE_CLOUD_PROJECT before running executor.py."
        )

    location = os.environ.get("GOOGLE_CLOUD_LOCATION", "global")
    return genai.Client(vertexai=True, project=project, location=location)

def _load_state(workspace: Path) -> dict:
    """Prefer project_state_compact.json if present, otherwise load project_state.json."""
    compact_path = workspace / "project_state_compact.json"
    raw_path = workspace / "project_state.json"
    target = compact_path if compact_path.exists() else raw_path
    if not target.exists():
        raise FileNotFoundError(f"Missing state file in {workspace}. Run parser.py first.")
    return json.loads(target.read_text(encoding="utf-8"))

def ask_for_action(
    client: genai.Client,
    step: dict,
    state_data: dict,
    prior_outputs: dict,
    error_feedback: Optional[str] = None,
    model: Optional[str] = None,
) -> StepAction:
    """Ask Gemini to generate a structured StepAction for the current DAG step using workspace context and prior step outputs."""
    model_name = model or os.environ.get("GEMINI_MODEL") or "gemini-3.8-flash"

    prompt = f"""
You are an autonomous execution agent operating inside a local workspace directory.
Execute the following step accurately using only files present in the workspace.

CURRENT STEP:
{json.dumps(step, indent=2)}

WORKSPACE STATE:
{json.dumps(state_data, indent=2)}

OUTPUTS FROM COMPLETED DEPENDENCIES:
{json.dumps(prior_outputs, indent=2)}
"""
    if error_feedback:
        prompt += f"""
PREVIOUS ATTEMPT FAILED WITH THIS ERROR. FIX THE CODE AND TRY AGAIN:
{error_feedback}
"""

    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=StepAction,
            temperature=0.1,
        ),
    )
    return StepAction.model_validate_json(response.text)


def execute_action(action: StepAction, workspace: Path) -> tuple[bool, str]:
    """Write the generated file inside the workspace and run it via subprocess if action_type is 'run_python'."""
    target_path = (workspace / action.filename).resolve()

    # Prevent path traversal outside workspace
    if not str(target_path).startswith(str(workspace.resolve())):
        return False, f"Security error: {action.filename} escapes workspace."

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(action.content, encoding="utf-8")

    if action.action_type == "write_file":
        return True, f"Wrote file {action.filename} ({len(action.content)} bytes)."

    if action.action_type == "run_python":
        result = subprocess.run(
            [sys.executable, str(target_path)],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0:
            return True, result.stdout.strip() or "(Script completed with no stdout)"
        return False, f"Exit code {result.returncode}:\n{result.stderr.strip()}"

    return False, f"Unknown action_type: {action.action_type}"


def run_plan(workspace: Path, max_retries: int = 2) -> dict:
    """Load plan.json and project_state.json, execute steps in dependency order with retries, and save execution_log.json."""
    plan_path = workspace / "plan.json"
    state_path = workspace / "project_state.json"

    if not plan_path.exists():
        raise FileNotFoundError(f"Missing {plan_path}. Run planner.py first.")
    if not state_path.exists():
        raise FileNotFoundError(f"Missing {state_path}. Run parser.py first.")

    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    state_data = json.loads(state_path.read_text(encoding="utf-8"))
    steps = plan.get("steps", [])

    client = get_client()
    completed: set[str] = set()
    step_outputs: dict[str, str] = {}
    execution_log: list[dict] = []

    while len(completed) < len(steps):
        # Find next step whose dependencies are satisfied
        ready_steps = [
            s for s in steps
            if s["id"] not in completed and all(dep in completed for dep in s.get("depends_on", []))
        ]

        if not ready_steps:
            raise RuntimeError("Deadlock: remaining steps have unmet or circular dependencies.")

        current_step = ready_steps[0]
        step_id = current_step["id"]
        print(f"\n--- Running {step_id}: {current_step['description']} ---")

        dep_context = {dep: step_outputs[dep] for dep in current_step.get("depends_on", [])}
        error_msg = None
        success = False

        for attempt in range(1, max_retries + 2):
            action = ask_for_action(client, current_step, state_data, dep_context, error_msg)
            print(f"[Attempt {attempt}] {action.action_type} -> {action.filename}")
            ok, output = execute_action(action, workspace)

            if ok:
                print(f"[Success] {output}")
                completed.add(step_id)
                step_outputs[step_id] = output
                execution_log.append({
                    "step_id": step_id,
                    "status": "completed",
                    "attempts": attempt,
                    "action": action.model_dump(),
                    "output": output,
                })
                success = True
                break
            else:
                print(f"[Failed] {output}")
                error_msg = output

        if not success:
            execution_log.append({
                "step_id": step_id,
                "status": "failed",
                "attempts": max_retries + 1,
                "last_error": error_msg,
            })
            raise RuntimeError(f"Step {step_id} failed after {max_retries + 1} attempts.")

    log_path = workspace / "execution_log.json"
    log_path.write_text(json.dumps(execution_log, indent=2), encoding="utf-8")
    print(f"\nAll steps completed. Execution log saved to: {log_path}")
    return {"status": "completed", "steps_run": len(completed)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Execute plan.json steps in a workspace.")
    parser.add_argument("--state", required=True, help="Path to workspace folder containing plan.json and project_state.json")
    args = parser.parse_args()

    run_plan(Path(args.state))