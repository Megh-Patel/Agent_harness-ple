"""V5: one persistent, task-local Pi RPC session, controlled by Python.

Requires Python 3.11+ and Pi RPC with the agent_settled event.
The controller must close the runner before closing its task relay.
The local control file is a contract for task-tools.ts, not an independent sandbox.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import pathlib
import tempfile
import time
import uuid
from dataclasses import dataclass
from typing import Any, Iterable

import taskbridge


@dataclass
class StageResult:
    stage: str
    success: bool
    response: str
    exit_code: int | None
    replies: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    error: str | None = None
    error_type: str | None = None
    elapsed_sec: float = 0.0
    budget_sec: float = 0.0
    stop_reason: str | None = None
    partial_output_possible: bool = False
    deadline_reached: bool = False


class RPCError(RuntimeError):
    """An RPC command failed or the subprocess/protocol became unusable."""


class Run:
    """Per-stage metrics; the conversation itself remains in Pi."""

    def __init__(self, session, model, stage):
        self.session, self.model, self.stage = session, model, stage
        self.replies = 0
        self.response = ""
        self.last_stop_reason = None
        self.input_tokens = self.output_tokens = self.cache_read_tokens = 0

    async def on_event(self, event: dict[str, Any]):
        kind = event.get("type")
        message = event.get("message") or {}
        if kind == "message_end" and message.get("role") == "assistant":
            self.replies += 1
            self.last_stop_reason = message.get("stopReason")
            text = "\n".join(
                b.get("text", "") for b in message.get("content") or []
                if b.get("type") == "text"
            )
            if text.strip():
                self.response = text.strip()
            usage = message.get("usage") or {}
            cached = usage.get("cacheRead", 0) or 0
            inputs = (usage.get("input", 0) or 0) + cached + (usage.get("cacheWrite", 0) or 0)
            outputs = usage.get("output", 0) or 0
            self.input_tokens += inputs
            self.output_tokens += outputs
            self.cache_read_tokens += cached
            await self.session.usage(
                self.model, input_tokens=inputs, output_tokens=outputs,
                cache_read_tokens=cached,
            )
        elif kind in ("auto_retry_start", "compaction_start"):
            await self.session.log(f"pi [{self.stage}]: {kind}")

    async def on_line(self, line: bytes):
        try:
            event = json.loads(line)
        except ValueError:
            return
        if isinstance(event, dict):
            await self.on_event(event)


class PiRunner:
    def __init__(
        self, session: taskbridge.Session, pi_path: str,
        provider: str, model: str, env: dict[str, str],
        workdir: pathlib.Path, extension_path: pathlib.Path,
        common_prompt: str, thinking: str = "max", reserve_sec: int = 90,
    ):
        self.session = session
        self.pi_path, self.provider, self.model = pi_path, provider, model
        self.env = env.copy()
        self.workdir, self.extension_path = pathlib.Path(workdir), extension_path
        self.common_prompt, self.thinking = common_prompt, thinking
        self.reserve_sec = reserve_sec
        self.stage_results: list[StageResult] = []

        self._process: asyncio.subprocess.Process | None = None
        self._read_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._settled = asyncio.Event()
        self._lock = asyncio.Lock()
        self._tracker: Run | None = None
        self._rpc_error: str | None = None
        self._closed = False
        self._started_processes = 0
        self._control_dir: tempfile.TemporaryDirectory | None = None
        self.control_file: pathlib.Path | None = None

    async def __aenter__(self):
        # Start lazily inside the first stage's time budget.
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.close()

    @property
    def closed(self) -> bool:
        return self._closed

    def remaining_time(self):
        return self.session.time_left()

    def calculate_stop_before(self, timeout_sec, reserve_sec=None):
        reserve = self.reserve_sec if reserve_sec is None else reserve_sec
        if (not math.isfinite(timeout_sec) or timeout_sec <= 0
                or not math.isfinite(reserve) or reserve < 0):
            raise ValueError("Invalid stage budget or reserve")
        remaining = self.remaining_time()
        if remaining is None or not math.isfinite(remaining):
            raise RuntimeError("Known task deadline required")
        if remaining - reserve < 10:
            raise TimeoutError("Insufficient remaining task time")
        return max(reserve, math.ceil(remaining - timeout_sec))

    def _write_control(
        self, stage: str, allowed_tools: Iterable[str] = (),
        deadline_ms: int = 0, verified_state_hash: str | None = None,
    ):
        """Atomic, harness-local policy. Only Python may publish it."""
        if self.control_file is None:
            raise RPCError("Control file not initialized")
        if isinstance(allowed_tools, str):
            raise ValueError("allowed_tools must be a collection of names")
        names = list(allowed_tools)
        if any(not isinstance(n, str) or not n.strip() for n in names):
            raise ValueError("Invalid tool name")
        if verified_state_hash is not None and (
            not isinstance(verified_state_hash, str)
            or len(verified_state_hash) != 64
            or any(c not in "0123456789abcdef" for c in verified_state_hash)
        ):
            raise ValueError("Expected lowercase SHA256 state hash")
        control = {
            "version": 1,
            "stage": stage,
            "allowed_tools": sorted(set(names)),
            "deadline_ms": deadline_ms,
            "verified_state_hash": verified_state_hash,
        }
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.control_file.parent,
            delete=False,
        ) as f:
            tmp = pathlib.Path(f.name)
            try:
                json.dump(control, f, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
                os.replace(tmp, self.control_file)
            finally:
                tmp.unlink(missing_ok=True)

    def _check_connection(self):
        if self._closed or self._rpc_error or self._process is None:
            raise RPCError("Pi RPC session is unavailable")
        if self._process.returncode is not None:
            raise RPCError("Pi RPC subprocess exited")

    async def _start(self):
        if self._process is not None:
            self._check_connection()
            return
        if self._closed:
            raise RPCError("Pi runner is closed")

        # This is the local harness workspace, NOT TASK_WORKDIR in the relay.
        self._control_dir = tempfile.TemporaryDirectory(
            prefix="pi-control-", dir=self.workdir,
        )
        self.control_file = pathlib.Path(self._control_dir.name) / "control.json"
        self._write_control("idle")
        env = self.env.copy()
        # Per-stage environment variables cannot change in a persistent process.
        env.pop("AGENT_STAGE", None)
        env.pop("AGENT_STAGE_DEADLINE_MS", None)
        env["AGENT_CONTROL_FILE"] = str(self.control_file.resolve())

        argv = [
            self.pi_path, "--mode", "rpc", "--no-session",
            "-nc", "-ns", "-np", "-na", "-e", str(self.extension_path),
            "--provider", self.provider, "--model", self.model,
            "--thinking", self.thinking,
            "--append-system-prompt", self.common_prompt,
        ]
        self._process = await asyncio.create_subprocess_exec(
            *argv, env=env, cwd=str(self.workdir),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=32 * 1024 * 1024,
        )
        self._started_processes += 1
        self._read_task = asyncio.create_task(self._read_stdout())
        self._stderr_task = asyncio.create_task(self._drain_stderr())
        await self.session.log("workflow: started persistent Pi RPC process")

    async def _read_stdout(self):
        assert self._process and self._process.stdout
        try:
            while line := await self._process.stdout.readline():
                try:
                    event = json.loads(line)
                except ValueError as exc:
                    raise RPCError("Malformed Pi RPC record") from exc
                if not isinstance(event, dict):
                    raise RPCError("Invalid Pi RPC record")
                kind = event.get("type")
                if kind == "response":
                    future = self._pending.get(event.get("id"))
                    if future is not None and not future.done():
                        future.set_result(event)
                    elif event.get("command") == "parse":
                        raise RPCError("Pi rejected RPC framing")
                elif kind == "agent_settled":
                    self._settled.set()
                elif self._tracker is not None:
                    await self._tracker.on_event(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._rpc_error = type(exc).__name__
        finally:
            self._rpc_error = self._rpc_error or "stdout_closed"
            for future in list(self._pending.values()):
                if not future.done():
                    future.set_exception(RPCError("Pi RPC connection lost"))
            self._settled.set()

    async def _drain_stderr(self):
        assert self._process and self._process.stderr
        # Drain indefinitely, without persisting raw task/provider data.
        while await self._process.stderr.read(65536):
            pass

    async def _rpc(self, command: str, **fields):
        self._check_connection()
        assert self._process and self._process.stdin
        request_id = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            record = {"id": request_id, "type": command, **fields}
            self._process.stdin.write(
                json.dumps(record, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
            )
            await self._process.stdin.drain()
            response = await future
            if response.get("command") != command or response.get("success") is not True:
                raise RPCError(f"RPC command failed: {command}")
            return response.get("data")
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                # Consume a possible exception even if stdin.drain failed first.
                future.exception()

    async def _require_idle(self):
        state = await self._rpc("get_state")
        if (not isinstance(state, dict)
                or state.get("isStreaming") is not False
                or state.get("isCompacting") is not False
                or state.get("pendingMessageCount") != 0):
            raise RPCError("Pi is not idle")

    async def _abort(self):
        # Do not let previously queued work continue after a timeout.
        await self._rpc("clear_queue")
        await self._rpc("abort")
        await self._require_idle()

    async def run(
        self, stage: str, prompt: str, timeout_sec: int,
        thinking: str | None = None, *, reserve_sec: int | None = None,
        allowed_tools: Iterable[str] = ("read",),
        verified_state_hash: str | None = None,
    ) -> StageResult:
        """Run exactly one prompt and wait for settlement.

        The controller supplies the allowed tool names and, after verification,
        the hash of the accepted state. A stage success is NOT verification.
        The conservative default is read-only; configure the new controller
        to explicitly allow the tools each stage really needs.
        """
        async with self._lock:
            return await self._run_stage(
                stage, prompt, timeout_sec, thinking, reserve_sec,
                allowed_tools, verified_state_hash,
            )

    async def _run_stage(
        self, stage, prompt, timeout_sec, thinking, reserve_sec,
        allowed_tools, verified_state_hash,
    ):
        started = time.monotonic()
        tracker = Run(self.session, self.model, stage)
        error = error_type = None
        budget = 0.0
        deadline = None
        submitted = False
        close_after_error = False

        try:
            stop_before = self.calculate_stop_before(timeout_sec, reserve_sec)
            budget = max(0.0, self.remaining_time() - stop_before)
            if budget < 10:
                raise TimeoutError("Insufficient effective stage time")
            deadline = time.monotonic() + budget

            async with asyncio.timeout(budget):
                await self._start()
                await self._require_idle()
                await self._rpc("set_thinking_level", level=thinking or self.thinking)
                self._settled.clear()
                self._tracker = tracker

                remaining = max(0.0, deadline - time.monotonic())
                if remaining < 5:
                    raise TimeoutError("Insufficient time to submit stage")
                self._write_control(
                    stage, allowed_tools, int((time.time() + remaining) * 1000),
                    verified_state_hash,
                )
                instruction = (
                    f"CONTROLLER ASSIGNMENT: {stage}\n"
                    f"Stage budget: approximately {int(remaining)} seconds.\n"
                    "Perform only this assignment. Use prior conversation context where relevant. "
                    "Save valid intermediate work progressively; leave time to persist it. "
                    "Do not change managed workflow policy or reports. "
                    "The controller alone advances the workflow and grants tools.\n\n"
                    + prompt
                )
                await self.session.log(
                    f"workflow: starting {stage}; budget_sec={budget:.1f}"
                )
                submitted = True
                accepted = await self._rpc("prompt", message=instruction)
                if not isinstance(accepted, dict) or accepted.get("disposition") != "started":
                    raise RPCError("Prompt did not start an independent stage")
                # Subscribed before prompt; a fast settled event cannot be lost.
                await self._settled.wait()
                self._check_connection()
                await self._require_idle()

                if not tracker.replies:
                    error_type, error = "no_response", "No assistant response"
                elif tracker.last_stop_reason in ("error", "aborted", "length", "toolUse"):
                    error_type = "model_incomplete"
                    error = f"Stop reason: {tracker.last_stop_reason}"
        except asyncio.CancelledError:
            await self._close_unlocked()
            raise
        except TimeoutError:
            error_type, error = "timeout", "Stage or task time budget exhausted"
            close_after_error = self._process is not None or self._control_dir is not None
        except Exception as exc:
            error_type = "rpc_error" if self._process is not None else "stage_setup_error"
            error = type(exc).__name__
            close_after_error = self._process is not None or self._control_dir is not None
        finally:
            if self.control_file is not None and not self._closed:
                try:
                    self._write_control("idle")
                except Exception:
                    error_type, error = "control_error", "Could not revoke stage tools"
                    close_after_error = True

        # On uncertain timeout/transport failure, retire the runner. A remote
        # bash call may outlive Pi; the controller must not overlap new work.
        if close_after_error:
            if submitted and not self._rpc_error:
                remaining = self.remaining_time()
                if remaining is not None and remaining > 5:
                    try:
                        async with asyncio.timeout(min(5, remaining - 4)):
                            await self._abort()
                    except Exception:
                        pass
            await self._close_unlocked()
        self._tracker = None

        result = StageResult(
            stage=stage, success=error is None, response=tracker.response,
            exit_code=self._process.returncode if self._process else None,
            replies=tracker.replies, input_tokens=tracker.input_tokens,
            output_tokens=tracker.output_tokens, cache_read_tokens=tracker.cache_read_tokens,
            error=error, error_type=error_type,
            elapsed_sec=time.monotonic() - started, budget_sec=budget,
            stop_reason=tracker.last_stop_reason,
            partial_output_possible=submitted and error is not None,
            deadline_reached=deadline is not None and (
                error_type == "timeout" or time.monotonic() >= deadline
            ),
        )
        self.stage_results.append(result)
        await self.session.log(
            f"workflow: stage {stage} finished; success={result.success}; "
            f"error_type={error_type}; elapsed_sec={result.elapsed_sec:.1f}; "
            f"input_tokens={result.input_tokens}; output_tokens={result.output_tokens}; "
            f"cache_read_tokens={result.cache_read_tokens}"
        )
        return result

    async def close(self):
        """Always call in finally, or use async with PiRunner(...)."""
        async with self._lock:
            await self._close_unlocked()

    async def _close_unlocked(self):
        if self._closed:
            return
        self._closed = True
        if self.control_file is not None:
            try:
                self._write_control("idle")
            except Exception:
                pass
        p = self._process
        try:
            if p is not None:
                if p.stdin is not None:
                    p.stdin.close()
                try:
                    await asyncio.wait_for(p.wait(), timeout=2)
                except TimeoutError:
                    try:
                        p.terminate()
                    except ProcessLookupError:
                        pass
                    try:
                        await asyncio.wait_for(p.wait(), timeout=2)
                    except TimeoutError:
                        try:
                            p.kill()
                        except ProcessLookupError:
                            pass
                        await p.wait()
        finally:
            tasks = [t for t in (self._read_task, self._stderr_task) if t is not None]
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._tracker = None
            if self._control_dir is not None:
                self._control_dir.cleanup()

    def usage_summary(self):
        return {
            "subprocesses": self._started_processes,
            "stages": len(self.stage_results),
            "successful_stages": sum(r.success for r in self.stage_results),
            "input_tokens": sum(r.input_tokens for r in self.stage_results),
            "output_tokens": sum(r.output_tokens for r in self.stage_results),
            "cache_read_tokens": sum(r.cache_read_tokens for r in self.stage_results),
            "stage_elapsed_sec": round(sum(r.elapsed_sec for r in self.stage_results), 3),
        }
