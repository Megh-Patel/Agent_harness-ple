# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Pi coding agent harness (`@earendil-works/pi-coding-agent`).

Runs one headless Pi session per task. Pi runs in the serve container while the
task's files live in the task container. `task-tools.ts` replaces Pi's built-in
`read`, `write`, `edit`, and `bash` tools with versions that operate on the task
container through `taskbridge.Relay`, and the task's MCP servers are proxied
through the same relay. Pi's agent loop handles model calls, tool execution,
retries, and conversation compaction, returning its last response as the final
message.

The model is configured from the environment variables set by the evaluator in
`models.json` for each task. Claude and Gemini models use their native APIs
under Pi's built-in provider names (`anthropic` and `google`) so Pi's catalog
supplies their limits, thinking support, and image input capabilities. Any other
model uses the OpenAI-compatible `MODEL_BASE_URL` and `MODEL_API_KEY` under a
custom `model` provider with `UNKNOWN_MODEL` limits.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
from typing import Any
import shlex
import uuid

import taskbridge

HERE = pathlib.Path(__file__).resolve().parent

WORKFLOW_SCRIPTS = (
    "preprocessor.py",
    "state_manager.py",
    "plan_manager.py",
    "verifier.py",
)

# npm ci, from package-lock.json
PI = shutil.which("pi") or str(HERE / "node_modules" / ".bin" / "pi")
# pi's --thinking level: off, minimal, low, medium, high, xhigh or max
THINKING = "max"
# stop pi this long before the deadline (less on short tasks) so its answer
# arrives
STOP_BEFORE_SEC = 90
CATALOG_TIMEOUT_SEC = 30
# Pi settings: retry failed requests up to 8 times with exponential backoff
# from 2 s to 60 s (~4 minutes total, versus Pi's 14 s default), set a 1-hour
# HTTP idle timeout so long max-effort thinking is not cut off at 5 minutes,
# and keep `streaming` cache warming so Pi refreshes Claude's prompt cache
# during long commands.
SETTINGS = {
    "defaultProjectTrust": "never",
    "quietStartup": True,
    "cacheWarming": "streaming",
    "retry": {"maxRetries": 8, "baseDelayMs": 2000, "maxAgentDelayMs": 60000},
    "httpIdleTimeoutMs": 3_600_000,
}
# Request features the Google Cloud route for Claude refuses. pi leaves them
# out, and the Anthropic API works without them too.
COMPAT = {
    "supportsStrictTools": False,
    "supportsMidConvoEffort": False,
    "supportsMidConvoSystemMessages": False,
    "supportsMidConvoToolChanges": False,
}
# A model pi's catalog does not know gets these limits; tune them for yours.
UNKNOWN_MODEL = {"input": ["text"], "contextWindow": 128000, "maxTokens": 16384}
NOTE = (
    "You are working on an engineering task. Your tools act on the task's Linux"
    " container, whose working directory is {workdir}; it has no internet"
    " access. Read the whole instruction and the files it points to, put every"
    " deliverable exactly where and in the format the instruction asks, and"
    " check what you wrote. When you are done, reply with a short summary of"
    " what you delivered and where."
)
TIME_NOTE = (
    " You have about {minutes} minutes in all; leave time to finish the"
    " deliverables."
)


def note(session: taskbridge.Session) -> str:
  """Returns the text appended to Pi's system prompt for a task.

  Pi is stopped `STOP_BEFORE_SEC` before the deadline, so the prompt note
  reports the remaining time available before that cutoff.

  Args:
    session: Active task session.

  Returns:
    `NOTE` for the task's workdir, plus `TIME_NOTE` when the task has a limit.
  """
  left = session.time_left()
  text = NOTE.format(workdir=session.workdir)
  if left is None:
    return text
  return text + TIME_NOTE.format(minutes=int(left // 60))


def provider() -> tuple[str, dict[str, Any]]:
  """Returns the Pi provider name and its `models.json` entry.

  Returns:
    A tuple of `(provider_name, provider_config)`.
  """
  if os.environ.get("ANTHROPIC_BASE_URL"):
    return "anthropic", {
        "baseUrl": os.environ["ANTHROPIC_BASE_URL"],
        "api": "anthropic-messages",
        "apiKey": "$ANTHROPIC_API_KEY",
        "compat": COMPAT,
    }
  if os.environ.get("GOOGLE_GEMINI_BASE_URL"):
    return "google", {
        "baseUrl": os.environ["GOOGLE_GEMINI_BASE_URL"] + "/v1beta",
        "api": "google-generative-ai",
        "apiKey": "$GEMINI_API_KEY",
    }
  return "model", {
      "baseUrl": os.environ["MODEL_BASE_URL"],
      "api": "openai-completions",
      "apiKey": "$MODEL_API_KEY",
  }


def in_catalog(name: str, model: str, env: dict[str, str]) -> bool:
  """Checks whether Pi's built-in model catalog recognizes `model`.

  If the probe hangs beyond `CATALOG_TIMEOUT_SEC` or fails, returns `False` so
  the model is configured explicitly with `UNKNOWN_MODEL` limits.

  Args:
    name: Provider name (`anthropic`, `google`, or `model`).
    model: Model identifier string.
    env: Subprocess environment variables for the Pi CLI probe.

  Returns:
    `True` if `(name, model)` appears in `pi --list-models`, else `False`.
  """
  try:
    out = subprocess.run(
        [PI, "--offline", "--list-models", model],
        env=env,
        capture_output=True,
        text=True,
        timeout=CATALOG_TIMEOUT_SEC,
        check=False,
    ).stdout
  except (subprocess.TimeoutExpired, OSError):
    return False
  return any(line.split()[:2] == [name, model] for line in out.splitlines())


def configure(
    agent_dir: pathlib.Path,
    relay: taskbridge.Relay,
    session: taskbridge.Session,
    env: dict[str, str],
) -> tuple[str, str]:
  """Writes Pi's model, settings, and MCP configuration files for a task.

  Args:
    agent_dir: Directory where Pi reads its configuration files.
    relay: Local HTTP relay for the task container and its MCP servers.
    session: Active task session.
    env: Environment dictionary passed to Pi subprocesses.

  Returns:
    A tuple of `(provider_name, model_name)`.
  """
  model = os.environ["MODEL_NAME"]
  name, config = provider()
  models = agent_dir / "models.json"
  # `pi --list-models` reads the provider here
  models.write_text(json.dumps({"providers": {name: config}}))
  if not in_catalog(name, model, env):
    config["models"] = [{"id": model, "name": model, **UNKNOWN_MODEL}]
    models.write_text(json.dumps({"providers": {name: config}}))
  (agent_dir / "settings.json").write_text(json.dumps(SETTINGS))
  servers = {
      s["name"]: {"url": relay.mcp_url(s["name"]), "timeout": 300}
      for s in session.mcp_servers
  }
  (agent_dir / "mcp.json").write_text(json.dumps({"mcpServers": servers}))
  return name, model


class Run:
  """Tracks JSON stream events from a single Pi subprocess run."""

  def __init__(self, session: taskbridge.Session, model: str):
    self.session, self.model, self.replies = session, model, 0

  async def on_event(self, event: dict[str, Any]) -> None:
    """Processes a parsed JSON event from Pi, updating final message and usage.

    Args:
      event: Decoded JSON event dictionary from Pi's stdout stream.
    """
    kind, message = event.get("type"), event.get("message") or {}
    if kind == "message_end" and message.get("role") == "assistant":
      self.replies += 1
      text = "\n".join(
          b.get("text", "")
          for b in message.get("content") or []
          if b.get("type") == "text"
      )
      if text.strip():
        self.session.final_message = text.strip()
      if message.get("stopReason") == "error":
        await self.session.log(
            f"pi: model error: {message.get('errorMessage')}"
        )
      # input_tokens counts cached prompt tokens too
      u = message.get("usage") or {}
      await self.session.usage(
          self.model,
          input_tokens=u.get("input", 0)
          + u.get("cacheRead", 0)
          + u.get("cacheWrite", 0),
          output_tokens=u.get("output", 0),
          cache_read_tokens=u.get("cacheRead", 0),
      )
    elif kind == "tool_execution_start":
      await self.session.log(
          f"pi: tool started: {event.get('toolName')}"
      )
    elif kind in ("auto_retry_start", "compaction_start"):
      await self.session.log(f"pi: {kind}")

  async def on_line(self, line: bytes) -> None:
    """Parses a raw stdout line from Pi as JSON and forwards it to `on_event`.

    Args:
      line: Raw line bytes emitted by Pi.
    """
    try:
      event = json.loads(line)
    except ValueError:
      return
    if isinstance(event, dict):
      await self.on_event(event)


async def solve(session: taskbridge.Session) -> str:
    """Runs a hybrid state-driven Pi agent on a single PLE task."""

    # Remote temporary directory inside the PLE task container.
    state_dir = f"/tmp/ple-agent-{uuid.uuid4().hex}"
    state_path = f"{state_dir}/project_state.json"
    scripts_dir = f"{state_dir}/scripts"

    quoted_dir = shlex.quote(state_dir)
    quoted_state = shlex.quote(state_path)

    try:
        # --------------------------------------------------
        # 1. Initialize remote working directory
        # --------------------------------------------------
        result = await session.exec(
            f"mkdir -p {shlex.quote(scripts_dir)}",
            timeout_sec=10,
        )

        if result["exit_code"] != 0:
            raise RuntimeError(
                "Failed to initialize remote agent directory"
            )

        # --------------------------------------------------
        # 2. Transfer supporting workflow scripts
        # --------------------------------------------------
        for filename in WORKFLOW_SCRIPTS:
            local_path = HERE / filename
            remote_path = f"{state_dir}/{filename}"

            if not local_path.is_file():
                raise FileNotFoundError(
                    f"Missing workflow script: {filename}"
                )

            await session.write_file(
                remote_path,
                local_path.read_bytes(),
            )

        # --------------------------------------------------
        # 3. Initialize managed project state
        # --------------------------------------------------
        result = await session.exec(
            f"cd {quoted_dir} && "
            f"python3 state_manager.py {quoted_state} init",
            timeout_sec=15,
        )

        if result["exit_code"] != 0:
            raise RuntimeError(
                "Failed to initialize managed project state"
            )

        # --------------------------------------------------
        # 4. Discover task environment capabilities
        # --------------------------------------------------
        result = await session.exec(
            f"cd {quoted_dir} && "
            "python3 -c "
            + shlex.quote(
                "from preprocessor import "
                "discover_capabilities, save; "
                "save('capabilities.json', "
                "discover_capabilities())"
            ),
            timeout_sec=15,
        )

        if result["exit_code"] != 0:
            await session.log(
                "workflow: initial capability discovery failed"
            )

        # --------------------------------------------------
        # 5. Load custom agent workflow
        # --------------------------------------------------
        workflow = (HERE / "agent_prompt.md").read_text(
            encoding="utf-8"
        )

        custom_prompt = f"""
{workflow}

## Runtime Environment

Task workspace: {session.workdir}
Assigned scratch directory: {state_dir}

Available workflow scripts:

- {state_dir}/preprocessor.py
- {state_dir}/state_manager.py
- {state_dir}/plan_manager.py
- {state_dir}/verifier.py

Managed working files:

- Project state: {state_path}
- Capabilities: {state_dir}/capabilities.json
- File inventory: {state_dir}/file_inventory.json
- Extracted data: {state_dir}/extracted_data/
- Execution plan: {state_dir}/plan.json
- Plan draft: {state_dir}/plan_draft.json
- Verification report: {state_dir}/verification.json
- Task requirements: {state_dir}/task_requirements.json
- Temporary scripts: {scripts_dir}

## Initialization Status

The harness has already transferred the workflow scripts
and initialized the managed project state.

Do not initialize project_state.json again.

The harness has attempted initial capability discovery.
If capabilities.json is missing, regenerate it through
preprocessing.

Source preprocessing has not yet been performed because
the authorized source directory depends on the task.

After understanding the original task, identify the
authorized source directory and run:

python3 {state_dir}/preprocessor.py SOURCE_ROOT {state_dir}

Replace SOURCE_ROOT with the actual authorized source
directory. Quote paths containing spaces.

Do not blindly scan the entire task container or unrelated
application infrastructure.

If inputs are distributed across unrelated directories,
use targeted inspection rather than scanning a broad
common ancestor.

For workflow commands using relative paths, first change
to the assigned scratch directory.

For example:

cd {state_dir} && python3 state_manager.py project_state.json validate

Use absolute paths for original source files and required
deliverables.

## Critical Execution Rules

1. Store important facts using the state manager.
2. Verify critical inputs before dependent calculations.
3. Declare required and produced facts in the DAG.
4. Execute ready steps using the plan manager.
5. Use deterministic code for numerical computations.
6. Correct invalid facts and recompute affected results.
7. Verify final deliverables against the original task.

Do not modify managed state or plan files directly.

Keep internal working files inside the scratch directory.

Save requested deliverables at the locations specified
in the original task instruction, not inside scratch.

The harness will remove the scratch directory after
execution.

The original task takes priority over workflow
administration. Adapt the workflow to task complexity.
"""

        system_prompt = (
            note(session) + "\n\n" + custom_prompt
        )

        # --------------------------------------------------
        # 6. Initialize local Pi environment
        # --------------------------------------------------
        with tempfile.TemporaryDirectory(
            prefix="pi-",
            dir=os.environ.get("HOME") or None,
            ignore_cleanup_errors=True,
        ) as scratch:

            agent_dir, work = (
                pathlib.Path(scratch) / "agent",
                pathlib.Path(scratch) / "work",
            )

            agent_dir.mkdir()
            work.mkdir()

            async with taskbridge.Relay(session) as relay:

                env = relay.env()

                env.update(
                    PI_CODING_AGENT_DIR=str(agent_dir),
                    PI_OFFLINE="1",
                    PI_SKIP_VERSION_CHECK="1",
                    PI_TELEMETRY="0",
                    NODE_NO_WARNINGS="1",
                    TASK_WORKDIR=session.workdir,
                )

                name, model = await asyncio.to_thread(
                    configure,
                    agent_dir,
                    relay,
                    session,
                    env,
                )

                # ------------------------------------------
                # 7. Configure Pi
                # ------------------------------------------
                argv = [
                    PI,
                    "--print",
                    "--mode",
                    "json",
                    "--no-session",
                    "-nc",
                    "-ns",
                    "-np",
                    "-na",
                    "-e",
                    str(HERE / "task-tools.ts"),
                    "--provider",
                    name,
                    "--model",
                    model,
                    "--thinking",
                    THINKING,
                    "--append-system-prompt",
                    system_prompt,
                ]

                run = Run(session, model)

                # ------------------------------------------
                # 8. Execute Pi
                # ------------------------------------------
                done = await taskbridge.run_process(
                    argv,
                    session,
                    env=env,
                    cwd=str(work),
                    on_line=run.on_line,
                    stdin=session.instruction.encode(),
                    stop_before_sec=max(
                        STOP_BEFORE_SEC, 20
                    ),
                    log_prefix="pi: ",
                )

        # --------------------------------------------------
        # 9. Confirm that Pi produced a response
        # --------------------------------------------------
        if not run.replies:
            raise RuntimeError(
                f"pi exited with {done.code} "
                "before the model answered"
            )

        # --------------------------------------------------
        # 10. Final structural validation
        # --------------------------------------------------
        validation_warnings = []

        try:
            left = session.time_left()

            # Reserve time for cleanup.
            if left is None or left > 25:

                result = await session.exec(
                    f"cd {quoted_dir} && "
                    "python3 state_manager.py "
                    "project_state.json validate",
                    timeout_sec=10,
                )

                if result["exit_code"] != 0:
                    validation_warnings.append(
                        "Project state validation failed"
                    )

            left = session.time_left()

            if left is None or left > 25:

                # Validate and synchronize the DAG, if one
                # was created for this task.
                check_code = """
from pathlib import Path
from plan_manager import read, validate, sync
from state_manager import load
from preprocessor import save

path = Path("plan.json")

if path.exists():
    plan = read(path)
    steps = validate(plan)
    facts = load("project_state.json")["facts"]

    sync(steps, facts)
    save(path, plan)

    if not all(
        step["status"] == "completed"
        for step in steps.values()
    ):
        raise SystemExit(1)
"""

                result = await session.exec(
                    f"cd {quoted_dir} && "
                    f"python3 -c {shlex.quote(check_code)}",
                    timeout_sec=10,
                )

                if result["exit_code"] != 0:
                    validation_warnings.append(
                        "Execution plan incomplete or invalid"
                    )

            left = session.time_left()

            if left is None or left > 25:

                # Inspect the latest verification report.
                # This is not a fresh verification run.
                check_code = """
import json
from pathlib import Path

path = Path("verification.json")

if not path.is_file():
    raise SystemExit(1)

report = json.loads(path.read_text(encoding="utf-8"))

if (
    report.get("scope") != "full"
    or not report.get("passed", False)
    or report.get("has_failures", False)
    or report.get("requires_review", False)
):
    raise SystemExit(1)
"""

                result = await session.exec(
                    f"cd {quoted_dir} && "
                    f"python3 -c {shlex.quote(check_code)}",
                    timeout_sec=10,
                )

                if result["exit_code"] != 0:
                    validation_warnings.append(
                        "Final verification report is missing, "
                        "incomplete, invalid, requires review "
                        "or contains failures"
                    )

        except Exception as exc:
            validation_warnings.append(
                "Final structural validation could not finish: "
                + type(exc).__name__
            )

        # Record generic diagnostics without source data.
        for warning in validation_warnings:
            await session.log(f"workflow: {warning}")

        # --------------------------------------------------
        # 11. Return final response
        # --------------------------------------------------
        final_response = (
            session.final_message
            or "(pi stopped without a final message)"
        )

        if validation_warnings:
            final_response += (
                "\n\nWorkflow validation warnings:\n"
                + "\n".join(
                    f"- {warning}"
                    for warning in validation_warnings
                )
            )

        return final_response

    finally:
        # --------------------------------------------------
        # 12. Clean up remote temporary files
        # --------------------------------------------------
        try:
            result = await session.exec(
                f"rm -rf -- {quoted_dir}",
                timeout_sec=10,
            )

            if result["exit_code"] != 0:
                print(
                    "Warning: remote agent cleanup failed"
                )

        except Exception as exc:
            print(
                "Warning: remote agent cleanup failed:",
                type(exc).__name__,
            )
