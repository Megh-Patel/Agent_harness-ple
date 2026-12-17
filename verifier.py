"""Deterministic source, arithmetic and artifact verification."""

import argparse
import json
import hashlib
import operator

from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from state_manager import load
from preprocessor import save, records


OPS = {
    "add": operator.add,
    "subtract": operator.sub,
    "multiply": operator.mul,
    "divide": operator.truediv,
}


def location_key(location):
    """Convert source coordinates into a stable lookup key."""
    return json.dumps(
        location,
        sort_keys=True,
        ensure_ascii=False,
    )


def file_hash(path):
    """Calculate SHA256 without loading the entire file into memory."""
    digest = hashlib.sha256()

    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def json_value(value):
    """Normalize parser values into JSON-compatible values."""
    return json.loads(
        json.dumps(
            value,
            default=str,
            ensure_ascii=False,
            allow_nan=False,
        )
    )


def _verify_checks(
    state_path,
    inventory_path,
    artifacts_root=None,
    expected=(),
    fact_ids=None,
):
    state = load(state_path)
    facts = state["facts"]

    inventory_path = Path(inventory_path)

    checks = []
    source_cache = {}
    source_errors = {}
    requested_locations = defaultdict(set)

    def check(key, status, detail, **extra):
        checks.append({
            "id": key,
            "status": status,
            "detail": detail,
            **extra,
        })

    # --------------------------------------------------
    # 1. Select facts to verify
    # --------------------------------------------------

    if fact_ids is not None:
        selected_ids = list(dict.fromkeys(fact_ids))
        seen = set(selected_ids)
        for key in selected_ids:
            for dep in facts.get(key, {}).get("dependencies", []):
                if dep not in seen:
                    seen.add(dep)
                    selected_ids.append(dep)
    else:
        selected_ids = list(facts)

    selected = {}

    for key in selected_ids:
        if key not in facts:
            check(key, "fail", "Fact does not exist")
        else:
            selected[key] = facts[key]

    # --------------------------------------------------
    # 2. Load source inventory
    # --------------------------------------------------

    root = None
    files = {}

    if inventory_path.is_file():
        inv = json.loads(
            inventory_path.read_text(encoding="utf-8")
        )

        root = Path(inv["root"]).resolve()

        files = {
            f["id"]: f
            for f in inv["files"]
        }

    # --------------------------------------------------
    # 3. Group requested locations by source file
    # --------------------------------------------------

    for key, fact in selected.items():

        if fact["kind"] != "observed":
            continue

        src = fact["source"]

        requested_locations[src["file_id"]].add(
            location_key(src["location"])
        )

    # --------------------------------------------------
    # 4. Parse each requested source file once
    # --------------------------------------------------

    for file_id, locations in requested_locations.items():

        try:
            if root is None:
                raise ValueError("Source inventory is missing")

            if file_id not in files:
                raise ValueError("Source file is not inventoried")

            entry = files[file_id]
            path = (root / entry["path"]).resolve()

            if not path.is_relative_to(root):
                raise ValueError("Source outside authorized root")

            if not path.is_file():
                raise FileNotFoundError("Source file is missing")

            if not entry.get("sha256"):
                source_errors[file_id] = (
                    "review",
                    "Source has no recorded hash",
                )
                continue

            actual_hash = file_hash(path)

            if actual_hash != entry["sha256"]:
                raise ValueError(
                    "Source changed since preprocessing"
                )

            # Cache only locations requested by selected facts.
            cached_records = defaultdict(list)

            for record in records(path):

                key = location_key(record["location"])

                if key in locations:
                    cached_records[key].append(
                        json_value(record["value"])
                    )

            source_cache[file_id] = cached_records

        except (ImportError, NotImplementedError) as exc:

            source_errors[file_id] = (
                "review",
                f"Automatic source parsing unavailable: {exc}",
            )

        except Exception as exc:

            source_errors[file_id] = (
                "fail",
                str(exc),
            )

    # --------------------------------------------------
    # 5. Verify selected facts
    # --------------------------------------------------

    for key, fact in selected.items():

        try:
            kind = fact["kind"]

            # ------------------------------------------
            # A. Observed facts
            # ------------------------------------------

            if kind == "observed":

                src = fact["source"]
                file_id = src["file_id"]

                if file_id in source_errors:

                    status, detail = source_errors[file_id]

                    check(
                        key,
                        status,
                        detail,
                        source=src,
                    )

                else:

                    matches = source_cache[file_id].get(
                        location_key(src["location"]),
                        [],
                    )

                    if len(matches) != 1:

                        check(
                            key,
                            "fail",
                            "Source location missing or ambiguous",
                            source=src,
                            matches_found=len(matches),
                        )

                    else:

                        actual = matches[0]

                        if "index" in src:
                            actual = actual[src["index"]]

                        recorded = fact["value"]

                        if actual != recorded:

                            check(
                                key,
                                "fail",
                                "Recorded value differs from source",
                                recorded_value=recorded,
                                actual_value=actual,
                                source=src,
                            )

                        else:

                            check(
                                key,
                                "pass",
                                "Exact source value matches",
                                method="source_comparison",
                            )

            # ------------------------------------------
            # B. Derived facts
            # ------------------------------------------

            elif kind == "derived":

                calc = fact.get("calculation")

                if not calc or calc.get("op") not in OPS:

                    check(
                        key,
                        "review",
                        "Independent custom calculation "
                        "verification required",
                    )

                else:

                    args = calc["args"]
                    dependencies = fact["dependencies"]

                    if (
                        len(args) != 2
                        or any(
                            d not in dependencies
                            for d in args
                        )
                    ):
                        raise ValueError(
                            "Calculation requires two "
                            "declared dependencies"
                        )

                    inputs = [
                        Decimal(str(facts[d]["value"]))
                        for d in args
                    ]

                    recorded = Decimal(str(fact["value"]))

                    tolerance = Decimal(
                        str(calc.get("tolerance", "0"))
                    )

                    if (
                        not all(v.is_finite() for v in inputs)
                        or not recorded.is_finite()
                        or not tolerance.is_finite()
                        or tolerance < 0
                    ):
                        raise ValueError(
                            "Invalid numeric value or tolerance"
                        )

                    result = OPS[calc["op"]](*inputs)

                    if not result.is_finite():
                        raise ValueError(
                            "Calculation produced non-finite result"
                        )

                    difference = abs(result - recorded)

                    if difference > tolerance:

                        check(
                            key,
                            "fail",
                            "Arithmetic mismatch",
                            recorded_value=str(recorded),
                            calculated_value=str(result),
                            difference=str(difference),
                            tolerance=str(tolerance),
                            operation=calc["op"],
                            dependencies=args,
                        )

                    else:

                        check(
                            key,
                            "pass",
                            "Arithmetic matches recorded inputs",
                            method="arithmetic_recomputation",
                        )

            # ------------------------------------------
            # C. Inferred facts
            # ------------------------------------------

            else:

                check(
                    key,
                    "review",
                    "Independent semantic verification required",
                )

            # ------------------------------------------
            # D. Dependency status checks
            # ------------------------------------------

            pending_dependencies = [
                dep
                for dep in fact.get("dependencies", [])
                if facts[dep]["status"] != "verified"
            ]

            if pending_dependencies:

                check(
                    key,
                    "review",
                    "Fact has unverified or stale dependencies",
                    dependencies=pending_dependencies,
                )

            # ------------------------------------------
            # E. Recorded verification status
            # ------------------------------------------

            if fact["status"] != "verified":

                check(
                    key,
                    "review",
                    f"State status: {fact['status']}",
                )

            else:

                check(
                    key,
                    "pass",
                    "Verification evidence recorded in state",
                    method="state_evidence_check",
                )

        except Exception as exc:

            check(
                key,
                "fail",
                str(exc),
            )

    # --------------------------------------------------
    # 6. Verify expected artifacts
    # --------------------------------------------------

    if expected:

        if not artifacts_root:
            raise ValueError("Artifacts root required")

        base = Path(artifacts_root).resolve()

        for name in expected:

            path = (base / name).resolve()

            ok = (
                path.is_relative_to(base)
                and path.is_file()
                and path.stat().st_size > 0
            )

            check(
                name,
                "pass" if ok else "fail",
                "Artifact exists and is nonempty"
                if ok
                else "Missing, empty or outside output root",
            )

    # --------------------------------------------------
    # 7. Distinguish recorded manual review from
    #    unresolved review and deterministic failure
    # --------------------------------------------------

    manual_review_details = {
        "Independent custom calculation verification required",
        "Independent semantic verification required",
    }

    for item in checks:

        if item["status"] != "review":
            continue

        fact = facts.get(item["id"])

        if not fact or fact["status"] != "verified":
            continue

        evidence = fact.get("verification", {})

        if (
            (item["detail"] in manual_review_details
             or item["detail"].startswith("Automatic source parsing unavailable:"))
            and evidence.get("method")
            and evidence.get("details")
        ):

            item["status"] = "manual_review_recorded"

            item["detail"] += (
                "; verification evidence recorded by agent, "
                "not independently confirmed by Python"
            )

    # --------------------------------------------------
    # 8. Build verification summary
    # --------------------------------------------------

    passed_count = sum(
        c["status"] == "pass"
        for c in checks
    )

    failed_count = sum(
        c["status"] == "fail"
        for c in checks
    )

    review_count = sum(
        c["status"] == "review"
        for c in checks
    )

    manual_count = sum(
        c["status"] == "manual_review_recorded"
        for c in checks
    )

    has_failures = failed_count > 0
    requires_review = review_count > 0

    return {
        "passed": (
            not has_failures
            and not requires_review
        ),
        "has_failures": has_failures,
        "requires_review": requires_review,
        "fully_deterministic": (
            bool(checks)
            and not has_failures
            and not requires_review
            and manual_count == 0
        ),
        "scope": "targeted" if fact_ids is not None else "full",
        "no_checks": not bool(checks),
        "summary": {
            "facts_checked": len(selected),
            "source_files_parsed": len(source_cache),
            "passed": passed_count,
            "failed": failed_count,
            "review": review_count,
            "manual_review_recorded": manual_count,
        },
        "checks": checks,
    }


def verify(state_path, inventory_path, artifacts_root=None,
           expected=(), fact_ids=None):
    """Read-only verification with structured recovery diagnostics."""
    scope = "full" if fact_ids is None else "targeted"
    try:
        state = load(state_path)
    except (ValueError, TypeError, KeyError, OSError, RecursionError) as exc:
        return error_report(scope, "invalid_state", exc)

    try:
        report = _verify_checks(state_path, inventory_path, artifacts_root,
                                expected, fact_ids)
    except (ValueError, TypeError, KeyError, OSError, RecursionError) as exc:
        return error_report(scope, "verification_error", exc)

    facts = state["facts"]
    grouped = defaultdict(list)
    for item in report["checks"]:
        detail = item["detail"]
        if detail.startswith("State status:"):
            category = "state_status"
        elif detail == "Fact has unverified or stale dependencies":
            category = "dependency_status"
        elif item["status"] == "manual_review_recorded":
            category = "manual_review"
        elif item["status"] == "fail":
            category = "check_failed"
        elif item["status"] == "review":
            category = "review_required"
        else:
            category = item.get("method", "check_passed")
        item["category"] = category
        grouped[item["id"]].append(item)

    outcomes = {}
    eligible = {}
    for key, rows in grouped.items():
        if key not in facts:
            continue
        substantive = [r for r in rows if r["category"] not in
                       {"state_status", "dependency_status", "state_evidence_check"}]
        if any(r["status"] == "fail" for r in rows):
            outcomes[key] = "failed"
        elif any(r["status"] == "review" for r in substantive):
            outcomes[key] = "unresolved"
        elif any(r["category"] == "dependency_status" for r in rows):
            outcomes[key] = "blocked"
        elif facts[key]["status"] == "verified":
            outcomes[key] = "verified"
        else:
            outcomes[key] = "unresolved"
            matches = [r for r in substantive if r["status"] == "pass"
                       and r.get("method") in {"source_comparison", "arithmetic_recomputation"}]
            if matches and facts[key]["status"] == "unverified":
                eligible[key] = {"method": matches[0]["method"],
                                 "details": matches[0]["detail"]}

    # A recorded verified status cannot override a failed upstream check.
    changed = True
    while changed:
        changed = False
        for key in outcomes:
            if outcomes[key] in {"failed", "blocked"}:
                continue
            if any(outcomes.get(d) != "verified" for d in facts[key].get("dependencies", [])):
                outcomes[key] = "blocked"
                eligible.pop(key, None)
                changed = True

    report["fact_outcomes"] = outcomes
    report["auto_verify_candidates"] = eligible
    report["verified_ids"] = sorted(k for k,v in outcomes.items() if v == "verified")
    report["failed_ids"] = sorted(k for k,v in outcomes.items() if v == "failed")
    report["blocked_ids"] = sorted(k for k,v in outcomes.items() if v == "blocked")
    report["unresolved_ids"] = sorted(k for k,v in outcomes.items() if v == "unresolved")
    report["error_type"] = None
    return report


def error_report(scope, category, exc):
    return {
        "passed": False, "has_failures": True, "requires_review": False,
        "fully_deterministic": False, "scope": scope, "no_checks": True,
        "error_type": category, "error": str(exc),
        "checks": [], "fact_outcomes": {}, "auto_verify_candidates": {},
        "verified_ids": [], "failed_ids": [], "blocked_ids": [],
        "unresolved_ids": [],
        "summary": {"facts_checked": 0, "source_files_parsed": 0,
                    "passed": 0, "failed": 0, "review": 0,
                    "manual_review_recorded": 0},
    }


# ------------------------------------------------------
# Command-line interface
# ------------------------------------------------------

if __name__ == "__main__":

    p = argparse.ArgumentParser(description=__doc__)

    p.add_argument("state")
    p.add_argument("inventory")
    p.add_argument("--artifacts-root")

    p.add_argument(
        "--expect",
        action="append",
        default=[],
    )

    p.add_argument(
        "--fact",
        action="append",
        default=None,
        help="Verify only the specified fact ID; repeatable",
    )

    p.add_argument("--report")

    a = p.parse_args()

    result = verify(
        state_path=a.state,
        inventory_path=a.inventory,
        artifacts_root=a.artifacts_root,
        expected=a.expect,
        fact_ids=a.fact,
    )

    if a.report:
        save(a.report, result)

    print(
        json.dumps(
            result,
            indent=2,
            ensure_ascii=False,
        )
    )

    raise SystemExit(
        0 if result["passed"] else 1
    )