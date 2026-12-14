"""Verify the separate owner approval without Docker or candidate execution."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deployment import ci_image_risk as gate


class DevelopmentRiskTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads(gate.DEVELOPMENT_POLICY.read_text())
        self.now = datetime.fromisoformat(self.policy['issuedAt'].replace('Z', '+00:00')) + timedelta(hours=1)
        self.environment = {
            'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': gate.REPOSITORY,
            'GITHUB_WORKFLOW': 'TalentForge CI', 'GITHUB_EVENT_NAME': 'push',
            'GITHUB_REF': 'refs/heads/development',
        }
        self.pull_request = {
            **self.environment, 'GITHUB_EVENT_NAME': 'pull_request',
            'GITHUB_REF': 'refs/pull/18/merge', 'GITHUB_BASE_REF': 'development',
            'GITHUB_HEAD_REF': 'fix/development-image-security',
            'RISK_HEAD_REPOSITORY': gate.REPOSITORY,
        }

    def test_only_development_push_and_same_repository_fix_pr_are_authorized(self):
        for environment in (self.environment, self.pull_request):
            gate.check_policy(self.policy, environment, self.now)

    def test_main_release_dispatch_foreign_repository_and_other_branches_fail(self):
        for changes in (
            {'GITHUB_REF': 'refs/heads/main'},
            {'GITHUB_REF': 'refs/heads/fix/development-image-security'},
            {'GITHUB_REF': 'refs/heads/sprint2/member4-devops'},
            {'GITHUB_EVENT_NAME': 'workflow_dispatch'},
            {'GITHUB_EVENT_NAME': 'pull_request_target'},
            {'GITHUB_WORKFLOW': 'Member 4 Manual Image Release'},
            {'GITHUB_REPOSITORY': 'other/repository'},
            {'GITHUB_ACTIONS': ''},
        ):
            with self.subTest(changes=changes), self.assertRaises(gate.EvidenceError):
                gate.check_policy(self.policy, {**self.environment, **changes}, self.now)

    def test_fork_other_source_target_and_non_merge_pr_refs_fail(self):
        for changes in (
            {'RISK_HEAD_REPOSITORY': 'fork/repository'},
            {'RISK_HEAD_REPOSITORY': ''},
            {'GITHUB_HEAD_REF': 'unreviewed'},
            {'GITHUB_BASE_REF': 'main'},
            {'GITHUB_REF': 'refs/heads/development'},
            {'GITHUB_REF': 'refs/pull/18/head'},
        ):
            with self.subTest(changes=changes), self.assertRaises(gate.EvidenceError):
                gate.check_policy(self.policy, {**self.pull_request, **changes}, self.now)

    def test_exact_owner_expiry_and_no_early_or_late_use(self):
        self.assertEqual(self.policy['expiresAt'], '2026-12-18T00:00:00Z')
        expiry = datetime.fromisoformat(self.policy['expiresAt'].replace('Z', '+00:00'))
        for now in (expiry, expiry + timedelta(seconds=1), self.now - timedelta(days=1)):
            with self.subTest(now=now), self.assertRaises(gate.EvidenceError):
                gate.check_policy(self.policy, self.environment, now)
        policy = deepcopy(self.policy)
        policy['expiresAt'] = '2026-12-18T00:00:01Z'
        with self.assertRaises(gate.EvidenceError):
            gate.check_policy(policy, self.environment, self.now)

    def test_old_pr_decision_cannot_authorize_development(self):
        old = json.loads(gate.POLICY.read_text())
        with self.assertRaises(gate.EvidenceError):
            gate.check_policy(old, self.environment, self.now)
        for field in ('sourceTree', 'baseImage', 'packages'):
            for component in gate.COMPONENTS:
                self.assertEqual(self.policy['images'][component][field], old['images'][component][field])

    def test_missing_approval_or_expiry_blocks_before_source_or_docker_access(self):
        for field in ('authorizedBy', 'expiresAt'):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                policy = deepcopy(self.policy)
                del policy[field]
                approval = root / 'decision.json'
                approval.write_text(json.dumps(policy))
                with patch.object(gate, 'ROOT', root), patch.object(gate, 'DEVELOPMENT_POLICY', approval), patch.dict('os.environ', self.environment, clear=True), patch.object(gate, 'command') as command, patch.object(gate, 'datetime') as clock:
                    clock.now.return_value = self.now
                    clock.fromisoformat.side_effect = datetime.fromisoformat
                    self.assertEqual(gate.main(), 1)
                    command.assert_not_called()
                self.assertEqual(json.loads((root / 'grype-ci-risk-review.json').read_text())['status'], 'blocked')

    def test_development_selects_its_own_decision_and_changed_source_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'Backend').mkdir()
            (root / 'Backend/Dockerfile').write_text('FROM ' + self.policy['images']['backend']['baseImage'])
            with patch.object(gate, 'ROOT', root), patch.dict('os.environ', self.environment, clear=True), patch.object(gate, 'command', side_effect=[b'a' * 40, b'unreviewed', b'']) as command, patch.object(gate, 'datetime') as clock:
                clock.now.return_value = self.now
                clock.fromisoformat.side_effect = datetime.fromisoformat
                self.assertEqual(gate.main(), 1)
                self.assertTrue(all(call.args[0] == 'git' for call in command.call_args_list))
            result = json.loads((root / 'grype-ci-risk-review.json').read_text())
            self.assertEqual(result['policy'], 'TF-DEVELOPMENT-CI-2026-12-15')
            self.assertEqual(result['expiresAt'], '2026-12-18T00:00:00Z')
            self.assertEqual(result['status'], 'blocked')


if __name__ == '__main__':
    unittest.main()
