"""Exercise the real CI aggregate shell with scanner failure/cancellation states."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]


class WorkflowGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow = yaml.safe_load((ROOT / '.github/workflows/ci.yml').read_text())
        cls.steps = workflow['jobs']['docker']['steps']
        cls.gate = next(step for step in cls.steps if step.get('name') == 'Enforce image vulnerability gates')
        cls.bash = shutil.which('bash') if os.name != 'nt' else r'C:\Program Files\Git\bin\bash.exe'
        if not cls.bash or not Path(cls.bash).is_file():
            raise RuntimeError('Bash is required to verify the actual GitHub security gate')

    def execute(self, **changes):
        values = {
            'BACKEND_SCAN': 'success', 'FRONTEND_SCAN': 'success', 'CONTROLLER_SCAN': 'success',
            'PYTHON_RUNTIME_SCAN': 'skipped', 'NODE_RUNTIME_SCAN': 'skipped', 'RUNTIME_SCANS_REQUIRED': 'false',
            'APPLICATION_RISK_REVIEW': 'success',
        }
        values.update(changes)
        return subprocess.run([self.bash, '--noprofile', '--norc', '-e', '-c', self.gate['run']], env=dict(os.environ, **values), capture_output=True, timeout=10).returncode

    def test_application_scans_and_optional_unconfigured_runtimes_pass(self):
        self.assertEqual(self.execute(), 0)

    def test_any_cancelled_missing_or_skipped_required_scan_fails(self):
        for name in ('BACKEND_SCAN', 'FRONTEND_SCAN', 'CONTROLLER_SCAN'):
            for state in ('cancelled', 'skipped', ''):
                with self.subTest(name=name, state=state):
                    self.assertNotEqual(self.execute(**{name: state}), 0)

    def test_raw_findings_require_successful_owner_risk_evaluation(self):
        for state in ('failure', 'cancelled', 'skipped', ''):
            with self.subTest(state=state):
                self.assertNotEqual(self.execute(BACKEND_SCAN='failure', APPLICATION_RISK_REVIEW=state), 0)
        self.assertEqual(self.execute(BACKEND_SCAN='failure', APPLICATION_RISK_REVIEW='success'), 0)

    def test_other_refs_keep_original_unfiltered_gate_when_policy_is_skipped(self):
        self.assertEqual(self.execute(APPLICATION_RISK_REVIEW='skipped'), 0)
        self.assertNotEqual(self.execute(APPLICATION_RISK_REVIEW='skipped', BACKEND_SCAN='failure'), 0)

    def test_configured_runtimes_cannot_skip_the_gate(self):
        self.assertNotEqual(self.execute(RUNTIME_SCANS_REQUIRED='true'), 0)
        self.assertEqual(self.execute(RUNTIME_SCANS_REQUIRED='true', PYTHON_RUNTIME_SCAN='success', NODE_RUNTIME_SCAN='success'), 0)
        for state in ('failure', 'cancelled', '', 'skipped'):
            with self.subTest(state=state):
                self.assertNotEqual(self.execute(RUNTIME_SCANS_REQUIRED='true', PYTHON_RUNTIME_SCAN=state, NODE_RUNTIME_SCAN='success'), 0)

    def test_gate_always_runs_and_scanner_thresholds_remain_high(self):
        self.assertEqual(self.gate['if'], 'always()')
        scans = [step for step in self.steps if step.get('uses', '').startswith('anchore/scan-action@')]
        self.assertEqual(len(scans), 5)
        for scan in scans:
            self.assertTrue(scan['continue-on-error'])
            self.assertTrue(scan['with']['fail-build'])
            self.assertEqual(scan['with']['severity-cutoff'], 'high')
            self.assertNotIn('only-fixed', scan['with'])
            self.assertNotIn('vex', scan['with'])


if __name__ == '__main__':
    unittest.main()
