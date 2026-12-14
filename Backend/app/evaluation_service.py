import hashlib
import json
from typing import Iterable


def snapshot_hash(file_snapshot: list[dict]) -> str:
    canonical = json.dumps(file_snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_comparison(actual, expected, rule: str) -> bool:
    if rule in {"exact", "json_exact"}:
        # JSON booleans and numbers have different types, including in nested
        # objects/arrays. JSON numeric values 1 and 1.0 remain equivalent.
        pending = [(actual, expected)]
        while pending:
            left, right = pending.pop()
            if isinstance(left, bool) or isinstance(right, bool):
                if type(left) is not type(right) or left != right:
                    return False
            elif isinstance(left, (int, float)) and isinstance(right, (int, float)):
                if left != right:
                    return False
            elif type(left) is not type(right):
                return False
            elif isinstance(left, list):
                if len(left) != len(right):
                    return False
                pending.extend(zip(left, right))
            elif isinstance(left, dict):
                if left.keys() != right.keys():
                    return False
                pending.extend((value, right[key]) for key, value in left.items())
            elif left != right:
                return False
        return True
    if rule == "whitespace_normalized":
        if isinstance(actual, str) and isinstance(expected, str):
            return " ".join(actual.strip().split()) == " ".join(expected.strip().split())
        return normalize_comparison(actual, expected, "json_exact")
    return normalize_comparison(actual, expected, "json_exact")


def score_test_results(test_results: Iterable[dict]) -> dict:
    earned = 0
    maximum = 0
    passed = 0
    failed = 0
    timed_out = 0
    errored = 0
    seen_test_ids = set()

    for result in test_results:
        test_id = result.get("test_case_id")
        if test_id is not None:
            if test_id in seen_test_ids:
                continue
            seen_test_ids.add(test_id)

        result_maximum = max(0, int(result.get("maximum_points") or 0))
        result_earned = max(0, int(result.get("earned_points") or 0))
        if result_earned > result_maximum:
            result_earned = result_maximum

        maximum += result_maximum
        earned += result_earned

        status = result.get("status")
        if status == "passed":
            passed += 1
        elif status == "timeout":
            timed_out += 1
        elif status in {"error", "runtime_error", "compilation_error"}:
            errored += 1
        else:
            failed += 1

    percentage = (earned / maximum * 100) if maximum > 0 else 0.0
    return {
        "passed": passed,
        "failed": failed,
        "timed_out": timed_out,
        "errored": errored,
        "earned_points": earned,
        "maximum_points": maximum,
        "percentage": round(percentage, 2),
    }


def normalize_task_score(earned_points: int, available_points: int, task_maximum_score: int) -> int:
    if available_points <= 0:
        return 0
    earned = max(0, int(earned_points))
    maximum = max(1, int(task_maximum_score))
    available = max(1, int(available_points))
    normalized = round(earned * maximum / available)
    return max(0, min(normalized, maximum))
