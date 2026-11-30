import argparse
import json
import shutil
from pathlib import Path
from pydantic import BaseModel, Field
from google.genai import types
from client_utils import get_client, get_model_name


class FileBulletSummary(BaseModel):
    """Concise summary of a workspace file preserving exact technical identifiers."""

    path: str
    contents: list[str] = Field(
        default_factory=list,
        description="Short bullet items naming only key data topics, columns, keys, units, or rules.",
    )
    format_notes: str = Field(
        default="",
        description="Brief note on delimiters, quoting, or encoding if relevant.",
    )


class CompactProjectState(BaseModel):
    """Concise project state produced once before planner.py and executor.py."""

    workspace_dir: str
    task_summary: list[str] = Field(
        description="Concise bullet points of task requirements, thresholds, formulas, and output rules."
    )
    files: list[FileBulletSummary]


def modify_project_state(state_dir: Path, char_threshold: int = 4000) -> Path:
    """Distill project_state.json into project_state_compact.json if above char_threshold."""
    raw_path = state_dir / "project_state.json"
    compact_path = state_dir / "project_state_compact.json"

    if not raw_path.exists():
        raise FileNotFoundError(f"Missing {raw_path}. Run parser.py first.")

    raw_text = raw_path.read_text(encoding="utf-8")

    if len(raw_text) <= char_threshold:
        shutil.copyfile(raw_path, compact_path)
        print(
            f"State size ({len(raw_text)} chars) <= {char_threshold}; copied directly to {compact_path}."
        )
        return compact_path

    prompt = f"""
Condense this project_state.json into concise bullet points for downstream planning and execution.
Rules:
- Keep exact file paths, column names, JSON keys, units, numeric thresholds, and output file names verbatim.
- Do NOT write long prose paragraphs or full file previews; list concise content names and key identifiers.
- Keep brief formatting notes (like quoted lines or delimiters) so code generation does not fail on parsing.

PROJECT_STATE_JSON:
{raw_text}
"""
    client = get_client()
    model_name = get_model_name()

    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=CompactProjectState,
            temperature=0.0,
        ),
    )

    compact_data = CompactProjectState.model_validate_json(response.text).model_dump()
    compact_path.write_text(json.dumps(compact_data, indent=2), encoding="utf-8")
    print(f"Wrote compact state ({compact_path.stat().st_size} bytes) to {compact_path}.")
    return compact_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Condense project_state.json before planner.py.")
    parser.add_argument(
        "--state",
        required=True,
        help="Workspace directory containing project_state.json",
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=4000,
        help="Character threshold above which Gemini compresses project_state.json",
    )
    args = parser.parse_args()
    modify_project_state(Path(args.state), char_threshold=args.threshold)