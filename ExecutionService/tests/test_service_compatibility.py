"""Release guard: v2 foundations must not expose an incomplete executor."""
import asyncio
import os
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx

from ExecutionService import main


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


if __name__ == "__main__":
    unittest.main()
