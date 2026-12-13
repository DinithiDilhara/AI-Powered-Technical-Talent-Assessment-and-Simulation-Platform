"""HTTP boundary to the separately deployed Docker execution service.

The service must implement idempotent PUT/DELETE by workspace UUID and enforce
expiresAt independently of API traffic. No candidate-controlled host or image
is accepted by this adapter.
"""
import json
import os
from datetime import datetime, timezone
from uuid import UUID
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler

from fastapi import HTTPException
from pydantic import ValidationError

from app.evaluation_schemas import ExecutionResult


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ExecutionService:
    def request(self, method, workspace_id, body=None):
        base = os.getenv("EXECUTION_SERVICE_URL", "").rstrip("/")
        if not base:
            raise HTTPException(503, "Docker execution service is not configured")
        headers = {"Content-Type": "application/json"}
        token = os.getenv("EXECUTION_SERVICE_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = Request(f"{base}/workspaces/{workspace_id}",
                          data=json.dumps(body).encode() if body is not None else None,
                          headers=headers, method=method)
        try:
            with build_opener(NoRedirects()).open(request, timeout=10) as response:
                if method == "DELETE":
                    return None
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise ValueError("Oversized execution response")
                result = json.loads(raw)
                if not isinstance(result, dict) or result.get("status") not in (
                    "provisioning", "ready", "failed", "terminated", "expired"
                ):
                    raise ValueError("Invalid execution status")
                return result
        except HTTPError as exc:
            if method == "DELETE" and exc.code == 404:
                return None
            raise HTTPException(502, "Docker execution service rejected the request") from exc
        except (TimeoutError, URLError) as exc:
            raise HTTPException(503, "Docker execution service is unavailable; retry the request") from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(502, "Invalid Docker execution service response") from exc

    def create(self, workspace_id, payload):
        return self.request("PUT", workspace_id, payload)

    def status(self, workspace_id):
        return self.request("GET", workspace_id)

    def terminate(self, workspace_id):
        return self.request("DELETE", workspace_id)

    def execute(self, workspace_id, payload):
        base = os.getenv("EXECUTION_SERVICE_URL", "").rstrip("/")
        if not base:
            raise HTTPException(503, "Docker execution service is not configured")
        headers = {"Content-Type": "application/json"}
        token = os.getenv("EXECUTION_SERVICE_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = Request(
            f"{base}/workspaces/{workspace_id}/execute",
            data=json.dumps(payload).encode(),
            headers=headers,
            method="POST",
        )
        try:
            with build_opener(NoRedirects()).open(request, timeout=30) as response:
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise ValueError("Oversized execution response")
                data = json.loads(raw)
                return ExecutionResult.model_validate(data)
        except HTTPError as exc:
            if exc.code in (404, 405):
                raise HTTPException(
                    501,
                    "Member 4 execution endpoint is not implemented",
                ) from exc
            raise HTTPException(502, "Docker execution service rejected the request") from exc
        except (TimeoutError, URLError) as exc:
            raise HTTPException(503, "Docker execution service is unavailable; retry the request") from exc
        except (ValidationError, ValueError, json.JSONDecodeError, OSError) as exc:
            raise HTTPException(502, "Invalid Docker execution response") from exc


def get_execution_service():
    return ExecutionService()
