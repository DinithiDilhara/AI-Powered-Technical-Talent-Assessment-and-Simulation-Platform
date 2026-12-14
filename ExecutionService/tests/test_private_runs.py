"""Private HTTP identity, replay and async integration with a fake runtime."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4
from urllib.parse import urlencode

import httpx

from ExecutionService import main
from ExecutionService.tests.test_worker import build_request, FakeRuntime
from ExecutionService.worker import ExecutionGate, ExecutionWorker, JobStore, ProcessResult


class PrivateRunTests(unittest.TestCase):
    def setUp(self):
        self.token = "test-only-" + "x" * 40
        self.contract = build_request()
        self.payload = self.contract.model_dump(mode="json", by_alias=True)
        self.worker = MagicMock()
        self.worker.completed.return_value = None
        self.db = MagicMock()
        self.db.__enter__.return_value.execute.return_value.fetchone.return_value = {
            "expires": self.contract.deadline_at.timestamp() + 60, "state": "ready",
        }

    def call(self, method, path, body=None, *, headers=None, worker=None):
        async def request():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
                return await client.request(method, path, json=body, headers={
                    "Authorization": f"Bearer {self.token}", **(headers or {}),
                })
        with patch.dict(os.environ, {"EXECUTION_SERVICE_TOKEN": self.token}), \
             patch.object(main, "execution_gate", ExecutionGate(True)), \
             patch.object(main, "execution_worker", worker or self.worker), \
             patch.object(main, "storage", return_value=self.db):
            return asyncio.run(request())

    def test_wrong_route_cannot_read_cached_receipt(self):
        response = self.call("POST", f"/workspaces/{uuid4()}/execute", self.payload)
        self.assertEqual(response.status_code, 409)
        self.worker.completed.assert_not_called()
        self.worker.execute.assert_not_called()

    def test_cached_receipt_survives_workspace_termination(self):
        self.worker.completed.return_value = MagicMock()
        self.worker.completed.return_value.model_dump.return_value = {"outcome": "completed"}
        response = self.call("POST", f"/workspaces/{self.contract.workspace_id}/execute", self.payload)
        self.assertEqual(response.status_code, 200)
        self.db.__enter__.assert_not_called()
        self.worker.execute.assert_not_called()

    def test_opt_in_async_dispatch_and_private_poll_identity(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        runtime = FakeRuntime([ProcessResult("exited", 0, 5, b"1\n", b"")])
        worker = ExecutionWorker(JobStore(Path(temporary.name) / "jobs.sqlite3"), runtime)
        response = self.call("POST", f"/workspaces/{self.contract.workspace_id}/execute", self.payload,
                             headers={"Prefer": "respond-async"}, worker=worker)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["execution_state"], "queued")
        until = time.monotonic() + 3
        while worker.observe(self.contract.run_id, self.contract.workspace_id).execution_state != "finished":
            self.assertLess(time.monotonic(), until)
            time.sleep(0.01)
        result = self.call("GET", f"/workspaces/{self.contract.workspace_id}/runs/{self.contract.run_id}", worker=worker)
        self.assertEqual(result.json()["outcome"], "completed")
        self.assertEqual(len(runtime.runtimes_seen), 1)
        wrong = self.call("GET", f"/workspaces/{uuid4()}/runs/{self.contract.run_id}", worker=worker)
        self.assertEqual(wrong.status_code, 404)

    def test_completed_cancel_is_idempotent(self):
        self.worker.observe.return_value.execution_state = "finished"
        self.worker.observe.return_value.outcome = "completed"
        response = self.call("DELETE", f"/workspaces/{self.contract.workspace_id}/runs/{self.contract.run_id}")
        self.assertEqual(response.json(), {"status": "completed"})
        self.worker.cancel.assert_not_called()

    def test_accepted_grading_can_dispatch_after_lease_expiry(self):
        now = datetime.now(timezone.utc)
        self.payload.update(purpose="task_submission", executionMode="all",
                            acceptedAt=(now - timedelta(seconds=10)).isoformat(),
                            deadlineAt=(now + timedelta(seconds=20)).isoformat())
        self.db.__enter__.return_value.execute.return_value.fetchone.return_value = {
            "expires": (now - timedelta(seconds=5)).timestamp(), "state": "expired",
        }
        self.worker.execute.return_value.model_dump.return_value = {"outcome": "completed"}
        response = self.call("POST", f"/workspaces/{self.contract.workspace_id}/execute", self.payload)
        self.assertEqual(response.status_code, 200)
        self.worker.execute.assert_called_once()

    def test_disabled_poll_is_unavailable_not_authoritative_missing(self):
        async def request():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
                return await client.get(f"/workspaces/{uuid4()}/runs/{uuid4()}", headers={"Authorization": f"Bearer {self.token}"})
        with patch.dict(os.environ, {"EXECUTION_SERVICE_TOKEN": self.token}), \
             patch.object(main, "execution_worker", None):
            self.assertEqual(asyncio.run(request()).status_code, 503)

    def test_missing_record_cleanup_waits_for_deadline_and_checks_global_owner(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        runtime = FakeRuntime()
        worker = ExecutionWorker(JobStore(Path(temporary.name) / "jobs.sqlite3"), runtime)
        path = f"/workspaces/{self.contract.workspace_id}/runs/{self.contract.run_id}"
        future = urlencode({"deadlineAt": self.contract.deadline_at.isoformat()})
        pending = self.call("GET", f"{path}?{future}", worker=worker)
        self.assertEqual(pending.status_code, 404)
        self.assertNotIn("X-TalentForge-Cleanup", pending.headers)
        self.assertEqual(runtime.cleanup_calls, [])
        expired = urlencode({"deadlineAt": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()})
        missing = self.call("GET", f"{path}?{expired}", worker=worker)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.headers["X-TalentForge-Cleanup"], "complete")
        self.assertEqual(runtime.cleanup_calls, [self.contract.run_id])
        worker.store.claim(self.contract)
        other = self.call("GET", f"/workspaces/{uuid4()}/runs/{self.contract.run_id}?{expired}", worker=worker)
        self.assertEqual(other.status_code, 404)
        self.assertNotIn("X-TalentForge-Cleanup", other.headers)
        self.assertEqual(runtime.cleanup_calls, [self.contract.run_id])
