import unittest
from datetime import datetime, timezone
from uuid import uuid4

from pydantic import ValidationError

from app.evaluation_schemas import (
    CodingTaskEvaluationConfigCreate as ConfigCreate,
    ExecutionResult,
    ExecutionStatus,
    TestCaseCreate as CaseCreateSchema,
    TestCaseUpdate as CaseUpdateSchema,
)
from app.evaluation_service import normalize_comparison, normalize_task_score, score_test_results


class EvaluationSchemaTests(unittest.TestCase):
    def test_test_case_validation(self):
        test_case = CaseCreateSchema(
            name="public example",
            description="A visible example",
            visibility="public",
            input=[1, 2],
            expected_output=[1],
            weight=20,
            timeout_seconds=5,
            order=1,
        )
        self.assertEqual(test_case.visibility.value, "public")
        self.assertEqual(test_case.weight, 20)

        with self.assertRaises(ValidationError):
            CaseCreateSchema(
                name=" ",
                visibility="hidden",
                input=[],
                expected_output=[],
                weight=0,
            )

    def test_empty_test_case_update_is_rejected(self):
        with self.assertRaises(ValidationError):
            CaseUpdateSchema()

    def test_evaluation_config_ranges(self):
        config = ConfigCreate(
            programming_language="python",
            runtime="python:3.12-alpine",
            entry_point="main.py",
            time_limit_seconds=30,
            memory_limit_mb=256,
            maximum_score=100,
        )
        self.assertEqual(config.maximum_score, 100)
        with self.assertRaises(ValidationError):
            ConfigCreate(
                programming_language="",
                runtime="python",
                entry_point="main.py",
            )

    def test_execution_result_contract_accepts_member4_statuses(self):
        run_id = uuid4()
        workspace_id = uuid4()
        result = ExecutionResult(
            run_id=run_id,
            workspace_id=workspace_id,
            task_id=1,
            status="compilation_error",
            stdout="",
            stderr="Syntax error",
            exit_code=1,
            duration_ms=12,
            timestamp=datetime.now(timezone.utc),
            test_summary={"passed": 0},
            test_results=[],
        )
        self.assertEqual(result.status, ExecutionStatus.compilation_error)


class DeterministicScoringTests(unittest.TestCase):
    def test_json_exact_preserves_json_types_recursively(self):
        for rule in ("exact", "json_exact", "whitespace_normalized"):
            for actual, expected in ((1, True), ([1], [True]), ({"a": False}, {"a": 0}), ("1", 1)):
                self.assertFalse(normalize_comparison(actual, expected, rule))
        self.assertTrue(normalize_comparison({"a": [1, None, True]}, {"a": [1.0, None, True]}, "json_exact"))
        self.assertTrue(normalize_comparison(" a  b\n", "a b", "whitespace_normalized"))
        self.assertFalse(normalize_comparison(" a  b\n", "a b", "exact"))

    def test_weighted_score_and_duplicate_protection(self):
        rows = [
            {"test_case_id": 1, "status": "passed", "earned_points": 20, "maximum_points": 20},
            {"test_case_id": 1, "status": "passed", "earned_points": 20, "maximum_points": 20},
            {"test_case_id": 2, "status": "failed", "earned_points": 0, "maximum_points": 10},
        ]
        summary = score_test_results(rows)
        self.assertEqual(summary["earned_points"], 20)
        self.assertEqual(summary["maximum_points"], 30)
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["failed"], 1)

    def test_normalizes_to_task_maximum_and_rejects_negative_values(self):
        self.assertEqual(normalize_task_score(15, 30, 100), 50)
        self.assertEqual(normalize_task_score(-5, 30, 100), 0)
        self.assertEqual(normalize_task_score(999, 30, 100), 100)
        self.assertEqual(normalize_task_score(10, 0, 100), 0)


if __name__ == "__main__":
    unittest.main()
