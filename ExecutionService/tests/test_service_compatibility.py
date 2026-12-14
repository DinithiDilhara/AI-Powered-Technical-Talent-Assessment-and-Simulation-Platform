"""Release guard: v2 foundations must not expose an incomplete executor."""
import asyncio
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx

from ExecutionService import main
from ExecutionService.contract_v2 import parse_execute_request
from ExecutionService.tests.test_worker import build_request
from ExecutionService.worker import ExecutionGate


class ServiceCompatibilityTests(unittest.TestCase):
    def test_execution_remains_unavailable_without_host_boundary_verification(self):
        token = "test-only-" + "x" * 40

        async def request():
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.post(
                    f"/workspaces/{uuid4()}/execute",
                    json={"contractVersion": "talentforge-execution-v2"},
                    headers={"Authorization": f"Bearer {token}"},
                )

        with patch.dict(os.environ, {"EXECUTION_SERVICE_TOKEN": token}), \
             patch.object(main, "docker") as docker, \
             patch.object(main, "storage") as storage:
            response = asyncio.run(request())
        self.assertEqual(response.status_code, 404)
        docker.assert_not_called()
        self.assertEqual(docker.mock_calls, [])
        storage.assert_not_called()

    def test_liveness_contract_is_unchanged(self):
        async def request():
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.get("/health")

        driver = MagicMock()
        with patch.object(main, "docker", driver):
            response = asyncio.run(request())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "healthy"})
        driver.command.assert_called_once_with("info", "--format", "{{.ServerVersion}}")

    def test_enabled_execute_route_validates_and_dispatches_to_mock_worker(self):
        token = "test-only-" + "x" * 40
        contract = build_request()
        payload = contract.model_dump(mode="json", by_alias=True)
        db_context = MagicMock()
        db_context.__enter__.return_value.execute.return_value.fetchone.return_value = {
            "expires": (contract.deadline_at.timestamp() + 60),
            "state": "ready",
        }
        worker = MagicMock()
        worker.completed.return_value = None
        worker.execute.return_value.model_dump.return_value = {"outcome": "completed"}

        async def request():
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.post(
                    f"/workspaces/{contract.workspace_id}/execute",
                    json=payload,
                    headers={"Authorization": f"Bearer {token}"},
                )

        with patch.dict(os.environ, {"EXECUTION_SERVICE_TOKEN": token}), \
             patch.object(main, "execution_gate", ExecutionGate(True)), \
             patch.object(main, "execution_worker", worker), \
             patch.object(main, "storage", return_value=db_context):
            response = asyncio.run(request())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"outcome": "completed"})
        worker.execute.assert_called_once()
        self.assertEqual(worker.execute.call_args.args[0].run_id, contract.run_id)

    def test_completed_receipt_is_replayed_after_its_deadline_without_execution(self):
        token = "test-only-" + "x" * 40
        payload = build_request().model_dump(mode="json", by_alias=True)
        accepted_at = datetime.now(timezone.utc) - timedelta(seconds=60)
        # One clock sample keeps this replay fixture within its exact budget.
        deadline_at = accepted_at + timedelta(seconds=30)
        payload["acceptedAt"] = accepted_at.isoformat().replace("+00:00", "Z")
        payload["deadlineAt"] = deadline_at.isoformat().replace("+00:00", "Z")
        contract = parse_execute_request(json.dumps(payload).encode())
        db_context = MagicMock()
        db_context.__enter__.return_value.execute.return_value.fetchone.return_value = {
            "expires": (datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp(),
            "state": "ready",
        }
        worker = MagicMock()
        cached = MagicMock()
        cached.model_dump.return_value = {"outcome": "completed"}
        worker.completed.return_value = cached

        async def request():
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.post(
                    f"/workspaces/{contract.workspace_id}/execute",
                    json=payload,
                    headers={"Authorization": f"Bearer {token}"},
                )

        with patch.dict(os.environ, {"EXECUTION_SERVICE_TOKEN": token}), \
             patch.object(main, "execution_gate", ExecutionGate(True)), \
             patch.object(main, "execution_worker", worker), \
             patch.object(main, "storage", return_value=db_context):
            response = asyncio.run(request())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"outcome": "completed"})
        worker.completed.assert_called_once()
        worker.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
