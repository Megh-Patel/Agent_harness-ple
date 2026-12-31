import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path

from preprocessor import PARSERS, file_hash, fingerprint, records, resolve_source, save
from state_manager import load, normalize_fact, state_hash, _topological

DEFAULT_MAX_SOURCE_BYTES = 64 * 1024**2
SUPPORTED_OPS = {
    "add", "subtract", "multiply", "divide", "sum", "product",
    "min", "max", "abs", "to_number", "round",
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def location_key(location):
    return canonical(location)


def exact(a, b):
    """Do not treat JSON true as 1, or the CSV string '800' as number 800."""
    return canonical(a) == canonical(b)


def preview(value, limit=1200):
    encoded = canonical(value)
    if len(encoded) <= limit:
        return value
    return {"preview": encoded[:limit], "truncated": True}


def verdict(status, method, details, **extra):
    return {"status": status, "method": method, "details": details, **extra}


def _anchors(src):
    items = src.get("anchors", [])
    if not isinstance(items, list) or len(items) > 32:
        raise ValueError("source.anchors must be a list of at most 32 source checks")
    for a in items:
        if (not isinstance(a, dict) or not isinstance(a.get("location"), dict)
                or not a["location"] or "value" not in a):
            raise ValueError("Each anchor requires location and exact raw value")
        if "index" in a and (type(a["index"]) is not int or a["index"] < 0):
            raise ValueError("Anchor index must be a zero-based nonnegative integer")
        if a["location"] == src["location"] and a.get("index") == src.get("index"):
            raise ValueError("Anchor must identify context other than the primary value")
    return items


def _stat_signature(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _check_extraction_path(scratch, extracted_path, cache):
    """Validate a cached evidence file and fingerprint its actual bytes.

    This confirms path containment, existence and byte identity, not the
    completeness or semantic accuracy of the extracted content.
    """
    if (not isinstance(extracted_path, str) or not extracted_path
            or Path(extracted_path).is_absolute()
            or "\x00" in extracted_path or "\\" in extracted_path):
        raise ValueError("Invalid scratch-relative extracted_path")

    parts = extracted_path.split("/")
    if (len(parts) < 2 or parts[0] not in {"extracted_data", "raw_evidence"}
            or any(part in {"", ".", ".."} for part in parts)):
        raise ValueError("Extraction must be inside extracted_data/ or raw_evidence/")

    allowed_root = scratch / parts[0]
    raw = scratch / extracted_path
    # Reject symlinked evidence directories as well as symlinked files.
    if allowed_root.resolve(strict=True) != allowed_root:
        raise ValueError("Extraction directory is symlinked")
    path = raw.resolve(strict=True)
    if (path != raw or not path.is_relative_to(allowed_root)
            or not path.is_file()):
        raise ValueError("Extraction is not a regular, non-symlinked evidence file")

    before = _stat_signature(path)
    if before[2] <= 0:
        raise ValueError("Extracted evidence file is empty")

    previous = cache.get(extracted_path)
    if previous is not None:
        if previous["signature"] != before:
            raise ValueError("Extracted evidence changed while verifying")
        return dict(previous["metadata"])

    digest = file_hash(path)
    if _stat_signature(path) != before:
        raise ValueError("Extracted evidence changed while hashing")

    metadata = {
        "extracted_path": extracted_path,
        "extracted_sha256": digest,
        "extracted_size": before[2],
    }
    cache[extracted_path] = {"signature": before, "metadata": metadata}
    return dict(metadata)


def _collect_sources(selected, inventory_path, max_source_bytes):
    """Fingerprint each referenced file once; scan original records once."""
    inventory_path = Path(inventory_path).resolve()
    if inventory_path.name != "file_inventory.json":
        raise ValueError("Expected the controller's file_inventory.json")
    output = inventory_path.parent
    requested = defaultdict(set)
    bad_source = {}
    extraction_cache = {}
    extractions = {}
    for key, fact in selected.items():
        src = fact.get("source")
        if src is None:
            continue
        try:
            extractions[key] = _check_extraction_path(
                output, src["extracted_path"], extraction_cache)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
            bad_source[key] = verdict("fail", "extraction_integrity", str(exc))
            continue
        try:
            locations = [src["location"]] + [a["location"] for a in _anchors(src)]
            requested[src["file_id"]].update(location_key(loc) for loc in locations)
        except (KeyError, TypeError, ValueError) as exc:
            bad_source[key] = verdict("fail", "source_coordinates", str(exc))

    sources = {}
    for fid, locations in requested.items():
        info = {"matches": defaultdict(list), "header": None, "digest": None,
                "parser": None, "problem": None, "scanned": False,
                "original_path": None}
        sources[fid] = info
        try:
            path, _ = resolve_source(output, fid)
            path = Path(path).resolve(strict=True)
            info["original_path"] = str(path)
            initial = _stat_signature(path)
            fp = fingerprint(output, fid)
            info["digest"] = fp["sha256"]
            info["parser"] = PARSERS.get(path.suffix.lower())
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            info["problem"] = verdict("fail", "source_integrity", str(exc))
            continue

        if info["parser"] is None:
            info["problem"] = verdict(
                "review", "custom_source_inspection",
                "Original source fingerprint checked; complex format requires manual interpretation")
        elif fp["size"] > max_source_bytes:
            info["problem"] = verdict(
                "review", "custom_source_inspection",
                "Original source fingerprint checked; file exceeds automatic verification size limit")
        else:
            try:
                # Do not rely on extracted_data JSONL; re-read the original.
                for record in records(path):
                    loc = record["location"]
                    if info["parser"] == "csv" and loc.get("record") == 1:
                        info["header"] = record["value"]
                    k = location_key(loc)
                    if k in locations:
                        info["matches"][k].append(record["value"])
                info["scanned"] = True
            except Exception as exc:
                # A parser failure is not evidence that a recorded fact is true
                # or false; manual inspection remains explicitly unconfirmed.
                info["matches"].clear()
                info["problem"] = verdict(
                    "review", "custom_source_inspection",
                    f"Original source fingerprint checked; automatic parser unavailable or failed ({type(exc).__name__})",
                )
        try:
            if _stat_signature(path) != initial:
                raise ValueError("Source changed while verifying")
        except (OSError, ValueError) as exc:
            info["problem"] = verdict("fail", "source_integrity", str(exc))
    return sources, bad_source, extractions


def _at_location(info, spec):
    matches = info["matches"].get(location_key(spec["location"]), [])
    if len(matches) != 1:
        raise ValueError(f"Source location missing or ambiguous ({len(matches)} matches)")
    whole = matches[0]
    value = whole
    if "index" in spec:
        if not isinstance(value, list) or not 0 <= spec["index"] < len(value):
            raise ValueError("Source index does not identify an element in a row/list")
        value = value[spec["index"]]
    return value, whole


def _check_source(key, fact, sources, bad_source, require_anchors):
    if key in bad_source:
        return bad_source[key]
    src = fact["source"]
    info = sources[src["file_id"]]
    if info["problem"] and info["problem"]["status"] == "fail":
        return {**info["problem"], "source": src}
    if info["original_path"] != src["original_path"]:
        return verdict(
            "fail", "source_integrity",
            "Recorded original_path does not match inventory file_id",
            source=src, actual_original_path=info["original_path"])
    if info["digest"] != src["sha256"]:
        return verdict("fail", "source_integrity", "Recorded source SHA-256 differs from original",
                       source=src, actual_sha256=info["digest"])
    if info["problem"]:
        return {**info["problem"], "source": src}
    try:
        actual, whole = _at_location(info, src)
        anchors = _anchors(src)
        context = {"source": src}
        if info["parser"] == "csv":
            context["row"] = preview(whole)
            if info["header"] is not None:
                context["first_row"] = preview(info["header"])
        # Check the row identifier and column label when supplied. Anchors
        # can be string labels, header cells, or any exact source coordinates.
        for anchor in anchors:
            actual_anchor, _ = _at_location(info, anchor)
            if not exact(actual_anchor, anchor["value"]):
                return verdict("fail", "source_anchor", "Source context label differs",
                               expected_anchor=preview(anchor), actual_value=preview(actual_anchor),
                               **context)
        if fact["kind"] == "observed" and not exact(actual, fact["value"]):
            return verdict("fail", "source_comparison", "Recorded value differs from source",
                           recorded_value=preview(fact["value"]), actual_value=preview(actual),
                           **context)
        scalar_table = (info["parser"] == "xlsx" or
                        (info["parser"] == "csv" and "index" in src))
        if require_anchors and scalar_table and not anchors:
            return verdict("fail", "source_anchor",
                           "Controller requires a separate row or column context anchor for scalar table facts",
                           **context)
        detail = ("Exact source value matches" if fact["kind"] == "observed"
                  else "Referenced source location exists")
        if anchors:
            detail += f"; {len(anchors)} context anchor(s) match"
        detail += "; semantic relevance is not established by matching alone"
        return verdict("pass", "source_comparison", detail,
                       anchors_checked=len(anchors),
                       context_advisory="Add row/column label anchors where available"
                       if scalar_table and not anchors else None)
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        return verdict("fail", "source_coordinates", str(exc), source=src)


def _number(value):
    """Convert a JSON number or plain numeric string to an exact rational."""
    if type(value) not in (int, float, str):
        raise ValueError("Expected number or plain numeric string, not boolean/object")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Non-finite number")
    text = str(value)
    if len(text) > 256:
        raise ValueError("Number exceeds verifier precision limit")
    d = Decimal(text)
    if not d.is_finite() or abs(d.as_tuple().exponent) > 256:
        raise ValueError("Invalid or excessive numeric exponent")
    return Fraction(d)


def _display_number(value):
    if value.denominator == 1:
        return str(value.numerator)
    with localcontext() as ctx:
        ctx.prec = 32
        return str(Decimal(value.numerator) / Decimal(value.denominator))


def _round_number(value, spec):
    if not isinstance(spec, dict):
        raise ValueError("rounding must provide digits and mode")
    digits, mode = spec.get("digits"), spec.get("mode")
    if type(digits) is not int or not -18 <= digits <= 18:
        raise ValueError("rounding.digits must be an integer from -18 to 18")
    allowed = {"half_up", "half_even", "floor", "ceiling", "toward_zero", "away_from_zero"}
    if mode not in allowed:
        raise ValueError("Specify explicit rounding mode: " + ", ".join(sorted(allowed)))
    scale = Fraction(10)**digits
    scaled = value * scale
    mag = abs(scaled)
    q, r = divmod(mag.numerator, mag.denominator)
    sign = -1 if scaled < 0 else 1
    if mode == "half_up":
        inc = 2*r >= mag.denominator
    elif mode == "half_even":
        inc = 2*r > mag.denominator or (2*r == mag.denominator and q % 2 == 1)
    elif mode == "floor":
        inc = sign < 0 and r != 0
    elif mode == "ceiling":
        inc = sign > 0 and r != 0
    elif mode == "away_from_zero":
        inc = r != 0
    else:
        inc = False
    return Fraction(sign * (q + int(inc))) / scale


def _check_calculation(fact, facts, max_tolerance):
    calc = fact.get("calculation")
    if calc is None:
        return verdict("review", "custom_calculation", "No supported calculation specification; independent review required")
    if not isinstance(calc, dict) or not isinstance(calc.get("op"), str):
        return verdict("fail", "arithmetic_recomputation", "Malformed calculation specification")
    op = calc["op"]
    if op not in SUPPORTED_OPS:
        return verdict("review", "custom_calculation", "Operation is not independently supported; review custom calculation")
    try:
        args = calc.get("args")
        if (not isinstance(args, list) or not 1 <= len(args) <= 256
                or any(not isinstance(d, str) or d not in fact["dependencies"] for d in args)):
            raise ValueError("Calculation args must refer to declared fact dependencies")
        if op in {"add", "subtract", "multiply", "divide"} and len(args) != 2:
            raise ValueError("Binary calculation requires two dependency arguments")
        if op in {"abs", "to_number", "round"} and len(args) != 1:
            raise ValueError("Unary calculation requires one dependency argument")
        inputs = [_number(facts[d]["value"]) for d in args]
        recorded = _number(fact["value"])
        tolerance = _number(calc.get("tolerance", "0"))
        if tolerance < 0 or tolerance > max_tolerance:
            raise ValueError("Tolerance exceeds controller policy; use explicit rounding instead")

        if op == "add":
            result = inputs[0] + inputs[1]
        elif op == "subtract":
            result = inputs[0] - inputs[1]
        elif op == "multiply":
            result = inputs[0] * inputs[1]
        elif op == "divide":
            result = inputs[0] / inputs[1]
        elif op == "sum":
            result = sum(inputs, Fraction(0))
        elif op == "product":
            result = math.prod(inputs)
        elif op == "min":
            result = min(inputs)
        elif op == "max":
            result = max(inputs)
        elif op == "abs":
            result = abs(inputs[0])
        else:
            result = inputs[0]
        if op == "round" or "rounding" in calc:
            result = _round_number(result, calc.get("rounding"))
        if max(result.numerator.bit_length(), result.denominator.bit_length()) > 32768:
            raise ValueError("Calculation exceeds exact verification size limit")
        difference = abs(result - recorded)
        if difference > tolerance:
            return verdict("fail", "arithmetic_recomputation", "Arithmetic mismatch",
                           recorded_value=_display_number(recorded),
                           calculated_value=_display_number(result),
                           difference=_display_number(difference),
                           tolerance=_display_number(tolerance), operation=op,
                           dependencies=args)
        return verdict("pass", "arithmetic_recomputation",
                       "Arithmetic matches declared inputs; formula relevance and units still require review",
                       operation=op)
    except Exception as exc:
        return verdict("fail", "arithmetic_recomputation",
                       f"Invalid calculation: {type(exc).__name__}: {exc}")


def _review_tokens(facts):
    """Bind manual evidence to the fact and all transitive input snapshots.

    Exclude the proposal's review_evidence and controller-owned state labels
    so committing the review itself does not invalidate the token.
    """
    tokens = {}
    for key in _topological(facts):
        content = normalize_fact(facts[key])
        content.pop("review_evidence", None)
        data = {
            "id": key, "fact": content,
            "dependencies": {d: tokens[d] for d in content.get("dependencies", [])},
        }
        tokens[key] = hashlib.sha256(canonical(data).encode("utf-8")).hexdigest()
    return tokens


def _manual_review(fact, check, token):
    if check["status"] != "review":
        return check  # A real failure can NEVER become a manual pass.
    evidence = fact.get("review_evidence")
    if (isinstance(evidence, dict) and evidence.get("token") == token
            and isinstance(evidence.get("method"), str) and evidence["method"].strip()
            and isinstance(evidence.get("details"), str) and evidence["details"].strip()):
        return {
            **check, "status": "manual_review_recorded",
            "details": check["details"] + "; independent review reported by agent, not proven by Python: "
                       + evidence["details"][:1200],
            "review_method": evidence["method"][:200], "review_token": token,
        }
    return {**check, "review_token": token,
            "correction": "Independently inspect/recompute, then propose review_evidence with this token, "
                          "method and concrete details; or replace with a supported deterministic calculation"}


def _check_artifacts(artifacts_root, expected):
    if not expected:
        return []
    if artifacts_root is None:
        raise ValueError("Artifacts root required for expected files")
    base = Path(artifacts_root).resolve()
    checks = []
    for name in expected:
        try:
            raw = base / name
            path = raw.resolve()
            if (not path.is_relative_to(base) or path != raw or not path.is_file()
                    or path.stat().st_size <= 0):
                raise ValueError("Missing, empty, symlinked or outside authorized output root")
            before = _stat_signature(path)
            digest = file_hash(path)
            if before != _stat_signature(path):
                raise ValueError("Artifact changed while hashing")
            checks.append({"path": str(name), **verdict(
                "pass", "artifact_exists", "Nonempty file and fingerprint confirmed; contents not graded",
                sha256=digest, size=before[2])})
        except (OSError, ValueError, TypeError) as exc:
            checks.append({"path": str(name), **verdict("fail", "artifact_exists", str(exc))})
    return checks


def _verify_checks(state, inventory_path, artifacts_root=None, expected=(),
                   fact_ids=None, *, allow_reviewed=False, allow_empty=False,
                   require_anchors=False, max_source_bytes=DEFAULT_MAX_SOURCE_BYTES,
                   max_tolerance="0"):
    if type(max_source_bytes) is not int or max_source_bytes <= 0:
        raise ValueError("max_source_bytes must be a positive integer")
    tolerance_limit = _number(max_tolerance)
    if tolerance_limit < 0:
        raise ValueError("max_tolerance must be nonnegative")

    facts = state["facts"]
    order = _topological(facts)
    selected_ids = set(facts) if fact_ids is None else set(fact_ids)
    if not selected_ids.issubset(facts):
        raise ValueError("Unknown requested fact ID")
    # Include dependencies for targeted inspection, but only a full report
    # can be applied to state or used to unlock execution.
    if fact_ids is not None:
        for key in reversed(order):
            if key in selected_ids:
                selected_ids.update(facts[key].get("dependencies", []))
    selected = {k: facts[k] for k in order if k in selected_ids}
    sources, bad_source, extractions = _collect_sources(
        selected, inventory_path, max_source_bytes)

    # Expose checked evidence references for the read-only supervisor.
    # Do not expose a reference with a mismatched original identity or hash.
    # A disputed fact value may still have valid source/extraction references.
    evidence_files = {}
    for key, metadata in extractions.items():
        if key in bad_source:
            continue
        source = selected[key]["source"]
        info = sources.get(source["file_id"])
        if (not info or info["original_path"] != source["original_path"]
                or info["digest"] != source["sha256"]
                or (info["problem"] and info["problem"]["status"] == "fail")):
            continue
        evidence_files[key] = {
            "file_id": source["file_id"],
            "original_path": info["original_path"],
            "source_sha256": info["digest"],
            **metadata,
        }

    tokens = _review_tokens(facts)
    results, effective = {}, {}

    for key, fact in selected.items():
        source_result = None
        if "source" in fact:
            source_result = _check_source(key, fact, sources, bad_source, require_anchors)
        if source_result and source_result["status"] == "fail":
            check = source_result
        elif fact["kind"] == "observed":
            check = source_result
        elif fact["kind"] == "derived":
            arithmetic = _check_calculation(fact, facts, tolerance_limit)
            # Preserve any arithmetic failure even if a separate source
            # reference needs manual review.
            if arithmetic["status"] == "fail":
                check = arithmetic
            elif source_result and source_result["status"] == "review":
                check = source_result
            else:
                check = arithmetic
        else:
            check = (source_result if source_result and source_result["status"] == "review"
                     else verdict("review", "semantic_inference", "Independent interpretation required"))
        check = _manual_review(fact, check, tokens[key])
        results[key] = check

        # Predict state_manager.apply_verification's dependency handling; do
        # not confuse the fact's own check with its readiness for execution.
        deps = fact.get("dependencies", [])
        pending = [d for d in deps if effective[d] not in {"verified", "reviewed"}]
        if check["status"] == "fail":
            effective[key] = "failed"
        elif check["status"] == "review" or (
            check["status"] == "manual_review_recorded" and not allow_reviewed
        ):
            effective[key] = "unresolved"
        elif pending:
            effective[key] = "blocked"
            check["blocked_by"] = pending
        elif check["status"] == "manual_review_recorded" or any(effective[d] == "reviewed" for d in deps):
            effective[key] = "reviewed"
        else:
            effective[key] = "verified"

    artifact_checks = _check_artifacts(artifacts_root, expected)
    counts = Counter(c["status"] for c in results.values())
    failed_ids = sorted(k for k, v in effective.items() if v == "failed")
    unresolved_ids = sorted(k for k, v in effective.items() if v == "unresolved")
    blocked_ids = sorted(k for k, v in effective.items() if v == "blocked")
    reviewed_ids = sorted(k for k, v in effective.items() if v == "reviewed")
    artifact_failed = any(c["status"] == "fail" for c in artifact_checks)
    empty_blocked = not selected and not allow_empty
    has_failures = bool(failed_ids or artifact_failed)
    requires_review = bool(unresolved_ids or blocked_ids or empty_blocked)
    return {
        "version": 1,
        "scope": "facts" if fact_ids is None else "targeted",
        "state_hash": state_hash(state),
        "passed": not has_failures and not requires_review,
        "has_failures": has_failures,
        "requires_review": requires_review,
        "fully_deterministic": bool(selected) and not has_failures and not requires_review and not reviewed_ids,
        "no_checks": not bool(selected or artifact_checks),
        "empty_state_requires_approval": empty_blocked,
        "error_type": None,
        "facts": results,
        "fact_outcomes": effective,
        "evidence_files": evidence_files,
        "failed_ids": failed_ids, "unresolved_ids": unresolved_ids, "blocked_ids": blocked_ids,
        "reviewed_ids": reviewed_ids,
        "verified_ids": sorted(k for k, v in effective.items() if v == "verified"),
        "artifacts": artifact_checks,
        "summary": {
            "facts_checked": len(selected),
            "source_files_hashed": sum(s["digest"] is not None for s in sources.values()),
            "source_files_parsed": sum(s["scanned"] for s in sources.values()),
            "extraction_files_hashed": len({
                entry["extracted_path"] for entry in extractions.values()
            }),
            **{status: counts[status] for status in ("pass", "fail", "review", "manual_review_recorded")},
        },
    }


def error_report(scope, category, exc):
    return {
        "version": 1, "scope": scope, "state_hash": None,
        "passed": False, "has_failures": True, "requires_review": False,
        "fully_deterministic": False, "no_checks": True,
        "error_type": category, "error": str(exc),
        "facts": {}, "fact_outcomes": {}, "artifacts": [], "evidence_files": {},
        "failed_ids": [], "blocked_ids": [], "unresolved_ids": [],
        "verified_ids": [], "reviewed_ids": [],
    }


def verify(state_path, inventory_path, artifacts_root=None, expected=(), fact_ids=None,
           **options):
    scope = "facts" if fact_ids is None else "targeted"
    try:
        state = load(state_path)
    except (ValueError, TypeError, KeyError, OSError, RecursionError) as exc:
        return error_report(scope, "invalid_state", exc)
    try:
        return _verify_checks(state, inventory_path, artifacts_root, expected, fact_ids, **options)
    except (ValueError, TypeError, KeyError, OSError, ArithmeticError, RecursionError) as exc:
        return error_report(scope, "verification_error", exc)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("state")
    p.add_argument("inventory")
    p.add_argument("--artifacts-root")
    p.add_argument("--expect", action="append", default=[])
    p.add_argument("--fact", action="append", default=None,
                   help="Targeted diagnostics only; cannot authorize execution")
    p.add_argument("--allow-reviewed", action="store_true")
    p.add_argument("--allow-empty", action="store_true")
    p.add_argument("--require-anchors", action="store_true")
    p.add_argument("--max-source-bytes", type=int, default=DEFAULT_MAX_SOURCE_BYTES)
    p.add_argument("--max-tolerance", default="0")
    p.add_argument("--report")
    a = p.parse_args()
    result = verify(
        a.state, a.inventory, a.artifacts_root, a.expect, a.fact,
        allow_reviewed=a.allow_reviewed, allow_empty=a.allow_empty,
        require_anchors=a.require_anchors, max_source_bytes=a.max_source_bytes,
        max_tolerance=a.max_tolerance,
    )
    if a.report:
        save(a.report, result)
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
