import json
import os
from pathlib import Path
from google import genai
from google.genai import types
from pydantic import BaseModel, Field


class PlanStep(BaseModel):
    id: str = Field(description="Unique step ID like 'step_1', 'step_2'")
    description: str = Field(description="Concrete action for executor.py to perform")
    depends_on: list[str] = Field(
        default_factory=list,
        description="List of step IDs that must finish before this step runs",
    )


class ExecutionPlan(BaseModel):
    goal: str = Field(description="Brief restatement of the user task")
    steps: list[PlanStep] = Field(description="Ordered DAG of steps without cycles")


def get_client() -> genai.Client:
    """Use GEMINI_API_KEY if provided for quick testing; otherwise use existing GCP/env auth."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if api_key:
        return genai.Client(api_key=api_key)

    project = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCLOUD_PROJECT")
    location = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")
    return genai.Client(vertexai=True, project=project, location=location)


def build_state_digest(state: dict) -> str:
    """Create a compact, token-friendly view of project_state.json for the planner."""
    compact_files = []
    for f in state.get("files", []):
        entry = {
            "path": f.get("path"),
            "ext": f.get("ext"),
            "size_bytes": f.get("size_bytes"),
            "status": f.get("status"),
        }
        if "summary" in f:
            entry["summary"] = f["summary"]
        elif "preview" in f:
            entry["preview_snippet"] = f["preview"][:400]
        compact_files.append(entry)

    digest = {
        "workspace": state.get("workspace"),
        "file_count": state.get("file_count"),
        "files": compact_files,
        "existing_parameters": state.get("parameters", {}),
        "completed_results_count": len(state.get("execution_results", [])),
    }
    return json.dumps(digest, indent=2)


def generate_plan(task_prompt: str, state: dict, model: str = "gemini-3.8-flash") -> dict:
    """Send the task + compact state digest to Gemini and get back a DAG plan dict."""
    client = get_client()
    state_digest = build_state_digest(state)

    system_instruction = (
        "You are a workflow planner for an engineering/data agent harness. "
        "Given a task and a workspace state digest, output a Directed Acyclic Graph (DAG) "
        "of steps. Every step must have a unique 'id' and a 'depends_on' list containing "
        "only earlier step IDs (no circular dependencies). Keep the plan concise and practical. "
        "If a relevant file has status 'metadata_only' or 'parse_error', include a step to "
        "inspect or extract from that specific file before using its values."
    )

    user_message = (
        f"TASK:\n{task_prompt}\n\n"
        f"PROJECT STATE DIGEST:\n{state_digest}"
    )

    response = client.models.generate_content(
        model=model,
        contents=user_message,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=ExecutionPlan,
            temperature=0.2,
        ),
    )

    return json.loads(response.text)


def validate_dag(plan: dict) -> None:
    """Basic sanity check that step IDs are unique and dependencies point to prior steps."""
    seen_ids = set()
    for step in plan.get("steps", []):
        sid = step["id"]
        if sid in seen_ids:
            raise ValueError(f"Duplicate step id: {sid}")
        for dep in step.get("depends_on", []):
            if dep not in seen_ids:
                raise ValueError(f"Step '{sid}' depends on '{dep}', which hasn't appeared yet or doesn't exist.")
        seen_ids.add(sid)


if __name__ == "__main__":
    state_path = Path("project_state.json")
    if not state_path.exists():
        raise FileNotFoundError("project_state.json not found. Run parser.py first.")

    state_data = json.loads(state_path.read_text(encoding="utf-8"))
    sample_task = "Inspect the available files, identify relevant inputs, and compute the required engineering result."

    plan = generate_plan(sample_task, state_data)
    validate_dag(plan)

    Path("plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    print(json.dumps(plan, indent=2))