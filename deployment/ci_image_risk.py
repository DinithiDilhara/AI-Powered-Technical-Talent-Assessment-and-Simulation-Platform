"""Apply separate owner-approved, expiring CI decisions to unfiltered reports.

This does not alter Grype results. Release/runtime scans never invoke this tool.
All unknown High/Critical matches and missing/invalid evidence remain blocking.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from datetime import datetime, timezone


ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / '.github/security/pr17-ci-acceptance.json'
DEVELOPMENT_POLICY = ROOT / '.github/security/development-ci-acceptance.json'
DEVELOPMENT_EXPIRY = '2026-12-18T00:00:00Z'
REPOSITORY = 'DinithiDilhara/AI-Powered-Technical-Talent-Assessment-and-Simulation-Platform'
COMPONENTS = {
    'backend': ('Backend', 'talentforge-backend:ci', 'grype-backend.json'),
    'frontend': ('Frontend', 'talentforge-frontend:ci', 'grype-frontend.json'),
    'controller': ('ExecutionService', 'talentforge-execution-controller:ci', 'grype-execution-controller.json'),
}
BUSYBOX_PACKAGES = {'busybox', 'busybox-binsh', 'ssl_client'}


class EvidenceError(RuntimeError):
    pass


def command(*arguments):
    try:
        result = subprocess.run(arguments, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise EvidenceError('Required read-only image/source inspection failed') from None
    if result.returncode:
        raise EvidenceError('Required read-only image/source inspection failed')
    return result.stdout


def development_scope(environment):
    event, ref = environment.get('GITHUB_EVENT_NAME'), environment.get('GITHUB_REF', '')
    return (
        (event == 'push' and ref == 'refs/heads/development')
        or (event == 'pull_request' and re.fullmatch(r'refs/pull/[1-9][0-9]*/merge', ref)
            and environment.get('GITHUB_BASE_REF') == 'development'
            and environment.get('GITHUB_HEAD_REF') == 'fix/development-image-security'
            and environment.get('RISK_HEAD_REPOSITORY') == REPOSITORY)
    )


def check_policy(policy, environment, now):
    if (environment.get('GITHUB_ACTIONS') != 'true'
            or environment.get('GITHUB_REPOSITORY') != REPOSITORY
            or environment.get('GITHUB_WORKFLOW') != 'TalentForge CI'):
        raise EvidenceError('Risk acceptance is restricted to the authorized repository/workflow')
    if policy['id'] == 'TF-DEVELOPMENT-CI-2026-12-15':
        authorized = (
            policy['scope'] == 'development-application-image-ci-only'
            and policy['authorizedBy'] == 'Project requester, authorized TalentForge security owner'
            and policy['expiresAt'] == DEVELOPMENT_EXPIRY
            and development_scope(environment)
        )
    else:
        authorized = (
            policy['id'] == 'TF-PR17-CI-2026-12-15'
            and policy['scope'] == 'pr17-application-image-ci-only'
            and policy['authorizedBy'] == 'Project requester, self-identified Member 4 security owner'
            and (environment.get('GITHUB_EVENT_NAME'), environment.get('GITHUB_REF')) in {
                ('push', 'refs/heads/sprint2/member4-devops'),
                ('pull_request', 'refs/pull/17/merge'),
            }
        )
    if not authorized:
        raise EvidenceError('Risk acceptance is restricted to the authorized PR/branch CI scope')
    issued = datetime.fromisoformat(policy['issuedAt'].replace('Z', '+00:00'))
    expiry = datetime.fromisoformat(policy['expiresAt'].replace('Z', '+00:00'))
    if not issued <= now < expiry or (expiry - issued).total_seconds() > 4 * 86400:
        raise EvidenceError('Risk acceptance is expired, not yet valid or exceeds its authorized duration')


def read_packages(database):
    result = {}
    for block in database.split('\n\n'):
        fields = dict(line.split(':', 1) for line in block.splitlines() if ':' in line)
        if fields.get('P') in BUSYBOX_PACKAGES | {'sqlite-libs', 'sqlite'}:
            result[fields['P']] = fields
    return result


def image_identity_matches(target, image):
    """Verify exported config hashes and bind classic Docker or OCI index IDs."""
    config_bytes = base64.b64decode(target['config'], validate=True)
    manifest_bytes = base64.b64decode(target['manifest'], validate=True)
    config, manifest = json.loads(config_bytes), json.loads(manifest_bytes)
    if (target['imageID'] != 'sha256:' + hashlib.sha256(config_bytes).hexdigest()
            or target['manifestDigest'] != 'sha256:' + hashlib.sha256(manifest_bytes).hexdigest()
            or manifest['config']['digest'] != target['imageID']):
        return False
    if image['Id'] == target['imageID']:
        return True
    # Containerd-backed Docker exposes an index/manifest ID instead of a config
    # ID. Require immutable repository identity AND the same execution config
    # and ordered filesystem content hashes; matching mutable tags is insufficient.
    return (
        image.get('Descriptor', {}).get('digest') == image['Id']
        and bool(set(image.get('RepoDigests', [])) & set(target.get('repoDigests', [])))
        and config.get('os') == image.get('Os') == 'linux'
        and config.get('architecture') == image.get('Architecture') == 'amd64'
        and config.get('config') == image.get('Config')
        and config.get('rootfs', {}).get('diff_ids') == image.get('RootFS', {}).get('Layers')
        and bool(config.get('rootfs', {}).get('diff_ids'))
    )


def evaluate(report, approval, *, component, image, packages, sqlite_cli, revision, scan_outcome):
    target = report['source']['target']
    if (scan_outcome not in {'success', 'failure'} or report['source']['type'] != 'image'
            or target['userInput'] != COMPONENTS[component][1]
            or not image_identity_matches(target, image)
            or target.get('os') != 'linux' or target.get('architecture') != 'amd64'
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', target.get('manifestDigest', ''))
            or image.get('Config', {}).get('Labels', {}).get('org.opencontainers.image.revision') != revision
            or report['distro']['name'] != 'alpine' or report['distro']['version'] != '3.25.0'
            or report.get('ignoredMatches')
            or report['descriptor']['db']['status']['valid'] is not True
            or not isinstance(report['matches'], list)):
        raise EvidenceError('Complete unfiltered scan and exact built-image provenance are required')
    if component != 'frontend' and (sqlite_cli is not None or 'sqlite' in packages):
        raise EvidenceError('SQLite CLI absence is a condition of this acceptance')
    accepted, blocked = [], []
    for match in report['matches']:
        vulnerability, artifact = match['vulnerability'], match['artifact']
        if vulnerability['severity'] not in {'High', 'Critical'}:
            if vulnerability['severity'] not in {'Unknown', 'Negligible', 'Low', 'Medium'}:
                raise EvidenceError('Unknown scanner severity representation')
            continue
        row = {'cve': vulnerability['id'], 'package': artifact['name'], 'version': artifact['version'], 'severity': vulnerability['severity']}
        installed = packages.get(artifact['name'], {})
        package = approval['packages'].get(artifact['name'], {})
        expected_purl = (
            f"pkg:apk/alpine/{artifact['name']}@{artifact['version']}?arch=x86_64&distro=alpine-3.25.0"
        )
        if package.get('origin') and package['origin'] != artifact['name']:
            expected_purl += '&upstream=' + package['origin']
        allowed = (
            vulnerability['severity'] == 'High'
            and vulnerability['namespace'] == 'nvd:cpe'
            and not vulnerability.get('fix', {}).get('versions')
            and artifact.get('type') == 'apk'
            and artifact.get('purl') == expected_purl
            and artifact['version'] == package.get('version')
            and installed.get('V') == package.get('version')
            and installed.get('o') == package.get('origin')
            and installed.get('c') == package.get('sourceCommit')
            and vulnerability['id'] in package.get('cves', [])
            and any(location.get('path') == '/lib/apk/db/installed' for location in artifact.get('locations', []))
        )
        (accepted if allowed else blocked).append(row)
    if (scan_outcome == 'failure' and not accepted and not blocked) or (scan_outcome == 'success' and (accepted or blocked)):
        raise EvidenceError('Raw scanner status is inconsistent with its complete High/Critical results')
    return {
        'component': component, 'imageID': target['imageID'], 'dockerImageID': image['Id'], 'manifestDigest': target['manifestDigest'],
        'repoDigests': target.get('repoDigests', []), 'sourceTree': approval['sourceTree'],
        'baseImage': approval['baseImage'], 'accepted': accepted, 'blocking': blocked,
    }


def main():
    output = {'images': [], 'status': 'blocked'}
    try:
        path = DEVELOPMENT_POLICY if development_scope(os.environ) else POLICY
        policy = json.loads(path.read_text(encoding='utf-8'))
        output['policy'] = policy['id']
        now = datetime.now(timezone.utc)
        check_policy(policy, os.environ, now)
        output.update(expiresAt=policy['expiresAt'], reviewedAt=now.isoformat())
        revision = command('git', 'rev-parse', 'HEAD').decode().strip()
        for component, (directory, tag, filename) in COMPONENTS.items():
            approval = policy['images'][component]
            tree = command('git', 'rev-parse', f'HEAD:{directory}').decode().strip()
            dirty = command('git', 'status', '--porcelain', '--untracked-files=all', '--', directory)
            dockerfile = (ROOT / directory / 'Dockerfile').read_text().splitlines()
            bases = [line.removeprefix('FROM ').strip() for line in dockerfile if line.startswith('FROM ')]
            if tree != approval['sourceTree'] or dirty.strip() or bases != [approval['baseImage']]:
                raise EvidenceError('Reviewed source/build inputs changed; renew the owner review')
            image = json.loads(command('docker', 'image', 'inspect', tag))[0]
            identifier = image['Id']
            if not re.fullmatch(r'sha256:[0-9a-f]{64}', identifier):
                raise EvidenceError('An immutable local image ID is required')
            fixed = ('docker', 'run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges')
            database = command(*fixed, '--entrypoint', '/bin/cat', identifier, '/lib/apk/db/installed').decode()
            cli = None
            if component != 'frontend':
                cli = json.loads(command(*fixed, '--entrypoint', '/usr/local/bin/python', identifier, '-B', '-c', 'import json,shutil;print(json.dumps(shutil.which("sqlite3")))'))
            report = json.loads((ROOT / filename).read_text(encoding='utf-8'))
            output['images'].append(evaluate(
                report, approval, component=component, image=image,
                packages=read_packages(database), sqlite_cli=cli, revision=revision,
                scan_outcome=os.environ.get(component.upper() + '_SCAN', ''),
            ))
        if any(image['blocking'] for image in output['images']):
            raise EvidenceError('Unaccepted High/Critical vulnerabilities remain blocking')
        output['status'] = ('accepted-for-development-ci-only' if path == DEVELOPMENT_POLICY
                            else 'accepted-for-pr-ci-only')
        print('CI-only image risk review passed; findings retained; publication/deployment/execution remain unapproved')
        return 0
    except (EvidenceError, KeyError, TypeError, ValueError, OSError):
        print('Image risk review blocked: missing/expired approval, changed inputs, invalid evidence or unaccepted vulnerabilities')
        return 1
    finally:
        (ROOT / 'grype-ci-risk-review.json').write_text(json.dumps(output, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    raise SystemExit(main())
