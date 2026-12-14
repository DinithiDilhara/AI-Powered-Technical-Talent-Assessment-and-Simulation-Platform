"""Worker tests use a fake runtime; they never start containers or run source."""

import base64
import ast
import io
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from ExecutionService.contract_v2 import (
    ContractError,
    SourceFile,
    parse_execute_request,
    source_hash,
)
from ExecutionService.runtime_policy import DEFAULT_LIMITS
from ExecutionService.worker import (
    CASE_LABEL,
    CONTAINER_LABEL,
    RUN_LABEL,
    DockerRuntimeDriver,
    ExecutionGate,
    ExecutionWorker,
    JobStore,
    ProcessResult,
    WorkerError,
)


def output_frame(stdout=b"", stderr=b"", *, exit_code=0, stdout_truncated=False, stderr_truncated=False):
    return json.dumps({
        "protocolVersion": "talentforge-process-output-v1", "exitCode": exit_code,
        "stdoutBase64": base64.b64encode(stdout).decode("ascii"),
        "stderrBase64": base64.b64encode(stderr).decode("ascii"),
        "stdoutTruncated": stdout_truncated, "stderrTruncated": stderr_truncated,
    }, separators=(",", ":")).encode()


def build_request(*, runtime="python-3.12", files=None, tests=None, purpose="preview"):
    run_id = str(uuid4())
    workspace_id = str(uuid4())
    manifest_id = str(uuid4())
    now = datetime.now(timezone.utc).replace(microsecond=0)
    if files is None:
        files = [{
            "path": "main.py" if runtime == "python-3.12" else "main.js",
            "content": "print('not run')\n" if runtime == "python-3.12" else "console.log('not run')\n",
        }]
    parsed_files = tuple(
        {"path": item["path"], "content": item["content"]} for item in files
    )
    validated_files = tuple(SourceFile.model_validate(item) for item in parsed_files)
    return parse_execute_request(json.dumps({
        "contractVersion": "talentforge-execution-v2",
        "runId": run_id,
        "requestId": run_id,
        "workspaceId": workspace_id,
        "assessmentId": 1,
        "taskId": 2,
        "submissionId": 3,
        "purpose": purpose,
        "acceptedAt": now.isoformat().replace("+00:00", "Z"),
        "deadlineAt": (now + timedelta(seconds=30)).isoformat().replace("+00:00", "Z"),
        "sourceSnapshotHash": source_hash(validated_files),
        "files": parsed_files,
        "programmingLanguage": "python" if runtime == "python-3.12" else "javascript",
        "runtime": runtime,
        "runtimePolicyVersion": "runtime-policy-v1",
        "entryPoint": parsed_files[0]["path"],
        "timeLimitSeconds": 30,
        "memoryLimitMb": DEFAULT_LIMITS.memory_limit_mb,
        "executionMode": "candidate_visible" if purpose == "preview" else "all",
        "testManifestVersion": manifest_id,
        "tests": tests or [{
            "testCaseId": 11,
            "visibility": "public",
            "stdin": '{"value":1}\n',
            "timeoutSeconds": 5,
        }],
    }, separators=(",", ":")).encode())


class FakeRuntime:
    def __init__(self, results=None, *, block=False, cleanup_error=False):
        self.results = list(results or [])
        self.block = block
        self.cleanup_error = cleanup_error
        self.entered = threading.Event()
        self.cancel_calls = []
        self.cleanup_calls = []
        self.recover_calls = 0
        self.runtimes_seen = []

    def execute_case(self, request, test_case_id, stdin, deadline, cancel_event):
        self.runtimes_seen.append(request.runtime)
        self.entered.set()
        if self.block:
            cancel_event.wait(5)
            return ProcessResult("not_run", None, 0, b"", b"")
        return self.results.pop(0)

    def cancel(self, run_id):
        self.cancel_calls.append(run_id)

    def cleanup_run(self, run_id):
        self.cleanup_calls.append(run_id)
        if self.cleanup_error:
            raise WorkerError("CONTAINER_CLEANUP_FAILED", "Execution container cleanup failed")

    def recover(self):
        self.recover_calls += 1


class ExecutionGateTests(unittest.TestCase):
    def test_gate_is_disabled_by_default_and_rejects_local_daemons(self):
        self.assertFalse(ExecutionGate.from_environment({}).enabled)
        environment = {
            "EXECUTION_ENABLED": "true",
            "EXECUTION_HOST_VERIFIED": "true",
            "EXECUTION_DOCKER_HOST": "tcp://localhost:2376",
        }
        self.assertFalse(ExecutionGate.from_environment(environment).enabled)

    def test_gate_requires_remote_tls_and_both_digest_pinned_runtimes(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("ca.pem", "cert.pem", "key.pem"):
                Path(directory, name).write_text("test-only", encoding="ascii")
            environment = {
                "EXECUTION_ENABLED": "true",
                "EXECUTION_HOST_VERIFIED": "true",
                "EXECUTION_DOCKER_HOST": "tcp://executor.internal:2376",
                "EXECUTION_DOCKER_CERT_PATH": directory,
                "EXECUTION_PYTHON_IMAGE": "registry.example/tf/python@sha256:" + "a" * 64,
                "EXECUTION_NODE_IMAGE": "registry.example/tf/node@sha256:" + "b" * 64,
            }
            gate = ExecutionGate.from_environment(environment)
            self.assertTrue(gate.enabled)
            self.assertEqual(set(gate.runtimes), {"python-3.12", "node-22"})
            environment["EXECUTION_NODE_IMAGE"] = "node:22"
            self.assertFalse(ExecutionGate.from_environment(environment).enabled)


class JobStoreTests(unittest.TestCase):
    def test_run_identity_freezes_resolved_image_digest(self):
        request = build_request()
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory, "jobs.sqlite3"))
            image = "registry.example/tf/python@sha256:" + "a" * 64
            store.claim(request, runtime_image=image)
            with self.assertRaises(ContractError) as error:
                store.claim(request, runtime_image=image.replace("a" * 64, "b" * 64))
            self.assertEqual(error.exception.code, "RUN_CONFLICT")
            with store.connect() as db:
                row = db.execute("SELECT runtime_image FROM execution_jobs").fetchone()
            self.assertEqual(row["runtime_image"], image)

    def test_workspace_cancellation_preserves_accepted_task_grading(self):
        preview = build_request()
        payload = build_request(purpose="task_submission").model_dump(mode="json", by_alias=True)
        payload["workspaceId"] = str(preview.workspace_id)
        grading = parse_execute_request(json.dumps(payload).encode())
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory, "jobs.sqlite3"))
            store.claim(preview)
            store.claim(grading)
            worker = ExecutionWorker(store, FakeRuntime())
            worker.cancel_workspace(preview.workspace_id)
            self.assertTrue(store.cancellation_requested(preview.run_id))
            self.assertFalse(store.cancellation_requested(grading.run_id))
            self.assertFalse(worker.cancel(grading.run_id, grading.workspace_id))
            self.assertTrue(worker.cancel(grading.run_id, grading.workspace_id, include_submissions=True))

    def test_cleanup_blocked_run_never_claims_finished_until_recovery(self):
        request = build_request()
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory, "jobs.sqlite3"))
            store.claim(request)
            store.fail(request.run_id, cleanup_state="blocked")
            blocked = store.get(request.run_id, request.workspace_id)
            self.assertEqual((blocked.execution_state, blocked.cleanup_state), ("stopping", "blocked"))
            self.assertIsNone(blocked.outcome)
            driver = FakeRuntime()
            store.recover_interrupted(driver)
            recovered = store.get(request.run_id, request.workspace_id)
            self.assertEqual((recovered.execution_state, recovered.cleanup_state), ("finished", "complete"))
            self.assertEqual(recovered.outcome, "unavailable")
            self.assertEqual(driver.cleanup_calls, [request.run_id])

    def test_durable_rows_exclude_candidate_source_and_test_input(self):
        request = build_request()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "jobs.sqlite3")
            store = JobStore(path)
            self.assertEqual(store.claim(request), ("claimed", None))
            stored = path.read_bytes()
            self.assertNotIn(b"print('not run')", stored)
            self.assertNotIn(b'{"value":1}', stored)

    def test_restart_recovery_cleans_and_reports_infrastructure_unavailable(self):
        request = build_request()
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory, "jobs.sqlite3"))
            store.claim(request)
            driver = FakeRuntime()
            store.recover_interrupted(driver)
            self.assertEqual(driver.cleanup_calls, [request.run_id])
            with store.connect() as db:
                row = db.execute(
                    "SELECT state, cleanup_state FROM execution_jobs WHERE run_id = ?",
                    (str(request.run_id),),
                ).fetchone()
            self.assertEqual((row["state"], row["cleanup_state"]), ("failed", "complete"))
            observation = store.get(request.run_id, request.workspace_id)
            self.assertEqual(observation.outcome, "unavailable")
            self.assertEqual(observation.execution_state, "finished")
            self.assertEqual(observation.case_observations, ())
            self.assertIsNone(store.get(request.run_id, uuid4()))

    def test_completed_receipt_is_read_only_and_bound_to_request_fingerprint(self):
        request = build_request()
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory, "jobs.sqlite3"))
            worker = ExecutionWorker(store, FakeRuntime([
                ProcessResult("exited", 0, 5, b"done\n", b""),
            ]))
            result = worker.execute(request)
            self.assertEqual(worker.completed(request), result)

            changed_payload = request.model_dump(mode="json", by_alias=True)
            changed_payload["tests"][0]["timeoutSeconds"] += 1
            changed_request = parse_execute_request(json.dumps(changed_payload).encode())
            with self.assertRaises(ContractError) as error:
                worker.completed(changed_request)
            self.assertEqual(error.exception.code, "RUN_CONFLICT")


class ExecutionWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = JobStore(Path(self.temp.name, "jobs.sqlite3"))

    def worker(self, driver):
        return ExecutionWorker(self.store, driver)

    def test_async_admission_is_durable_before_dispatch_and_retry_dispatches_once(self):
        request = build_request()
        driver = FakeRuntime([ProcessResult("exited", 0, 1, b"", b"")])
        worker = self.worker(driver)
        with patch("ExecutionService.worker.threading.Thread") as thread:
            accepted = worker.submit(request)
            duplicate = worker.submit(request)
        self.assertEqual(accepted.execution_state, "queued")
        self.assertEqual(duplicate, accepted)
        thread.return_value.start.assert_called_once()
        self.assertEqual(driver.runtimes_seen, [])
        self.assertIsNone(worker.observe(request.run_id, uuid4()))
        worker.recover()
        self.assertEqual(worker.observe(request.run_id, request.workspace_id).outcome, "unavailable")

    def test_async_execution_can_be_polled_and_cancelled_without_waiting_for_process(self):
        request = build_request()
        driver = FakeRuntime(block=True)
        worker = self.worker(driver)
        accepted = worker.submit(request)
        self.assertEqual(accepted.execution_state, "queued")
        self.assertTrue(driver.entered.wait(2))
        try:
            self.assertEqual(worker.observe(request.run_id, request.workspace_id).execution_state, "running")
            self.assertEqual(worker.submit(request).execution_state, "running")
        finally:
            worker.cancel(request.run_id, request.workspace_id)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                finished = worker.observe(request.run_id, request.workspace_id)
                if finished.execution_state == "finished":
                    break
                time.sleep(0.01)
        self.assertEqual(finished.outcome, "cancelled")
        self.assertEqual(driver.runtimes_seen, [request.runtime])
        self.assertEqual(driver.cleanup_calls, [request.run_id])

    def test_deadline_expired_before_dispatch_is_infrastructure_unavailable(self):
        payload = build_request().model_dump(mode="json", by_alias=True)
        now = datetime.now(timezone.utc)
        payload["acceptedAt"] = (now - timedelta(seconds=60)).isoformat()
        payload["deadlineAt"] = (now - timedelta(seconds=30)).isoformat()
        request = parse_execute_request(json.dumps(payload).encode())
        driver = FakeRuntime()
        worker = self.worker(driver)
        with self.assertRaises(WorkerError) as error:
            worker.execute(request)
        self.assertEqual(error.exception.code, "DEADLINE_ELAPSED")
        result = worker.observe(request.run_id, request.workspace_id)
        self.assertEqual(result.outcome, "unavailable")
        self.assertEqual(result.case_observations, ())
        self.assertEqual(driver.runtimes_seen, [])

    def test_cleanup_blocked_jobs_keep_the_capacity_reservation(self):
        for _ in range(DEFAULT_LIMITS.max_concurrent_runs):
            request = build_request()
            self.store.claim(request)
            self.store.fail(request.run_id, cleanup_state="blocked")
        with self.assertRaises(WorkerError) as error:
            self.store.claim(build_request())
        self.assertEqual(error.exception.code, "CAPACITY_REACHED")

    def test_python_and_node_success_use_mocked_runtime_and_cleanup(self):
        for runtime, output in (("python-3.12", b"python result\n"), ("node-22", b"node result\n")):
            request = build_request(runtime=runtime)
            driver = FakeRuntime([ProcessResult("exited", 0, 25, output, b"")])
            result = self.worker(driver).execute(request)
            self.assertEqual(result.outcome, "completed")
            self.assertEqual(result.case_observations[0].process_status, "exited")
            self.assertEqual(base64.b64decode(result.case_observations[0].stdout_base64), output)
            self.assertEqual(driver.runtimes_seen, [runtime])
            self.assertEqual(driver.cleanup_calls, [request.run_id])
            self.assertEqual(result.run_id, request.run_id)
            self.assertEqual(self.worker(driver).execute(request), result)
            self.assertEqual(driver.cleanup_calls, [request.run_id])

    def test_invalid_source_paths_fail_contract_validation_before_dispatch(self):
        request = build_request()
        payload = request.model_dump(mode="json", by_alias=True)
        payload["files"][0]["path"] = "../invalid.py"
        with self.assertRaises(ContractError):
            parse_execute_request(json.dumps(payload).encode())

    def test_timeout_and_output_flood_are_bounded(self):
        timeout_request = build_request()
        timed_out = self.worker(FakeRuntime([
            ProcessResult("timeout", None, 5_100, b"", b"deadline"),
        ])).execute(timeout_request)
        self.assertEqual(timed_out.outcome, "timeout")
        self.assertEqual(timed_out.case_observations[0].process_status, "timeout")

        flood_request = build_request()
        flood = self.worker(FakeRuntime([
            ProcessResult("exited", 0, 10, b"x" * (DEFAULT_LIMITS.stdout_case_bytes + 1), b""),
        ])).execute(flood_request)
        case = flood.case_observations[0]
        self.assertEqual(case.process_status, "output_limit")
        self.assertTrue(case.stdout_truncated)
        self.assertEqual(len(base64.b64decode(case.stdout_base64)), DEFAULT_LIMITS.stdout_case_bytes)

    def test_candidate_runtime_error_is_preserved_in_private_observation(self):
        request = build_request()
        result = self.worker(FakeRuntime([
            ProcessResult("runtime_error", 1, 15, b"", b"private traceback"),
        ])).execute(request)
        self.assertEqual(result.outcome, "failed")
        self.assertEqual(result.case_observations[0].process_status, "runtime_error")
        self.assertEqual(
            base64.b64decode(result.case_observations[0].stderr_base64),
            b"private traceback",
        )

    def test_cancellation_signals_driver_and_persists_terminal_state(self):
        request = build_request()
        driver = FakeRuntime(block=True)
        worker = self.worker(driver)
        results = []
        execution = threading.Thread(target=lambda: results.append(worker.execute(request)))
        execution.start()
        self.assertTrue(driver.entered.wait(2))
        self.assertTrue(worker.cancel(request.run_id, request.workspace_id))
        execution.join(3)
        self.assertFalse(execution.is_alive())
        self.assertEqual(driver.cancel_calls, [request.run_id])
        self.assertEqual(results[0].outcome, "cancelled")
        self.assertEqual(driver.cleanup_calls, [request.run_id])

    def test_cancellation_between_claim_and_event_registration_is_not_lost(self):
        request = build_request()
        claim = self.store.claim

        def claim_then_cancel(execute_request, **kwargs):
            result = claim(execute_request, **kwargs)
            self.store.request_cancel(
                execute_request.run_id, execute_request.workspace_id,
            )
            return result

        self.store.claim = claim_then_cancel
        driver = FakeRuntime([ProcessResult("exited", 0, 1, b"", b"")])
        result = self.worker(driver).execute(request)
        self.assertEqual(result.outcome, "cancelled")
        self.assertEqual(driver.runtimes_seen, [])
        self.assertEqual(driver.cleanup_calls, [request.run_id])

    def test_cleanup_failure_is_reported_and_durable(self):
        request = build_request()
        worker = self.worker(FakeRuntime(
            [ProcessResult("exited", 0, 1, b"", b"")],
            cleanup_error=True,
        ))
        with self.assertRaises(WorkerError):
            worker.execute(request)
        with self.store.connect() as db:
            row = db.execute(
                "SELECT state, cleanup_state FROM execution_jobs WHERE run_id = ?",
                (str(request.run_id),),
            ).fetchone()
        self.assertEqual((row["state"], row["cleanup_state"]), ("failed", "blocked"))


class DockerStagingTests(unittest.TestCase):
    def test_staged_manifest_preserves_validated_source_without_archive_paths(self):
        driver = object.__new__(DockerRuntimeDriver)
        request = build_request()
        manifest = json.loads(driver._source_manifest(request))
        self.assertEqual(manifest, [{"path": "main.py", "content": "print('not run')\n"}])

    def test_container_creation_contains_restrictive_runtime_options(self):
        from ExecutionService.runtime_policy import BoundRuntime, get_runtime_spec

        runtime = BoundRuntime(
            get_runtime_spec("python-3.12"),
            "registry.example/tf/python@sha256:" + "a" * 64,
        )
        gate = ExecutionGate(True, "tcp://executor.internal:2376", "ca", "cert", "key", {
            "python-3.12": runtime,
        })
        driver = DockerRuntimeDriver(gate)
        request = build_request()
        with patch.object(driver, "_run_cli", return_value=type("Result", (), {
            "returncode": 0, "stdout": b"a" * 64 + b"\n",
        })()) as call:
            deadline = time.monotonic() + 20
            identifier = driver._create(request, 11, "tf-exec-safe", runtime, deadline)
        self.assertEqual(identifier, "a" * 64)
        command = call.call_args.args[0]
        for option in (
            "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--memory", "256m", "--memory-swap", "256m", "--cpus", "0.5",
            "--pids-limit", "64", "--pull", "never", "--security-opt",
            "seccomp=builtin", "--ulimit", "core=0:0", "nofile=64:64",
        ):
            self.assertIn(option, command)
        self.assertNotIn("/var/run/docker.sock", command)
        self.assertIn("no-new-privileges:true", command)
        self.assertIn(f"{CONTAINER_LABEL}=case", command)
        self.assertIn(f"{RUN_LABEL}={request.run_id}", command)
        self.assertIn(f"{CASE_LABEL}=11", command)
        self.assertEqual(command[command.index("--user") + 1], "65533:65533")
        self.assertEqual(command[command.index("--workdir") + 1], "/")
        self.assertAlmostEqual(float(command[-2]), time.time() + 20, delta=1)
        self.assertAlmostEqual(float(command[-1]), 20, delta=1)
        self.assertIn("os._exit(0)", command[-3])
        self.assertIn("deadline-time.time()", command[-3])
        self.assertIn("monotonic_deadline-time.monotonic()", command[-3])

    def configured_driver(self, *, real_create=False, runtime_id="python-3.12"):
        from ExecutionService.runtime_policy import BoundRuntime, get_runtime_spec

        runtime = BoundRuntime(
            get_runtime_spec(runtime_id),
            "registry.example/tf/python@sha256:" + "a" * 64,
        )
        driver = object.__new__(DockerRuntimeDriver)
        driver.gate = ExecutionGate(True, "tcp://executor.internal:2376", "ca", "cert", "key", {
            runtime_id: runtime,
        })
        driver._active = {}
        driver._active_lock = threading.Lock()
        if not real_create:
            driver._create = lambda *args: "a" * 64
        driver._run_cli = Mock(return_value=SimpleNamespace(
            returncode=0, stdout=b"", stderr=b"",
        ))
        driver._inspect_owned = Mock(return_value={})
        driver._remove_owned = lambda *args: None
        return driver

    def test_both_runtimes_stage_on_running_tmpfs_before_candidate_dispatch(self):
        class CompletedProcess:
            def __init__(self):
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO(output_frame(b"done\n", b"candidate stderr\n"))
                self.stderr = io.BytesIO(b"docker TLS warning: /private/controller/key.pem\n")

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        for runtime_id in ("python-3.12", "node-22"):
            with self.subTest(runtime=runtime_id):
                driver = self.configured_driver(runtime_id=runtime_id)
                request = build_request(runtime=runtime_id)
                with patch("ExecutionService.worker.subprocess.Popen", return_value=CompletedProcess()) as popen:
                    result = driver.execute_case(
                        request, 11, "private input", time.monotonic() + 10, threading.Event(),
                    )
                self.assertEqual(result.status, "exited")
                self.assertEqual(result.stdout, b"done\n")
                self.assertEqual(result.stderr, b"candidate stderr\n")
                self.assertNotIn(b"/private/controller", result.stdout + result.stderr)
                calls = driver._run_cli.call_args_list
                self.assertEqual(calls[0].args[0][-2:], ["start", "a" * 64])
                stage = calls[1]
                command = stage.args[0]
                self.assertIn("exec", command)
                self.assertEqual(command[command.index("--user") + 1], "65534:65534")
                self.assertNotIn("cp", command)
                self.assertNotIn(request.files[0].content, command)
                self.assertEqual(json.loads(stage.kwargs["input_data"]), [{
                    "path": request.files[0].path, "content": request.files[0].content,
                }])
                self.assertEqual(popen.call_args.args[0][-1], "/workspace/" + request.entry_point)
                self.assertFalse(popen.call_args.kwargs["shell"])
                self.assertEqual(popen.call_args.args[0][popen.call_args.args[0].index("--workdir") + 1], "/")

    def test_fast_exit_output_overflow_is_never_a_truncated_success(self):
        class CompletedProcess:
            def __init__(self):
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO(output_frame(
                    b"x" * DEFAULT_LIMITS.stdout_case_bytes, stdout_truncated=True,
                ))
                self.stderr = io.BytesIO()

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        driver = self.configured_driver()
        request = build_request()
        with patch("ExecutionService.worker.subprocess.Popen", return_value=CompletedProcess()):
            result = driver.execute_case(
                request, 11, "private input", time.monotonic() + 10, threading.Event(),
            )
        self.assertEqual(result.status, "output_limit")
        self.assertTrue(result.stdout_truncated)
        self.assertEqual(len(result.stdout), DEFAULT_LIMITS.stdout_case_bytes)
        observation = ExecutionWorker._case_observation(11, result)
        self.assertEqual(observation.process_status, "output_limit")

    def test_node_keeper_has_independent_absolute_deadline_and_separate_uid(self):
        driver = self.configured_driver(real_create=True, runtime_id="node-22")
        request = build_request(runtime="node-22")
        driver._run_cli.return_value = SimpleNamespace(returncode=0, stdout=b"a" * 64, stderr=b"")
        driver._create(
            request, 11, "tf-exec-safe", driver.gate.runtimes[request.runtime], time.monotonic() + 10,
        )
        command = driver._run_cli.call_args.args[0]
        self.assertEqual(command[command.index("--user") + 1], "65533:65533")
        self.assertIn("deadline*1000-Date.now()", command[-3])
        self.assertIn("process.hrtime.bigint()", command[-3])
        self.assertIn("process.exit(0)", command[-3])
        self.assertAlmostEqual(float(command[-2]), time.time() + 10, delta=1)
        self.assertAlmostEqual(float(command[-1]), 10, delta=1)

    def test_driver_honors_deadline_and_cleans_up_with_mocked_process(self):
        class FakeProcess:
            def __init__(self):
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO()
                self.stderr = io.BytesIO()
                self.returncode = None

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                self.returncode = -9
                return self.returncode

            def kill(self):
                self.returncode = -9

        driver = self.configured_driver()
        request = build_request()
        process = FakeProcess()
        cancel_event = threading.Event()
        with patch("ExecutionService.worker.subprocess.Popen", return_value=process) as popen:
            with patch.object(driver, "_remove_owned") as cleanup:
                result = driver.execute_case(
                    request, 11, "private input", time.monotonic() + 1, cancel_event,
                )
        self.assertEqual(result.status, "timeout")
        popen.assert_called_once()
        self.assertFalse(popen.call_args.kwargs["shell"])
        self.assertTrue(any("kill" in call.args[0] for call in driver._run_cli.mock_calls))
        cleanup.assert_called_once_with("a" * 64, request.run_id)

    def test_driver_cancellation_before_staging_never_starts_candidate_process(self):
        driver = self.configured_driver()
        request = build_request()
        cancel_event = threading.Event()
        cancel_event.set()
        with patch("ExecutionService.worker.subprocess.Popen") as popen:
            with patch.object(driver, "_remove_owned") as cleanup:
                result = driver.execute_case(
                    request, 11, "private input", time.monotonic() + 10, cancel_event,
                )
        self.assertEqual(result.status, "not_run")
        popen.assert_not_called()
        cleanup.assert_not_called()

    def test_driver_cancellation_during_staging_does_not_start_candidate_process(self):
        driver = self.configured_driver()
        request = build_request()
        cancel_event = threading.Event()

        def cancel_during_stage(command, **kwargs):
            if "exec" in command:
                cancel_event.set()
                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        driver._run_cli.side_effect = cancel_during_stage
        with patch("ExecutionService.worker.subprocess.Popen") as popen:
            with patch.object(driver, "_remove_owned") as cleanup:
                result = driver.execute_case(
                    request, 11, "private input", time.monotonic() + 10, cancel_event,
                )
        self.assertEqual(result.status, "not_run")
        popen.assert_not_called()
        cleanup.assert_called_once_with("a" * 64, request.run_id)

    def test_driver_decodes_bounded_wrapper_output_limit(self):
        class FakeProcess:
            def __init__(self):
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO(output_frame(
                    b"x" * DEFAULT_LIMITS.stdout_case_bytes, stdout_truncated=True,
                ))
                self.stderr = io.BytesIO()
                self.returncode = 0

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                return self.returncode

            def kill(self):
                self.returncode = -9

        driver = self.configured_driver()
        request = build_request()
        with patch("ExecutionService.worker.subprocess.Popen", return_value=FakeProcess()):
            result = driver.execute_case(
                request, 11, "private input", time.monotonic() + 10, threading.Event(),
            )
        self.assertEqual(result.status, "output_limit")
        self.assertTrue(result.stdout_truncated)
        self.assertEqual(len(result.stdout), DEFAULT_LIMITS.stdout_case_bytes)

    def test_cli_failures_never_become_candidate_stderr_for_either_runtime(self):
        class FailedCLI:
            def __init__(self):
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO()
                self.stderr = io.BytesIO(b"Docker TLS /private/controller/key.pem: unauthorized daemon")

            def poll(self):
                return 1

            def wait(self, timeout=None):
                return 1

        for runtime_id in ("python-3.12", "node-22"):
            with self.subTest(runtime=runtime_id):
                driver = self.configured_driver(runtime_id=runtime_id)
                request = build_request(runtime=runtime_id)
                with patch("ExecutionService.worker.subprocess.Popen", return_value=FailedCLI()):
                    with self.assertRaises(WorkerError) as error:
                        driver.execute_case(request, 11, "null\n", time.monotonic() + 10, threading.Event())
                self.assertEqual(error.exception.code, "RUNTIME_UNAVAILABLE")
                self.assertNotIn("private", str(error.exception))
                self.assertNotIn("TLS", str(error.exception))

    def test_malformed_or_overflowing_process_protocol_fails_without_raw_evidence(self):
        class CompletedCLI:
            def __init__(self, payload, diagnostics=b""):
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO(payload)
                self.stderr = io.BytesIO(diagnostics)

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        invalid_frames = [
            (b"Docker daemon error /private/controller/key.pem", b""),
            (b"x" * 65_537, b""),
            (output_frame(), b"diagnostic" * 1_000),
        ]
        for payload, diagnostics in invalid_frames:
            with self.subTest(size=len(payload), diagnostics=len(diagnostics)):
                driver = self.configured_driver()
                request = build_request()
                with patch("ExecutionService.worker.subprocess.Popen", return_value=CompletedCLI(payload, diagnostics)):
                    with self.assertRaises(WorkerError) as error:
                        driver.execute_case(request, 11, "null\n", time.monotonic() + 10, threading.Event())
                self.assertEqual(error.exception.code, "OUTPUT_PROTOCOL_INVALID")
                self.assertEqual(str(error.exception), "Execution output is unavailable")

    def test_protocol_rejects_identity_scores_noncanonical_base64_and_coerced_metadata(self):
        base = json.loads(output_frame())
        variants = [
            {**base, "runId": str(uuid4())}, {**base, "score": 100},
            {**base, "elapsedMs": 1}, {**base, "cleanupState": "complete"},
            {**base, "stdoutBase64": "AB=="}, {**base, "exitCode": True},
            {**base, "stdoutTruncated": 1}, {**base, "protocolVersion": "other"},
            {**base, "stdoutBase64": base64.b64encode(b"x" * 16_385).decode()},
        ]
        for frame in variants:
            with self.subTest(keys=tuple(frame)):
                with self.assertRaises(WorkerError):
                    DockerRuntimeDriver._decode_output_frame(json.dumps(frame).encode(), 11)
        duplicate = output_frame().replace(b'"exitCode":0', b'"exitCode":0,"exitCode":1')
        with self.assertRaises(WorkerError):
            DockerRuntimeDriver._decode_output_frame(duplicate, 11)

    def test_trusted_python_output_wrapper_has_valid_syntax_and_fixed_child_options(self):
        from ExecutionService.worker import _PYTHON_OUTPUT_WRAPPER, _NODE_OUTPUT_WRAPPER

        ast.parse(_PYTHON_OUTPUT_WRAPPER)
        self.assertIn("['/usr/local/bin/python','-E','-s','-S','-B','-u',sys.argv[1]]", _PYTHON_OUTPUT_WRAPPER)
        self.assertIn("shell=False", _PYTHON_OUTPUT_WRAPPER)
        self.assertIn("spawn('/usr/local/bin/node',['--no-addons',process.argv[1]]", _NODE_OUTPUT_WRAPPER)
        self.assertIn("shell:false", _NODE_OUTPUT_WRAPPER)

    def test_driver_does_not_start_process_after_deadline(self):
        driver = self.configured_driver()
        request = build_request()
        with patch("ExecutionService.worker.subprocess.Popen") as popen:
            with patch.object(driver, "_remove_owned") as cleanup:
                result = driver.execute_case(
                    request, 11, "private input", time.monotonic() - 1, threading.Event(),
                )
        self.assertEqual(result.status, "timeout")
        popen.assert_not_called()
        cleanup.assert_not_called()

    def test_create_timeout_attempts_owned_name_recovery(self):
        driver = self.configured_driver(real_create=True)
        request = build_request()
        runtime = driver.gate.runtimes["python-3.12"]
        driver._run_cli.side_effect = WorkerError(
            "RUNTIME_UNAVAILABLE", "Execution runtime is unavailable",
        )
        with patch.object(driver, "_cleanup_named_after_create") as recover:
            with self.assertRaises(WorkerError):
                driver._create(request, 11, "tf-exec-safe", runtime, time.monotonic() + 10)
        recover.assert_called_once_with("tf-exec-safe", request.run_id)

    def test_cancel_checks_container_ownership_before_killing(self):
        driver = self.configured_driver()
        run_id = uuid4()
        driver._active[run_id] = {"a" * 64}
        driver._inspect_owned.side_effect = WorkerError(
            "CONTAINER_OWNERSHIP_MISMATCH", "Execution container ownership check failed",
        )
        with self.assertRaises(WorkerError):
            driver.cancel(run_id)
        driver._inspect_owned.assert_called_once_with("a" * 64, run_id)
        driver._run_cli.assert_not_called()

    def test_cancel_tolerates_container_exiting_before_or_during_kill(self):
        for already_stopped in (True, False):
            with self.subTest(already_stopped=already_stopped):
                driver = self.configured_driver()
                run_id = uuid4()
                driver._active[run_id] = {"a" * 64}
                driver._inspect_owned.side_effect = (
                    [{"State": {"Running": False}}]
                    if already_stopped
                    else [{"State": {"Running": True}}, {"State": {"Running": False}}]
                )
                driver._run_cli.return_value.returncode = 1
                driver.cancel(run_id)
                self.assertEqual(driver._run_cli.call_count, 0 if already_stopped else 1)


if __name__ == "__main__":
    unittest.main()
