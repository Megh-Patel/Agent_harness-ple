
"""Transactional state management for the V4 workflow."""

import argparse
import copy
import json
from pathlib import Path

from preprocessor import save


VALID_KINDS = {"observed", "derived", "inferred"}
VALID_STATUSES = {"unverified", "verified", "stale"}


def validate(state):
    if (
        not isinstance(state, dict)
        or state.get("version") != 1
        or not isinstance(state.get("facts"), dict)
    ):
        raise ValueError("Invalid state schema")

    facts = state["facts"]
    visiting = set()
    done = set()

    def visit(key):
        if key in visiting:
            raise ValueError("Dependency cycle: " + key)

        if key in done:
            return

        if key not in facts:
            raise ValueError("Unknown dependency: " + key)

        fact = facts[key]

        if (
            not isinstance(fact, dict)
            or not isinstance(fact.get("description"), str)
            or not fact["description"].strip()
            or "value" not in fact
        ):
            raise ValueError("Invalid fact: " + key)

        if fact.get("kind") not in VALID_KINDS:
            raise ValueError("Invalid kind: " + key)

        if fact.get("status") not in VALID_STATUSES:
            raise ValueError("Invalid status: " + key)

        deps = fact.get("dependencies", [])

        if (
            not isinstance(deps, list)
            or any(not isinstance(d, str) for d in deps)
            or len(deps) != len(set(deps))
        ):
            raise ValueError("Invalid dependencies: " + key)

        if fact["kind"] == "observed":
            source = fact.get("source")

            if (
                not isinstance(source, dict)
                or not isinstance(source.get("file_id"), str)
                or not source["file_id"].strip()
                or not isinstance(source.get("location"), dict)
                or not source["location"]
            ):
                raise ValueError(
                    "Observed fact requires source: " + key
                )

        if fact["kind"] == "derived" and not deps:
            raise ValueError(
                "Derived fact requires dependencies: " + key
            )

        if fact["status"] == "verified":
            evidence = fact.get("verification")

            if (
                not isinstance(evidence, dict)
                or not isinstance(evidence.get("method"), str)
                or not evidence["method"].strip()
                or not isinstance(evidence.get("details"), str)
                or not evidence["details"].strip()
            ):
                raise ValueError(
                    "Invalid verification evidence: " + key
                )

        visiting.add(key)

        for dep in deps:
            visit(dep)

            if (
                fact["status"] == "verified"
                and facts[dep]["status"] != "verified"
            ):
                raise ValueError(
                    "Unverified dependency: " + dep
                )

        visiting.remove(key)
        done.add(key)

    for key in facts:
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Invalid fact ID")

        visit(key)

    json.dumps(state, allow_nan=False)

    return state


def load(path):
    return validate(
        json.loads(
            Path(path).read_text(encoding="utf-8")
        )
    )


def invalidate(state, key):
    affected = {key}
    changed = True

    while changed:
        changed = False

        for fact_id, fact in state["facts"].items():
            if (
                fact_id not in affected
                and affected.intersection(
                    fact.get("dependencies", [])
                )
            ):
                affected.add(fact_id)
                changed = True

    for fact_id in affected - {key}:
        fact = state["facts"][fact_id]
        fact["status"] = "stale"
        fact.pop("verification", None)

    return sorted(affected - {key})


def normalize_fact(fact):
    """Python owns fact status and verification metadata."""

    if not isinstance(fact, dict):
        raise ValueError("Fact must be an object")

    normalized = copy.deepcopy(fact)

    normalized["status"] = "unverified"
    normalized.pop("verification", None)
    normalized.setdefault("dependencies", [])

    return normalized


def put_batch(state, proposals):
    """
    Apply multiple fact updates as one transaction.

    The original state remains unchanged if validation fails.
    Dependencies between facts in the same batch are supported.
    """

    validate(state)

    if not isinstance(proposals, dict):
        raise ValueError("Fact proposals must be an object")

    candidate = copy.deepcopy(state)
    changed_ids = set()

    for key, fact in proposals.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Invalid fact ID")

        normalized = normalize_fact(fact)

        existing = candidate["facts"].get(key)

        # Preserve verification for identical facts.
        if existing is not None:
            if normalize_fact(existing) == normalized:
                continue

        candidate["facts"][key] = normalized
        changed_ids.add(key)

    invalidated = set()

    for key in changed_ids:
        invalidated.update(invalidate(candidate, key))

    # Newly supplied facts require fresh verification.
    for key in changed_ids:
        candidate["facts"][key]["status"] = "unverified"
        candidate["facts"][key].pop("verification", None)

    # Validate the complete candidate before committing.
    validate(candidate)

    state.clear()
    state.update(candidate)

    return {
        "committed": sorted(changed_ids),
        "unchanged": sorted(set(proposals) - changed_ids),
        "invalidated": sorted(invalidated - changed_ids)
    }


def put(state, key, fact):
    """Backward-compatible single-fact transaction."""

    put_batch(state, {key: fact})

    return state


def mark_verified(state, key, evidence):
    """Apply verification as a transaction."""

    validate(state)

    if key not in state["facts"]:
        raise ValueError("Unknown fact: " + key)

    if (
        not isinstance(evidence, dict)
        or not isinstance(evidence.get("method"), str)
        or not evidence["method"].strip()
        or not isinstance(evidence.get("details"), str)
        or not evidence["details"].strip()
    ):
        raise ValueError("Provide method and details")

    candidate = copy.deepcopy(state)

    fact = candidate["facts"][key]
    fact["status"] = "verified"
    fact["verification"] = copy.deepcopy(evidence)

    validate(candidate)

    state.clear()
    state.update(candidate)

    return state


def checkpoint_path(path):
    path = Path(path)

    return path.with_name(
        path.stem + ".checkpoint" + path.suffix
    )


def checkpoint(path):
    """Save a validated state checkpoint."""

    path = Path(path)
    state = load(path)

    backup = checkpoint_path(path)

    save(backup, state)

    return backup


def commit(path, state):
    """Persist a validated state and refresh its checkpoint."""

    path = Path(path)

    validate(state)

    # Both writes use the preprocessor's atomic save function.
    save(path, state)
    save(checkpoint_path(path), state)


def restore(path):
    """Restore the last valid checkpoint."""

    path = Path(path)
    backup = checkpoint_path(path)

    if not backup.exists():
        raise FileNotFoundError(
            "No valid state checkpoint available"
        )

    state = load(backup)

    save(path, state)

    return state


def read_json(path):
    return json.loads(
        Path(path).read_text(encoding="utf-8")
    )


def main():
    parser = argparse.ArgumentParser(
        description=__doc__
    )

    parser.add_argument("state")

    sub = parser.add_subparsers(
        dest="command",
        required=True
    )

    for command in (
        "init",
        "validate",
        "pending",
        "checkpoint",
        "restore"
    ):
        sub.add_parser(command)

    q = sub.add_parser("get")
    q.add_argument("id")

    for command in ("put", "verify"):
        q = sub.add_parser(command)
        q.add_argument("id")
        q.add_argument("json_file")

    q = sub.add_parser("put-batch")
    q.add_argument("json_file")

    args = parser.parse_args()
    path = Path(args.state)

    try:
        if args.command == "init":
            if path.exists():
                raise FileExistsError(path)

            commit(
                path,
                {"version": 1, "facts": {}}
            )

            print("State initialized")
            return

        # Restore must work even if the current state is invalid.
        if args.command == "restore":
            restore(path)
            print("State restored")
            return

        state = load(path)

        if args.command == "validate":
            print("State valid")

        elif args.command == "checkpoint":
            checkpoint(path)
            print("Checkpoint saved")

        elif args.command == "pending":
            print(json.dumps(
                {
                    key: fact
                    for key, fact in state["facts"].items()
                    if fact["status"] != "verified"
                },
                indent=2,
                ensure_ascii=False
            ))

        elif args.command == "get":
            if args.id not in state["facts"]:
                raise ValueError(
                    "Fact not found: " + args.id
                )

            print(json.dumps(
                {
                    **state["facts"][args.id],
                    "id": args.id
                },
                indent=2,
                ensure_ascii=False
            ))

        elif args.command == "put":
            data = read_json(args.json_file)

            put(state, args.id, data)
            commit(path, state)

            print(json.dumps({
                "success": True,
                "id": args.id
            }))

        elif args.command == "put-batch":
            data = read_json(args.json_file)

            if (
                not isinstance(data, dict)
                or not isinstance(data.get("facts"), dict)
            ):
                raise ValueError(
                    "Expected an object containing facts"
                )

            result = put_batch(state, data["facts"])

            commit(path, state)

            print(json.dumps({
                "success": True,
                **result
            }, indent=2))

        elif args.command == "verify":
            evidence = read_json(args.json_file)

            mark_verified(state, args.id, evidence)
            commit(path, state)

            print(json.dumps({
                "success": True,
                "id": args.id,
                "status": "verified"
            }))

    except (ValueError, TypeError, KeyError, OSError) as exc:
        print(json.dumps({
            "success": False,
            "error_type": type(exc).__name__,
            "error": str(exc)
        }))

        raise SystemExit(1)


if __name__ == "__main__":
    main()
