from __future__ import annotations

import hashlib
import json
import math
import posixpath
import shlex
from pathlib import Path, PurePosixPath

from stage_prompts import build_stage_prompt


class WorkflowError(RuntimeError):
    """Recoverable proposal/review/verification problem."""


class FatalWorkflowError(WorkflowError):
    """Do not continue: deadline, RPC uncertainty, or managed-file mutation."""


# These are infrastructure locations, not assumed authorized source trees.
BROAD_SOURCE_ROOTS = {
    "/", "/app", "/tmp", "/home", "/root", "/usr", "/opt", "/var",
    "/etc", "/mnt", "/proc", "/sys", "/dev", "/tests", "/logs", "/run",
    "/bin", "/sbin", "/lib", "/lib64",
}
HELPERS = ("preprocessor.py", "state_manager.py", "verifier.py")
BASE_TOOLS = ("read", "write", "edit", "bash")
MANAGED_FILES = (
    *HELPERS, "project_state.json", "project_state.checkpoint.json",
    "file_inventory.json", "capabilities.json", "verification.json",
)

# Only walks explicitly supplied trusted roots, never their common parent.
# Multiple roots/file selections are combined with the same V5 inventory schema.
INVENTORY_CODE = """
import json, os, sys
from pathlib import Path
from preprocessor import (PARSERS, _id, discover_capabilities, save,
                          DEFAULT_MAX_BYTES, DEFAULT_MAX_RECORDS, preprocess)
cfg = json.loads(sys.argv[1])
scratch = Path.cwd().resolve()
broad = set(cfg['broad'])
roots = []
for name in cfg['roots']:
    root = Path(name).resolve()
    if str(root) in broad or not root.is_dir() or root.is_relative_to(scratch):
        raise ValueError('Invalid authorized source root: ' + name)
    roots.append(root)
roots = sorted(set(roots), key=lambda p: (len(p.parts), str(p)))
selected = []
for root in roots:
    if not any(root.is_relative_to(parent) for parent in selected):
        selected.append(root)
explicit = []
for name in cfg['files']:
    p = Path(name)
    if p.resolve() != p or not p.is_file() or p.is_relative_to(scratch):
        raise ValueError('Invalid authorized source file: ' + name)
    explicit.append(p)
if len(selected) == 1 and not explicit:
    result = preprocess(selected[0], scratch)
    print(json.dumps({'files': len(result)}))
    sys.exit(0)
parents = [str(p) for p in selected] + [str(p.parent) for p in explicit]
common = Path(os.path.commonpath(parents)) if parents else Path('/')
paths = set(explicit)
def walk_error(exc):
    raise exc
for root in selected:
    for folder, dirs, names in os.walk(root, followlinks=False, onerror=walk_error):
        dirs[:] = sorted(d for d in dirs
            if not (Path(folder) / d).is_symlink()
            and not (Path(folder) / d).resolve().is_relative_to(scratch))
        for name in names:
            p = Path(folder) / name
            if p.is_symlink() or not p.is_file() or p.resolve().is_relative_to(scratch):
                continue
            paths.add(p)
cap = discover_capabilities()
entries = []
for p in sorted(paths):
    st = p.stat()
    rel = p.relative_to(common).as_posix()
    ext = p.suffix.lower()
    parser = PARSERS.get(ext)
    entry = {'id': _id(rel), 'path': rel, 'size': st.st_size,
             'mtime_ns': st.st_mtime_ns, 'ctime_ns': st.st_ctime_ns,
             'extension': ext, 'parser': parser, 'status': 'unparsed',
             'sha256': None, 'records': 0}
    if parser is None:
        entry.update(status='deferred', reason='Custom inspection required')
    elif parser == 'xlsx' and 'openpyxl' not in cap['available_libraries']:
        entry.update(status='deferred', reason='openpyxl unavailable')
    elif st.st_size > DEFAULT_MAX_BYTES:
        entry.update(status='deferred', reason='Size limit; inspect selectively')
    entries.append(entry)
save('capabilities.json', cap)
save('file_inventory.json', {'version': 2, 'root': str(common),
    'limits': {'max_bytes': DEFAULT_MAX_BYTES, 'max_records': DEFAULT_MAX_RECORDS},
    'files': entries})
print(json.dumps({'files': len(entries)}))
"""

# One integrity check rather than separate relay reads for every managed file.
HASH_CODE = """
import hashlib, json, sys
from pathlib import Path
expected = Path(sys.argv[1])
if Path.cwd() != expected or expected.resolve() != expected:
    raise ValueError('Scratch directory changed or is aliased')
result = {}
for name in json.loads(sys.argv[2]):
    p = Path(name)
    if p.is_symlink() or (p.exists() and not p.is_file()):
        raise ValueError('Invalid managed file: ' + name)
    if not p.exists():
        result[name] = None
        continue
    h = hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda: f.read(1048576), b''):
            h.update(chunk)
    result[name] = h.hexdigest()
print(json.dumps(result))
"""


def _absolute(value):
    if (not isinstance(value, str) or not value.startswith("/")
            or value.startswith("//") or "\x00" in value
            or posixpath.normpath(value) != value):
        raise ValueError("Expected a normalized absolute task path")
    return value


def _inside(path, roots):
    p = PurePosixPath(path)
    return any(p.is_relative_to(PurePosixPath(r)) for r in roots)


def _string(value):
    return isinstance(value, str) and bool(value.strip())


class WorkflowManager:
    def __init__(
        self, session, runner, workspace, *,
        source_roots=None, source_files=(), output_roots=None,
        inspection_tools=BASE_TOOLS, execution_tools=BASE_TOOLS,
        review_tools=BASE_TOOLS,
        max_retries=2, max_delivery_retries=1,
        reserve_sec=60, delivery_reserve_sec=180,
        allow_reviewed=True, allow_empty_with_sources=False,
        require_anchors=False, allow_fact_removals=False,
    ):
        self.session, self.runner = session, runner
        self.workspace = _absolute(str(workspace))
        workdir = _absolute(str(session.workdir))
        # Do not assume /app or / is a safe source tree. Harness must supply
        # authorized task-data directories when the workdir is infrastructure.
        if source_roots is None:
            source_roots = () if workdir in BROAD_SOURCE_ROOTS else (workdir,)
        if output_roots is None:
            output_roots = (workdir,)
        self.source_roots = tuple(dict.fromkeys(_absolute(r) for r in source_roots))
        self.source_files = tuple(dict.fromkeys(_absolute(f) for f in source_files))
        self.output_roots = tuple(dict.fromkeys(_absolute(r) for r in output_roots))
        if any(r in BROAD_SOURCE_ROOTS for r in self.source_roots):
            raise ValueError("Use authorized task-data directories, not broad infrastructure roots")
        if not self.output_roots or "/" in self.output_roots:
            raise ValueError("Explicit authorized output directory required")
        if any(_inside(r, (self.workspace,)) for r in self.source_roots + self.source_files):
            raise ValueError("Scratch is not an original source")
        if (type(max_retries) is not int or max_retries < 0
                or type(max_delivery_retries) is not int or max_delivery_retries < 0
                or not math.isfinite(reserve_sec) or reserve_sec < 0
                or not math.isfinite(delivery_reserve_sec) or delivery_reserve_sec < 0):
            raise ValueError("Invalid retry/time policy")
        self.fact_retries_left = max_retries
        self.max_delivery_retries = max_delivery_retries
        self.reserve_sec, self.delivery_reserve_sec = reserve_sec, delivery_reserve_sec
        self.allow_reviewed = allow_reviewed
        self.allow_empty_with_sources = allow_empty_with_sources
        self.require_anchors = require_anchors
        self.allow_fact_removals = allow_fact_removals
        self.inspection_tools = self._tools(inspection_tools)
        self.execution_tools = self._tools(execution_tools)
        self.review_tools = self._tools(review_tools)
        self.managed = {}
        self.requirements = None
        self.inventory_count = 0
        self.accepted_hash = None  # Held only in the harness, never by Pi.
        self.input_checkpoint_complete = False
        self.supervisor_report = None
        self.phase = "initialization"
        self.diagnostics = []
        self.execution_answer = ""
        self.execution_attempted = False
        self.last_report = None
        self.last_stage = None

    def _revoke_approval(self):
        """A changed or uncertain state must not retain execution authority."""
        self.accepted_hash = None
        self.input_checkpoint_complete = False

    @staticmethod
    def _tools(names):
        if isinstance(names, str):
            raise ValueError("Expected explicit tool names")
        names = tuple(names)
        if any(not _string(n) for n in names):
            raise ValueError("Expected explicit tool names")
        return tuple(dict.fromkeys(names))

    def _remaining(self):
        left = self.session.time_left()
        if left is None or not math.isfinite(left):
            raise FatalWorkflowError("Task deadline unavailable")
        return left

    def budget(self, cap=None, fraction=1.0, *, protect_delivery=False):
        available = int(self._remaining() - self.reserve_sec)
        if protect_delivery:
            # Preserve delivery time, but do not reserve away a short task.
            available -= min(int(self.delivery_reserve_sec), max(0, int(available * .35)))
        if available < 10:
            raise FatalWorkflowError("Insufficient time for another operation")
        chosen = min(available, max(10, int(available * fraction)))
        return chosen if cap is None else min(chosen, cap)

    async def command(self, *args, timeout=120, allow_failure=False):
        cmd = "cd " + shlex.quote(self.workspace) + " && " + shlex.join(args)
        result = await self.session.exec(cmd, timeout_sec=self.budget(timeout))
        if not isinstance(result, dict) or type(result.get("exit_code")) is not int:
            raise FatalWorkflowError("Invalid task relay response")
        if result.get("timed_out"):
            raise FatalWorkflowError("Deterministic command timed out; remote completion uncertain")
        if result.get("exit_code") != 0 and not allow_failure:
            detail = str(result.get("output", ""))[-1600:]
            raise WorkflowError("Deterministic command failed: " + detail)
        return result

    @staticmethod
    def _json_output(result):
        if result.get("truncated"):
            raise WorkflowError("Controller command output was truncated")
        try:
            return json.loads(result["output"])
        except (ValueError, TypeError, KeyError) as exc:
            raise WorkflowError("Invalid deterministic command response") from exc

    async def read(self, name):
        try:
            return json.loads(await self.session.read_file(f"{self.workspace}/{name}"))
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise WorkflowError("Missing or invalid JSON: " + name) from exc
        except Exception as exc:
            # The taskbridge implementations may use a custom relay exception.
            raise WorkflowError("Could not read required JSON: " + name) from exc

    async def _snapshot(self, names):
        result = await self.command(
            "python3", "-I", "-c", HASH_CODE, self.workspace,
            json.dumps(list(names)), timeout=60,
        )
        snapshot = self._json_output(result)
        if not isinstance(snapshot, dict) or set(snapshot) != set(names):
            raise FatalWorkflowError("Invalid managed-file integrity snapshot")
        return snapshot

    async def _check_managed(self, changed=()):
        """Update expected hashes only for files the controller just wrote."""
        actual = await self._snapshot(self.managed)
        unexpected = [n for n, old in self.managed.items()
                      if n not in changed and actual[n] != old]
        if unexpected:
            self._revoke_approval()
            raise FatalWorkflowError("Controller-owned files changed: " + ", ".join(unexpected))
        self.managed = actual

    async def initialize(self):
        # The harness must install exactly these V5 helpers into fresh scratch.
        self.managed = {name: None for name in MANAGED_FILES}
        for name in HELPERS:
            data = (Path(__file__).resolve().parent / name).read_bytes()
            self.managed[name] = hashlib.sha256(data).hexdigest()
        await self._check_managed()
        await self.command("python3", "state_manager.py", "project_state.json", "init")
        await self._check_managed(changed=("project_state.json",))

        self.phase = "inventory"
        # Validate canonical task-data roots before any directory traversal.
        # The single-root branch delegates to the V5 preprocessor itself.
        cfg = {"roots": self.source_roots, "files": self.source_files,
               "broad": sorted(BROAD_SOURCE_ROOTS)}
        await self.command("python3", "-c", INVENTORY_CODE, json.dumps(cfg), timeout=240)
        await self._check_managed(changed=("file_inventory.json", "capabilities.json"))
        inv = await self.read("file_inventory.json")
        if inv.get("version") != 2 or not isinstance(inv.get("files"), list):
            raise FatalWorkflowError("Invalid V5 inventory")
        self.inventory_count = len(inv["files"])

    def validate_requirements(self, data):
        """Small task contract, not a rigid planning DAG."""
        if not isinstance(data, dict) or not _string(data.get("objective")):
            raise WorkflowError("Missing task objective")
        if type(data.get("requires_source_facts")) is not bool:
            raise WorkflowError("Specify requires_source_facts as true or false")
        if not data["requires_source_facts"] and not _string(data.get("source_free_reason")):
            raise WorkflowError("Source-free tasks require an explicit reason")
        for field in ("requirements", "deliverables", "constraints"):
            if not isinstance(data.get(field), list):
                raise WorkflowError("Invalid requirements field: " + field)
        for field in ("requirements", "deliverables"):
            ids = set()
            for item in data[field]:
                if (not isinstance(item, dict) or not _string(item.get("id"))
                        or item["id"] in ids or not _string(item.get("description"))):
                    raise WorkflowError("Invalid or duplicate " + field + " item")
                ids.add(item["id"])
        req_ids = {r["id"] for r in data["requirements"]}
        for item in data["deliverables"]:
            if "path" not in item:
                raise WorkflowError("Deliverable must provide a path or null")
            path = item["path"]
            if path is not None:
                try:
                    _absolute(path)
                except ValueError as exc:
                    raise WorkflowError("Deliverable path must be normalized and absolute") from exc
                if not _inside(path, self.output_roots) or _inside(path, (self.workspace,)):
                    raise WorkflowError("Deliverable path outside authorized output directories")
            refs = item.get("requirements")
            if (not isinstance(refs, list) or any(not isinstance(r, str) for r in refs)
                    or not set(refs) <= req_ids):
                raise WorkflowError("Invalid deliverable requirement references")
        return data

    @property
    def allow_empty(self):
        return bool(self.requirements and not self.requirements["requires_source_facts"]
                    and (not self.inventory_count or self.allow_empty_with_sources))

    def expected_paths(self):
        return list(dict.fromkeys(d["path"] for d in self.requirements["deliverables"]
                                  if d["path"] is not None))

    async def stage(
        self, name, *, context=None, outputs=(), fraction=.6,
        tools=BASE_TOOLS, execution=False, protect_delivery=False
    ):
        self.phase = name

        if self.runner.closed:
            raise FatalWorkflowError("Persistent Pi session is closed")

        await self._check_managed()

        if execution:

            if not getattr(self, "input_checkpoint_complete", False):
                raise FatalWorkflowError(
                    "Input supervision checkpoint not completed"
                )

            if not self.accepted_hash:
                raise FatalWorkflowError(
                    "Execution locked: no approved state snapshot"
                )

            result = await self.command(
                "python3",
                "state_manager.py",
                "project_state.json",
                "hash",
            )

            if self._json_output(result).get("state_hash") != self.accepted_hash:
                self._revoke_approval()

                raise FatalWorkflowError(
                    "Execution locked: state changed after supervision"
                )

        if outputs:

            if any("/" in n or n in self.managed for n in outputs):
                raise FatalWorkflowError("Invalid stage output path")

            await self.command(
                "rm", "-f", "--", *outputs, timeout=20
            )

        prompt = build_stage_prompt(
            stage=name,
            scratch_dir=self.workspace,
            task_workdir=self.session.workdir,
            original_instruction=self.session.instruction
            if name in {
                "extract_facts",
                "execute_task",
                "correct_deliverables",
                "review_deliverables",
            }
            else None,
            context={
                **(context or {}),
                "authorized_output_roots": list(self.output_roots),
                "diagnostics": self.diagnostics[-3:],
                "inventory_count": self.inventory_count,
                "manual_review_allowed": self.allow_reviewed,
            },
        )

        stage_reserve = self.reserve_sec

        if name == "extract_facts":

            stage_reserve = self.extraction_stop_before

            timeout_sec = int(
                self._remaining() - stage_reserve
            )

        elif name == "correct_facts":

            stage_reserve += self.delivery_reserve_sec

            timeout_sec = min(
                self.correction_budget_sec,
                int(self._remaining() - stage_reserve),
            )

        else:

            timeout_sec = self.budget(
                fraction=fraction,
                protect_delivery=protect_delivery,
            )

        if timeout_sec < 10:
            raise FatalWorkflowError(
                f"Insufficient reserved time for {name}"
            )

        if execution:
            # Mark the attempt only after all execution gates have passed.
            self.execution_attempted = True

        result = await self.runner.run(
            stage=name,
            prompt=prompt,
            timeout_sec=timeout_sec,
            reserve_sec=stage_reserve,
            allowed_tools=tools,
            verified_state_hash=self.accepted_hash
            if execution else None,
        )

        self.last_stage = result

        if self.runner.closed:
            # Remote execution may still be active.
            # Do not overlap it with another stage.
            self._revoke_approval()

            raise FatalWorkflowError(
                "Pi session retired after uncertain stage completion"
            )

        await self._check_managed()

        if not result.success:
            self.diagnostics.append({
                "stage": name,
                "error_type": result.error_type,
                "detail": result.error,
            })

        # An incomplete response may still contain useful outputs.
        return result

    async def commit_proposals(self):
        draft = await self.read("facts_draft.json")
        if not isinstance(draft, dict) or not isinstance(draft.get("facts"), dict):
            raise WorkflowError("facts_draft.json must contain a facts object")
        if draft.get("remove") and not self.allow_fact_removals:
            raise WorkflowError("Fact removals require explicit controller approval")
        args = ["python3", "state_manager.py", "project_state.json",
                "put-batch", "facts_draft.json"]
        if self.allow_fact_removals:
            args.append("--allow-removals")
        self._revoke_approval()
        result = await self.command(*args, timeout=90, allow_failure=True)
        if result.get("exit_code") != 0:
            await self._check_managed()  # Transaction should have left state intact.
            raise WorkflowError("Fact batch rejected: " + str(result.get("output", ""))[-1600:])
        await self._check_managed(changed=("project_state.json",))
        return True

    def configure_stage_budgets(self):
        available = int(
            self._remaining() - self.reserve_sec
        )

        if available < 30:
            raise FatalWorkflowError(
                "Insufficient workflow time"
            )

        # 20% for independent supervision (maximum 10 minutes).
        self.supervision_budget_sec = min(
            600, int(available * 0.20)
        )

        # 10% for corrections.
        self.correction_budget_sec = int(
            available * 0.10
        )

        # 20% reserved for final execution.
        self.delivery_reserve_sec = int(
            available * 0.20
        )

        # Extraction gets at most 45%.
        # The remaining 5% provides verification overhead.
        self.extraction_stop_before = (
            self.reserve_sec
            + math.ceil(available * 0.55)
        )    

    async def extract(self):
        self.configure_stage_budgets()
        while True:
            try:
                requirements_accepted = bool(self.requirements)

                outputs = (
                    ("facts_draft.json",)
                    if requirements_accepted
                    else ("task_requirements.json", "facts_draft.json")
                )

                await self.stage(
                    "extract_facts",
                    outputs=outputs,
                    fraction=1.0,
                    protect_delivery=False,
                    tools=self.inspection_tools,
                    context={
                        "authorized_source_roots": list(self.source_roots),
                        "authorized_source_files": list(self.source_files),
                        "requirements_already_accepted": requirements_accepted,
                    },
                )

                # Validate and preserve requirements independently.
                if not requirements_accepted:
                    data = self.validate_requirements(
                        await self.read("task_requirements.json")
                    )

                    snapshot = await self._snapshot(
                        ("task_requirements.json",)
                    )

                    self.managed["task_requirements.json"] = (
                        snapshot["task_requirements.json"]
                    )

                    self.requirements = data

                # Commit extracted facts separately.
                await self.commit_proposals()

                return

            except FatalWorkflowError:
                raise

            except WorkflowError as exc:
                self.diagnostics.append({
                    "stage": "extract_facts",
                    "detail": str(exc)[-1600:],
                })

                if self.fact_retries_left <= 0:
                    raise

                self.fact_retries_left -= 1

    async def verify(self, *, final=False):
        """One independent verification + one atomic application, no convergence loop."""
        self.phase = "final_verification" if final else "verification"
        self._revoke_approval()
        await self._check_managed()
        args = ["python3", "verifier.py", "project_state.json", "file_inventory.json",
                "--report", "verification.json"]
        if self.allow_reviewed:
            args.append("--allow-reviewed")
        if self.allow_empty:
            args.append("--allow-empty")
        if self.require_anchors:
            args.append("--require-anchors")
        if final and self.expected_paths():
            base = posixpath.commonpath(self.output_roots)
            args += ["--artifacts-root", base]
            for path in self.expected_paths():
                args += ["--expect", path]
        # Old report may not be reused after a crashed verification command.
        await self.command("rm", "-f", "--", "verification.json", timeout=20)
        self.managed["verification.json"] = None
        result = await self.command(*args, timeout=300, allow_failure=True)
        await self._check_managed(changed=("verification.json",))
        report = await self.read("verification.json")
        if (not isinstance(report, dict) or report.get("error_type")
                or report.get("version") != 1 or report.get("scope") != "facts"
                or not isinstance(report.get("facts"), dict)
                or type(report.get("passed")) is not bool
                or (result.get("exit_code") == 0) != report["passed"]):
            raise WorkflowError("Independent verifier failed or returned an invalid report")
        self.last_report = report

        # State manager checks the report's canonical state hash and full coverage.
        apply = ["python3", "state_manager.py", "project_state.json",
                 "apply-verification", "verification.json"]
        if self.allow_reviewed:
            apply.append("--allow-reviewed")
        await self.command(*apply, timeout=90)
        await self._check_managed(changed=("project_state.json",))
        if report["passed"]:
            args = ["python3", "state_manager.py", "project_state.json", "accepted-hash"]
            if self.allow_reviewed:
                args.append("--allow-reviewed")
            if self.allow_empty:
                args.append("--allow-empty")
            accepted = self._json_output(await self.command(*args))
            digest = accepted.get("state_hash")
            if (not isinstance(digest, str) or len(digest) != 64
                    or any(c not in "0123456789abcdef" for c in digest)):
                raise FatalWorkflowError("Invalid accepted state hash")
            self.accepted_hash = digest
        verification_summary = {
            "passed": report["passed"],
            "summary": report.get("summary", {}),
            "failed_ids": report.get("failed_ids", []),
            "unresolved_ids": report.get("unresolved_ids", []),
            "blocked_ids": report.get("blocked_ids", []),
        }
        message = "workflow: verifier " + json.dumps(
            verification_summary, ensure_ascii=False)
        print(message, flush=True)
        await self.session.log(message)
        return report

    @staticmethod
    def correction_context(report):
        ids = list(dict.fromkeys(
            report.get("failed_ids", []) + report.get("unresolved_ids", [])
            + report.get("blocked_ids", [])
        ))
        # Avoid resending all facts or checks to the persistent model.
        issues = {}
        for key in ids[:12]:
            check = report["facts"].get(key, {})
            text = json.dumps(check, ensure_ascii=False)
            issues[key] = check if len(text) <= 1800 else {
                "status": check.get("status"), "details": check.get("details", "")[:500],
                "review_token": check.get("review_token"), "full_report": "verification.json",
            }
        return {
            "failed_ids": report.get("failed_ids", []),
            "unresolved_ids": report.get("unresolved_ids", []),
            "blocked_ids": report.get("blocked_ids", []),
            "issues": issues, "full_report": "verification.json",
            "empty_state_requires_approval": report.get("empty_state_requires_approval", False),
        }

    async def verify_and_correct(self):
        """Require both deterministic and independent semantic approval."""
        if self.input_checkpoint_complete and self.accepted_hash:
            return False

        from supervisor import supervise_inputs

        self._revoke_approval()
        self.supervisor_report = None

        # The supervisor coordinates its own bounded correction and re-review.
        report = await self.verify()
        self.phase = "input_supervision"
        outcome = await supervise_inputs(self, report)
        self.phase = "input_supervision"
        self.supervisor_report = outcome
        await self._check_managed()

        if not isinstance(outcome, dict):
            self._revoke_approval()
            raise WorkflowError("Invalid supervisor checkpoint response")

        unresolved = outcome.get("unresolved_fact_ids")
        summary = {
            "status": outcome.get("status"),
            "deterministic_verification_passed":
                outcome.get("deterministic_verification_passed"),
            "selected_fact_ids": outcome.get("selected_fact_ids"),
            "unresolved_fact_ids": unresolved,
        }
        message = "workflow: input supervision decision " + json.dumps(
            summary, ensure_ascii=False)
        print(message, flush=True)
        await self.session.log(message)

        # Fail closed. A Python pass alone, or a partial supervisor review,
        # must never authorize work on the disputed input state.
        if (outcome.get("status") != "approved"
                or not isinstance(unresolved, list) or unresolved):
            self._revoke_approval()
            ids = ", ".join(str(fid) for fid in unresolved[:20]) if isinstance(
                unresolved, list) and unresolved else "not reported"
            raise WorkflowError(
                "Supervisor has not approved the required facts; unresolved: " + ids
            )

        # Use the most recent verifier result, including any correction round.
        if (outcome.get("deterministic_verification_passed") is not True
                or not isinstance(self.last_report, dict)
                or self.last_report.get("passed") is not True
                or not self.accepted_hash):
            self._revoke_approval()
            raise WorkflowError("Deterministic verification has not passed")

        # Confirm the supervisor-approved snapshot is still the verified state.
        result = await self.command(
            "python3", "state_manager.py", "project_state.json", "hash",
        )
        digest = self._json_output(result).get("state_hash")
        if digest != self.accepted_hash:
            self._revoke_approval()
            raise FatalWorkflowError("State changed after verification")

        self.input_checkpoint_complete = True
        message = "workflow: input supervision passed; execution authorized"
        print(message, flush=True)
        await self.session.log(message)
        return outcome.get("corrected", False)

    def _execution_report(self, data):

        if (
            not isinstance(data, dict)
            or data.get("status") not in {
                "completed", "partial", "failed"
            }
            or not isinstance(data.get("issues"), list)
            or not isinstance(data.get("artifacts"), list)
        ):
            raise WorkflowError(
                "Malformed execution_report.json"
            )

        for path in data["artifacts"]:
            try:
                _absolute(path)

            except ValueError as exc:
                raise WorkflowError(
                    "Invalid reported artifact path"
                ) from exc

            if (
                not _inside(path, self.output_roots)
                or _inside(path, (self.workspace,))
            ):
                raise WorkflowError(
                    "Reported artifact is outside authorized outputs"
                )

        # Preserve partial results and reported limitations.
        # Do not reject an otherwise valid report solely because
        # execution was incomplete.

        return data

    def review_passed(self, data):
        if not isinstance(data, dict) or data.get("passed") is not True or data.get("issues") != []:
            return False
        for field in ("requirements", "deliverables"):
            rows = data.get(field)
            expected = {r["id"] for r in self.requirements[field]}
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                return False
            if any(not _string(row.get("id")) for row in rows):
                return False
            if len(rows) != len(expected) or {row["id"] for row in rows} != expected:
                return False
            if any(row.get("status") != "pass" or not _string(row.get("evidence")) for row in rows):
                return False
        return True

    async def execute_and_review(self):

        if not getattr(self, "input_checkpoint_complete", False):
            await self.verify_and_correct()

        result = await self.stage(
            "execute_task",
            outputs=("execution_report.json",),
            context={
                "expected_paths": self.expected_paths(),
                "supervisor_report": self.supervisor_report,
                "previous_verification": "verification.json",
            },
            fraction=1.0,
            tools=self.execution_tools,
            execution=True,
        )

        answer = result.response or ""
        self.execution_answer = answer

        try:
            execution = self._execution_report(
                await self.read("execution_report.json")
            )

            if _string(execution.get("final_answer")):
                answer = execution["final_answer"]

            if execution["status"] != "completed":
                answer += (
                    "\n\nSome task requirements remain incomplete."
                )

        except FatalWorkflowError:
            raise

        except WorkflowError as exc:
            self.diagnostics.append({
                "stage": "execution",
                "detail": str(exc)[-1600:],
            })

            answer += (
                "\n\nA complete execution report was not available."
            )

        self.execution_answer = answer
        self.phase = "completed"

        return answer or (
            "Execution finished, but completion could not be confirmed."
        )

    async def run(self):
        try:
            await self.initialize()

            # Worker understands the task and extracts facts.
            await self.extract()

            # Deterministic verification and independent supervision.
            await self.verify_and_correct()

            # Worker autonomously completes the task.
            return await self.execute_and_review()

        except Exception as exc:

            failed_phase = self.phase
            self._revoke_approval()

            self.diagnostics.append({
                "phase": failed_phase,
                "error_type": type(exc).__name__,
                "detail": str(exc)[-1600:],
            })

            # The serve log must retain the reason, not just the phase.
            # Include controlled workflow error details; unexpected runtime
            # exceptions are identified by type rather than raw contents.
            stop = "workflow: stopped at " + failed_phase + "; " + type(exc).__name__
            if isinstance(exc, WorkflowError):
                stop += "; " + str(exc)[-1000:]
            print(stop, flush=True)
            await self.session.log(stop)

            if self.execution_attempted:
                return (
                    (self.execution_answer + "\n\n")
                    if self.execution_answer
                    else ""
                ) + (
                    "Task execution was interrupted. "
                    "Existing deliverables have been preserved "
                    "but may be incomplete or incorrect."
                )

            return (
                "Workflow stopped at "
                + failed_phase
                + ". Task execution was not completed."
            )

        finally:
            await self.runner.close()

            await self.session.log(
                "workflow: main agent usage "
                + json.dumps(self.runner.usage_summary())
            )
