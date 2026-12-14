"""Pure policy tests: no Docker, process execution, or candidate evaluation."""

from dataclasses import FrozenInstanceError
import os
import unittest
from unittest.mock import patch

from ExecutionService.runtime_policy import (
    CONTRACT_VERSION,
    DEFAULT_LIMITS,
    RUNTIME_POLICY_VERSION,
    PolicyError,
    RuntimePolicy,
    get_runtime_spec,
    validate_entrypoint,
)


PYTHON_IMAGE = "ghcr.io/talentforge/python-executor@sha256:" + "a" * 64
NODE_IMAGE = "ghcr.io/talentforge/node-executor@sha256:" + "b" * 64


class RuntimePolicyTests(unittest.TestCase):
    def test_only_exact_runtime_identifiers_are_supported(self):
        self.assertEqual(get_runtime_spec("python-3.12").language, "python")
        self.assertEqual(get_runtime_spec("node-22").language, "javascript")
        for identifier in ("python", "node", "javascript", "python:3.12-alpine", "node-22 ",
                           "PYTHON-3.12", "--privileged", "", None, True, []):
            with self.subTest(identifier=identifier), self.assertRaises(PolicyError) as error:
                get_runtime_spec(identifier)
            self.assertEqual(error.exception.code, "unsupported_runtime")

    def test_fixed_commands_and_configuration_names(self):
        python = get_runtime_spec("python-3.12")
        node = get_runtime_spec("node-22")
        self.assertEqual(python.executable, "/usr/local/bin/python")
        self.assertEqual(python.fixed_args, ("-E", "-s", "-S", "-B", "-u"))
        self.assertEqual(python.image_env, "EXECUTION_PYTHON_IMAGE")
        self.assertEqual(node.executable, "/usr/local/bin/node")
        self.assertEqual(node.fixed_args, ("--no-addons",))
        self.assertEqual(node.image_env, "EXECUTION_NODE_IMAGE")

    def test_supported_entrypoint_extensions(self):
        validate_entrypoint(get_runtime_spec("python-3.12"), "src/main.py")
        for path in ("main.js", "src/main.mjs", "main.cjs"):
            validate_entrypoint(get_runtime_spec("node-22"), path)

    def test_runtime_entrypoint_mismatches_are_rejected(self):
        for runtime, path in (("python-3.12", "main.js"), ("node-22", "main.py"),
                              ("node-22", "main.ts"), ("python-3.12", "main.PY"),
                              ("python-3.12", "main.py.sh"), ("node-22", "main"),
                              ("python-3.12", None)):
            with self.subTest(runtime=runtime, path=path), self.assertRaises(PolicyError) as error:
                validate_entrypoint(get_runtime_spec(runtime), path)
            self.assertEqual(error.exception.code, "unsupported_entrypoint")

    def test_pinned_images_resolve_to_their_runtime(self):
        policy = RuntimePolicy.from_environment({
            "EXECUTION_PYTHON_IMAGE": PYTHON_IMAGE,
            "EXECUTION_NODE_IMAGE": NODE_IMAGE,
        })
        bound = policy.resolve("python-3.12")
        self.assertIs(bound.spec, get_runtime_spec("python-3.12"))
        self.assertEqual(bound.image, PYTHON_IMAGE)
        self.assertEqual(policy.resolve("node-22").image, NODE_IMAGE)

    def test_explicit_registry_digest_forms(self):
        for repository in ("docker.io/library/python", "registry.example:5000/tf/python_runner",
                           "localhost:5000/tf/node", "registry:5000/node", "localhost/node"):
            image = repository + "@sha256:" + "c" * 64
            with self.subTest(repository=repository):
                policy = RuntimePolicy.from_environment({"EXECUTION_PYTHON_IMAGE": image})
                self.assertEqual(policy.resolve("python-3.12").image, image)

    def test_missing_runtime_bindings_fail_only_when_resolved(self):
        policy = RuntimePolicy.from_environment({"EXECUTION_PYTHON_IMAGE": PYTHON_IMAGE})
        self.assertEqual(policy.resolve("python-3.12").image, PYTHON_IMAGE)
        with self.assertRaises(PolicyError) as error:
            policy.resolve("node-22")
        self.assertEqual(error.exception.code, "runtime_image_unconfigured")

    def test_unselected_invalid_binding_does_not_block_configured_runtime(self):
        policy = RuntimePolicy.from_environment({
            "EXECUTION_PYTHON_IMAGE": PYTHON_IMAGE,
            "EXECUTION_NODE_IMAGE": "node:22-alpine",
        })
        self.assertEqual(policy.resolve("python-3.12").image, PYTHON_IMAGE)
        with self.assertRaises(PolicyError) as error:
            policy.resolve("node-22")
        self.assertEqual(error.exception.code, "runtime_image_invalid")

    def test_image_tags_unqualified_names_and_malformed_digests_fail_closed(self):
        suffix = "@sha256:" + "a" * 64
        invalid = (
            "python:3.12-alpine", "python" + suffix, "library/python" + suffix,
            "ghcr.io/tf/python:latest" + suffix, "ghcr.io/tf/python@sha256:" + "a" * 63,
            "ghcr.io/tf/python@sha256:" + "A" * 64,
            "ghcr.io/tf/python@sha512:" + "a" * 64,
            "ghcr.io/tf/python@sha256:" + "z" * 64,
            PYTHON_IMAGE + "\n", " " + PYTHON_IMAGE, PYTHON_IMAGE + " --privileged",
            "https://ghcr.io/tf/python" + suffix, "ghcr.io//python" + suffix,
            "ghcr.io/tf/../python" + suffix, "ghcr.io/Tf/python" + suffix,
            "ghcr.io/tf/python" + suffix + suffix, "ghcr.io/tf/python@sha256:$(secret)",
            "registry.example:0/tf/python" + suffix, "registry.example:65536/tf/python" + suffix,
            "registry.example:port/tf/python" + suffix,
            "-registry.example/tf/python" + suffix, "registry.example./tf/python" + suffix,
            "ghcr.io/tf/pyth\u043en" + suffix, "[::1]:5000/tf/python" + suffix,
            "ghcr.io/tf/" + "p" * 256 + suffix, 42, False, {},
        )
        for image in invalid:
            with self.subTest(image=image):
                policy = RuntimePolicy.from_environment({"EXECUTION_PYTHON_IMAGE": image})
                with self.assertRaises(PolicyError) as error:
                    policy.resolve("python-3.12")
                self.assertEqual(error.exception.code, "runtime_image_invalid")

    def test_no_defaults_or_legacy_image_fallback(self):
        for bindings in ({}, {"WORKSPACE_IMAGE": PYTHON_IMAGE}, {"EXECUTION_PYTHON_IMAGE": ""}):
            policy = RuntimePolicy.from_environment(bindings)
            with self.subTest(bindings=bindings), self.assertRaises(PolicyError) as error:
                policy.resolve("python-3.12")
            self.assertEqual(error.exception.code, "runtime_image_unconfigured")

    def test_environment_is_snapshotted_without_import_time_configuration(self):
        with patch.dict(os.environ, {"EXECUTION_PYTHON_IMAGE": PYTHON_IMAGE}, clear=True):
            policy = RuntimePolicy.from_environment()
            os.environ["EXECUTION_PYTHON_IMAGE"] = "untrusted:latest"
            self.assertEqual(policy.resolve("python-3.12").image, PYTHON_IMAGE)

    def test_supplied_mapping_is_copied(self):
        bindings = {"EXECUTION_PYTHON_IMAGE": PYTHON_IMAGE}
        policy = RuntimePolicy.from_environment(bindings)
        bindings["EXECUTION_PYTHON_IMAGE"] = "untrusted:latest"
        self.assertEqual(policy.resolve("python-3.12").image, PYTHON_IMAGE)

    def test_safe_errors_do_not_disclose_invalid_values(self):
        secret = "do-not-echo-this-secret"
        with self.assertRaises(PolicyError) as image_error:
            RuntimePolicy.from_environment({"EXECUTION_NODE_IMAGE": secret}).resolve("node-22")
        with self.assertRaises(PolicyError) as runtime_error:
            get_runtime_spec(secret)
        for error in (image_error.exception, runtime_error.exception):
            self.assertIsInstance(error, ValueError)
            self.assertEqual(str(error), error.message)
            self.assertNotIn(secret, str(error))
            self.assertNotIn(secret, error.code)

    def test_specs_bindings_and_limits_are_immutable(self):
        spec = get_runtime_spec("python-3.12")
        bound = RuntimePolicy.from_environment({"EXECUTION_PYTHON_IMAGE": PYTHON_IMAGE}).resolve(spec.identifier)
        with self.assertRaises(FrozenInstanceError):
            spec.executable = "/bin/sh"
        with self.assertRaises(FrozenInstanceError):
            bound.image = "untrusted:latest"
        with self.assertRaises(FrozenInstanceError):
            DEFAULT_LIMITS.memory_limit_mb = 4096

    def test_approved_limits_and_versions(self):
        self.assertEqual(CONTRACT_VERSION, "talentforge-execution-v2")
        self.assertEqual(RUNTIME_POLICY_VERSION, "runtime-policy-v1")
        expected = {
            "source_files": 100, "per_file_utf8_bytes": 100_000,
            "source_utf8_bytes": 1_000_000, "public_body_bytes": 2_000_000,
            "internal_body_bytes": 4_000_000, "tests": 50,
            "stdin_case_bytes": 16_384, "stdin_total_bytes": 262_144,
            "expected_output_case_bytes": 16_384, "stdout_case_bytes": 16_384,
            "stderr_case_bytes": 16_384, "captured_total_bytes": 262_144,
            "public_stdout_bytes": 65_536, "public_stderr_bytes": 65_536,
            "internal_response_bytes": 2_000_000, "default_run_seconds": 30,
            "max_run_seconds": 300, "max_concurrent_runs": 2, "max_workspaces": 20,
            "memory_limit_mb": 256, "cpus": 0.5, "pids_limit": 64,
            "workspace_tmpfs_mb": 64, "tmp_tmpfs_mb": 16,
            "keeper_uid": 65_533, "keeper_gid": 65_533,
            "candidate_uid": 65_534, "candidate_gid": 65_534,
        }
        for field, value in expected.items():
            with self.subTest(field=field):
                self.assertEqual(getattr(DEFAULT_LIMITS, field), value)


if __name__ == "__main__":
    unittest.main()
