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
from uuid import uuid4

import uvicorn
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ExecutionService import main as service
from app.execution_service import ExecutionService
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
