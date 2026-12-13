"""Opt in with TEST_DATABASE_URL and RUN_DOCKER_TESTS=1; requires the workspace image.

Uses an isolated PostgreSQL schema, temporary service state, localhost HTTP and
real Docker. Only containers created by this test are removed on cleanup.
"""
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ExecutionService import main as execution
import test_postgres_integration as postgres_tests


@unittest.skipUnless(os.getenv("RUN_DOCKER_TESTS") == "1", "Set RUN_DOCKER_TESTS=1 for real Docker tests")
class WorkspaceDockerTests(postgres_tests.PostgresIntegrationTests):
    test_full_workflow_and_concurrent_idempotent_claim = None
    test_submission_failure_rolls_back_invitation_claim = None
    test_invalid_expired_revoked_and_mismatched_tokens_rejected = None

    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch("app.routers.workspaces.get_connection", side_effect=self.connect))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        self.stack.enter_context(patch.dict(os.environ, {
            "WORKSPACE_STATE_DB": str(Path(temporary.name) / "sessions.sqlite3"),
            "EXECUTION_SERVICE_URL": f"http://127.0.0.1:{listener.getsockname()[1]}",
            "EXECUTION_SERVICE_TOKEN": secrets.token_urlsafe(32),
        }))
        server = uvicorn.Server(uvicorn.Config(execution.app, log_level="error", lifespan="off"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()

        def stop_server():
            server.should_exit = True
            worker.join(timeout=10)
            listener.close()

        self.addCleanup(stop_server)
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(server.started)
        self.call("POST", "/invitations/claim", self.payload, self.candidate)

    def create_task(self, seconds=120):
        with self.connect() as connection:
            return connection.execute(
                "INSERT INTO assessment_tasks (assessment_id, title, description, task_type, difficulty, "
                "instructions, maximum_score, time_limit_seconds) VALUES (%s, 'Docker test', 'Test', "
                "'coding', 'easy', 'Implement', 10, %s) RETURNING id", (self.assessment_id, seconds),
            ).fetchone()[0]

    def test_backend_to_real_docker_lifecycle_and_expiry(self):
        task_id = self.create_task()
        payload = {"assessmentId": self.assessment_id, "taskId": task_id}
        opened = self.call("POST", "/workspaces", payload, self.candidate, 201)
        identifier = opened["workspaceId"]
        self.addCleanup(execution.docker.remove, identifier)
        self.assertEqual(opened["status"], "ready")
        container = execution.docker.inspect(identifier)
        self.assertTrue(container["State"]["Running"])
        self.assertTrue(container["HostConfig"]["ReadonlyRootfs"])
        self.assertEqual(container["HostConfig"]["NetworkMode"], "none")
        self.assertEqual(container["Config"]["User"], "65534:65534")
        self.assertEqual(container["HostConfig"]["Memory"], 256 * 1024 * 1024)
        resumed = self.call("POST", "/workspaces", payload, self.candidate)
        self.assertEqual(resumed["workspaceId"], identifier)
        self.assertEqual(execution.docker.inspect(identifier)["Id"], container["Id"])
        self.call("POST", f"/workspaces/{identifier}/heartbeat", token=self.candidate)
        self.assertEqual(self.call("GET", f"/workspaces/{identifier}/status", token=self.candidate)["status"], "ready")
        self.assertEqual(self.call("DELETE", f"/workspaces/{identifier}", token=self.candidate)["status"], "terminated")
        self.call("DELETE", f"/workspaces/{identifier}", token=self.candidate)
        self.assertIsNone(execution.docker.inspect(identifier))

        # Confirm the container exits on its own, with no API request or sweeper.
        expiry_task = self.create_task(seconds=8)
        expiring = self.call("POST", "/workspaces", {"assessmentId": self.assessment_id, "taskId": expiry_task}, self.candidate, 201)
        expiry_id = expiring["workspaceId"]
        self.addCleanup(execution.docker.remove, expiry_id)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            item = execution.docker.inspect(expiry_id)
            if not item["State"]["Running"]:
                break
            time.sleep(0.25)
        self.assertFalse(execution.docker.inspect(expiry_id)["State"]["Running"])
        execution.sweep()
        self.assertIsNone(execution.docker.inspect(expiry_id))
        state = self.call("GET", f"/workspaces/{expiry_id}/status", token=self.candidate)
        self.assertEqual(state["status"], "expired")
