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
import math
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
from workflow_manager import BASE_TOOLS, BROAD_SOURCE_ROOTS, HELPERS, WorkflowManager

HERE = pathlib.Path(__file__).resolve().parent

# Use the controller's exact helper list. No V4 DAG scripts are needed.
WORKFLOW_SCRIPTS = HELPERS

# Known task-data mount from the PLE filesystem tasks. Probe existence, not
# contents. Add other documented task-data roots only when authorized.
TASK_DATA_ROOTS = ("/filesystem",)
# Optional trusted harness configuration for environments with other mounts.
# These are local process environment settings, not task/model instructions.
SOURCE_ROOTS_ENV = "PLE_SOURCE_ROOTS"
OUTPUT_ROOTS_ENV = "PLE_OUTPUT_ROOTS"
FACT_CORRECTIONS = 2
DELIVERY_RETRIES = 1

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
        cwd=env.get("PI_CODING_AGENT_DIR") or str(HERE),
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


def _normalized_path(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected normalized absolute task directory")
    p = pathlib.PurePosixPath(value)
    if (not p.is_absolute()
            or str(p) != value or value.startswith("//")
            or ".." in p.parts or "\x00" in value):
        raise ValueError("Expected normalized absolute task directory")
    return value


def _configured_roots(variable: str) -> tuple[str, ...] | None:
    raw = os.environ.get(variable)
    if raw is None:
        return None
    try:
        roots = json.loads(raw)
        if not isinstance(roots, list) or any(not isinstance(r, str) for r in roots):
            raise ValueError
        return tuple(dict.fromkeys(_normalized_path(r) for r in roots))
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{variable} must be a JSON array of absolute paths") from exc


async def task_directories(session: taskbridge.Session) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Resolve only trusted data mounts and a task-specific working directory.

    /app can contain infrastructure, so it is not automatically inventoried.
    Explicit override roots are trusted harness configuration, not names
    extracted from a benchmark document or the model's proposed plan.
    The controller also checks canonical source paths before traversal.
    """
    workdir = _normalized_path(str(session.workdir))
    configured = _configured_roots(SOURCE_ROOTS_ENV)
    output = _configured_roots(OUTPUT_ROOTS_ENV)
    if configured is None:
        # Probe only known paths (and never search arbitrary container roots).
        candidates = tuple(dict.fromkeys(
            (*TASK_DATA_ROOTS, *((workdir,) if workdir not in BROAD_SOURCE_ROOTS else ()))
        ))
        code = (
            "import json,sys; from pathlib import Path; "
            "print(json.dumps([p for p in json.loads(sys.argv[1]) "
            "if Path(p).is_dir()]))"
        )
        cmd = shlex.join(("python3", "-I", "-c", code, json.dumps(candidates)))
        result = await session.exec(cmd, timeout_sec=15)
        if (not isinstance(result, dict) or result.get("exit_code") != 0
                or result.get("timed_out") or result.get("truncated")):
            raise RuntimeError("Unable to check authorized task-data mounts")
        found = json.loads(result["output"])
        if (not isinstance(found, list) or any(not isinstance(r, str) for r in found)
                or not set(found).issubset(candidates)):
            raise RuntimeError("Invalid task-data mount response")
        source = tuple(dict.fromkeys(found))
    else:
        source = configured
    if any(r in BROAD_SOURCE_ROOTS for r in source):
        raise ValueError("Source roots must refer to task data, not infrastructure")

    if output is None:
        # Filesystem tasks typically write under their data mount. Workdir is
        # also permitted for task outputs, but is never broadly scanned.
        output = tuple(dict.fromkeys((*source, *((workdir,) if workdir != "/" else ()))))
    if not output or "/" in output:
        raise ValueError("An authorized output directory is required")
    return source, output


def _remaining_time(session: taskbridge.Session) -> float:
    left = session.time_left()
    if left is None or not math.isfinite(left):
        raise RuntimeError("A known task deadline is required by the V5 controller")
    return left


def _cleanup_safe(runner: PiRunner | None) -> bool:
    if runner is None:
        return True
    # Relay execs cannot always be cancelled. Never overlap a cleanup command
    # with an uncertain remote tool operation; the isolated task container
    # will be removed by the evaluator.
    return not any(
        r.partial_output_possible
        and r.error_type in {"timeout", "rpc_error", "control_error"}
        for r in runner.stage_results
    )


async def solve(session: taskbridge.Session) -> str:
    """Run one persistent Pi RPC session under the V5 deterministic controller."""
    state_dir = f"/tmp/ple-agent-{uuid.uuid4().hex}"
    scripts_dir = f"{state_dir}/scripts"
    runner = None
    created = False
    safe_cleanup = True

    try:
        left = _remaining_time(session)
        if left < 45:
            raise TimeoutError("Insufficient task time for V5 setup")
        reserve = min(STOP_BEFORE_SEC, max(15, int(left * 0.10)))

        # Resolve the trusted task data and output roots before initialization.
        source_roots, output_roots = await task_directories(session)
        await session.log(
            f"workflow: V5 setup; source_roots={len(source_roots)}; "
            f"output_roots={len(output_roots)}; reserve_sec={reserve}"
        )

        # Fresh remote scratch. The controller initializes state and performs
        # inventory/capability discovery once; do NOT run V4 initialization here.
        result = await session.exec(
            shlex.join(("mkdir", "-p", "--", scripts_dir)),
            timeout_sec=10,
        )
        if not isinstance(result, dict) or result.get("exit_code") != 0 or result.get("timed_out"):
            raise RuntimeError("Failed to initialize remote agent directory")
        created = True
        for filename in WORKFLOW_SCRIPTS:
            local_path = HERE / filename
            if not local_path.is_file():
                raise FileNotFoundError(f"Missing V5 workflow script: {filename}")
            await session.write_file(f"{state_dir}/{filename}", local_path.read_bytes())

        common_prompt = (HERE / "agent_prompt.md").read_text(encoding="utf-8")
        common_prompt += f"""

## Runtime environment

Your tools operate in the isolated task environment via the task relay.
Task working directory: {session.workdir}
Assigned scratch directory: {state_dir}
Only inspect authorized task data. The controller initializes inventory,
capabilities and project state. Do not initialize them yourself.
"""

        # One private local configuration directory and one relay for this
        # entire task. PiRunner starts a single persistent RPC process lazily.
        with tempfile.TemporaryDirectory(
            prefix="pi-",
            dir=os.environ.get("HOME") or None,
            ignore_cleanup_errors=True,
        ) as scratch:
            agent_dir = pathlib.Path(scratch) / "agent"
            work = pathlib.Path(scratch) / "work"
            agent_dir.mkdir(mode=0o700)
            work.mkdir(mode=0o700)

            async with taskbridge.Relay(session) as relay:
                env = relay.env()
                env.update(
                    PI_CODING_AGENT_DIR=str(agent_dir),
                    PI_OFFLINE="1",
                    PI_SKIP_VERSION_CHECK="1",
                    PI_TELEMETRY="0",
                    NODE_NO_WARNINGS="1",
                    TASK_WORKDIR=str(session.workdir),
                    # Must be remote task scratch, not the local Pi directory.
                    AGENT_TASK_SCRATCH_DIR=state_dir,
                )
                # Remove V4 stage settings. The runner supplies AGENT_CONTROL_FILE
                # and atomic per-stage policy when it starts the RPC process.
                for key in ("AGENT_STAGE", "AGENT_STAGE_DEADLINE_MS", "AGENT_CONTROL_FILE"):
                    env.pop(key, None)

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
                    reserve_sec=reserve,
                )
                # Direct native MCP tools are not implicitly authorized. Their
                # names and read/write effects must be explicitly classified
                # before adding them to a stage allowlist.
                manager = WorkflowManager(
                    session=session,
                    runner=runner,
                    workspace=state_dir,
                    source_roots=source_roots,
                    output_roots=output_roots,
                    inspection_tools=BASE_TOOLS,
                    execution_tools=BASE_TOOLS,
                    review_tools=BASE_TOOLS,
                    max_retries=FACT_CORRECTIONS,
                    max_delivery_retries=DELIVERY_RETRIES,
                    reserve_sec=reserve,
                    delivery_reserve_sec=180,
                    allow_reviewed=True,
                    allow_empty_with_sources=False,
                    require_anchors=False,
                    allow_fact_removals=False,
                )

                # The controller closes the runner in its own finally block.
                # Idempotent close here also protects setup/transport failures.
                safe_cleanup = False
                try:
                    final_response = await manager.run()
                    safe_cleanup = _cleanup_safe(runner) and not any(
                        "remote completion uncertain" in str(item.get("detail", ""))
                        for item in manager.diagnostics
                    )
                finally:
                    await runner.close()

                session.final_message = final_response
                return final_response
    finally:
        # Only clean the private task scratch directory. Never delete source
        # files, deliverables, Docker images, or evaluator artifacts.
        if created and safe_cleanup:
            try:
                if _remaining_time(session) > 3:
                    result = await session.exec(
                        shlex.join(("rm", "-rf", "--", state_dir)),
                        timeout_sec=min(10, max(1, int(_remaining_time(session) - 2))),
                    )
                    if result.get("exit_code") != 0 or result.get("timed_out"):
                        print("Warning: remote agent cleanup failed")
            except Exception as exc:
                print("Warning: remote agent cleanup failed:", type(exc).__name__)
        elif created:
            # The task environment is disposable; do not race a remote command.
            print("Warning: skipped scratch cleanup after uncertain task execution")
