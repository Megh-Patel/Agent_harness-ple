from __future__ import annotations

import json
import pathlib
import math
import time
from dataclasses import dataclass
from typing import Any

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


class Run:
    """Tracks events from one independent Pi subprocess."""

    def __init__(self, session, model, stage):

        self.session = session
        self.model = model
        self.stage = stage

        self.replies = 0
        self.response = ""
        self.last_stop_reason = None

        self.input_tokens = 0
        self.output_tokens = 0
        self.cache_read_tokens = 0

    async def on_event(self, event: dict[str, Any]):

        kind = event.get("type")
        message = event.get("message") or {}

        if (
            kind == "message_end"
            and message.get("role") == "assistant"
        ):

            self.replies += 1
            self.last_stop_reason = message.get("stopReason")

            text = "\n".join(
                block.get("text", "")
                for block in message.get("content") or []
                if block.get("type") == "text"
            )

            if text.strip():
                self.response = text.strip()

            if self.last_stop_reason == "error":
                await self.session.log(
                    f"pi [{self.stage}]: model error"
                )

            usage = message.get("usage") or {}

            input_tokens = (
                usage.get("input", 0)
                + usage.get("cacheRead", 0)
                + usage.get("cacheWrite", 0)
            )

            output_tokens = usage.get("output", 0)
            cache_read_tokens = usage.get("cacheRead", 0)

            self.input_tokens += input_tokens
            self.output_tokens += output_tokens
            self.cache_read_tokens += cache_read_tokens

            await self.session.usage(
                self.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read_tokens,
            )

        elif kind == "tool_execution_start":

            await self.session.log(
                f"pi [{self.stage}]: tool started: "
                f"{event.get('toolName')}"
            )

        elif kind in (
            "auto_retry_start",
            "compaction_start",
        ):

            await self.session.log(
                f"pi [{self.stage}]: {kind}"
            )

    async def on_line(self, line: bytes):

        try:
            event = json.loads(line)

        except ValueError:
            return

        if isinstance(event, dict):
            await self.on_event(event)


class PiRunner:
    """Launches independent Pi subprocesses."""

    def __init__(
        self,
        session: taskbridge.Session,
        pi_path: str,
        provider: str,
        model: str,
        env: dict[str, str],
        workdir: pathlib.Path,
        extension_path: pathlib.Path,
        common_prompt: str,
        thinking: str = "max",
        reserve_sec: int = 90,
    ):

        self.session = session
        self.pi_path = pi_path
        self.provider = provider
        self.model = model
        self.env = env.copy()

        self.workdir = workdir
        self.extension_path = extension_path
        self.common_prompt = common_prompt

        self.thinking = thinking
        self.reserve_sec = reserve_sec

        self.stage_results: list[StageResult] = []

    def remaining_time(self):

        return self.session.time_left()

    def calculate_stop_before(self, timeout_sec):

        remaining = self.remaining_time()

        if remaining is None:
            raise RuntimeError(
                "Cannot enforce stage budget without "
                "a known task deadline"
            )

        available = remaining - self.reserve_sec

        if available <= 0:
            raise TimeoutError(
                "Insufficient remaining task time"
            )

        budget = min(timeout_sec, available)

        return max(
            self.reserve_sec,
            math.ceil(remaining - budget),
        )

    async def run(
        self,
        stage: str,
        prompt: str,
        timeout_sec: int,
        thinking: str | None = None,
    ) -> StageResult:

        if timeout_sec <= 0:
            raise ValueError(
                "Stage timeout must be positive"
            )

        stop_before_sec = self.calculate_stop_before(
            timeout_sec
        )

        stage_env = self.env.copy()
        stage_env["AGENT_STAGE"] = stage

        remaining = self.remaining_time()

        effective_budget = max(
            0,
            remaining - stop_before_sec
        )

        stage_env["AGENT_STAGE_DEADLINE_MS"] = str(
            int((time.time() + effective_budget) * 1000)
        )

        system_prompt = (
            self.common_prompt
            + "\n\n"
            + "## Current assignment\n"
            + f"Stage: {stage}\n"
            + f"Maximum stage budget: {timeout_sec} seconds.\n"
            + "Perform only the assigned stage.\n"
            + "Do not independently advance the workflow.\n"
            + "Persist required information in the shared "
              "workspace before finishing.\n"
            + "The Python controller determines the next stage."
        )

        argv = [
            self.pi_path,
            "--print",
            "--mode",
            "json",
            "--no-session",
            "-nc",
            "-ns",
            "-np",
            "-na",
            "-e",
            str(self.extension_path),
            "--provider",
            self.provider,
            "--model",
            self.model,
            "--thinking",
            thinking or self.thinking,
            "--append-system-prompt",
            system_prompt,
        ]

        tracker = Run(
            self.session,
            self.model,
            stage,
        )

        await self.session.log(
            f"workflow: starting stage {stage}"
        )

        exit_code = None
        error = None

        try:

            done = await taskbridge.run_process(
                argv,
                self.session,
                env=stage_env,
                cwd=str(self.workdir),
                on_line=tracker.on_line,
                stdin=prompt.encode("utf-8"),
                stop_before_sec=stop_before_sec,
                log_prefix=f"pi [{stage}]: ",
            )

            exit_code = done.code

            if exit_code != 0:
                error = "Non-zero subprocess exit code"

            elif tracker.replies == 0:
                error = "No assistant response"

            elif tracker.last_stop_reason in (
                "error",
                "aborted",
                "length",
                "toolUse",
            ):
                error = "Incomplete or unsuccessful model response"

        except Exception as exc:

            error = type(exc).__name__

        result = StageResult(
            stage=stage,
            success=error is None,
            response=tracker.response,
            exit_code=exit_code,
            replies=tracker.replies,
            input_tokens=tracker.input_tokens,
            output_tokens=tracker.output_tokens,
            cache_read_tokens=tracker.cache_read_tokens,
            error=error,
        )

        self.stage_results.append(result)

        await self.session.log(
            f"workflow: stage {stage} finished; "
            f"success={result.success}; "
            f"input_tokens={result.input_tokens}; "
            f"output_tokens={result.output_tokens}; "
            f"cache_read_tokens={result.cache_read_tokens}"
        )

        return result

    def usage_summary(self):

        return {
            "subprocesses": len(self.stage_results),

            "successful_subprocesses": sum(
                result.success
                for result in self.stage_results
            ),

            "input_tokens": sum(
                result.input_tokens
                for result in self.stage_results
            ),

            "output_tokens": sum(
                result.output_tokens
                for result in self.stage_results
            ),

            "cache_read_tokens": sum(
                result.cache_read_tokens
                for result in self.stage_results
            ),
        }