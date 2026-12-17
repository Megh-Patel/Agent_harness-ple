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

from pi_runner import PiRunner
from workflow_manager import WorkflowManager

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


async def solve(session: taskbridge.Session) -> str:
    """Initialize one task environment and delegate to the workflow controller."""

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

        # Common instructions only; the controller supplies each stage prompt.
        common_prompt = (HERE / "agent_prompt.md").read_text(encoding="utf-8")
        common_prompt += f"""

## Runtime environment
Your tools operate in the isolated task container, not the serve container.
Task working directory: {session.workdir}
Assigned scratch directory: {state_dir}
The task container has no internet access.
The workflow scripts have been transferred and project_state.json initialized.
Do not reinitialize state. The controller owns preprocessing and plan progression.
Use absolute source and deliverable paths. Keep temporary work in scratch.
"""

        # One local configuration and one Relay for all independent Pi runs.
        with tempfile.TemporaryDirectory(
            prefix="pi-",
            dir=os.environ.get("HOME") or None,
            ignore_cleanup_errors=True,
        ) as scratch:
            agent_dir = pathlib.Path(scratch) / "agent"
            work = pathlib.Path(scratch) / "work"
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
                    configure, agent_dir, relay, session, env
                )
                runner = PiRunner(
                    session=session,
                    pi_path=PI,
                    provider=name,
                    model=model,
                    env=env,
                    workdir=work,
                    extension_path=HERE / "task-tools.ts",
                    common_prompt=common_prompt,
                    thinking=THINKING,
                    reserve_sec=STOP_BEFORE_SEC,
                )
                manager = WorkflowManager(
                    session=session,
                    runner=runner,
                    workspace=state_dir,
                    reserve_sec=STOP_BEFORE_SEC,
                )
                final_response = await manager.run()
                session.final_message = final_response
                return final_response

    finally:
        # --------------------------------------------------
        # Clean up remote temporary files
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