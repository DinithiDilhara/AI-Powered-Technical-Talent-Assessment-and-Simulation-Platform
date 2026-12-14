import base64
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4
from urllib.error import URLError

from fastapi import HTTPException

import test_postgres_integration as postgres_tests
from app.execution_service import ExecutionProgress, ExecutionReceipt, ExecutionService, MissingExecution, get_execution_service
from app.evaluation_service import snapshot_hash
from app.main import app
from app.routers.workspaces import _bounded_output
from app.security import create_access_token
from test_auth_route_access import _AsgiClient


async def _query_aware_workspace_app(scope, receive, send):
    # The shared stdlib test client treats its path argument literally. Supply
    # the separate ASGI query string when exercising wait=false admission.
    path, separator, query = scope["path"].partition("?")
    if separator:
        scope = {**scope, "path": path, "raw_path": path.encode(), "query_string": query.encode()}
    await app(scope, receive, send)


class WorkspaceValidationTests(unittest.TestCase):
    def test_candidate_output_is_utf8_byte_bounded_and_null_safe(self):
        output = _bounded_output(["\x00", "😀" * 30_000])
        self.assertNotIn("\x00", output)
        self.assertLessEqual(len(output.encode("utf-8")), 65_536)
        self.assertEqual(output, "\ufffd" + "😀" * 16_383)

    def test_auth_roles_and_invalid_input(self):
        client = _AsgiClient(app)
        candidate = create_access_token(1, "candidate")
        employer = create_access_token(2, "employer")
        for token, payload, expected in (
            (None, {"assessmentId": 1, "taskId": 1}, 401),
            (employer, {"assessmentId": 1, "taskId": 1}, 403),
            (candidate, {"assessmentId": 0, "taskId": 1}, 422),
            (candidate, {"assessmentId": 1, "taskId": None}, 422),
            (candidate, {"assessmentId": 1, "taskId": 1, "candidate_id": 2}, 422),
        ):
            self.assertEqual(client.request("POST", "/workspaces", payload, token=token).status, expected)
        self.assertEqual(client.request("GET", "/workspaces/invalid", token=candidate).status, 422)

    def test_execution_service_errors_and_contract(self):
        service = ExecutionService()
        with patch.dict("os.environ", {"EXECUTION_SERVICE_URL": ""}):
            with self.assertRaises(HTTPException) as error:
                service.status("id")
            self.assertEqual(error.exception.status_code, 503)
        with patch.dict("os.environ", {"EXECUTION_SERVICE_URL": "http://execution"}), \
             patch("app.execution_service.build_opener") as opener:
            opener.return_value.open.side_effect = URLError("offline")
            with self.assertRaises(HTTPException) as error:
                service.create("id", {})
            self.assertEqual(error.exception.status_code, 503)
            opener.return_value.open.side_effect = None
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value = b'{"status":"invented"}'
            with self.assertRaises(HTTPException) as error:
                service.status("id")
            self.assertEqual(error.exception.status_code, 502)
            response.read.return_value = json.dumps({"status": "ready"}).encode()
            self.assertEqual(service.create("id", {"taskId": 1}), {"status": "ready"})
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.method, "PUT")
            self.assertEqual(request.full_url, "http://execution/workspaces/id")


class WorkspacePostgresTests(postgres_tests.PostgresIntegrationTests):
    def setUp(self):
        super().setUp()
        self.client = _AsgiClient(_query_aware_workspace_app)
        self.stack.enter_context(patch("app.routers.workspaces.get_connection", side_effect=self.connect))
        self.stack.enter_context(patch("app.routers.evaluation.get_connection", side_effect=self.connect))
        self.execution = MagicMock()
        self.execution.create.return_value = {"status": "ready"}
        self.execution.status.return_value = {"status": "ready"}
        app.dependency_overrides[get_execution_service] = lambda: self.execution
        self.addCleanup(app.dependency_overrides.clear)
        with self.connect() as connection:
            self.task_id = connection.execute(
                "INSERT INTO assessment_tasks (assessment_id, title, description, task_type, difficulty, "
                "instructions, maximum_score) VALUES (%s, 'Coding task', 'Build an API', 'coding', "
                "'easy', 'Read\nImplement', 10) RETURNING id", (self.assessment_id,),
            ).fetchone()[0]
        self.claim = self.call("POST", "/invitations/claim", self.payload, self.candidate)
        self.workspace_payload = {"assessmentId": self.assessment_id, "taskId": self.task_id}

    # Base-class workflows use an unclaimed invitation and are tested separately.
    test_full_workflow_and_concurrent_idempotent_claim = None
    test_submission_failure_rolls_back_invitation_claim = None
    test_invalid_expired_revoked_and_mismatched_tokens_rejected = None

    def open_workspace(self, expected=201):
        return self.call("POST", "/workspaces", self.workspace_payload, self.candidate, expected)

    def configure_execution(self, cases):
        with self.connect() as connection:
            connection.execute(
                """INSERT INTO coding_task_evaluation_configs
                   (task_id, programming_language, runtime, entry_point,
                    time_limit_seconds, memory_limit_mb, maximum_score,
                    evaluation_mode, rubric_version)
                   VALUES (%s, 'python', 'python:3.12-alpine', 'main.py',
                           30, 256, 10, 'test_based', 'deterministic-v1')""",
                (self.task_id,),
            )
            test_ids = []
            for name, visibility, stdin_value, expected in cases:
                test_id = connection.execute(
                    """INSERT INTO coding_task_test_cases
                       (task_id, name, visibility, input_json, expected_output_json,
                        comparison_rule, weight, timeout_seconds, sort_order)
                       VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, 'exact', 1, 10, %s)
                       RETURNING id""",
                    (
                        self.task_id, name, visibility, json.dumps(stdin_value),
                        json.dumps(expected), len(test_ids),
                    ),
                ).fetchone()[0]
                test_ids.append(test_id)
        return test_ids

    def progress(self, payload, state="queued"):
        return ExecutionProgress.model_validate({
            "contract_version": "talentforge-execution-v2",
            "run_id": payload["runId"],
            "workspace_id": payload["workspaceId"],
            "task_id": payload["taskId"],
            "source_snapshot_hash": payload["sourceSnapshotHash"],
            "execution_state": state,
            "cleanup_state": "pending",
            "case_observations": [],
        })

    def finished(self, payload, outputs=None, *, outcome="completed"):
        outputs = outputs or {}
        return ExecutionReceipt.model_validate({
            "contract_version": "talentforge-execution-v2",
            "run_id": payload["runId"],
            "workspace_id": payload["workspaceId"],
            "task_id": payload["taskId"],
            "source_snapshot_hash": payload["sourceSnapshotHash"],
            "execution_state": "finished",
            "cleanup_state": "complete",
            "outcome": outcome,
            "case_observations": [] if outcome == "cancelled" else [{
                "test_case_id": test["testCaseId"],
                "process_status": "exited",
                "exit_code": 0,
                "duration_ms": 1,
                "stdout_base64": base64.b64encode(
                    outputs.get(test["testCaseId"], "ok").encode("utf-8")
                ).decode("ascii"),
                "stderr_base64": "",
            } for test in payload["tests"]],
        })

    def test_task_review_keeps_deterministic_evidence_pending_ai_without_finalizing_assessment(self):
        self.configure_execution([
            ("Visible case", "public", {}, "ok"),
            ("Hidden case", "hidden", {"private": True}, "ok"),
        ])
        with self.connect() as connection:
            connection.execute(
                "UPDATE coding_task_evaluation_configs SET evaluation_mode = 'test_and_review' WHERE task_id = %s",
                (self.task_id,),
            )
        workspace = self.open_workspace()
        request_id = str(uuid4())
        self.execution.execute.side_effect = lambda _, payload: self.finished(payload)
        receipt = self.call(
            "POST", f"/workspaces/{workspace['workspaceId']}/submit",
            {"requestId": request_id, "files": [{"path": "main.py", "content": "pass"}]},
            self.candidate,
        )
        self.assertEqual(receipt["status"], "task_submitted")
        with self.connect() as connection:
            evaluation = connection.execute(
                "SELECT deterministic_score, evaluation_status, final_score, ai_score, evaluated_at "
                "FROM coding_evaluations WHERE submission_id = %s AND task_id = %s",
                (workspace["submissionId"], self.task_id),
            ).fetchone()
            self.assertEqual(evaluation, (10, "ai_pending", 0, None, None))
            evidence = connection.execute(
                "SELECT execution_run_id, test_summary FROM coding_evaluation_evidence "
                "WHERE submission_id = %s AND task_id = %s",
                (workspace["submissionId"], self.task_id),
            ).fetchone()
            self.assertEqual(str(evidence[0]), request_id)
            self.assertEqual(evidence[1]["passed"], 2)
            submission = connection.execute(
                "SELECT status, submitted_at FROM submissions WHERE id = %s", (workspace["submissionId"],),
            ).fetchone()
            self.assertEqual(submission, ("in_progress", None))

    def test_candidate_summary_uses_frozen_public_scale_after_employer_edits(self):
        public_id, _hidden_id = self.configure_execution([
            ("Visible case", "public", {}, "ok"),
            ("PRIVATE_CASE", "hidden", {}, "PRIVATE_EXPECTED"),
        ])
        with self.connect() as connection:
            connection.execute(
                "UPDATE assessment_tasks SET maximum_score = 25 WHERE id = %s", (self.task_id,),
            )
        workspace = self.open_workspace()
        request_id = str(uuid4())
        self.execution.execute.side_effect = lambda _, payload: self.finished(payload)
        receipt = self.call(
            "POST", f"/workspaces/{workspace['workspaceId']}/submit",
            {"requestId": request_id, "files": [{"path": "main.py", "content": "# inert fixture"}]},
            self.candidate,
        )
        self.assertEqual(receipt["run"]["deterministic_score"], 10)
        endpoint = f"/candidate/submissions/{workspace['submissionId']}/evaluations"
        before = self.call("GET", endpoint, token=self.candidate)["evaluations"][0]
        self.assertEqual(before["public_deterministic_score"], 10)
        with self.connect() as connection:
            self.assertEqual(connection.execute(
                "SELECT deterministic_score FROM coding_evaluations WHERE task_id = %s", (self.task_id,),
            ).fetchone()[0], 5)
            connection.execute(
                "UPDATE assessment_tasks SET maximum_score = 40 WHERE id = %s", (self.task_id,),
            )
            connection.execute(
                "UPDATE coding_task_evaluation_configs SET maximum_score = 99 WHERE task_id = %s",
                (self.task_id,),
            )
        after = self.call("GET", endpoint, token=self.candidate)["evaluations"][0]
        self.assertEqual(after, before)
        self.assertEqual(after["public_test_summary"]["passed"], 1)
        self.assertNotIn("deterministic_score", after)
        self.assertNotIn("final_score", after)
        self.assertNotIn("PRIVATE", json.dumps(after))
        self.execution.execute.side_effect = lambda _, payload: self.finished(payload, {public_id: "wrong"})
        preview = self.call(
            "POST", f"/workspaces/{workspace['workspaceId']}/run",
            {"requestId": str(uuid4()), "files": [{"path": "main.py", "content": "# inert fixture"}]},
            self.candidate,
        )
        self.assertEqual(preview["deterministic_score"], 0)
        self.assertEqual(self.call("GET", endpoint, token=self.candidate)["evaluations"][0], before)
        # Pre-v2 projections have no frozen public score: do not substitute the
        # private all-test grade or mutable current settings.
        with self.connect() as connection:
            connection.execute(
                "UPDATE coding_execution_runs SET candidate_test_summary = '{}'::jsonb WHERE id = %s",
                (request_id,),
            )
        legacy = self.call("GET", endpoint, token=self.candidate)["evaluations"][0]
        self.assertEqual(legacy["public_deterministic_score"], 0)

    def test_deep_or_invalid_unicode_output_does_not_block_durable_result_ingestion(self):
        public_id, = self.configure_execution([("Visible case", "public", {}, "ok")])
        workspace = self.open_workspace()
        endpoint = f"/workspaces/{workspace['workspaceId']}"
        for raw in ("[" * 100 + "0" + "]" * 100, '"\\ud800"', '{"\\ud800":"value"}'):
            with self.subTest(raw=raw[:40]):
                request_id = str(uuid4())
                self.execution.execute.side_effect = lambda _, payload: self.finished(payload, {public_id: raw})
                run = self.call(
                    "POST", endpoint + "/run",
                    {"requestId": request_id, "files": [{"path": "main.py", "content": "# inert fixture"}]},
                    self.candidate,
                )
                self.assertEqual(run["status"], "completed")
                self.assertEqual(run["test_results"][0]["actual_output"], raw)
                json.dumps(run, ensure_ascii=False).encode("utf-8")
                cached = self.call("GET", endpoint + f"/runs/{request_id}", token=self.candidate)
                self.assertEqual(cached, run)
                with self.connect() as connection:
                    self.assertEqual(connection.execute(
                        "SELECT state FROM coding_execution_receipts WHERE request_id = %s", (request_id,),
                    ).fetchone()[0], "completed")

    def test_candidate_task_requires_invitation_and_preserves_task_and_execution_limits(self):
        public_id, _hidden_id = self.configure_execution([
            ("Visible case", "public", {"visible": True}, "ok"),
            ("PRIVATE_CASE_NAME", "hidden", {"value": "PRIVATE_INPUT"}, "PRIVATE_EXPECTATION"),
        ])
        with self.connect() as connection:
            connection.execute(
                "UPDATE assessment_tasks SET time_limit_seconds = 1200, maximum_score = 25 WHERE id = %s",
                (self.task_id,),
            )
        task = self.call("GET", f"/candidate/tasks/{self.task_id}", token=self.candidate)
        self.assertEqual(task["time_limit_seconds"], 1200)
        self.assertEqual(task["maximum_score"], 25)
        self.assertEqual(task["evaluation"]["time_limit_seconds"], 30)
        self.assertEqual(task["evaluation"]["maximum_score"], 10)
        self.assertEqual([test["id"] for test in task["public_test_cases"]], [public_id])
        self.assertEqual(task["public_test_cases"][0]["input"], {"visible": True})
        self.assertNotIn("PRIVATE", json.dumps(task))
        self.call(
            "GET", f"/candidate/tasks/{self.task_id}", token=create_access_token(99999, "candidate"), expected=404,
        )

    def test_workspace_starter_files_are_frozen_when_workspace_is_created(self):
        self.configure_execution([("Visible case", "public", {}, "ok")])
        original = {"path": "main.py", "content": "# Original task starter\n"}
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO coding_task_starter_files (task_id, path, content) VALUES (%s, %s, %s)",
                (self.task_id, original["path"], original["content"]),
            )
        opened = self.open_workspace()
        self.assertEqual(opened["files"], [original])
        changed_content = "# Later employer edit\n"
        with self.connect() as connection:
            connection.execute(
                "UPDATE coding_task_starter_files SET content = %s WHERE task_id = %s AND path = %s",
                (changed_content, self.task_id, original["path"]),
            )
        current_task = self.call("GET", f"/candidate/tasks/{self.task_id}", token=self.candidate)
        self.assertEqual(current_task["starter_files"][0]["content"], changed_content)
        restored = self.call("GET", f"/workspaces/{opened['workspaceId']}", token=self.candidate)
        self.assertEqual(restored["files"], [original])
        self.assertEqual(self.open_workspace(200)["files"], [original])
        self.assertEqual(self.execution.create.call_count, 1)

    def test_lifecycle_http_calls_release_all_workspace_authorization_locks(self):
        checked = []

        def external_check(action, workspace_id):
            # NOWAIT makes a held transaction lock fail immediately instead of
            # hiding an external-HTTP/SQL deadlock behind a successful mock.
            with self.connect() as connection:
                self.assertIsNotNone(connection.execute(
                    "SELECT id FROM workspace_sessions WHERE id = %s FOR UPDATE NOWAIT", (workspace_id,),
                ).fetchone())
                self.assertIsNotNone(connection.execute(
                    "SELECT c.id FROM candidates c JOIN workspace_sessions w ON w.candidate_id = c.id "
                    "WHERE w.id = %s FOR UPDATE OF c NOWAIT", (workspace_id,),
                ).fetchone())
                self.assertIsNotNone(connection.execute(
                    "SELECT s.id FROM submissions s JOIN workspace_sessions w ON w.submission_id = s.id "
                    "WHERE w.id = %s FOR UPDATE OF s NOWAIT", (workspace_id,),
                ).fetchone())
                self.assertIsNotNone(connection.execute(
                    "SELECT id FROM assessment_invitations WHERE id = %s FOR UPDATE NOWAIT", (self.invitation_id,),
                ).fetchone())
            checked.append(action)
            return {"status": "ready"}

        self.execution.create.side_effect = lambda workspace_id, _: external_check("create", workspace_id)
        self.execution.status.side_effect = lambda workspace_id: external_check("status", workspace_id)
        self.execution.terminate.side_effect = lambda workspace_id: external_check("terminate", workspace_id)
        workspace = self.open_workspace()
        path = f"/workspaces/{workspace['workspaceId']}"
        self.call("GET", path, token=self.candidate)
        self.call("POST", path + "/heartbeat", token=self.candidate)
        self.call("DELETE", path, token=self.candidate)
        self.assertEqual(checked, ["create", "status", "status", "terminate"])

    def test_async_task_uses_frozen_grading_after_mutation_finalization_and_lease_expiry(self):
        public_id, hidden_id = self.configure_execution([
            ("Visible case", "public", {"value": 1}, "original public"),
            ("PRIVATE_CASE_NAME", "hidden", {"value": "PRIVATE_INPUT"}, "PRIVATE_OUTPUT"),
        ])
        workspace = self.open_workspace()
        workspace_id = workspace["workspaceId"]
        request_id = str(uuid4())
        body = {"requestId": request_id, "files": [{"path": "main.py", "content": "pass"}]}
        self.execution.execute.side_effect = lambda _, payload, **__: self.progress(payload)
        accepted = self.call(
            "POST", f"/workspaces/{workspace_id}/submit?wait=false", body, self.candidate, expected=202,
        )
        self.assertEqual(accepted["status"], "task_submitted")
        self.assertEqual(accepted["run"]["status"], "queued")
        self.assertEqual(accepted["run"]["run_id"], request_id)
        self.assertEqual(accepted["run"]["test_results"], [])
        self.call(
            "DELETE", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate, expected=409,
        )
        self.execution.cancel.assert_not_called()
        self.assertEqual(self.execution.execute.call_args.kwargs, {"wait": False})
        payload = self.execution.execute.call_args.args[1]
        self.assertEqual({test["testCaseId"] for test in payload["tests"]}, {public_id, hidden_id})
        self.execution.observe.side_effect = lambda _, value: self.progress(value, "running")
        running = self.call(
            "GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate,
        )
        self.assertEqual(running["status"], "running")
        self.assertNotIn("PRIVATE", json.dumps(running))
        with self.connect() as connection:
            self.assertEqual(connection.execute(
                "SELECT state FROM coding_execution_receipts WHERE request_id = %s", (request_id,),
            ).fetchone()[0], "pending")
            self.assertEqual(connection.execute(
                "SELECT status FROM submissions WHERE id = %s", (workspace["submissionId"],),
            ).fetchone()[0], "in_progress")
            # A later employer edit must never change grading for an admitted run.
            connection.execute(
                "UPDATE coding_task_evaluation_configs SET runtime = 'unsupported', "
                "maximum_score = 99, rubric_version = 'edited' WHERE task_id = %s", (self.task_id,),
            )
            connection.execute(
                "UPDATE coding_task_test_cases SET expected_output_json = '\"edited\"'::jsonb, "
                "weight = 99, is_active = FALSE WHERE task_id = %s", (self.task_id,),
            )
            connection.execute(
                "UPDATE workspace_sessions SET status = 'expired', created_at = CURRENT_TIMESTAMP - INTERVAL '2 minutes', "
                "expires_at = CURRENT_TIMESTAMP - INTERVAL '1 second' "
                "WHERE id = %s", (workspace_id,),
            )
        self.call(
            "POST", f"/submissions/{workspace['submissionId']}/submit", token=self.candidate,
        )
        self.execution.observe.side_effect = lambda _, value: self.finished(
            value, {public_id: "original public", hidden_id: "PRIVATE_OUTPUT"},
        )
        completed = self.call(
            "GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate,
        )
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["test_summary"]["passed"], 1)
        self.assertEqual(completed["deterministic_score"], 10)
        self.assertEqual([test["test_case_id"] for test in completed["test_results"]], [public_id])
        self.assertNotIn("PRIVATE", json.dumps(completed))
        replay = self.call(
            "POST", f"/workspaces/{workspace_id}/submit?wait=false", body, self.candidate,
        )
        self.assertEqual(replay["run"]["run_id"], request_id)
        self.assertEqual(self.execution.execute.call_count, 1)
        with self.connect() as connection:
            evaluation = connection.execute(
                "SELECT deterministic_score, rubric_version FROM coding_evaluations WHERE task_id = %s",
                (self.task_id,),
            ).fetchone()
            self.assertEqual(evaluation, (10, "deterministic-v1"))
            self.assertEqual(connection.execute(
                "SELECT status FROM submissions WHERE id = %s", (workspace["submissionId"],),
            ).fetchone()[0], "submitted")
            self.assertEqual(connection.execute("SELECT count(*) FROM coding_evaluation_evidence").fetchone()[0], 1)

    def test_lost_admission_response_recovers_exact_snapshot_without_database_lock_during_http(self):
        public_id, _hidden_id = self.configure_execution([
            ("Visible case", "public", {"value": "original"}, "ok"),
            ("PRIVATE_CASE", "hidden", {"value": "PRIVATE_INPUT"}, "PRIVATE_OUTPUT"),
        ])
        workspace = self.open_workspace()
        workspace_id = workspace["workspaceId"]
        request_id = str(uuid4())
        body = {"requestId": request_id, "files": [{"path": "main.py", "content": "original source"}]}

        def lose_response(_, payload, **__):
            # An independently connected transaction can acquire these locks
            # only when admission committed before the remote HTTP operation.
            with self.connect() as connection:
                connection.execute("SET LOCAL lock_timeout = '300ms'")
                connection.execute("SELECT id FROM workspace_sessions WHERE id = %s FOR UPDATE", (workspace_id,))
                frozen = connection.execute(
                    "SELECT request_payload FROM coding_execution_receipts WHERE request_id = %s FOR UPDATE",
                    (request_id,),
                ).fetchone()[0]
                self.assertEqual(frozen, payload)
            raise HTTPException(503, "response lost")

        self.execution.execute.side_effect = lose_response
        self.call(
            "POST", f"/workspaces/{workspace_id}/run?wait=false", body, self.candidate, expected=503,
        )
        original = self.execution.execute.call_args.args[1]
        self.assertEqual([test["testCaseId"] for test in original["tests"]], [public_id])
        self.assertNotIn("PRIVATE", json.dumps(original))
        with self.connect() as connection:
            connection.execute(
                "UPDATE coding_task_test_cases SET input_json = '\"changed\"'::jsonb, "
                "expected_output_json = '\"changed\"'::jsonb WHERE task_id = %s", (self.task_id,),
            )
        self.execution.observe.side_effect = lambda _, payload: self.progress(payload)
        recovered = self.call(
            "GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate,
        )
        self.assertEqual(recovered["status"], "queued")
        self.assertEqual(self.execution.observe.call_args.args[1], original)
        self.execution.observe.side_effect = lambda _, payload: self.finished(payload)
        result = self.call(
            "GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate,
        )
        self.assertEqual(result["test_summary"]["passed"], 1)
        self.assertEqual(result["test_results"][0]["expected_output"], "ok")
        self.assertEqual(self.execution.execute.call_count, 1)

    def test_missing_controller_state_never_redispatches_uncertain_execution(self):
        self.configure_execution([("Visible case", "public", {}, "ok")])
        workspace = self.open_workspace()
        workspace_id = workspace["workspaceId"]
        request_id = str(uuid4())
        body = {"requestId": request_id, "files": [{"path": "main.py", "content": "pass"}]}
        self.execution.execute.side_effect = HTTPException(503, "response lost")
        self.call("POST", f"/workspaces/{workspace_id}/run?wait=false", body, self.candidate, expected=503)
        self.execution.observe.side_effect = HTTPException(404, "controller state missing")
        result = self.call("GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate)
        self.assertEqual(result["status"], "queued")
        self.assertEqual(result["stdout"], "")
        self.assertEqual(self.execution.execute.call_count, 1)
        # Even an ownership-cleanup confirmation cannot finish a request whose
        # admission may still be in flight before the immutable deadline.
        self.execution.observe.side_effect = MissingExecution(cleanup_confirmed=True)
        early = self.call("GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate)
        self.assertEqual(early["status"], "queued")
        future = datetime.now(timezone.utc) + timedelta(seconds=301)
        with patch("app.routers.workspaces.datetime", wraps=datetime) as clock:
            clock.now.return_value = future
            self.execution.observe.side_effect = HTTPException(404, "controller state missing")
            unconfirmed = self.call("GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate)
            self.assertEqual(unconfirmed["status"], "queued")
            with self.connect() as connection:
                self.assertEqual(connection.execute(
                    "SELECT state FROM coding_execution_receipts WHERE request_id = %s", (request_id,),
                ).fetchone()[0], "pending")
            self.execution.observe.side_effect = MissingExecution(cleanup_confirmed=True)
            terminal = self.call("GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate)
            self.assertEqual(terminal["status"], "unavailable")
        # Replaying admission also returns the terminal unavailable result;
        # uncertainty cannot turn into a second execution under the same ID.
        replayed = self.call("POST", f"/workspaces/{workspace_id}/run?wait=false", body, self.candidate)
        self.assertEqual(replayed["status"], "unavailable")
        self.assertEqual(self.execution.execute.call_count, 1)

    def test_pending_run_ownership_conflicts_and_preview_confidentiality(self):
        self.configure_execution([
            ("Visible case", "public", {}, "ok"),
            ("PRIVATE_NAME", "hidden", {"secret": "PRIVATE_INPUT"}, "PRIVATE_OUTPUT"),
        ])
        workspace = self.open_workspace()
        workspace_id = workspace["workspaceId"]
        request_id = str(uuid4())
        body = {"requestId": request_id, "files": [{"path": "main.py", "content": "pass"}]}
        self.execution.execute.side_effect = lambda _, payload, **__: self.progress(payload)
        self.call("POST", f"/workspaces/{workspace_id}/run?wait=false", body, self.candidate, expected=202)
        other_candidate = create_access_token(99999, "candidate")
        for method in ("GET", "DELETE"):
            self.call(
                method, f"/workspaces/{workspace_id}/runs/{request_id}", token=other_candidate, expected=404,
            )
        self.execution.observe.assert_not_called()
        self.execution.cancel.assert_not_called()
        changed = {"requestId": request_id, "files": [{"path": "main.py", "content": "different"}]}
        self.call("POST", f"/workspaces/{workspace_id}/run?wait=false", changed, self.candidate, expected=409)
        another = {"requestId": str(uuid4()), "files": body["files"]}
        self.call("POST", f"/workspaces/{workspace_id}/run?wait=false", another, self.candidate, expected=409)
        with self.connect() as connection:
            payload, grading = connection.execute(
                "SELECT request_payload, grading_snapshot FROM coding_execution_receipts WHERE request_id = %s",
                (request_id,),
            ).fetchone()
            self.assertNotIn("PRIVATE", json.dumps(payload))
            self.assertNotIn("PRIVATE", json.dumps(grading))
            self.assertTrue(all(test["visibility"] == "public" for test in payload["tests"]))

    def test_pending_cancellation_is_durable_and_never_redispatches_lost_controller_state(self):
        self.configure_execution([("Visible case", "public", {}, "ok")])
        workspace = self.open_workspace()
        workspace_id = workspace["workspaceId"]
        request_id = str(uuid4())
        body = {"requestId": request_id, "files": [{"path": "main.py", "content": "pass"}]}
        self.execution.execute.side_effect = HTTPException(503, "offline")
        self.call("POST", f"/workspaces/{workspace_id}/run?wait=false", body, self.candidate, expected=503)
        original = self.execution.execute.call_args.args[1]
        self.execution.cancel.side_effect = HTTPException(503, "offline")
        self.call("DELETE", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate, expected=503)
        with self.connect() as connection:
            self.assertEqual(connection.execute(
                "SELECT state FROM coding_execution_receipts WHERE request_id = %s", (request_id,),
            ).fetchone()[0], "cancelling")
        self.execution.observe.side_effect = lambda _, payload: self.progress(payload, "stopping")
        self.execution.cancel.side_effect = None
        self.execution.cancel.return_value = {"status": "cancelling"}
        pending = self.call("GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate)
        self.assertEqual(pending["status"], "cancelling")
        self.assertEqual(self.execution.observe.call_args.args[1], original)
        self.assertEqual(self.execution.cancel.call_count, 2)
        self.execution.observe.side_effect = HTTPException(404, "controller state missing")
        missing = self.call("GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate)
        self.assertEqual(missing["status"], "cancelling")
        future = datetime.now(timezone.utc) + timedelta(seconds=301)
        with patch("app.routers.workspaces.datetime", wraps=datetime) as clock:
            clock.now.return_value = future
            unconfirmed = self.call("GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate)
            self.assertEqual(unconfirmed["status"], "cancelling")
            self.execution.observe.side_effect = MissingExecution(cleanup_confirmed=True)
            cancelled = self.call("GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["stdout"], "")
        self.assertEqual(self.execution.execute.call_count, 1)
        self.assertTrue(all(test["status"] == "skipped" for test in cancelled["test_results"]))
        with self.connect() as connection:
            self.assertEqual(connection.execute(
                "SELECT state FROM coding_execution_receipts WHERE request_id = %s", (request_id,),
            ).fetchone()[0], "cancelled")
            self.assertEqual(connection.execute("SELECT count(*) FROM coding_evaluation_evidence").fetchone()[0], 0)

    def test_task_submission_uses_v2_receipt_and_hides_private_results(self):
        public_id, hidden_id = self.configure_execution([
            ("Visible case", "public", {"input": "visible"}, "public output"),
            ("HIDDEN_NAME_MARKER", "hidden", {"input": "HIDDEN_INPUT_MARKER"}, "private expected"),
        ])
        workspace = self.open_workspace()
        workspace_id = workspace["workspaceId"]
        request_id = str(uuid4())
        files = [{"path": "main.py", "content": "print('output')"}]
        source_hash = snapshot_hash(files)
        self.execution.execute.return_value = ExecutionReceipt.model_validate({
            "contract_version": "talentforge-execution-v2",
            "run_id": request_id,
            "workspace_id": workspace_id,
            "task_id": self.task_id,
            "source_snapshot_hash": source_hash,
            "execution_state": "finished",
            "cleanup_state": "complete",
            "outcome": "timeout",
            "case_observations": [
                {
                    "test_case_id": public_id,
                    "process_status": "exited",
                    "exit_code": 0,
                    "duration_ms": 8,
                    "stdout_base64": base64.b64encode(b"public output\n").decode("ascii"),
                    "stderr_base64": "",
                },
                {
                    "test_case_id": hidden_id,
                    "process_status": "timeout",
                    "duration_ms": 9,
                    "stdout_base64": base64.b64encode(b"HIDDEN_OUTPUT_MARKER").decode("ascii"),
                    "stderr_base64": base64.b64encode(b"HIDDEN_ERROR_MARKER").decode("ascii"),
                },
            ],
        })

        body = {"requestId": request_id, "files": files}
        response = self.call(
            "POST", f"/workspaces/{workspace_id}/submit", body, self.candidate
        )
        self.assertEqual(response["status"], "task_submitted")
        self.assertEqual(response["run"]["status"], "completed")
        self.assertEqual(response["run"]["stdout"], "public output\n")
        self.assertEqual(response["run"]["exit_code"], 0)
        self.assertEqual(response["run"]["duration_ms"], 8)
        self.assertEqual(response["run"]["test_summary"]["passed"], 1)
        self.assertEqual(
            [test["test_case_id"] for test in response["run"]["test_results"]],
            [public_id],
        )
        serialized = json.dumps(response)
        for marker in (
            "HIDDEN_NAME_MARKER", "HIDDEN_INPUT_MARKER", "HIDDEN_OUTPUT_MARKER",
            "HIDDEN_ERROR_MARKER", "private expected",
        ):
            self.assertNotIn(marker, serialized)
        self.assertEqual(self.execution.execute.call_count, 1)
        payload = self.execution.execute.call_args.args[1]
        self.assertEqual(payload["contractVersion"], "talentforge-execution-v2")
        self.assertEqual(payload["purpose"], "task_submission")
        self.assertEqual(payload["executionMode"], "all")
        self.assertEqual(
            [test["testCaseId"] for test in payload["tests"]],
            [public_id, hidden_id],
        )

        repeated = self.call(
            "POST", f"/workspaces/{workspace_id}/submit", body, self.candidate
        )
        self.assertEqual(repeated["run"]["run_id"], request_id)
        self.assertEqual(self.execution.execute.call_count, 1)
        self.call(
            "GET", f"/workspaces/{workspace_id}/runs/{request_id}", token=self.candidate
        )
        candidate_evaluation = self.call(
            "GET",
            f"/candidate/submissions/{workspace['submissionId']}/evaluations",
            token=self.candidate,
        )
        public_evaluation = candidate_evaluation["evaluations"][0]
        self.assertEqual(public_evaluation["public_deterministic_score"], 10)
        self.assertEqual(public_evaluation["public_test_summary"]["passed"], 1)
        self.assertNotIn("deterministic_score", public_evaluation)
        self.assertNotIn("final_score", public_evaluation)
        with self.connect() as connection:
            status = connection.execute(
                "SELECT status FROM submissions WHERE id = %s",
                (workspace["submissionId"],),
            ).fetchone()[0]
            evaluated_score = connection.execute(
                "SELECT deterministic_score FROM coding_evaluations "
                "WHERE submission_id = %s AND task_id = %s",
                (workspace["submissionId"], self.task_id),
            ).fetchone()[0]
        self.assertEqual(status, "in_progress")
        self.assertEqual(evaluated_score, 5)

        changed = {"requestId": request_id, "files": [{"path": "main.py", "content": "changed"}]}
        self.call(
            "POST", f"/workspaces/{workspace_id}/submit", changed,
            self.candidate, expected=409,
        )

    def test_preview_runs_public_cases_without_finalizing_task_evaluation(self):
        public_id, _hidden_id = self.configure_execution([
            ("Visible case", "public", {"input": "visible"}, "public output"),
            ("Hidden case", "hidden", {"input": "private"}, "private output"),
        ])
        workspace = self.open_workspace()
        workspace_id = workspace["workspaceId"]
        request_id = str(uuid4())
        files = [{"path": "main.py", "content": "print('output')"}]
        self.execution.execute.return_value = ExecutionReceipt.model_validate({
            "contract_version": "talentforge-execution-v2",
            "run_id": request_id,
            "workspace_id": workspace_id,
            "task_id": self.task_id,
            "source_snapshot_hash": snapshot_hash(files),
            "execution_state": "finished",
            "cleanup_state": "complete",
            "outcome": "completed",
            "case_observations": [{
                "test_case_id": public_id,
                "process_status": "exited",
                "exit_code": 0,
                "duration_ms": 8,
                "stdout_base64": base64.b64encode(b"public output\n").decode("ascii"),
                "stderr_base64": "",
            }],
        })

        result = self.call(
            "POST",
            f"/workspaces/{workspace_id}/run",
            {"requestId": request_id, "files": files},
            self.candidate,
        )
        self.assertEqual(result["test_summary"]["passed"], 1)
        self.assertEqual(
            [test["test_case_id"] for test in result["test_results"]],
            [public_id],
        )
        payload = self.execution.execute.call_args.args[1]
        self.assertEqual(payload["purpose"], "preview")
        self.assertEqual(payload["executionMode"], "candidate_visible")
        self.assertEqual([test["visibility"] for test in payload["tests"]], ["public"])
        with self.connect() as connection:
            evaluation_count = connection.execute(
                "SELECT count(*) FROM coding_evaluations WHERE submission_id = %s AND task_id = %s",
                (workspace["submissionId"], self.task_id),
            ).fetchone()[0]
        self.assertEqual(evaluation_count, 0)

    def test_cancel_requires_workspace_owner_and_keeps_durable_state(self):
        self.configure_execution([("Visible case", "public", {}, "ok")])
        workspace = self.open_workspace()
        workspace_id = workspace["workspaceId"]
        request_id = str(uuid4())
        self.execution.execute.side_effect = HTTPException(503, "offline")
        self.call(
            "POST",
            f"/workspaces/{workspace_id}/run",
            {"requestId": request_id, "files": [{"path": "main.py", "content": "pass"}]},
            self.candidate,
            expected=503,
        )
        self.execution.execute.side_effect = None
        self.execution.cancel.return_value = {"status": "cancelling"}
        other_candidate = create_access_token(99999, "candidate")
        self.call(
            "DELETE", f"/workspaces/{workspace_id}/runs/{request_id}",
            token=other_candidate, expected=404,
        )
        cancelled = self.call(
            "DELETE", f"/workspaces/{workspace_id}/runs/{request_id}",
            token=self.candidate, expected=202,
        )
        self.assertEqual(cancelled["status"], "cancelling")
        self.execution.cancel.assert_called_once()
        with self.connect() as connection:
            receipt_state = connection.execute(
                "SELECT state FROM coding_execution_receipts WHERE request_id = %s",
                (request_id,),
            ).fetchone()[0]
        self.assertEqual(receipt_state, "cancelling")
        self.execution.execute.return_value = ExecutionReceipt.model_validate({
            "contract_version": "talentforge-execution-v2",
            "run_id": request_id,
            "workspace_id": workspace_id,
            "task_id": self.task_id,
            "source_snapshot_hash": snapshot_hash([
                {"path": "main.py", "content": "pass"},
            ]),
            "execution_state": "finished",
            "cleanup_state": "complete",
            "outcome": "cancelled",
            "case_observations": [],
        })
        self.execution.observe.return_value = self.execution.execute.return_value
        recovered = self.call(
            "POST",
            f"/workspaces/{workspace_id}/run",
            {"requestId": request_id, "files": [{"path": "main.py", "content": "pass"}]},
            self.candidate,
        )
        self.assertEqual(recovered["status"], "cancelled")
        self.assertEqual(self.execution.execute.call_count, 1)
        with self.connect() as connection:
            receipt_state = connection.execute(
                "SELECT state FROM coding_execution_receipts WHERE request_id = %s",
                (request_id,),
            ).fetchone()[0]
        self.assertEqual(receipt_state, "cancelled")

    def test_in_progress_conflict_does_not_terminalize_the_durable_receipt(self):
        self.configure_execution([("Visible case", "public", {}, "ok")])
        workspace = self.open_workspace()
        request_id = str(uuid4())
        self.execution.execute.side_effect = HTTPException(409, "in progress")

        self.call(
            "POST",
            f"/workspaces/{workspace['workspaceId']}/run?wait=true",
            {"requestId": request_id, "files": [{"path": "main.py", "content": "pass"}]},
            self.candidate,
            expected=409,
        )
        with self.connect() as connection:
            receipt_state = connection.execute(
                "SELECT state FROM coding_execution_receipts WHERE request_id = %s",
                (request_id,),
            ).fetchone()[0]
        self.assertEqual(receipt_state, "pending")

    def test_lifecycle_ownership_and_retry(self):
        opened = self.open_workspace()
        identifier = opened["workspaceId"]
        self.assertEqual(opened["status"], "ready")
        self.assertEqual(opened["task"]["instructions"], ["Read", "Implement"])
        self.assertEqual(self.open_workspace(200)["workspaceId"], identifier)
        self.assertEqual(self.execution.create.call_count, 1)
        for suffix in ("", "/status"):
            self.call("GET", f"/workspaces/{identifier}{suffix}", token=self.candidate)
            self.call("GET", f"/workspaces/{identifier}{suffix}", token=create_access_token(99999, "candidate"), expected=404)
        heartbeat = self.call("POST", f"/workspaces/{identifier}/heartbeat", token=self.candidate)
        self.assertEqual(heartbeat["expiresAt"], opened["expiresAt"])
        self.assertEqual(len(self.call("GET", "/workspaces", token=self.candidate)), 1)
        for _ in range(2):
            ended = self.call("DELETE", f"/workspaces/{identifier}", token=self.candidate)
            self.assertEqual(ended["status"], "terminated")
        self.assertEqual(self.execution.terminate.call_count, 1)
        self.open_workspace(409)

    def test_timeout_reuses_durable_identity_and_concurrent_creation(self):
        self.execution.create.side_effect = HTTPException(503, "offline")
        self.open_workspace(503)
        identifier = self.execution.create.call_args.args[0]
        self.execution.create.side_effect = None
        with ThreadPoolExecutor(max_workers=2) as pool:
            rows = list(pool.map(lambda _: self.open_workspace(200), range(2)))
        self.assertEqual({row["workspaceId"] for row in rows}, {str(identifier)})
        with self.connect() as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM workspace_sessions").fetchone()[0], 1)

    def test_revocation_and_submission_block_access_but_allow_cleanup(self):
        opened = self.open_workspace()
        identifier = opened["workspaceId"]
        with self.connect() as connection:
            connection.execute("UPDATE assessment_invitations SET revoked_at = CURRENT_TIMESTAMP")
        self.open_workspace(403)
        self.call("GET", f"/workspaces/{identifier}", token=self.candidate, expected=403)
        self.call("DELETE", f"/workspaces/{identifier}", token=self.candidate)

    def test_expiry_and_invalid_task(self):
        self.workspace_payload["assessmentId"] += 100
        self.open_workspace(404)
        self.workspace_payload["assessmentId"] = self.assessment_id
        opened = self.open_workspace()
        future = datetime.now(timezone.utc) + timedelta(days=1)
        with patch("app.routers.workspaces.datetime") as clock:
            clock.now.return_value = future
            expired = self.call("GET", f'/workspaces/{opened["workspaceId"]}/status', token=self.candidate)
        self.assertEqual(expired["status"], "expired")
        self.execution.terminate.assert_called_once()

    def test_termination_failure_is_retryable(self):
        opened = self.open_workspace()
        self.execution.terminate.side_effect = HTTPException(503, "offline")
        self.call("DELETE", f'/workspaces/{opened["workspaceId"]}', token=self.candidate, expected=503)
        self.execution.terminate.side_effect = None
        ended = self.call("DELETE", f'/workspaces/{opened["workspaceId"]}', token=self.candidate)
        self.assertEqual(ended["status"], "terminated")

    def test_completed_submission_and_non_coding_tasks_rejected(self):
        with self.connect() as connection:
            connection.execute("UPDATE assessment_tasks SET task_type = 'IQ' WHERE id = %s", (self.task_id,))
        self.open_workspace(422)
        with self.connect() as connection:
            connection.execute("UPDATE assessment_tasks SET task_type = 'coding' WHERE id = %s", (self.task_id,))
        self.call("POST", f'/submissions/{self.claim["submission"]["id"]}/submit', token=self.candidate)
        self.open_workspace(409)
