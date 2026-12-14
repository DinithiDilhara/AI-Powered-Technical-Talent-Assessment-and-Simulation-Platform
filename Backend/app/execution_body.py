"""Bound execution uploads before FastAPI parses or allocates a source tree."""
import json
import math
import re

from starlette.responses import JSONResponse


class ExecutionBodyLimit:
    def __init__(self, app, limit=2_000_000):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http" or scope["method"] != "POST"
            or not re.fullmatch(r"/workspaces/[^/]+/(run|submit)", scope["path"])
        ):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        if headers.get(b"content-encoding", b"identity").lower() not in {b"", b"identity"}:
            return await JSONResponse({"detail": "Compressed execution uploads are not supported"}, 415)(scope, receive, send)
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.limit:
                return await JSONResponse({"detail": "Execution upload exceeds 2 MB"}, 413)(scope, receive, send)
            body.extend(chunk)
            if not message.get("more_body", False):
                break
        try:
            # Bound nesting before decoding. Brackets inside source text do not
            # count, including escaped quotes/backslashes in JSON strings.
            depth = 0
            quoted = escaped = False
            for char in body.decode("utf-8"):
                if quoted:
                    if escaped:
                        escaped = False
                    elif char == "\\":
                        escaped = True
                    elif char == '"':
                        quoted = False
                elif char == '"':
                    quoted = True
                elif char in "[{":
                    depth += 1
                    if depth > 32:
                        raise ValueError("Nested JSON")
                elif char in "]}":
                    depth -= 1

            def unique_pairs(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError("Duplicate JSON key")
                    result[key] = value
                return result

            def reject_constant(_):
                raise ValueError("Non-finite JSON")

            decoded = json.loads(body, object_pairs_hook=unique_pairs, parse_constant=reject_constant)
            pending = [decoded]
            nodes = 0
            while pending:
                value = pending.pop()
                nodes += 1
                if nodes > 10_000:
                    raise ValueError("JSON complexity")
                if isinstance(value, str):
                    value.encode("utf-8")
                elif isinstance(value, dict):
                    pending.extend(value.keys())
                    pending.extend(value.values())
                elif isinstance(value, list):
                    pending.extend(value)
                elif isinstance(value, float) and not math.isfinite(value):
                    raise ValueError("Non-finite JSON number")
        except (ValueError, RecursionError):
            return await JSONResponse({"detail": "Execution upload must be bounded UTF-8 JSON"}, 422)(scope, receive, send)

        consumed = False

        async def replay():
            nonlocal consumed
            if consumed:
                return await receive()
            consumed = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)
