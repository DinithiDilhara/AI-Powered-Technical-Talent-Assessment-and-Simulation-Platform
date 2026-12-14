"""Security-policy regression tests: no actual Docker calls or candidate programs."""
from copy import deepcopy
import base64
from datetime import datetime, timedelta, timezone
import json
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deployment import ci_image_risk as gate


class ImageRiskTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads(gate.POLICY.read_text())
        self.approval = self.policy['images']['backend']
        self.revision = 'a' * 40
        self.identity = 'sha256:' + 'b' * 64
        self.environment = {
            'GITHUB_ACTIONS': 'true',
            'GITHUB_REPOSITORY': 'DinithiDilhara/AI-Powered-Technical-Talent-Assessment-and-Simulation-Platform',
            'GITHUB_WORKFLOW': 'TalentForge CI', 'GITHUB_EVENT_NAME': 'push',
            'GITHUB_REF': 'refs/heads/sprint2/member4-devops',
        }
        self.now = datetime.fromisoformat(self.policy['issuedAt'].replace('Z', '+00:00')) + timedelta(hours=1)
        self.packages = {name: {'P': name, 'V': values['version'], 'o': values['origin'], 'c': values['sourceCommit']} for name, values in self.approval['packages'].items()}
        self.image = {'Id': self.identity, 'Config': {'Labels': {'org.opencontainers.image.revision': self.revision}}}
        config = json.dumps({'os': 'linux', 'architecture': 'amd64', 'config': self.image['Config'], 'rootfs': {'type': 'layers', 'diff_ids': ['sha256:' + 'd' * 64]}}).encode()
        self.identity = 'sha256:' + hashlib.sha256(config).hexdigest()
        self.image['Id'] = self.identity
        manifest = json.dumps({'config': {'digest': self.identity}}).encode()
        self.report = {
            'source': {'type': 'image', 'target': {'userInput': 'talentforge-backend:ci', 'imageID': self.identity, 'manifestDigest': 'sha256:' + hashlib.sha256(manifest).hexdigest(), 'os': 'linux', 'architecture': 'amd64', 'config': base64.b64encode(config).decode(), 'manifest': base64.b64encode(manifest).decode()}},
            'distro': {'name': 'alpine', 'version': '3.25.0'},
            'descriptor': {'db': {'status': {'valid': True}}}, 'matches': [],
        }
        for name, package in self.approval['packages'].items():
            for cve in package['cves']:
                purl = f"pkg:apk/alpine/{name}@{package['version']}?arch=x86_64&distro=alpine-3.25.0"
                if name != package['origin']: purl += '&upstream=' + package['origin']
                self.report['matches'].append({
                    'vulnerability': {'id': cve, 'severity': 'High', 'namespace': 'nvd:cpe', 'fix': {'versions': []}},
                    'artifact': {'name': name, 'version': package['version'], 'type': 'apk', 'purl': purl, 'locations': [{'path': '/lib/apk/db/installed'}]},
                })

    def evaluate(self, **changes):
        arguments = dict(component='backend', image=self.image, packages=self.packages, sqlite_cli=None, revision=self.revision, scan_outcome='failure')
        arguments.update(changes)
        return gate.evaluate(self.report, self.approval, **arguments)

    def test_exact_known_matches_are_recorded_without_removing_raw_findings(self):
        original = deepcopy(self.report)
        result = self.evaluate()
        self.assertEqual(len(result['accepted']), 10)
        self.assertEqual(result['blocking'], [])
        self.assertEqual(self.report, original)
        self.assertEqual(result['imageID'], self.identity)

    def test_new_cve_and_critical_escalation_remain_blocking(self):
        for field, value in (('id', 'CVE-2099-999999'), ('severity', 'Critical'), ('namespace', 'alpine:distro:alpine:3.25')):
            with self.subTest(field=field):
                saved = deepcopy(self.report)
                self.report['matches'][0]['vulnerability'][field] = value
                self.assertEqual(len(self.evaluate()['blocking']), 1)
                self.report = saved

    def configure_oci_index(self):
        config = json.loads(base64.b64decode(self.report['source']['target']['config']))
        self.image.update(Id='sha256:' + 'e' * 64, Descriptor={'digest': 'sha256:' + 'e' * 64}, RepoDigests=['registry.invalid/backend@sha256:' + 'e' * 64], Os='linux', Architecture='amd64', RootFS={'Layers': config['rootfs']['diff_ids']})
        self.report['source']['target']['repoDigests'] = self.image['RepoDigests'][:]

    def test_oci_index_requires_exact_config_filesystem_and_shared_digest(self):
        self.configure_oci_index()
        self.assertEqual(self.evaluate()['blocking'], [])
        for key, value in (('RepoDigests', []), ('RootFS', {'Layers': ['unreviewed']}), ('Config', {'Env': ['UNREVIEWED=true']})):
            with self.subTest(key=key):
                saved = deepcopy(self.image)
                self.image[key] = value
                with self.assertRaises(gate.EvidenceError): self.evaluate()
                self.image = saved

    def test_tampered_export_hashes_and_manifest_config_binding_are_rejected(self):
        for key, value in (('config', base64.b64encode(b'{}').decode()), ('manifest', base64.b64encode(b'{}').decode()), ('manifestDigest', 'sha256:' + 'f' * 64)):
            with self.subTest(key=key):
                saved = deepcopy(self.report)
                self.report['source']['target'][key] = value
                with self.assertRaises(gate.EvidenceError): self.evaluate()
                self.report = saved

    def test_newly_available_patch_invalidates_the_exception(self):
        self.report['matches'][0]['vulnerability']['fix']['versions'] = ['3.55.0-r0']
        self.assertEqual(len(self.evaluate()['blocking']), 1)

    def test_changed_package_version_type_origin_source_or_purl_is_not_accepted(self):
        for field, value in (('V', '3.54.2-r0'), ('o', 'other'), ('c', 'unreviewed')):
            with self.subTest(field=field):
                original = deepcopy(self.packages)
                self.packages['sqlite-libs'][field] = value
                self.assertEqual(len(self.evaluate()['blocking']), 1)
                self.packages = original
        for field in ('type', 'purl'):
            saved = deepcopy(self.report)
            self.report['matches'][0]['artifact'][field] = 'unreviewed'
            self.assertEqual(len(self.evaluate()['blocking']), 1)
            self.report = saved

    def test_image_identity_revision_platform_and_database_are_required(self):
        for field, value in (('imageID', 'sha256:' + 'd' * 64), ('userInput', 'talentforge-python-runtime:ci'), ('os', 'windows'), ('architecture', 'arm64')):
            with self.subTest(field=field):
                saved = deepcopy(self.report)
                self.report['source']['target'][field] = value
                with self.assertRaises(gate.EvidenceError): self.evaluate()
                self.report = saved
        self.report['descriptor']['db']['status']['valid'] = False
        with self.assertRaises(gate.EvidenceError): self.evaluate()

    def test_cli_presence_and_filtered_reports_are_rejected(self):
        with self.assertRaises(gate.EvidenceError): self.evaluate(sqlite_cli='/usr/bin/sqlite3')
        self.packages['sqlite'] = {'P': 'sqlite'}
        with self.assertRaises(gate.EvidenceError): self.evaluate()
        self.packages.pop('sqlite')
        self.report['ignoredMatches'] = [{'ignored': 'finding'}]
        with self.assertRaises(gate.EvidenceError): self.evaluate()

    def test_failed_missing_or_inconsistent_scanner_evidence_is_rejected(self):
        for state in ('', 'skipped', 'cancelled', 'success'):
            with self.subTest(state=state), self.assertRaises(gate.EvidenceError): self.evaluate(scan_outcome=state)
        self.report['matches'] = []
        with self.assertRaises(gate.EvidenceError): self.evaluate()
        self.assertEqual(self.evaluate(scan_outcome='success')['blocking'], [])

    def test_expiry_boundary_and_excessive_duration_fail_closed(self):
        gate.check_policy(self.policy, self.environment, self.now)
        expiry = datetime.fromisoformat(self.policy['expiresAt'].replace('Z', '+00:00'))
        with self.assertRaises(gate.EvidenceError): gate.check_policy(self.policy, self.environment, expiry)
        with self.assertRaises(gate.EvidenceError): gate.check_policy(self.policy, self.environment, self.now - timedelta(days=1))
        policy = deepcopy(self.policy); policy['expiresAt'] = (self.now + timedelta(days=30)).isoformat()
        with self.assertRaises(gate.EvidenceError): gate.check_policy(policy, self.environment, self.now)

    def test_release_development_other_repository_and_other_pr_are_out_of_scope(self):
        for change in ({'GITHUB_REF': 'refs/heads/development'}, {'GITHUB_REF': 'refs/pull/18/merge'}, {'GITHUB_REPOSITORY': 'other/repository'}, {'GITHUB_WORKFLOW': 'Member 4 Manual Image Release'}, {'GITHUB_ACTIONS': ''}):
            with self.subTest(change=change), self.assertRaises(gate.EvidenceError): gate.check_policy(self.policy, {**self.environment, **change}, self.now)

    def test_changed_source_stops_before_any_docker_access(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / 'Backend').mkdir()
            (root / 'Backend/Dockerfile').write_text('FROM ' + self.approval['baseImage'])
            with patch.object(gate, 'ROOT', root), patch.object(gate, 'command', side_effect=[self.revision.encode(), b'unreviewed-source', b'']) as call, patch.dict('os.environ', self.environment, clear=True), patch.object(gate, 'datetime') as clock:
                clock.now.return_value = self.now
                clock.fromisoformat.side_effect = datetime.fromisoformat
                self.assertEqual(gate.main(), 1)
                self.assertTrue(all(c.args[0] == 'git' for c in call.call_args_list))
            self.assertEqual(json.loads((root / 'grype-ci-risk-review.json').read_text())['status'], 'blocked')


if __name__ == '__main__':
    unittest.main()
