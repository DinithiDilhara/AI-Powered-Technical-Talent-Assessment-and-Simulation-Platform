import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from deployment.deploy_backend import BackendDeployment, DeploymentError, Settings


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.env_file = Path(self.directory.name, 'production.env')
        self.env_file.write_text('DATABASE_URL=private-test-fixture', encoding='utf-8')
        self.settings = Settings(
            'registry.invalid/team/backend@sha256:' + 'a' * 64,
            'registry.invalid/team/backend@sha256:' + 'b' * 64,
            'registry.invalid/team/backend', 'c' * 40, 'approved-application-id',
            'existing-project', str(self.env_file), False,
        )
        self.deployment = BackendDeployment(self.settings)

    def test_missing_approval_stops_before_any_daemon_access(self):
        approved = {
            'MEMBER4_DEPLOY_ENABLED': 'true', 'MEMBER4_MIGRATION_APPROVED': 'true',
            'GITHUB_REF': 'refs/heads/development',
        }
        for missing in approved:
            with self.subTest(missing=missing), patch.dict(os.environ, {k: v for k, v in approved.items() if k != missing}, clear=True), patch('subprocess.run') as run:
                with self.assertRaises(DeploymentError):
                    Settings.from_environment()
                run.assert_not_called()

    def validate(self, settings):
        metadata = Mock(st_uid=42, st_mode=0o100600)
        with patch('deployment.deploy_backend.sys.platform', 'linux'), patch('os.geteuid', create=True, return_value=42), patch.object(Path, 'stat', return_value=metadata):
            settings.validate()

    def test_tags_foreign_repositories_equal_releases_and_invalid_project_are_rejected(self):
        for values in (
            {'image': 'registry.invalid/team/backend:latest'},
            {'previous': 'other.invalid/team/backend@sha256:' + 'b' * 64},
            {'previous': self.settings.image}, {'project': '--other-project'},
            {'revision': 'latest'}, {'env_file': 'relative.env'}, {'daemon_id': ''},
        ):
            with self.subTest(values=values), self.assertRaises(DeploymentError):
                self.validate(replace(self.settings, **values))

    def test_approved_settings_are_valid(self):
        self.validate(self.settings)

    def test_secret_file_ownership_and_permissions_are_required(self):
        for mode, uid in ((0o100644, 42), (0o100600, 43)):
            metadata = Mock(st_uid=uid, st_mode=mode)
            with patch('deployment.deploy_backend.sys.platform', 'linux'), patch('os.geteuid', create=True, return_value=42), patch.object(Path, 'stat', return_value=metadata), self.assertRaises(DeploymentError):
                self.settings.validate()

    def configure_preflight(self, *, info=None, config=None, current=None):
        self.deployment.compose = Mock(side_effect=[
            json.dumps(config or {'services': {'backend': {'image': self.settings.image, 'environment': {}}}}).encode(),
            b'd' * 64,
        ])
        self.deployment.read = Mock(side_effect=[
            info or {'ID': self.settings.daemon_id, 'OSType': 'linux', 'OperatingSystem': 'Linux'},
            [current or {'Image': 'previous-id', 'State': {'Running': True}}],
            [{'Id': 'previous-id', 'RepoDigests': [self.settings.previous]}],
        ])

    def test_desktop_and_wrong_daemon_stop_before_compose(self):
        for info in (
            {'ID': self.settings.daemon_id, 'OSType': 'linux', 'OperatingSystem': 'Docker Desktop'},
            {'ID': 'wrong', 'OSType': 'linux', 'OperatingSystem': 'Linux'},
        ):
            self.configure_preflight(info=info)
            with patch.object(Settings, 'validate'), self.assertRaises(DeploymentError):
                self.deployment.preflight()
            self.deployment.compose.assert_not_called()

    def test_execution_integration_or_foreign_service_configuration_is_rejected(self):
        for services in (
            {'backend': {'image': self.settings.image, 'environment': {'EXECUTION_SERVICE_URL': 'https://private'}}},
            {'backend': {'image': self.settings.image, 'environment': {'EXECUTION_SERVICE_TOKEN': 'private-token'}}},
            {'backend': {'image': self.settings.image}, 'execution-service': {}},
        ):
            self.configure_preflight(config={'services': services})
            with patch.object(Settings, 'validate'), self.assertRaises(DeploymentError):
                self.deployment.preflight()
            self.assertEqual(self.deployment.read.call_count, 1)

    def test_current_release_must_match_the_approved_rollback(self):
        self.configure_preflight(current={'Image': 'unapproved-id', 'State': {'Running': True}})
        with patch.object(Settings, 'validate'), self.assertRaises(DeploymentError):
            self.deployment.preflight()

    def test_read_only_plan_never_pulls_or_rolls_out(self):
        self.configure_preflight()
        self.deployment.call = Mock()
        self.deployment.rollout = Mock()
        with patch.object(Settings, 'validate'):
            self.assertIn('no release was pulled', self.deployment.run())
        self.deployment.call.assert_not_called()
        self.deployment.rollout.assert_not_called()

    def test_failed_health_restores_previous_digest_and_still_fails_job(self):
        self.deployment.settings = replace(self.settings, apply=True)
        self.deployment.preflight = Mock()
        self.deployment.call = Mock()
        self.deployment.verify_image = Mock()
        self.deployment.rollout = Mock(side_effect=[DeploymentError('unhealthy'), None])
        with self.assertRaisesRegex(DeploymentError, 'previous digest restored'):
            self.deployment.run()
        self.assertEqual([c.args[0] for c in self.deployment.rollout.call_args_list], [self.settings.image, self.settings.previous])

    def test_failed_rollback_requires_operator_intervention(self):
        self.deployment.settings = replace(self.settings, apply=True)
        self.deployment.preflight = Mock()
        self.deployment.call = Mock()
        self.deployment.verify_image = Mock()
        self.deployment.rollout = Mock(side_effect=DeploymentError('unhealthy'))
        with self.assertRaisesRegex(DeploymentError, 'operator intervention'):
            self.deployment.run()

    def test_image_policy_requires_exact_digest_non_root_and_matching_revision(self):
        baseline = {'Os': 'linux', 'RepoDigests': [self.settings.image], 'Config': {'User': 'appuser', 'Labels': {'org.opencontainers.image.revision': self.settings.revision}}}
        for metadata in (
            {**baseline, 'RepoDigests': []}, {**baseline, 'Config': {'User': 'root'}},
            {**baseline, 'Config': {'User': 'appuser', 'Volumes': {'/data': {}}}},
            {**baseline, 'Config': {'User': 'appuser', 'Labels': {}}},
        ):
            self.deployment.read = Mock(return_value=[metadata])
            with self.subTest(metadata=metadata), self.assertRaises(DeploymentError):
                self.deployment.verify_image(self.settings.image, revision=self.settings.revision)

    def test_cli_overrides_remote_context_and_does_not_disclose_secret_diagnostics(self):
        with patch.dict(os.environ, {'DOCKER_HOST': 'tcp://execution.invalid:2376', 'DOCKER_CONTEXT': 'remote'}), patch('subprocess.run', return_value=Mock(returncode=1, stdout=b'private-dsn', stderr=b'private-token')) as run:
            with self.assertRaises(DeploymentError) as caught:
                self.deployment.call('info')
        self.assertNotIn('private', str(caught.exception))
        self.assertEqual(run.call_args.args[0][:3], ['docker', '--host', 'unix:///var/run/docker.sock'])
        self.assertNotIn('DOCKER_HOST', run.call_args.kwargs['env'])
        self.assertNotIn('DOCKER_CONTEXT', run.call_args.kwargs['env'])

    def test_timeout_is_sanitized(self):
        with patch('subprocess.run', side_effect=subprocess.TimeoutExpired('private-command', 30)), self.assertRaisesRegex(DeploymentError, 'timed out'):
            self.deployment.call('info')


if __name__ == '__main__':
    unittest.main()
