"""Behavioral security checks for the inactive, private v2 wire contract.

Fixtures are synthetic. These tests never start Docker, write candidate files,
or execute source; they exercise the parser that future HTTP handlers must use.
"""
import base64
import copy
import hashlib
import json
import traceback
import unittest
from datetime import datetime, timedelta, timezone
from uuid import UUID

from pydantic import ValidationError

from ExecutionService.contract_v2 import (
    CaseObservation,
    ContractError,
    RunObservation,
    SourceFile,
    decode_body,
    parse_execute_request,
    parse_run_observation,
    source_hash,
    validate_path,
)
from ExecutionService.runtime_policy import (
    CONTRACT_VERSION,
    DEFAULT_LIMITS,
    RUNTIME_POLICY_VERSION,
)


RUN_ID = "1ec6609e-5be7-4d92-b3e2-6a4163eb6a17"
WORKSPACE_ID = "2ec6609e-5be7-4d92-b3e2-6a4163eb6a17"
MANIFEST_ID = "3ec6609e-5be7-4d92-b3e2-6a4163eb6a17"
OTHER_ID = "4ec6609e-5be7-4d92-b3e2-6a4163eb6a17"
ACCEPTED_AT = datetime(2026, 12, 14, tzinfo=timezone.utc)
GOLDEN_FILES = [{
    "path": "main.py",
    "content": "import json, sys\nprint(json.dumps(sum(json.load(sys.stdin))))\n",
}]
# Independently computed with Node crypto while the approved contract was drafted.
GOLDEN_HASH = "f38676a355578fc30bd24527c6f33cf24154eb3603b459d0e158cb46ab70a2b3"


def wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def fixture_hash(files):
    """Prepare valid modified fixtures independently of the production helper."""
    manifest = sorted(files, key=lambda file: file["path"])
    document = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(document.encode("utf-8")).hexdigest()


def request_payload(**updates):
    value = {
        "contractVersion": CONTRACT_VERSION,
        "runId": RUN_ID,
        "requestId": RUN_ID,
        "workspaceId": WORKSPACE_ID,
        "assessmentId": 1,
        "taskId": 2,
        "submissionId": 3,
        "purpose": "preview",
        "acceptedAt": "2026-12-14T00:00:00Z",
        "deadlineAt": "2026-12-14T00:00:30Z",
        "sourceSnapshotHash": GOLDEN_HASH,
        "files": copy.deepcopy(GOLDEN_FILES),
        "programmingLanguage": "python",
        "runtime": "python-3.12",
        "runtimePolicyVersion": RUNTIME_POLICY_VERSION,
        "entryPoint": "main.py",
        "timeLimitSeconds": 30,
        "memoryLimitMb": 256,
        "executionMode": "candidate_visible",
        "testManifestVersion": MANIFEST_ID,
        "tests": [{
            "testCaseId": 11,
            "visibility": "public",
            "stdin": "[2,7,11,15]\n",
            "timeoutSeconds": 10,
        }],
    }
    value.update(updates)
    if "files" in updates and "sourceSnapshotHash" not in updates:
        value["sourceSnapshotHash"] = fixture_hash(value["files"])
    return value


def observation_payload(**updates):
    value = {
        "contract_version": CONTRACT_VERSION,
        "run_id": RUN_ID,
        "workspace_id": WORKSPACE_ID,
        "task_id": 2,
        "source_snapshot_hash": GOLDEN_HASH,
        "execution_state": "finished",
        "cleanup_state": "complete",
        "outcome": "completed",
        "case_observations": [{
            "test_case_id": 11,
            "process_status": "exited",
            "exit_code": 0,
            "duration_ms": 12,
            "stdout_base64": base64.b64encode(b"35\n").decode("ascii"),
            "stderr_base64": "",
            "stdout_truncated": False,
            "stderr_truncated": False,
        }],
    }
    value.update(updates)
    return value


class ContractBoundaryTests(unittest.TestCase):
    def assert_safe_rejection(self, callback, *, code=None, secret="PRIVATE_SENTINEL_7f0c"):
        with self.assertRaises(ContractError) as caught:
            callback()
        error = caught.exception
        if code is not None:
            self.assertEqual(error.code, code)
        for rendered in (str(error), repr(error), repr(error.args), "".join(traceback.format_exception(error))):
            self.assertNotIn(secret, rendered)
        return error

    def test_approved_request_parses_without_enabling_execution(self):
        request = parse_execute_request(wire(request_payload()))
        self.assertEqual(request.run_id, UUID(RUN_ID))
        self.assertEqual(request.files[0].content, GOLDEN_FILES[0]["content"])
        self.assertEqual(request.tests[0].stdin, "[2,7,11,15]\n")
        with self.assertRaises(ValidationError):
            request.memory_limit_mb = 4096

    def test_source_nul_is_rejected_with_a_sanitized_contract_error(self):
        files = [{"path": "main.py", "content": "PRIVATE_SENTINEL_7f0c\x00"}]
        self.assert_safe_rejection(
            lambda: parse_execute_request(wire(request_payload(files=files))),
            code="INVALID_EXECUTION_REQUEST",
        )
        self.assertRaises(ValidationError, SourceFile, **files[0])

    def test_raw_json_rejects_duplicate_keys_nonfinite_values_and_trailing_documents(self):
        examples = [
            b'{"a":1,"a":2}',
            b'{"a":{"stdin":1,"stdin":2}}',
            b'{"a":NaN}', b'{"a":Infinity}', b'{"a":-Infinity}', b'{"a":1e999}',
            b'{} {}', b'{"a":}', b'\xef\xbb\xbf{}',
        ]
        for body in examples:
            with self.subTest(body=body):
                self.assert_safe_rejection(lambda: decode_body(body, limit=1000), code="INVALID_JSON")

    def test_wire_body_requires_strict_utf8_and_valid_unicode_scalars(self):
        for body in (b'{"a":"\xff"}', b'{"a":"\xed\xa0\x80"}', b'{"a":"\\ud800"}'):
            with self.subTest(body=body):
                self.assert_safe_rejection(lambda: decode_body(body, limit=1000), code="INVALID_JSON")
        self.assertEqual(decode_body(wire({"text": "é 😀"}), limit=1000), {"text": "é 😀"})

    def test_media_type_and_encoding_are_checked_before_parsing(self):
        for content_type in ("text/plain", "application/jsonp", "application/json; charset=latin1", "", None, 12):
            with self.subTest(content_type=content_type):
                self.assert_safe_rejection(
                    lambda: decode_body(b"{}", limit=1000, content_type=content_type),
                    code="UNSUPPORTED_MEDIA_TYPE",
                )
        for encoding in ("gzip", "br", "deflate"):
            with self.subTest(encoding=encoding):
                self.assert_safe_rejection(
                    lambda: decode_body(b"{}", limit=1000, content_encoding=encoding),
                    code="UNSUPPORTED_ENCODING",
                )
        for content_type in ("application/json", "application/json; charset=utf-8", 'Application/JSON; charset="UTF-8"'):
            self.assertEqual(decode_body(b"{}", limit=1000, content_type=content_type), {})

    def test_body_limits_apply_to_wire_bytes_including_whitespace(self):
        self.assertEqual(decode_body(b"{}" + b" " * 14, limit=16), {})
        self.assert_safe_rejection(lambda: decode_body(b"{}" + b" " * 15, limit=16), code="BODY_TOO_LARGE")
        self.assert_safe_rejection(
            lambda: parse_execute_request(b" " * (DEFAULT_LIMITS.internal_body_bytes + 1)),
            code="BODY_TOO_LARGE",
        )
        self.assert_safe_rejection(
            lambda: parse_run_observation(b" " * (DEFAULT_LIMITS.internal_response_bytes + 1)),
            code="BODY_TOO_LARGE",
        )

    def test_json_structure_is_bounded_but_brackets_in_strings_are_not_nesting(self):
        self.assert_safe_rejection(lambda: decode_body(b"[" * 33 + b"0" + b"]" * 33, limit=1000), code="INVALID_JSON")
        self.assert_safe_rejection(lambda: decode_body(wire([0] * 10001), limit=100000), code="INVALID_JSON")
        text = "[" * 100 + '" escaped \\ literal' + "]" * 100
        self.assertEqual(decode_body(wire({"text": text}), limit=1000)["text"], text)

    def test_scalar_roots_extra_fields_and_legacy_requests_are_rejected_safely(self):
        for value in (None, [], 1, "PRIVATE_SENTINEL_7f0c", True):
            with self.subTest(value=value):
                self.assert_safe_rejection(lambda: parse_execute_request(wire(value)), code="INVALID_EXECUTION_REQUEST")
        for field, value in (("image", "PRIVATE_SENTINEL_7f0c"), ("command", ["sh", "-c", "source"]), ("dockerOptions", {"privileged": True})):
            self.assert_safe_rejection(lambda: parse_execute_request(wire(request_payload(**{field: value}))))
        legacy = request_payload(runtime="python:3.12-alpine")
        legacy.pop("contractVersion")
        self.assert_safe_rejection(lambda: parse_execute_request(wire(legacy)), code="INVALID_EXECUTION_REQUEST")

    def test_invalid_source_and_hidden_input_never_appear_in_boundary_errors(self):
        secret = "PRIVATE_SENTINEL_7f0c"
        payload = request_payload(files=[{"path": "../" + secret, "content": secret + "\n"}])
        error = self.assert_safe_rejection(lambda: parse_execute_request(wire(payload)), secret=secret)
        self.assertTrue(error.__suppress_context__)
        payload = request_payload()
        payload["tests"][0]["stdin"] = '{"' + secret + '":NaN}\n'
        self.assert_safe_rejection(lambda: parse_execute_request(wire(payload)), secret=secret)
        self.assert_safe_rejection(lambda: decode_body(wire({"secret": secret}) + b"invalid", limit=1000), secret=secret)


class SourceSnapshotTests(unittest.TestCase):
    def test_safe_paths_are_preserved_without_normalization(self):
        for path in ("main.py", "src/helper.py", "package.json", "a_b/c-1.test.mjs", "a" * 157 + ".py"):
            with self.subTest(path=path):
                self.assertEqual(validate_path(path), path)

    def test_unsafe_and_aliased_paths_fail_without_filesystem_access(self):
        paths = ["", ".", "..", "../main.py", "src/../main.py", "./main.py", "/main.py", "a//b.py", "a/", "a\\b.py",
                 "C:/main.py", "C:main.py", "//server/share", "main.py\x00", " main.py", "main.py ", "a./b.py", ".hidden.py",
                 "con", "CON.txt", "src/Lpt9.log", "aux.py", "a:stream", "a\nb.py", "é.py", "a" * 158 + ".py"]
        for path in paths:
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    validate_path(path)

    def test_duplicate_case_aliases_and_file_directory_conflicts_fail(self):
        examples = [
            [{"path": "main.py", "content": "1"}, {"path": "main.py", "content": "2"}],
            [{"path": "main.py", "content": "1"}, {"path": "MAIN.PY", "content": "2"}],
            [{"path": "src/a.py", "content": "1"}, {"path": "SRC/b.py", "content": "2"}],
            [{"path": "src", "content": "1"}, {"path": "src/main.py", "content": "2"}],
        ]
        for files in examples:
            with self.subTest(paths=[file["path"] for file in files]):
                with self.assertRaises(ValueError):
                    source_hash(tuple(SourceFile.model_validate(file) for file in files))

    def test_file_caps_count_utf8_bytes_not_python_characters(self):
        accepted = "é" * 50000
        SourceFile(path="main.py", content=accepted)
        with self.assertRaises(ValidationError):
            SourceFile(path="main.py", content=accepted + "a")
        with self.assertRaises(ValidationError):
            SourceFile(path="main.py", content="😀" * 25001)

    def test_aggregate_snapshot_cap_and_file_count_are_enforced(self):
        files = [{"path": "main.py" if i == 0 else f"source{i}.py", "content": "é" * 50000} for i in range(10)]
        self.assertEqual(len(parse_execute_request(wire(request_payload(files=files))).files), 10)
        files.append({"path": "overflow.py", "content": "x"})
        with self.assertRaises(ValueError):
            source_hash(tuple(SourceFile.model_validate(file) for file in files))
        hundred = [{"path": "main.py" if i == 0 else f"source{i}.py", "content": ""} for i in range(100)]
        self.assertEqual(len(parse_execute_request(wire(request_payload(files=hundred))).files), 100)
        self.assertRaises(ContractError, parse_execute_request, wire(request_payload(files=hundred + [{"path": "extra.py", "content": ""}])))
        self.assertRaises(ContractError, parse_execute_request, wire(request_payload(files=[])))

    def test_entrypoint_is_safe_present_and_runtime_compatible(self):
        for entrypoint in ("missing.py", "main.py --version", "../main.py", "/main.py", "main.js", "main.py\n"):
            with self.subTest(entrypoint=entrypoint):
                self.assertRaises(ContractError, parse_execute_request, wire(request_payload(entryPoint=entrypoint)))
        for extension in (".js", ".mjs", ".cjs"):
            path = "main" + extension
            payload = request_payload(files=[{"path": path, "content": "console.log(1);\n"}], entryPoint=path,
                                      programmingLanguage="javascript", runtime="node-22")
            self.assertEqual(parse_execute_request(wire(payload)).entry_point, path)
        for extension in (".ts", ".jsx", ".sh"):
            path = "main" + extension
            payload = request_payload(files=[{"path": path, "content": "source"}], entryPoint=path,
                                      programmingLanguage="javascript", runtime="node-22")
            self.assertRaises(ContractError, parse_execute_request, wire(payload))

    def test_approved_source_hash_golden_vector_and_unicode_bytes(self):
        files = tuple(SourceFile.model_validate(file) for file in GOLDEN_FILES)
        self.assertEqual(source_hash(files), GOLDEN_HASH)
        unicode_file = (SourceFile(path="main.py", content="é\n"),)
        expected_bytes = b'[{"content":"\xc3\xa9\\n","path":"main.py"}]'
        self.assertEqual(source_hash(unicode_file), hashlib.sha256(expected_bytes).hexdigest())

    def test_source_hash_ignores_manifest_order_but_preserves_content(self):
        files = (SourceFile(path="main.py", content="line\n"), SourceFile(path="src/helper.py", content="help\n"))
        self.assertEqual(source_hash(files), source_hash(tuple(reversed(files))))
        self.assertNotEqual(source_hash(files), source_hash((SourceFile(path="main.py", content="line\r\n"), files[1])))
        self.assertNotEqual(source_hash(files), source_hash((SourceFile(path="main.py", content="line\n "), files[1])))


class RequestSemanticsTests(unittest.TestCase):
    def test_identity_and_limit_fields_do_not_accept_coercion(self):
        for name in ("assessmentId", "taskId", "submissionId", "timeLimitSeconds", "memoryLimitMb"):
            for value in (True, "1", 1.0, None):
                with self.subTest(field=name, value=value):
                    self.assertRaises(ContractError, parse_execute_request, wire(request_payload(**{name: value})))
        for value in (0, -1):
            self.assertRaises(ContractError, parse_execute_request, wire(request_payload(taskId=value)))
        for value in (16, 128, 512, 4096):
            self.assertRaises(ContractError, parse_execute_request, wire(request_payload(memoryLimitMb=value)))

    def test_uuids_versions_runtime_and_language_must_match_policy(self):
        for value in (RUN_ID.upper(), RUN_ID.replace("-", ""), "00000000-0000-0000-0000-000000000000", 1):
            with self.subTest(value=value):
                self.assertRaises(ContractError, parse_execute_request, wire(request_payload(runId=value, requestId=value)))
        for updates in ({"requestId": OTHER_ID}, {"contractVersion": "talentforge-execution-v1"},
                        {"runtimePolicyVersion": "invented"}, {"runtime": "python:3.12-alpine"},
                        {"runtime": "node-22"}, {"programmingLanguage": "javascript"}):
            with self.subTest(updates=updates):
                self.assertRaises(ContractError, parse_execute_request, wire(request_payload(**updates)))
        self.assertRaises(ContractError, parse_execute_request, wire(request_payload(sourceSnapshotHash="0" * 64)))

    def test_deadlines_are_aware_utc_iso_and_bounded_by_the_budget(self):
        for value in ("2026-12-14T00:00:00", "2026-12-14T05:30:00+05:30", 1797206400, "1797206400", True):
            with self.subTest(value=value):
                self.assertRaises(ContractError, parse_execute_request, wire(request_payload(acceptedAt=value)))
        for deadline in ("2026-12-14T00:00:00Z", "2026-12-13T23:59:59Z", "2026-12-14T00:00:31Z"):
            self.assertRaises(ContractError, parse_execute_request, wire(request_payload(deadlineAt=deadline)))
        parse_execute_request(wire(request_payload(timeLimitSeconds=300, deadlineAt="2026-12-14T00:05:00Z")))
        self.assertRaises(ContractError, parse_execute_request, wire(request_payload(timeLimitSeconds=301, deadlineAt="2026-12-14T00:05:01Z")))

    def test_stdin_is_one_bounded_strict_json_value_with_newline_framing(self):
        for stdin in ("[]", "[]\n{}\n", "NaN\n", '{"a":1,"a":2}\n', "{invalid}\n", "x" * 16385):
            payload = request_payload()
            payload["tests"][0]["stdin"] = stdin
            with self.subTest(stdin=stdin[:40]):
                self.assertRaises(ContractError, parse_execute_request, wire(payload))
        for stdin in ("null\n", "42\n", '"é"\n', "{\"value\":[1,true,null]}\n"):
            payload = request_payload()
            payload["tests"][0]["stdin"] = stdin
            self.assertEqual(parse_execute_request(wire(payload)).tests[0].stdin, stdin)

    def test_stdin_byte_caps_test_counts_and_duplicate_ids(self):
        case = request_payload()["tests"][0]
        # Quotes plus newline count towards the byte ceiling.
        case["stdin"] = '"' + "é" * 8190 + '"\n'
        payload = request_payload(tests=[case])
        parse_execute_request(wire(payload))
        case["stdin"] = '"' + "é" * 8191 + '"\n'
        self.assertRaises(ContractError, parse_execute_request, wire(payload))
        tests = [{**request_payload()["tests"][0], "testCaseId": i + 1, "stdin": '"' + "x" * 16000 + '"\n'} for i in range(17)]
        self.assertRaises(ContractError, parse_execute_request, wire(request_payload(tests=tests)))
        fifty = [{**request_payload()["tests"][0], "testCaseId": i + 1} for i in range(50)]
        self.assertEqual(len(parse_execute_request(wire(request_payload(tests=fifty))).tests), 50)
        self.assertRaises(ContractError, parse_execute_request, wire(request_payload(tests=fifty + [{**fifty[0], "testCaseId": 51}])))
        self.assertRaises(ContractError, parse_execute_request, wire(request_payload(tests=[fifty[0], fifty[0]])))

    def test_previews_cannot_request_hidden_tests_or_all_test_mode(self):
        hidden = [{**request_payload()["tests"][0], "visibility": "hidden"}]
        self.assertRaises(ContractError, parse_execute_request, wire(request_payload(tests=hidden)))
        self.assertRaises(ContractError, parse_execute_request, wire(request_payload(executionMode="all")))
        self.assertRaises(ContractError, parse_execute_request, wire(request_payload(purpose="task_submission")))
        request = parse_execute_request(wire(request_payload(purpose="task_submission", executionMode="all", tests=hidden)))
        self.assertEqual(request.tests[0].visibility, "hidden")

    def test_fingerprint_is_stable_for_wire_order_and_equivalent_utc_notation(self):
        files = GOLDEN_FILES + [{"path": "src/helper.py", "content": "# helper\n"}]
        first = request_payload(files=files)
        second = dict(reversed(list(first.items())))
        second["files"] = list(reversed(second["files"]))
        second["acceptedAt"] = "2026-12-14T00:00:00+00:00"
        second["deadlineAt"] = "2026-12-14T00:00:30.000Z"
        self.assertEqual(parse_execute_request(wire(first)).fingerprint(), parse_execute_request(wire(second)).fingerprint())

    def test_fingerprint_binds_source_input_identity_manifest_and_deadline(self):
        base = request_payload()
        reference = parse_execute_request(wire(base)).fingerprint()
        variants = [request_payload(files=[{"path": "main.py", "content": "print(0)\n"}]),
                    request_payload(runId=OTHER_ID, requestId=OTHER_ID), request_payload(workspaceId=OTHER_ID),
                    request_payload(taskId=99), request_payload(assessmentId=99), request_payload(submissionId=99),
                    request_payload(testManifestVersion=OTHER_ID), request_payload(deadlineAt="2026-12-14T00:00:29Z"),
                    request_payload(purpose="task_submission", executionMode="all")]
        changed_input = request_payload()
        changed_input["tests"][0]["stdin"] = "[9]\n"
        variants.append(changed_input)
        for payload in variants:
            with self.subTest(fields=[key for key in payload if payload[key] != base[key]]):
                self.assertNotEqual(parse_execute_request(wire(payload)).fingerprint(), reference)

    def test_admission_requires_route_identity_trusted_clock_and_live_preview_lease(self):
        request = parse_execute_request(wire(request_payload()))
        common = {"workspace_id": UUID(WORKSPACE_ID), "now": ACCEPTED_AT + timedelta(seconds=1),
                  "workspace_expires_at": ACCEPTED_AT + timedelta(seconds=30)}
        request.validate_admission(**common)
        for change, code in (({"workspace_id": UUID(OTHER_ID)}, "WORKSPACE_MISMATCH"),
                             ({"now": ACCEPTED_AT.replace(tzinfo=None)}, "INVALID_CLOCK"),
                             ({"now": ACCEPTED_AT - timedelta(seconds=1)}, "INVALID_DEADLINE"),
                             ({"now": ACCEPTED_AT + timedelta(seconds=30)}, "INVALID_DEADLINE"),
                             ({"workspace_expires_at": None}, "LEASE_REQUIRED"),
                             ({"workspace_expires_at": ACCEPTED_AT.replace(tzinfo=None)}, "LEASE_REQUIRED"),
                             ({"workspace_expires_at": ACCEPTED_AT + timedelta(seconds=29)}, "LEASE_EXCEEDED")):
            with self.subTest(change=change):
                with self.assertRaises(ContractError) as caught:
                    request.validate_admission(**{**common, **change})
                self.assertEqual(caught.exception.code, code)

    def test_accepted_grading_can_outlive_the_interactive_lease(self):
        request = parse_execute_request(wire(request_payload(purpose="task_submission", executionMode="all")))
        request.validate_admission(workspace_id=UUID(WORKSPACE_ID), now=ACCEPTED_AT + timedelta(seconds=1),
                                   workspace_expires_at=ACCEPTED_AT - timedelta(seconds=1))
        request.validate_admission(workspace_id=UUID(WORKSPACE_ID), now=ACCEPTED_AT + timedelta(seconds=1))


class ProcessObservationTests(unittest.TestCase):
    def test_private_observations_preserve_binary_bytes_without_interpreting_them(self):
        payload = observation_payload()
        raw = b'\xff\x00{"passed":true,"earned_points":100}\n'
        payload["case_observations"][0]["stdout_base64"] = base64.b64encode(raw).decode("ascii")
        observation = parse_run_observation(wire(payload))
        observation.validate_for(parse_execute_request(wire(request_payload())))
        self.assertEqual(base64.b64decode(observation.case_observations[0].stdout_base64), raw)
        self.assertFalse(hasattr(observation.case_observations[0], "earned_points"))

    def test_private_contract_rejects_expected_values_scores_and_unknown_metadata(self):
        for field in ("expected_output", "earned_points", "maximum_points", "test_name", "docker_inspect"):
            payload = observation_payload()
            payload["case_observations"][0][field] = "PRIVATE_SENTINEL_7f0c"
            with self.subTest(field=field):
                with self.assertRaises(ContractError) as caught:
                    parse_run_observation(wire(payload))
                self.assertEqual(caught.exception.code, "INVALID_EXECUTION_OBSERVATION")
                self.assertNotIn("PRIVATE_SENTINEL_7f0c", str(caught.exception))
        self.assertRaises(ContractError, parse_run_observation, wire(observation_payload(deterministic_score=100)))
        payload = request_payload()
        payload["tests"][0]["expectedOutput"] = "private"
        self.assertRaises(ContractError, parse_execute_request, wire(payload))

    def test_finished_results_require_confirmed_cleanup_and_an_outcome(self):
        for updates in ({"cleanup_state": "pending"}, {"cleanup_state": "blocked"}, {"outcome": None}):
            self.assertRaises(ContractError, parse_run_observation, wire(observation_payload(**updates)))
        for state in ("queued", "running", "stopping"):
            self.assertRaises(ContractError, parse_run_observation, wire(observation_payload(execution_state=state)))
            pending = observation_payload(execution_state=state, cleanup_state="pending", outcome=None, case_observations=[])
            self.assertEqual(parse_run_observation(wire(pending)).execution_state, state)

    def test_observation_identity_and_case_membership_are_verified_against_request(self):
        request = parse_execute_request(wire(request_payload()))
        for field, value in (("run_id", OTHER_ID), ("workspace_id", OTHER_ID), ("task_id", 99), ("source_snapshot_hash", "0" * 64)):
            with self.subTest(field=field):
                result = parse_run_observation(wire(observation_payload(**{field: value})))
                self.assertRaises(ContractError, result.validate_for, request)
        unknown = observation_payload()
        unknown["case_observations"][0]["test_case_id"] = 999
        self.assertRaises(ContractError, parse_run_observation(wire(unknown)).validate_for, request)
        self.assertRaises(ContractError, parse_run_observation(wire(observation_payload(case_observations=[]))).validate_for, request)
        for outcome in ("unavailable", "rejected", "cancelled"):
            result = parse_run_observation(wire(observation_payload(outcome=outcome, case_observations=[])))
            result.validate_for(request)
            unknown["outcome"] = outcome
            self.assertRaises(ContractError, parse_run_observation(wire(unknown)).validate_for, request)

    def test_duplicate_cases_and_coerced_process_metadata_are_rejected(self):
        payload = observation_payload()
        payload["case_observations"].append(copy.deepcopy(payload["case_observations"][0]))
        self.assertRaises(ContractError, parse_run_observation, wire(payload))
        for field, value in (("test_case_id", True), ("duration_ms", "12"), ("exit_code", False),
                             ("stdout_truncated", "false"), ("stderr_truncated", 0)):
            payload = observation_payload()
            payload["case_observations"][0][field] = value
            with self.subTest(field=field):
                self.assertRaises(ContractError, parse_run_observation, wire(payload))

    def test_base64_is_canonical_and_each_decoded_stream_is_bounded(self):
        case = observation_payload()["case_observations"][0]
        for invalid in ("!!!!", "YQ", "YQ====", "YR==", "YQ==\n", "é"):
            with self.subTest(encoded=invalid):
                self.assertRaises(ValidationError, CaseObservation.model_validate, {**case, "stdout_base64": invalid})
        exact = base64.b64encode(b"x" * DEFAULT_LIMITS.stdout_case_bytes).decode("ascii")
        CaseObservation.model_validate({**case, "stdout_base64": exact, "stderr_base64": exact})
        over = base64.b64encode(b"x" * (DEFAULT_LIMITS.stdout_case_bytes + 1)).decode("ascii")
        for field in ("stdout_base64", "stderr_base64"):
            self.assertRaises(ValidationError, CaseObservation.model_validate, {**case, field: over})

    def test_aggregate_capture_limit_counts_both_streams_of_all_cases(self):
        chunk = base64.b64encode(b"x" * 16384).decode("ascii")
        case = observation_payload()["case_observations"][0]
        cases = [{**case, "test_case_id": i + 1, "stdout_base64": chunk, "stderr_base64": chunk} for i in range(8)]
        self.assertEqual(len(parse_run_observation(wire(observation_payload(case_observations=cases))).case_observations), 8)
        cases.append({**case, "test_case_id": 9, "stdout_base64": "eA==", "stderr_base64": ""})
        self.assertRaises(ContractError, parse_run_observation, wire(observation_payload(case_observations=cases)))


if __name__ == "__main__":
    unittest.main()
