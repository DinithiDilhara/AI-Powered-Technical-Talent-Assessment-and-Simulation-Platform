"""Execution boundary checks do not need Docker or execute candidate source."""
import asyncio
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import ValidationError

from app.execution_service import ExecutionProgress
from app.main import app
from app.workspace_schemas import WorkspaceRunRequest


class ExecutionValidationTests(unittest.TestCase):
    def test_rejects_unsafe_paths_and_ambiguous_trees(self):
        for path in ("/main.py", "../main.py", "a/../main.py", "C:/main.py", "a\\main.py",
                     "a//main.py", "-main.py", ".hidden.py", "con.py", "a/NUL", "main.py.", "a/./b"):
            with self.subTest(path=path), self.assertRaises(ValidationError):
                WorkspaceRunRequest(files=[{"path": path, "content": ""}])
        for paths in (("a", "a/b.py"), ("A/main.py", "a/test.py"), ("main.py", "MAIN.py")):
            with self.subTest(paths=paths), self.assertRaises(ValidationError):
                WorkspaceRunRequest(files=[{"path": name, "content": ""} for name in paths])

    def test_source_limits_are_utf8_bytes_and_reject_surrogates(self):
        for content in ("\U0001f600" * 25_001, "\ud800"):
            with self.assertRaises(ValidationError):
                WorkspaceRunRequest(files=[{"path": "main.py", "content": content}])
        with self.assertRaises(ValidationError):
            WorkspaceRunRequest(files=[{"path": f"file{i}.py", "content": "a" * 100_000} for i in range(11)])

    def test_pending_receipt_cannot_contain_evidence_or_outcome(self):
        body = {
            "contract_version": "talentforge-execution-v2", "run_id": str(uuid4()),
            "workspace_id": str(uuid4()), "task_id": 1, "source_snapshot_hash": "a" * 64,
            "execution_state": "running", "cleanup_state": "pending", "case_observations": [],
        }
        ExecutionProgress.model_validate(body)
        for changed in (
            {"outcome": "completed"},
            {"case_observations": [{"test_case_id": 1, "process_status": "exited", "exit_code": 0, "duration_ms": 1}]},
        ):
            with self.assertRaises(ValidationError):
                ExecutionProgress.model_validate(body | changed)

    def request(self, content, headers=None):
        async def send():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                return await client.post(f"/workspaces/{uuid4()}/run", content=content, headers=headers)
        return asyncio.run(send())

    def test_upload_limit_precedes_database_and_json_parsing(self):
        with patch("app.routers.workspaces.get_connection") as connection:
            self.assertEqual(self.request(b"x" * 2_000_001).status_code, 413)
            connection.assert_not_called()

    def test_rejects_duplicate_compressed_and_deep_json_uploads(self):
        self.assertEqual(self.request(b'{"files":[],"files":[]}').status_code, 422)
        self.assertEqual(self.request(b"[" * 33 + b"0" + b"]" * 33).status_code, 422)
        self.assertEqual(self.request(b"{}", {"Content-Encoding": "gzip"}).status_code, 415)
        self.assertEqual(self.request(b'{"files":NaN}').status_code, 422)
        self.assertEqual(self.request(b'{"files":[{"path":"main.py","content":"\\ud800"}]}').status_code, 422)
        self.assertEqual(self.request(b'{"files":1e99999}').status_code, 422)

    def test_source_brackets_and_escaped_quotes_are_not_json_nesting(self):
        body = json.dumps({"files": [{"path": "main.py", "content": ('[\\\"' * 100)}]})
        # A structurally valid upload reaches authentication, without a DB call.
        self.assertEqual(self.request(body).status_code, 401)
