# Development CI security decision TF-DEVELOPMENT-CI-2026-12-15

Status: **TEMPORARY DEVELOPMENT CI ACCEPTANCE ONLY; vulnerabilities remain.**

## Owner approval and expiry

Approval source: the current task instruction from the project requester on
2026-12-15 (Asia/Colombo), explicitly identifying themselves as the authorized
TalentForge security owner:

> I am the authorized TalentForge security owner. I explicitly approve a separate,
> temporary development-CI-only risk acceptance for the previously reviewed
> BusyBox and SQLite CVEs, expiring at **2026-12-18T00:00:00Z**.

Issued: `2026-12-14T20:47:42Z`. Hard expiry: **`2026-12-18T00:00:00Z`**
(December 18, 05:30 Asia/Colombo). No automatic renewal. This instruction is
owner authorization, not a GitHub review or branch-protection bypass.
The UTC expiry is also enforced in code; changing only the JSON cannot extend it.

This is a separate decision under [the existing policy](SECURITY_EXCEPTION_POLICY.md).
The PR #17 decision, its scope and expiry are unchanged.

## Exact accepted findings and build inputs

Machine-readable approval: `.github/security/development-ci-acceptance.json`.
It freezes the same previously reviewed component source trees, pinned official
Python 3.12 / Node.js 22 bases and APK source identities; application files,
Dockerfiles and dependencies are unchanged.

| Packages | Installed version / APK source commit | Accepted High CVEs, namespace `nvd:cpe` only |
| --- | --- | --- |
| `busybox`, `busybox-binsh`, `ssl_client` | `1.38.0-r9` / `670c4c332e98ff2e88db95867c088c82161d1cf5` | `CVE-2026-38753`, `CVE-2026-38754`, `CVE-2026-38755` |
| `sqlite-libs` (backend/controller only) | `3.54.1-r0` / `f8081b25590214e2695a4faa77c7892bd902a4e8` | `CVE-2026-119586` |

Reviewed evidence is [development run 49386088461](https://github.com/DinithiDilhara/AI-Powered-Technical-Talent-Assessment-and-Simulation-Platform/actions/runs/49386088461),
artifact `16805019170`, source `3fa316a972676d26e8f744ffd3ad4505d73937d2`.
Its exact image config IDs and manifest digests are recorded per component in
the decision. The raw reports contain 10 backend, 9 frontend and 10 controller
High package matches; no Critical matches. The prior investigation found no
verified suitable stable remediation; it is not repeated or represented as a fix.

As in the baseline policy, a rebuild is eligible only with the frozen source
tree/base/package identities. Its new immutable image ID and manifest digest
must be independently verified against the full raw scan and the actual local
image, including the current source revision. Historical digests do not authorize
a different build or a mutable tag. Each current digest, accepted match and
blocking match is retained in `grype-ci-risk-review.json` alongside raw reports.

## CI scope and fail-closed conditions

Only `TalentForge CI` in the original repository may use this decision:

- A `push` to `refs/heads/development`.
- The review PR from the same repository's `fix/development-image-security`
  branch targeting `development`; fork PRs and other source/target branches fail.

Release, publishing, deployment, main, runtime images, production operation and
candidate execution are excluded. No workflow dispatch or live acceptance is
authorized. Existing production/runtime gates remain unchanged.

Every raw Grype scan still runs with `fail-build: true` and a High cutoff.
No ignore, VEX, only-fixed filter or severity-provider change is introduced.
Complete reports are uploaded even on failure. Missing/invalid reports,
cancelled/skipped scans, changed source/base/package/origin/source commit,
image identity mismatch, SQLite CLI presence, expiry, available fixed versions,
new High/Critical CVEs, Critical escalation or changed advisory namespaces block.

## Applicability, residual risk and compensating controls

The [original analysis](MEMBER4_SECURITY_DECISION.md) remains the evidence for
applicability: the reviewed BusyBox source contains the 38754 backport, but raw
Grype findings persist. The awk use-after-free (38753) and ash recursion defect
(38755) remain accepted residual risks only in these ephemeral application CI
builds. SQLite's reported recovery-pipeline issue concerns its CLI, whose package
and executable must remain absent; this does not declare all SQLite use safe.

No candidate-supplied program or recovery pipeline is authorized. CI-only
inspection uses fixed commands, no network, a read-only root and dropped
capabilities. Public execution stays disabled. Resource controls and isolation
are mitigations, not patches. The owner must obtain verified compatible fixes
before expiry or issue a separately reviewed decision; expiry is never extended
implicitly. Production/runtime use remains unapproved.
