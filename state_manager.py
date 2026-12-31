import argparse
import copy
import hashlib
import json
import posixpath
from pathlib import Path

from preprocessor import save

VERSION = 2
VALID_KINDS = {"observed", "derived", "inferred"}
VALID_STATUSES = {"unverified", "verified", "reviewed", "stale"}
ACCEPTED_STATUSES = {"verified", "reviewed"}
VERDICTS = {"pass", "fail", "review", "manual_review_recorded"}


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _hex(value, size):
    return (isinstance(value, str) and len(value) == size
            and all(c in "0123456789abcdef" for c in value))


def _canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _topological(facts):
    """Dependencies first; reject missing dependencies and cycles."""
    visiting, done, order = set(), set(), []

    def visit(key):
        if key in visiting:
            raise ValueError("Dependency cycle: " + key)
        if key in done:
            return
        if key not in facts:
            raise ValueError("Unknown dependency: " + key)
        visiting.add(key)
        for dep in facts[key].get("dependencies", []):
            visit(dep)
        visiting.remove(key)
        done.add(key)
        order.append(key)

    for key in facts:
        visit(key)
    return order


def _validate_source(source, key):
    """Validate provenance metadata without performing filesystem I/O.

    The controller/verifier must independently check the inventory mapping,
    original fingerprint, extraction existence and resolved path before use.
    Keeping validation pure allows state hashes and transactional proposals
    to remain independent of the current working directory.
    """
    if not isinstance(source, dict):
        raise ValueError("Source-backed fact requires source: " + key)
    if not _hex(source.get("file_id"), 24):
        raise ValueError("Use actual 24-character inventory file_id: " + key)
    if not _hex(source.get("sha256"), 64):
        raise ValueError("Source SHA-256 required; use parse or fingerprint: " + key)

    original = source.get("original_path")
    if (
        not _nonempty(original)
        or not original.startswith("/")
        or original.startswith("//")
        or original == "/"
        or "\x00" in original
        or posixpath.normpath(original) != original
    ):
        raise ValueError(
            "Source original_path must be a normalized absolute file path: " + key
        )

    extracted = source.get("extracted_path")
    if (
        not _nonempty(extracted)
        or posixpath.isabs(extracted)
        or "\x00" in extracted
        or "\\" in extracted
        or posixpath.normpath(extracted) != extracted
    ):
        raise ValueError(
            "Source extracted_path must be a normalized scratch-relative path: " + key
        )

    parts = extracted.split("/")
    if (
        len(parts) < 2
        or parts[0] not in {"extracted_data", "raw_evidence"}
        or any(part in {"", ".", ".."} for part in parts)
    ):
        raise ValueError(
            "Source extracted_path must point inside extracted_data/ or raw_evidence/: " + key
        )

    if not isinstance(source.get("location"), dict) or not source["location"]:
        raise ValueError("Exact original source location required: " + key)
    if "index" in source and (type(source["index"]) is not int or source["index"] < 0):
        raise ValueError("Source index must be a zero-based nonnegative integer: " + key)


def _validate_evidence(evidence, key):
    if (not isinstance(evidence, dict)
            or not _nonempty(evidence.get("method"))
            or not _nonempty(evidence.get("details"))):
        raise ValueError("Verification method and details required: " + key)


def validate(state):
    if (not isinstance(state, dict) or state.get("version") != VERSION
            or not isinstance(state.get("facts"), dict)):
        raise ValueError("Expected V5 state schema (version 2)")
    facts = state["facts"]

    for key, fact in facts.items():
        if not _nonempty(key):
            raise ValueError("Invalid fact ID")
        if (not isinstance(fact, dict) or not _nonempty(fact.get("description"))
                or "value" not in fact):
            raise ValueError("Invalid fact: " + key)
        if fact.get("kind") not in VALID_KINDS:
            raise ValueError("Invalid kind: " + key)
        if fact.get("status") not in VALID_STATUSES:
            raise ValueError("Invalid status: " + key)

        deps = fact.get("dependencies", [])
        if (not isinstance(deps, list) or any(not _nonempty(d) for d in deps)
                or len(deps) != len(set(deps))):
            raise ValueError("Invalid dependencies: " + key)

        if fact["kind"] == "observed" or "source" in fact:
            _validate_source(fact.get("source"), key)
        if fact["kind"] == "derived" and not deps:
            raise ValueError("Derived fact requires dependencies: " + key)
        if fact["status"] in ACCEPTED_STATUSES:
            _validate_evidence(fact.get("verification"), key)
            result = fact["verification"].get("result")
            if fact["status"] == "verified" and result != "pass":
                raise ValueError("Verified fact requires a passing verifier verdict: " + key)
            if fact["status"] == "reviewed" and result not in {"pass", "manual_review_recorded"}:
                raise ValueError("Reviewed fact requires recorded review evidence: " + key)
        elif "verification" in fact:
            raise ValueError("Unaccepted fact must not retain old verification: " + key)

    for key in _topological(facts):
        fact = facts[key]
        for dep in fact.get("dependencies", []):
            if fact["status"] == "verified" and facts[dep]["status"] != "verified":
                raise ValueError("Verified fact depends on non-verified fact: " + dep)
            if fact["status"] == "reviewed" and facts[dep]["status"] not in ACCEPTED_STATUSES:
                raise ValueError("Reviewed fact depends on unresolved fact: " + dep)

    _canonical(state)
    return state


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON key: " + key)
        obj[key] = value
    return obj


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"),
                      object_pairs_hook=_unique_object)


def load(path):
    return validate(read_json(path))


def state_hash(state):
    """Canonical hash INCLUDING fact values, sources, statuses and evidence."""
    validate(state)
    return hashlib.sha256(_canonical(state)).hexdigest()


def normalize_fact(fact):
    if not isinstance(fact, dict):
        raise ValueError("Fact must be an object")
    result = copy.deepcopy(fact)
    # The model cannot supply status or verification by proposing a fact.
    result["status"] = "unverified"
    result.pop("verification", None)
    result.pop("id", None)
    result.setdefault("dependencies", [])
    return result


def _descendants(facts, keys):
    children = {}
    for key, fact in facts.items():
        for dep in fact.get("dependencies", []):
            children.setdefault(dep, set()).add(key)
    touched, todo = set(keys), list(keys)
    while todo:
        for child in children.get(todo.pop(), ()):
            if child not in touched:
                touched.add(child)
                todo.append(child)
    return touched - set(keys)


def invalidate(state, key):
    """Invalidate downstream facts after a source value changes."""
    if key not in state["facts"]:
        raise ValueError("Unknown fact: " + key)
    affected = _descendants(state["facts"], {key})
    for child in affected:
        state["facts"][child]["status"] = "stale"
        state["facts"][child].pop("verification", None)
    return sorted(affected)


def put_batch(state, proposals, *, remove=()):
    """Commit a complete draft in memory or leave original state unchanged.

    Removal must be explicitly authorized by the controller; do not remove
    unresolved facts merely to make the verification gate pass.
    """
    validate(state)
    if not isinstance(proposals, dict):
        raise ValueError("Fact proposals must be an object")
    if (not isinstance(remove, (list, tuple)) or any(not _nonempty(k) for k in remove)
            or len(remove) != len(set(remove))):
        raise ValueError("Invalid fact removal list")
    if set(proposals) & set(remove):
        raise ValueError("Cannot update and remove the same fact")
    candidate = copy.deepcopy(state)
    facts = candidate["facts"]
    for key in remove:
        if key not in facts:
            raise ValueError("Unknown fact to remove: " + key)
        del facts[key]

    changed = set()
    for key, proposed in proposals.items():
        if not _nonempty(key):
            raise ValueError("Invalid fact ID")
        normalized = normalize_fact(proposed)
        # Canonical comparison distinguishes e.g. true, 1 and 1.0.
        if key in facts and _canonical(normalize_fact(facts[key])) == _canonical(normalized):
            continue
        facts[key] = normalized
        changed.add(key)

    # Validate dependency list shapes before constructing the reverse graph.
    for key, fact in facts.items():
        deps = fact.get("dependencies", [])
        if not isinstance(deps, list) or any(not _nonempty(d) for d in deps):
            raise ValueError("Invalid dependencies: " + key)

    invalidated = _descendants(facts, changed | set(remove))
    for key in invalidated:
        facts[key]["status"] = "stale"
        facts[key].pop("verification", None)

    # A proposed replacement is unverified, not stale. Identical descendants
    # of a changed fact remain stale and need fresh verification.
    for key in changed:
        facts[key]["status"] = "unverified"
        facts[key].pop("verification", None)

    validate(candidate)
    state.clear()
    state.update(candidate)
    return {
        "committed": sorted(changed),
        "unchanged": sorted(set(proposals) - changed),
        "invalidated": sorted(invalidated - changed),
        "removed": sorted(remove),
    }


def put(state, key, fact):
    put_batch(state, {key: fact})
    return state


def apply_verification(state, report, *, allow_reviewed=False):
    """Apply ONLY a fresh, complete report generated by the trusted verifier.

    Report contract:
      {"version": 1, "scope": "facts", "state_hash": "...",
       "facts": {"F001": {"status": "pass", "method": "...", "details": "..."}}}

    review = unresolved. manual_review_recorded = manual evidence, not a
    machine proof. Even a passing derived calculation inherits reviewed/stale
    status when a dependency is not machine-verified.
    """
    validate(state)
    if (not isinstance(report, dict) or report.get("version") != 1
            or report.get("scope") != "facts"
            or report.get("state_hash") != state_hash(state)
            or not isinstance(report.get("facts"), dict)):
        raise ValueError("Expected fresh full-fact report for current state")
    verdicts = report["facts"]
    if set(verdicts) != set(state["facts"]):
        raise ValueError("Verifier must report every current fact exactly once")

    for key, verdict in verdicts.items():
        if not isinstance(verdict, dict) or verdict.get("status") not in VERDICTS:
            raise ValueError("Invalid verifier verdict: " + key)
        _validate_evidence(verdict, key)

    candidate = copy.deepcopy(state)
    facts = candidate["facts"]
    for key in _topological(facts):
        fact, verdict = facts[key], verdicts[key]
        result = verdict["status"]
        dep_statuses = [facts[d]["status"] for d in fact.get("dependencies", [])]
        if result in {"fail", "review"}:
            status = "unverified"
        elif result == "manual_review_recorded" and not allow_reviewed:
            status = "unverified"
        elif any(s not in ACCEPTED_STATUSES for s in dep_statuses):
            status = "stale"
        elif result == "manual_review_recorded" or "reviewed" in dep_statuses:
            status = "reviewed" if allow_reviewed else "stale"
        else:
            status = "verified"

        fact["status"] = status
        if status in ACCEPTED_STATUSES:
            fact["verification"] = {
                "result": result,
                "method": verdict["method"],
                "details": verdict["details"],
            }
        else:
            fact.pop("verification", None)

    validate(candidate)
    state.clear()
    state.update(candidate)
    return summary(state)


def summary(state):
    validate(state)
    by_status = {status: [] for status in sorted(VALID_STATUSES)}
    for key, fact in state["facts"].items():
        by_status[fact["status"]].append(key)
    for keys in by_status.values():
        keys.sort()
    return {
        "state_hash": state_hash(state),
        "counts": {status: len(keys) for status, keys in by_status.items()},
        "by_status": by_status,
    }


def accepted_state_hash(state, *, allow_reviewed=False, allow_empty=False):
    """Hash a snapshot only if every fact is acceptable under explicit policy.

    This is a state-level check, not proof of requirement coverage, source
    freshness or semantic correctness. The controller independently verifies
    the current sources and keeps this hash outside the task filesystem.
    """
    validate(state)
    if not state["facts"] and not allow_empty:
        raise ValueError("Empty state; explicitly authorize a source-free task")
    accepted = ACCEPTED_STATUSES if allow_reviewed else {"verified"}
    pending = sorted(k for k, f in state["facts"].items() if f["status"] not in accepted)
    if pending:
        raise ValueError("Unresolved facts: " + ", ".join(pending))
    return state_hash(state)


def commit(path, state):
    """Atomic state replacement; do not rewrite a checkpoint on every change."""
    validate(state)
    save(path, state)


def checkpoint_path(path):
    path = Path(path)
    return path.with_name(path.stem + ".checkpoint" + path.suffix)


def checkpoint(path):
    state = load(path)
    backup = checkpoint_path(path)
    save(backup, state)
    return backup


def restore(path):
    """Explicit recovery only. Restored facts require fresh verification."""
    state = load(checkpoint_path(path))
    for fact in state["facts"].values():
        fact["status"] = "unverified"
        fact.pop("verification", None)
    commit(path, state)
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state")
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("init", "validate", "pending", "summary", "hash", "checkpoint", "restore"):
        sub.add_parser(command)

    sub.add_parser("get").add_argument("id")
    q = sub.add_parser("put")
    q.add_argument("id")
    q.add_argument("json_file")
    q = sub.add_parser("put-batch")
    q.add_argument("json_file")
    q.add_argument("--allow-removals", action="store_true")
    q = sub.add_parser("apply-verification")
    q.add_argument("report")
    q.add_argument("--allow-reviewed", action="store_true")
    q = sub.add_parser("accepted-hash")
    q.add_argument("--allow-reviewed", action="store_true")
    q.add_argument("--allow-empty", action="store_true")
    args = parser.parse_args()
    path = Path(args.state)

    try:
        if args.command == "init":
            if path.exists():
                raise FileExistsError("State already initialized")
            commit(path, {"version": VERSION, "facts": {}})
            result = {"success": True, "version": VERSION}
        elif args.command == "restore":
            result = summary(restore(path))
        else:
            state = load(path)
            if args.command == "validate":
                result = {"success": True, "state_hash": state_hash(state)}
            elif args.command == "summary":
                result = summary(state)
            elif args.command == "hash":
                result = {"state_hash": state_hash(state)}
            elif args.command == "accepted-hash":
                result = {"state_hash": accepted_state_hash(
                    state, allow_reviewed=args.allow_reviewed, allow_empty=args.allow_empty)}
            elif args.command == "pending":
                # Reviewed facts remain visible as distinct from machine-verified.
                result = {k: f for k, f in state["facts"].items() if f["status"] != "verified"}
            elif args.command == "get":
                result = {"id": args.id, **state["facts"][args.id]}
            elif args.command == "checkpoint":
                result = {"checkpoint": str(checkpoint(path))}
            elif args.command == "put":
                result = put_batch(state, {args.id: read_json(args.json_file)})
                commit(path, state)
            elif args.command == "put-batch":
                draft = read_json(args.json_file)
                if not isinstance(draft, dict) or not isinstance(draft.get("facts"), dict):
                    raise ValueError("Expected an object containing facts")
                removals = draft.get("remove", [])
                if removals and not args.allow_removals:
                    raise ValueError("Explicit controller approval required for fact removals")
                result = put_batch(state, draft["facts"], remove=removals)
                commit(path, state)
            elif args.command == "apply-verification":
                result = apply_verification(
                    state, read_json(args.report), allow_reviewed=args.allow_reviewed)
                commit(path, state)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except (ValueError, TypeError, KeyError, OSError, RecursionError) as exc:
        print(json.dumps({"success": False, "error_type": type(exc).__name__,
                          "error": str(exc)}, ensure_ascii=False))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
