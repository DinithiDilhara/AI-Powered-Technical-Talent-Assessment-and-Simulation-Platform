import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from urllib.error import URLError

from fastapi import HTTPException

import test_postgres_integration as postgres_tests
from app.execution_service import ExecutionService, get_execution_service
from app.main import app
from app.security import create_access_token
from test_auth_route_access import _AsgiClient


class WorkspaceValidationTests(unittest.TestCase):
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
        self.stack.enter_context(patch("app.routers.workspaces.get_connection", side_effect=self.connect))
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
