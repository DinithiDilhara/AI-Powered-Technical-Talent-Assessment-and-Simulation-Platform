import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid4, uuid5
from urllib.error import HTTPError

import uvicorn
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ExecutionService import main as service
from ExecutionService.contract_v2 import parse_execute_request
from app.execution_service import ExecutionService, ExecutionProgress, MissingExecution
from app.evaluation_service import snapshot_hash
from app.routers.workspaces import (
    _build_execute_payload,
    _manifest_fingerprint,
    _request_fingerprint,
)
from test_auth_route_access import _AsgiClient

TOKEN = "test-service-token-" + "x" * 32


class FakeDocker:
    def __init__(self):
        self.items = {}
        self.creations = 0
        self.fail_remove = False

    def inspect(self, identifier):
        return self.items.get(identifier)

    def create(self, identifier, expiry):
        self.creations += 1
        self.items[identifier] = {"Id": identifier, "State": {"Status": "created", "Running": False}}

    def start(self, identifier):
        self.items[identifier]["State"] = {"Status": "running", "Running": True}

    def remove(self, identifier):
        if self.fail_remove:
            raise HTTPException(503, "offline")
        self.items.pop(identifier, None)


class ExecutionServiceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        env = patch.dict(os.environ, {
            "WORKSPACE_STATE_DB": str(Path(temporary.name) / "state.sqlite3"),
            "EXECUTION_SERVICE_TOKEN": TOKEN,
        })
        env.start()
        self.addCleanup(env.stop)
        self.docker = FakeDocker()
        driver = patch.object(service, "docker", self.docker)
        driver.start()
        self.addCleanup(driver.stop)
        self.client = _AsgiClient(service.app)
        self.identifier = str(uuid4())
        self.path = f"/workspaces/{self.identifier}"
        self.payload = {"workspaceId": self.identifier, "assessmentId": 1, "taskId": 2,
                        "submissionId": 3, "expiresAt": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
                        "task": {"title": "Task", "instructions": ["Build"]}}

    def call(self, method, payload=None, expected=200):
        result = self.client.request(method, self.path, payload, token=TOKEN)
        self.assertEqual(result.status, expected, result.text)
        return result.json

    def test_auth_and_input_validation(self):
        self.assertEqual(self.client.request("PUT", self.path, self.payload).status, 401)
        for extra in ({"image": "untrusted"}, {"workspaceId": str(uuid4())}, {"taskId": -1},
                      {"expiresAt": "2026-01-01T00:00:00"}):
            self.call("PUT", {**self.payload, **extra}, 422)
        with patch.dict(os.environ, {"EXECUTION_SERVICE_TOKEN": ""}):
            self.call("PUT", self.payload, 503)
        self.assertEqual(self.docker.creations, 0)

    def test_concurrent_creation_and_termination_tombstone(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.call("PUT", self.payload), range(4)))
        self.assertEqual(results, [{"status": "ready"}] * 4)
        self.assertEqual(self.docker.creations, 1)
        self.call("PUT", {**self.payload, "taskId": 4}, 409)
        self.call("DELETE", expected=204)
        self.call("DELETE", expected=204)
        self.assertEqual(self.call("PUT", self.payload), {"status": "terminated"})
        self.assertEqual(self.docker.creations, 1)

    def test_delete_before_delayed_create(self):
        self.call("DELETE", expected=204)
        self.call("PUT", self.payload, 409)
        self.assertEqual(self.docker.creations, 0)

    def test_expiry_cleanup_and_retry_after_failed_delete(self):
        self.call("PUT", self.payload)
        self.docker.fail_remove = True
        self.call("DELETE", expected=503)
        self.docker.fail_remove = False
        service.sweep()
        self.assertEqual(self.call("GET"), {"status": "terminated"})
        self.assertFalse(self.docker.items)

    def test_expiry_without_browser_and_restart_persistence(self):
        self.call("PUT", self.payload)
        with service.storage() as db:
            db.execute("UPDATE sessions SET expires = 1")
        service.sweep()
        self.assertEqual(self.call("GET"), {"status": "expired"})
        self.assertFalse(self.docker.items)
        # New client/process connections read the same persisted terminal state.
        self.client = _AsgiClient(service.app)
        self.assertEqual(self.call("PUT", self.payload), {"status": "expired"})

    def test_retry_after_create_before_start_failure(self):
        with patch.object(self.docker, "start", side_effect=HTTPException(503, "timeout")):
            self.call("PUT", self.payload, 503)
        self.assertEqual(self.call("PUT", self.payload), {"status": "ready"})
        self.assertEqual(self.docker.creations, 1)

    def test_v2_adapter_validates_receipt_identity_and_cancellation(self):
        run_id = uuid4()
        workspace_id = uuid4()
        files = [{"path": "main.py", "content": "print('ok')"}]
        source_hash = snapshot_hash(files)
        accepted_at = datetime.now(timezone.utc)
        deadline_at = accepted_at + timedelta(seconds=20)
        payload = {
            "contractVersion": "talentforge-execution-v2",
            "runId": str(run_id),
            "requestId": str(run_id),
            "workspaceId": str(workspace_id),
            "assessmentId": 1,
            "taskId": 2,
            "submissionId": 3,
            "sourceSnapshotHash": source_hash,
            "acceptedAt": accepted_at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "deadlineAt": deadline_at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "timeLimitSeconds": 30,
            "purpose": "preview",
            "executionMode": "candidate_visible",
            "programmingLanguage": "python",
            "runtime": "python-3.12",
            "runtimePolicyVersion": "runtime-policy-v1",
            "entryPoint": "main.py",
            "memoryLimitMb": 256,
            "files": files,
            "testManifestVersion": str(uuid4()),
            "tests": [{"testCaseId": 7, "visibility": "public", "stdin": "{}\n", "timeoutSeconds": 10}],
        }
        response_body = {
            "contract_version": "talentforge-execution-v2",
            "run_id": str(run_id),
            "workspace_id": str(workspace_id),
            "task_id": 2,
            "source_snapshot_hash": source_hash,
            "execution_state": "finished",
            "cleanup_state": "complete",
            "outcome": "completed",
            "case_observations": [{
                "test_case_id": 7,
                "process_status": "exited",
                "exit_code": 0,
                "duration_ms": 8,
                "stdout_base64": base64.b64encode(b"ok\n").decode("ascii"),
                "stderr_base64": "",
                "stdout_truncated": False,
                "stderr_truncated": False,
            }],
        }
        with patch.dict("os.environ", {
            "EXECUTION_SERVICE_URL": "http://execution",
            "EXECUTION_SERVICE_TOKEN": "x" * 40,
        }), patch("app.execution_service.build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value = json.dumps(response_body).encode()
            invalid_identity = dict(payload, requestId=str(uuid4()))
            with self.assertRaises(HTTPException) as error:
                ExecutionService().execute(workspace_id, invalid_identity)
            self.assertEqual(error.exception.status_code, 422)
            opener.return_value.open.assert_not_called()

            expired_payload = dict(payload)
            expired_at = datetime.now(timezone.utc) - timedelta(seconds=60)
            expired_payload["acceptedAt"] = expired_at.isoformat().replace("+00:00", "Z")
            expired_payload["deadlineAt"] = (
                expired_at + timedelta(seconds=30)
            ).isoformat().replace("+00:00", "Z")
            receipt = ExecutionService().execute(workspace_id, expired_payload)
            self.assertEqual(receipt.run_id, run_id)
            self.assertEqual(opener.return_value.open.call_count, 1)

            receipt = ExecutionService().execute(workspace_id, payload)
            self.assertEqual(receipt.run_id, run_id)
            self.assertEqual(receipt.case_observations[0].test_case_id, 7)
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.full_url, f"http://execution/workspaces/{workspace_id}/execute")
            self.assertEqual(request.get_header("Authorization"), f"Bearer {'x' * 40}")
            self.assertEqual(opener.return_value.open.call_args.kwargs["timeout"], 45)

            response_body["workspace_id"] = str(uuid4())
            response.read.return_value = json.dumps(response_body).encode()
            with self.assertRaises(HTTPException) as error:
                ExecutionService().execute(workspace_id, payload)
            self.assertEqual(error.exception.status_code, 502)

            response_body["workspace_id"] = str(workspace_id)
            response_body["case_observations"][0]["test_case_id"] = 8
            response.read.return_value = json.dumps(response_body).encode()
            with self.assertRaises(HTTPException) as error:
                ExecutionService().execute(workspace_id, payload)
            self.assertEqual(error.exception.status_code, 502)

            response.read.return_value = b'{"status":"cancelling"}'
            result = ExecutionService().cancel(workspace_id, run_id)
            self.assertEqual(result, {"status": "cancelling"})
            cancel_request = opener.return_value.open.call_args.args[0]
            self.assertEqual(cancel_request.method, "DELETE")
            self.assertEqual(
                cancel_request.full_url,
                f"http://execution/workspaces/{workspace_id}/runs/{run_id}",
            )

            pending_body = dict(response_body, execution_state="running", cleanup_state="pending",
                                outcome=None, case_observations=[])
            response.read.return_value = json.dumps(pending_body).encode()
            progress = ExecutionService().execute(workspace_id, payload, wait=False)
            self.assertIsInstance(progress, ExecutionProgress)
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header("Prefer"), "respond-async")
            self.assertEqual(ExecutionService().observe(workspace_id, payload).run_id, run_id)
            query_request = opener.return_value.open.call_args.args[0]
            self.assertEqual(query_request.method, "GET")
            self.assertIn("?deadlineAt=", query_request.full_url)
            for headers, confirmed in (({}, False), ({"X-TalentForge-Cleanup": "complete"}, True)):
                opener.return_value.open.side_effect = HTTPError("http://execution", 404, "missing", headers, None)
                with self.assertRaises(MissingExecution) as error:
                    ExecutionService().observe(workspace_id, payload)
                self.assertEqual(error.exception.cleanup_confirmed, confirmed)

    def test_backend_fingerprint_matches_worker_canonical_timestamps(self):
        row = {
            "id": uuid4(),
            "assessment_id": 1,
            "task_id": 2,
            "submission_id": 3,
        }
        config = {
            "programming_language": "python",
            "runtime": "python:3.12-alpine",
            "memory_limit_mb": 256,
            "time_limit_seconds": 30,
            "maximum_score": 100,
            "rubric_version": "deterministic-v1",
            "entry_point": "main.py",
        }
        tests = [{
            "id": 7,
            "name": "public",
            "visibility": "public",
            "input_json": {},
            "expected_output_json": 1,
            "comparison_rule": "json_exact",
            "weight": 1,
            "timeout_seconds": 10,
        }]
        files = [{"path": "main.py", "content": "print(1)"}]
        manifest_hash = _manifest_fingerprint(tests, config)
        manifest_version = uuid5(
            NAMESPACE_URL, f"talentforge-execution-manifest:preview:{manifest_hash}"
        )
        for accepted_at in (
            datetime(2026, 1, 1, tzinfo=timezone.utc),
            datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=timezone.utc),
        ):
            payload = _build_execute_payload(
                row, config, tests, files, uuid4(), "preview",
                accepted_at, accepted_at + timedelta(seconds=30), manifest_version,
            )
            worker_request = parse_execute_request(json.dumps(payload).encode())
            self.assertEqual(
                _request_fingerprint(payload),
                worker_request.fingerprint(),
            )

    def test_backend_adapter_over_real_http(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        config = uvicorn.Config(service.app, log_level="error", lifespan="off")
        server = uvicorn.Server(config)
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(server.started)
            with patch.dict(os.environ, {"EXECUTION_SERVICE_URL": f"http://127.0.0.1:{port}"}):
                adapter = ExecutionService()
                self.assertEqual(adapter.create(self.identifier, self.payload), {"status": "ready"})
                self.assertEqual(adapter.status(self.identifier), {"status": "ready"})
                adapter.terminate(self.identifier)
                self.assertEqual(adapter.status(self.identifier), {"status": "terminated"})
        finally:
            server.should_exit = True
            worker.join(timeout=5)
            listener.close()


class DockerCommandTests(unittest.TestCase):
    def test_container_resource_limits_and_no_shell(self):
        driver = service.Docker()
        with patch.object(driver, "command") as command:
            driver.create(str(uuid4()), 9999999999)
        args = command.call_args.args
        for flag in ("--read-only", "--cap-drop", "--network", "--memory", "--pids-limit", "--user", "--pull"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--network") + 1], "none")
        self.assertNotIn("--privileged", args)
        self.assertNotIn("--volume", args)

    def test_daemon_error_and_missing_binary_are_unavailable(self):
        for failure in (FileNotFoundError(), subprocess.TimeoutExpired("docker", 6)):
            with patch("ExecutionService.main.subprocess.run", side_effect=failure):
                with self.assertRaises(HTTPException) as error:
                    service.Docker().command("info")
                self.assertEqual(error.exception.status_code, 503)

    def test_refuses_unrelated_container(self):
        with patch.object(service.Docker, "command", side_effect=["abc", '[{"Config":{"Labels":{}}}]']):
            with self.assertRaises(HTTPException) as error:
                service.Docker().remove(str(uuid4()))
            self.assertEqual(error.exception.status_code, 409)
