"""Opt-in destructive-to-owned-test-containers acceptance, never ordinary CI.

The live class is skipped before any Docker call unless two explicit approvals
are present. Its read-only preflight must then establish the independently
recorded daemon identity and required capabilities before a container is created.
All programs below are controlled fixtures; never substitute candidate source.
"""

import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from ExecutionService.runtime_policy import DEFAULT_LIMITS, RuntimePolicy
from ExecutionService.tests.test_worker import build_request
from ExecutionService.worker import (
    CONTAINER_LABEL, RUN_LABEL, DockerRuntimeDriver, ExecutionGate,
    ExecutionWorker, JobStore,
)


def _inspect_json(driver, *arguments):
    result = driver._run_cli(driver._command(*arguments), timeout=20)
    if result.returncode or len(result.stdout) > 1_000_000:
        raise RuntimeError("Dedicated-host read-only inspection failed")
    try:
        return json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise RuntimeError("Dedicated-host inspection returned invalid metadata") from None


def verify_dedicated_host(environment=None, *, inspect=None):
    """Fail closed; no write operation is available through this preflight."""
    env = os.environ if environment is None else environment
    if (
        env.get("RUN_DEDICATED_EXECUTION_TESTS") != "1"
        or env.get("EXECUTION_ACCEPTANCE_APPROVED") != "true"
    ):
        raise unittest.SkipTest("Dedicated-host acceptance is not independently approved")
    if sys.platform != "linux":
        raise RuntimeError("Live acceptance requires the restricted dedicated Linux runner")
    expected_id = env.get("EXPECTED_DOCKER_ID", "").strip()
    if not expected_id:
        raise RuntimeError("An independently recorded dedicated daemon ID is required")
    gate = ExecutionGate.from_environment(env)
    if not gate.enabled:
        raise RuntimeError("Verified remote mTLS host and both reviewed image digests are required")
    if not all(Path(path).is_absolute() for path in (gate.tls_ca, gate.tls_cert, gate.tls_key)):
        raise RuntimeError("Preprovision absolute read-only mTLS certificate paths on the runner")
    driver = DockerRuntimeDriver(gate)
    reader = inspect if inspect is not None else lambda *args: _inspect_json(driver, *args)
    info = reader("info", "--format", "{{json .}}")
    if not isinstance(info, dict) or info.get("ID") != expected_id:
        raise RuntimeError("Dedicated daemon identity did not match")
    if (
        info.get("OSType") != "linux"
        or str(info.get("CgroupVersion")) != "2"
        or "docker desktop" in str(info.get("OperatingSystem", "")).lower()
        or any("com.docker.desktop" in str(label) for label in info.get("Labels", []))
    ):
        raise RuntimeError("Docker Desktop is forbidden; a dedicated Linux cgroup v2 daemon is required")
    if info.get("Containers") != 0:
        raise RuntimeError("Acceptance requires a disposable dedicated daemon with no existing containers")
    for feature in ("MemoryLimit", "SwapLimit", "PidsLimit", "CpuCfsQuota"):
        if info.get(feature) is not True:
            raise RuntimeError("A required Docker resource-control capability is unavailable")
    if not any(
        str(option).startswith("name=seccomp") and "unconfined" not in str(option)
        for option in info.get("SecurityOptions", [])
    ):
        raise RuntimeError("The dedicated daemon must support an enforced seccomp profile")
    for runtime in gate.runtimes.values():
        images = reader("image", "inspect", runtime.image)
        if (
            not isinstance(images, list) or len(images) != 1
            or images[0].get("Os") != "linux"
            or runtime.image not in images[0].get("RepoDigests", [])
            or images[0].get("Config", {}).get("Volumes")
        ):
            raise RuntimeError("Reviewed Linux runtime digests must be preloaded without implicit volumes")
    return gate


class DedicatedHostGuardTests(unittest.TestCase):
    """Always safe: these tests mock all daemon access and never create one."""

    def setUp(self):
        self.env = {
            "RUN_DEDICATED_EXECUTION_TESTS": "1",
            "EXECUTION_ACCEPTANCE_APPROVED": "true",
            "EXPECTED_DOCKER_ID": "independently-recorded-unit-fixture",
        }
        runtimes = RuntimePolicy({
            "python-3.12": "registry.invalid/tf/python@sha256:" + "a" * 64,
            "node-22": "registry.invalid/tf/node@sha256:" + "b" * 64,
        })
        self.gate = ExecutionGate(
            True, "tcp://executor.invalid:2376",
            *(str(Path.cwd() / "certificates" / name) for name in ("ca.pem", "cert.pem", "key.pem")),
            {name: runtimes.resolve(name) for name in ("python-3.12", "node-22")},
        )
        self.info = {
            "ID": self.env["EXPECTED_DOCKER_ID"], "OSType": "linux", "CgroupVersion": "2",
            "OperatingSystem": "Dedicated Linux fixture", "Containers": 0, "Labels": [],
            "MemoryLimit": True, "SwapLimit": True, "PidsLimit": True, "CpuCfsQuota": True,
            "SecurityOptions": ["name=seccomp,profile=builtin"],
        }

    def reader(self, *arguments):
        if arguments[0] == "info":
            return self.info
        return [{"Os": "linux", "RepoDigests": [arguments[-1]], "Config": {}}]

    def verify(self, *, reader=None, gate=None):
        with patch("ExecutionService.tests.test_dedicated_host.sys.platform", "linux"), \
             patch.object(ExecutionGate, "from_environment", return_value=self.gate if gate is None else gate), \
             patch.object(DockerRuntimeDriver, "_run_cli") as cli:
            result = verify_dedicated_host(self.env, inspect=reader or self.reader)
        cli.assert_not_called()
        return result

    def test_both_opt_ins_are_required_before_any_gate_or_docker_access(self):
        for environment in ({}, {"RUN_DEDICATED_EXECUTION_TESTS": "1"}, {"EXECUTION_ACCEPTANCE_APPROVED": "true"}):
            with self.subTest(environment=environment), \
                 patch.object(ExecutionGate, "from_environment") as gate, \
                 patch.object(DockerRuntimeDriver, "_run_cli") as cli:
                with self.assertRaises(unittest.SkipTest):
                    verify_dedicated_host(environment)
                gate.assert_not_called()
                cli.assert_not_called()

    def test_missing_expected_identity_or_unverified_gate_fails_closed(self):
        self.env["EXPECTED_DOCKER_ID"] = ""
        with self.assertRaisesRegex(RuntimeError, "independently recorded"):
            self.verify()
        self.env["EXPECTED_DOCKER_ID"] = self.info["ID"]
        with self.assertRaisesRegex(RuntimeError, "remote mTLS"):
            self.verify(gate=ExecutionGate(False))

    def test_identity_mismatch_stops_at_read_only_info(self):
        self.info["ID"] = "a-different-daemon"
        reader = Mock(side_effect=self.reader)
        with self.assertRaisesRegex(RuntimeError, "identity"):
            self.verify(reader=reader)
        reader.assert_called_once_with("info", "--format", "{{json .}}")

    def test_desktop_or_existing_containers_are_rejected(self):
        self.info["OperatingSystem"] = "Docker Desktop"
        with self.assertRaisesRegex(RuntimeError, "Desktop"):
            self.verify()
        self.info["OperatingSystem"] = "Linux"
        self.info["Containers"] = 1
        with self.assertRaisesRegex(RuntimeError, "no existing containers"):
            self.verify()

    def test_missing_resource_or_seccomp_controls_are_rejected(self):
        self.info["PidsLimit"] = False
        with self.assertRaisesRegex(RuntimeError, "resource-control"):
            self.verify()
        self.info["PidsLimit"] = True
        self.info["SecurityOptions"] = []
        with self.assertRaisesRegex(RuntimeError, "seccomp"):
            self.verify()

    def test_missing_digest_or_implicit_volume_fails_before_container_creation(self):
        for metadata in (
            {"Os": "linux", "RepoDigests": [], "Config": {}},
            {"Os": "linux", "RepoDigests": [self.gate.runtimes["python-3.12"].image], "Config": {"Volumes": {"/data": {}}}},
        ):
            with self.subTest(metadata=metadata):
                reader = lambda *args: self.info if args[0] == "info" else [metadata]
                with self.assertRaisesRegex(RuntimeError, "preloaded"):
                    self.verify(reader=reader)

    def test_matching_read_only_preflight_returns_gate_without_execution(self):
        self.assertEqual(self.verify(), self.gate)


class _AuditedDriver(DockerRuntimeDriver):
    def __init__(self, gate):
        super().__init__(gate)
        self.created = []

    def _create(self, request, test_case_id, name, runtime, deadline):
        identifier = super()._create(request, test_case_id, name, runtime, deadline)
        self.created.append((identifier, self._inspect_owned(identifier, request.run_id)))
        return identifier


class DedicatedHostAcceptanceTests(unittest.TestCase):
    """Never run until isolated-host and runtime provenance reviews authorize it."""

    @classmethod
    def setUpClass(cls):
        cls.gate = verify_dedicated_host()

    def setUp(self):
        self.driver = _AuditedDriver(self.gate)
        self.directory = tempfile.TemporaryDirectory(prefix="tf-acceptance-")
        self.worker = ExecutionWorker(JobStore(Path(self.directory.name, "jobs.sqlite3")), self.driver)
        self.run_ids = []
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(self.cleanup_owned_tests)

    def cleanup_owned_tests(self):
        for run_id in self.run_ids:
            self.driver.cleanup_run(run_id)
            result = self.driver._run_cli(self.driver._command(
                "ps", "-aq", "--filter", f"label={CONTAINER_LABEL}=case",
                "--filter", f"label={RUN_LABEL}={run_id}",
            ))
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout.strip(), b"", "An owned acceptance container remains")

    def request(self, runtime, source, *, tests=None, purpose="preview", additional_files=()):
        request = build_request(
            runtime=runtime,
            files=[{"path": "main.py" if runtime == "python-3.12" else "main.js", "content": source}, *additional_files],
            tests=tests, purpose=purpose,
        )
        self.run_ids.append(request.run_id)
        return request

    def assert_sandbox(self, inspected):
        host = inspected["HostConfig"]
        self.assertEqual(inspected["Config"]["User"], "65533:65533")
        self.assertEqual(host["NetworkMode"], "none")
        self.assertTrue(host["ReadonlyRootfs"])
        self.assertEqual(host["Memory"], 256 * 1024 * 1024)
        self.assertEqual(host["MemorySwap"], 256 * 1024 * 1024)
        self.assertEqual(host["NanoCpus"], 500_000_000)
        self.assertEqual(host["PidsLimit"], 64)
        self.assertEqual(host["CapDrop"], ["ALL"])
        self.assertFalse(host["Privileged"])
        self.assertFalse(host.get("Binds"))
        self.assertFalse(host.get("VolumesFrom"))
        self.assertEqual(host["LogConfig"]["Type"], "none")
        self.assertIn("no-new-privileges", ",".join(host["SecurityOpt"]))
        self.assertIn("seccomp=builtin", host["SecurityOpt"])
        for mount in ("/workspace", "/tmp"):
            for restriction in ("nosuid", "nodev", "noexec", "uid=65534", "mode=700"):
                self.assertIn(restriction, host["Tmpfs"][mount])

    def test_python_and_node_execute_staged_input_under_candidate_identity(self):
        sources = {
            "python-3.12": "import json,os,sys\nprint(json.dumps({'sum':sum(json.load(sys.stdin)),'uid':os.getuid(),'runtime':list(sys.version_info[:2])}))\n",
            "node-22": "const fs=require('node:fs');const values=JSON.parse(fs.readFileSync(0,'utf8'));console.log(JSON.stringify({sum:values.reduce((a,b)=>a+b,0),uid:process.getuid(),runtime:process.versions.node.split('.').slice(0,1).map(Number)}));\n",
        }
        for runtime, source in sources.items():
            with self.subTest(runtime=runtime):
                request = self.request(runtime, source, tests=[{
                    "testCaseId": 11, "visibility": "public", "stdin": "[2,3]\n", "timeoutSeconds": 10,
                }])
                result = self.worker.execute(request)
                self.assertEqual(result.outcome, "completed")
                output = json.loads(base64.b64decode(result.case_observations[0].stdout_base64))
                self.assertEqual(output["sum"], 5)
                self.assertEqual(output["uid"], DEFAULT_LIMITS.candidate_uid)
                self.assertEqual(output["runtime"], [3, 12] if runtime == "python-3.12" else [22])
                self.assert_sandbox(self.driver.created[-1][1])

    def test_both_runtimes_stop_at_case_deadline(self):
        for runtime, source in (("python-3.12", "while True: pass\n"), ("node-22", "while(true) {}\n")):
            with self.subTest(runtime=runtime):
                request = self.request(runtime, source, tests=[{
                    "testCaseId": 11, "visibility": "public", "stdin": "null\n", "timeoutSeconds": 3,
                }])
                started = time.monotonic()
                result = self.worker.execute(request)
                self.assertEqual(result.case_observations[0].process_status, "timeout")
                self.assertLess(time.monotonic() - started, 15)
                self.assertEqual(result.cleanup_state, "complete")

    def test_output_flood_is_bounded_and_cleaned(self):
        request = self.request("python-3.12", "import os\nwhile True: os.write(1,b'x'*8192)\n")
        result = self.worker.execute(request)
        case = result.case_observations[0]
        self.assertEqual(case.process_status, "output_limit")
        self.assertTrue(case.stdout_truncated)
        self.assertLessEqual(len(base64.b64decode(case.stdout_base64)), DEFAULT_LIMITS.stdout_case_bytes)
        self.assertEqual(result.cleanup_state, "complete")

    def test_public_and_hidden_cases_receive_fresh_filesystems(self):
        source = "from pathlib import Path\np=Path('/workspace/marker')\nprint('reused' if p.exists() else 'fresh')\np.write_text('fixture')\n"
        request = self.request("python-3.12", source, purpose="task_submission", tests=[
            {"testCaseId": number, "visibility": visibility, "stdin": "null\n", "timeoutSeconds": 5}
            for number, visibility in ((11, "public"), (12, "hidden"))
        ])
        result = self.worker.execute(request)
        self.assertEqual(result.outcome, "completed")
        self.assertEqual([base64.b64decode(case.stdout_base64) for case in result.case_observations], [b"fresh\n", b"fresh\n"])
        self.assertEqual(len(self.driver.created), 2)
        other = self.request("python-3.12", source)
        self.assertNotEqual(other.workspace_id, request.workspace_id)
        separate = self.worker.execute(other)
        self.assertEqual(base64.b64decode(separate.case_observations[0].stdout_base64), b"fresh\n")

    def test_cancellation_stops_a_running_preview_and_confirms_cleanup(self):
        request = self.request("python-3.12", "import time\ntime.sleep(60)\n", tests=[{
            "testCaseId": 11, "visibility": "public", "stdin": "null\n", "timeoutSeconds": 20,
        }])
        self.worker.submit(request)
        running = False
        until = time.monotonic() + 10
        while time.monotonic() < until:
            if self.driver.created:
                identifier = self.driver.created[0][0]
                processes = self.driver._run_cli(self.driver._command("top", identifier, "-eo", "args"))
                child_command = b"/usr/local/bin/python -E -s -S -B -u /workspace/main.py"
                if processes.returncode == 0 and child_command in processes.stdout:
                    running = True
                    break
            time.sleep(0.05)
        self.assertTrue(self.worker.cancel(request.run_id, request.workspace_id))
        until = time.monotonic() + 15
        while time.monotonic() < until:
            result = self.worker.observe(request.run_id, request.workspace_id)
            if result.execution_state == "finished":
                break
            time.sleep(0.05)
        self.assertTrue(running, "The controlled candidate fixture did not start before cancellation")
        self.assertEqual((result.outcome, result.cleanup_state), ("cancelled", "complete"))

    def test_keeper_deadline_terminates_detached_process_without_controller_polling(self):
        request = self.request("python-3.12", "# Controlled detached-process acceptance fixture\n")
        runtime = self.gate.runtimes[request.runtime]
        deadline = time.monotonic() + 4
        identifier = self.driver._create(
            request, 11, self.driver._safe_container_name(request.run_id, 11), runtime, deadline,
        )
        started = self.driver._run_cli(self.driver._command("start", identifier))
        self.assertEqual(started.returncode, 0)
        detached = self.driver._run_cli(self.driver._command(
            "exec", "-d", "--user", "65534:65534", identifier, runtime.spec.executable,
            *runtime.spec.fixed_args, "-c", "import time; time.sleep(60)",
        ))
        self.assertEqual(detached.returncode, 0)
        # 'wait' only observes termination; no controller timer or kill is active.
        waited = self.driver._run_cli(self.driver._command("wait", identifier), timeout=12)
        self.assertEqual(waited.returncode, 0)
        self.assertFalse(self.driver._inspect_owned(identifier, request.run_id)["State"]["Running"])
        self.assertLess(time.monotonic(), deadline + 10)

    def test_multifile_imports_work_in_both_runtimes(self):
        fixtures = (
            ("python-3.12", "from helper import value\nprint(value)\n", "helper.py", "value=42\n"),
            ("node-22", "console.log(require('./helper.js').value)\n", "helper.js", "exports.value=42;\n"),
        )
        for runtime, source, path, helper in fixtures:
            with self.subTest(runtime=runtime):
                result = self.worker.execute(self.request(runtime, source, additional_files=[{"path": path, "content": helper}]))
                self.assertEqual(result.outcome, "completed")
                self.assertEqual(base64.b64decode(result.case_observations[0].stdout_base64), b"42\n")

    def test_syntax_and_runtime_errors_are_observations_with_cleanup(self):
        for runtime, source in (
            ("python-3.12", "def broken(:\n"), ("python-3.12", "raise RuntimeError('fixture')\n"),
            ("node-22", "const broken = ;\n"), ("node-22", "throw new Error('fixture');\n"),
        ):
            with self.subTest(runtime=runtime, source=source):
                result = self.worker.execute(self.request(runtime, source))
                case = result.case_observations[0]
                self.assertIn(case.process_status, ("compilation_error", "runtime_error"))
                self.assertNotEqual(case.exit_code, 0)
                self.assertTrue(base64.b64decode(case.stderr_base64))
                self.assertEqual(result.cleanup_state, "complete")

    def test_network_root_filesystem_and_executable_tmpfs_are_denied(self):
        source = """import json,os,socket,subprocess
checks={}
try:
    with socket.create_connection(('192.0.2.1',80),timeout=0.3): pass
    checks['network']=False
except OSError: checks['network']=True
try:
    open('/talentforge-forbidden','w').close()
    checks['root_write']=False
except OSError: checks['root_write']=True
path='/workspace/executable-fixture'
with open(path,'w') as handle: handle.write('#!/bin/sh\\nexit 0\\n')
os.chmod(path,0o700)
try:
    subprocess.run([path],check=False,timeout=1)
    checks['tmpfs_noexec']=False
except PermissionError: checks['tmpfs_noexec']=True
checks['no_socket']=not os.path.exists('/var/run/docker.sock')
checks['no_host_certificates']=not os.path.exists('/certificates/key.pem')
print(json.dumps(checks))
"""
        result = self.worker.execute(self.request("python-3.12", source))
        checks = json.loads(base64.b64decode(result.case_observations[0].stdout_base64))
        self.assertEqual(checks, {name: True for name in (
            "network", "root_write", "tmpfs_noexec", "no_socket", "no_host_certificates",
        )})

    def test_memory_ceiling_and_cpu_quota_are_visible_and_effective(self):
        # The allocation is bounded, not an unbounded memory bomb. A killed child
        # may be reported as runtime_error; it must never allocate past 256 MiB.
        source = """import json,time
from pathlib import Path
print(json.dumps({'memory':Path('/sys/fs/cgroup/memory.max').read_text().strip(),'cpu':Path('/sys/fs/cgroup/cpu.max').read_text().strip()}),flush=True)
started=time.monotonic(); cpu=time.process_time()
while time.monotonic()-started < 2: pass
print(json.dumps({'wall':time.monotonic()-started,'cpu':time.process_time()-cpu}),flush=True)
data=bytearray(300*1024*1024)
print('allocation-exceeded-policy',flush=True)
"""
        result = self.worker.execute(self.request("python-3.12", source, tests=[{
            "testCaseId": 11, "visibility": "public", "stdin": "null\n", "timeoutSeconds": 10,
        }]))
        case = result.case_observations[0]
        output = base64.b64decode(case.stdout_base64).decode()
        limits, usage = (json.loads(line) for line in output.splitlines()[:2])
        self.assertEqual(int(limits["memory"]), 256 * 1024 * 1024)
        quota, period = map(int, limits["cpu"].split())
        self.assertAlmostEqual(quota / period, 0.5)
        self.assertLess(usage["cpu"], usage["wall"] * 0.8 + 0.1)
        self.assertNotIn("allocation-exceeded-policy", output)
        self.assertIn(case.process_status, ("memory_limit", "runtime_error"))
        self.assertEqual(result.cleanup_state, "complete")

    def test_pid_limit_denies_a_bounded_number_of_forks(self):
        source = """import errno,json,os,signal,time
children=[]; blocked=False
try:
    for number in range(80):
        try: child=os.fork()
        except OSError as error:
            if error.errno != errno.EAGAIN: raise
            blocked=True; break
        if child == 0:
            time.sleep(3); os._exit(0)
        children.append(child)
finally:
    for child in children:
        try: os.kill(child,signal.SIGKILL)
        except ProcessLookupError: pass
    for child in children: os.waitpid(child,0)
print(json.dumps({'blocked':blocked,'children':len(children)}))
"""
        result = self.worker.execute(self.request("python-3.12", source))
        output = json.loads(base64.b64decode(result.case_observations[0].stdout_base64))
        self.assertTrue(output["blocked"])
        self.assertGreater(output["children"], 0)
        self.assertLess(output["children"], DEFAULT_LIMITS.pids_limit)
        self.assertEqual(result.cleanup_state, "complete")

    def test_reopened_job_store_recovers_owned_orphan_without_reexecuting_source(self):
        request = self.request("python-3.12", "# Never dispatched during restart recovery\n")
        self.worker.store.claim(request)
        runtime = self.gate.runtimes[request.runtime]
        identifier = self.driver._create(request, 11, self.driver._safe_container_name(request.run_id, 11), runtime, time.monotonic() + 10)
        started = self.driver._run_cli(self.driver._command("start", identifier))
        self.assertEqual(started.returncode, 0)
        reopened = JobStore(self.worker.store.path)
        new_driver = DockerRuntimeDriver(self.gate)
        reopened.recover_interrupted(new_driver)
        result = reopened.get(request.run_id, request.workspace_id)
        self.assertEqual((result.outcome, result.cleanup_state), ("unavailable", "complete"))
        self.assertEqual(result.case_observations, ())


if __name__ == "__main__":
    unittest.main()
