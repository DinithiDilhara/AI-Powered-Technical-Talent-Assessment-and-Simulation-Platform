# Sprint 2 Member 4 — final team integration and PR evidence

For the current submission, demo checklist, viva answers and verified 12/12 CI
result at `a4e1af4`, see [the Sprint 2 handover](MEMBER4_SPRINT2_HANDOVER.md).
The dated review tables below retain earlier evidence; later CI-only acceptance
does not approve runtime images, live execution or deployment.

Reviewed on 2026-12-14 (Asia/Colombo). Target: `development`; source:
`sprint2/member4-devops`. The fetched development commit was `1b4fbc6` and is an
ancestor of this branch. A merge simulation completed without conflicts.

The requester confirmed the team contract decisions during this review. This
change is prepared for a **draft PR** and implementation reviews from the owners
below. It does not merge, deploy, or enable public candidate execution.

## Resulting behavior

The existing ExecutionService implements gated Python 3.12 / Node 22 execution.
The existing backend owns authorization, durable run identities, immutable source
and grading snapshots, public-only results, and task submission receipts. A task
receipt does not finalize its assessment. The frontend adapter polls/resumes the
same run and requests preview cancellation instead of equating HTTP abort with
server cancellation. Existing services and backend architecture are retained.

Execution remains disabled until the dedicated host and reviewed runtime digests
are independently verified. No candidate code was executed on the shared daemon.

## Verified integration fixes from this final review

- Rejected frontend uploads release the pending UI operation only after an
  authenticated backend GET confirms that no durable receipt exists. Accepted or
  uncertain operations retain their retry identity; nothing reruns automatically.
- Backend task descriptions now appear as workspace prompts while explicit prompt
  fields and other Member 2 task fields are preserved.
- Deep or malformed Unicode JSON in captured stdout falls back to bounded text.
  It cannot prevent durable result ingestion or break candidate serialization.
- Source NUL characters are rejected at both input boundaries before PostgreSQL
  JSONB storage or execution admission.
- Candidate evaluation summaries use the accepted grading run's frozen public
  score. Later task/config edits and preview runs cannot regrade it. Legacy empty
  public projections return zero without revealing private scores.
- A populated legacy workspace schema upgrades twice while preserving existing
  rows. New candidate projections safely exclude historical hidden raw streams.

## Container and dependency security fixes

Actual image scans found vulnerabilities in the former backend Debian base and
frontend application/tooling. Security thresholds and CI protections were retained.

- Backend uses Python 3.12 Alpine with current APK patches and equivalent non-root
  startup. Pinned application dependencies, FastAPI APIs, CMD and healthcheck remain
  unchanged. Native musllinux wheels, Argon2, cryptography, psycopg, PostgreSQL and
  HTTP health were verified inside the image.
- Frontend now locks Vite 8.3.7, Rolldown 1.2.19, Zod 4.6.7 and cross-spawn 7.1.2.
  Changes to platform bindings follow that dependency family; no application
  dependency or technology was added. Vite 8.3.3 alone would not address the later
  [upstream Vite advisory](https://github.com/vitejs/vite/security/advisories/GHSA-p4f5-76q4-ffq7).
- The frontend image patches APK packages and removes unused global npm,
  Corepack and Yarn after installation. It starts the same development Vite server
  directly through Node. Local npm scripts remain available in the repository;
  container commands use Node directly. Default startup returned HTTP 200.

## Final local verification

| Check | Result |
| --- | --- |
| Backend full suite, temporary PostgreSQL | **164 passed**, 0 failed, 34 passing subtests |
| Real Docker lifecycle in that suite | Passed; fixed trusted keeper only, execution gates false |
| Full suite inside hardened Alpine backend image | **163 passed**, 1 Docker lifecycle test skipped, 34 passing subtests |
| ExecutionService suite | **103 passed**, live acceptance class skipped (6 test methods not run) |
| Patched frontend image, Node 22 | **44 passed**, 0 failed/skipped; lint and production asset build passed |
| Application image builds | Backend, frontend and controller passed |
| Docker Scout high/critical gate | All 3 application images passed with **0 critical / 0 high** |
| Remote Grype image gate | Blocked by SQLite/BusyBox findings described below; no security exception applied |
| Pinned Python requirements audit | No known vulnerabilities (`--disable-pip --no-deps`) |
| ExecutionService Bandit | Existing medium/high gate passed; no threshold changes |
| npm CI-equivalent audit gate | `--audit-level=high` exited 0: **0 critical, 0 high, 3 moderate** |
| Configuration validation | 5 Compose configurations; 4 workflow YAML files and embedded Python passed |
| Source hygiene | Diff whitespace, tracked-file review and credential-pattern checks passed |

The first remote standalone service run exposed a test-fixture clock race: two
separate clock samples made a nominal 30-second interval exceed its strict budget
by microseconds. The replay fixture now derives its deadline from one acceptance
timestamp. Production deadline validation and security limits are unchanged.

The remote Grype database also reports `CVE-2026-119586` against `sqlite-libs`
and `CVE-2026-38753`, `CVE-2026-38754`, `CVE-2026-38755` against BusyBox packages.
This differs from the local Scout result. The backend contains the SQLite library
but no `sqlite3` CLI; the [SQLite vendor analysis](https://www.sqlite.org/cves.html)
describes the first finding as CLI-specific and not a core-library vulnerability.
The [BusyBox maintainer clarification](https://lists.busybox.net/pipermail/busybox/2026-July/092392.html)
documents Medium/Low CNA scores alongside older High CISA-ADP scores. Grype's
reported distro findings currently have no fixed version. These facts require
security-owner review before a scoped exception or severity-source policy change;
the image gate remains blocking. No ignore list, threshold reduction, forced
merge or branch-protection bypass was added.

### Current Grype rescan

After the `c8936ac` source was checked out, all three application images were
rebuilt locally without build cache and scanned independently with Grype `0.122.1`
and vulnerability DB `v6.1.10` (built `2026-12-14T06:33:18Z`, the same database
build reported by the failed CI scan). These local image builds are not the remote
CI image artifacts. Backend and controller scans reported `sqlite-libs 3.54.1-r0`
for `CVE-2026-119586` and BusyBox `1.38.0-r9` for
`CVE-2026-38753/38754/38755`; frontend reported the three BusyBox findings.
All have blank fixed-version fields in this database. No Critical matches were
reported. Each scan exited `2` at the unchanged High threshold. Do not remove the
gate or substitute an unverified package update; request security-owner
adjudication until Alpine publishes an applicable fix or the advisory is corrected.

The CI workflow now allows each configured image scan to finish and then fails an
aggregate gate if any required image scan fails or does not run. The cutoff and
scanner action pin remain unchanged. The frontend scan also reported Medium
minimatch findings; these do not meet the image gate threshold and are tracked
separately from the unresolved High BusyBox reports.

The host npm proxy refused advisory connections. The patched-lockfile npm audit
completed through an isolated trusted Node container with a read-only mount and
no installation or project scripts. The three remaining moderate reports concern
ESLint/config-array's transitive minimatch. Current parent ranges do not admit
minimatch 11.0.8; a reviewed parent tooling update is required rather than a forced
major override. See the [amplification advisory](https://github.com/advisories/GHSA-g3hv-75wg-m249)
and [escaping advisory](https://github.com/advisories/GHSA-c859-jr93-m5j4).

Image evidence (local artifacts, not registry publication):

| Artifact | Local image ID (not a registry manifest digest) |
| --- | --- |
| Backend `alpine-security` | `sha256:b2582848897511ec2214c8fdc407175427bc063b39ebb20b022060fc7f0295cf` |
| Frontend `security` | `sha256:0246aa39641e11b16f0ab83a61c6618a844e743bd2c8125a0779990a0685cd60` |
| Controller `final-review` | `sha256:1bd792b387c159cf27d9bed9e93e30c8237f072a3649095823d09a1456cd3c54` |

## Owner review and remaining implementation handoffs

| Owner | Verified boundary and requested review |
| --- | --- |
| Member 1 — `ssenura92-alt` | Authentication/ownership, additive schema rollout, accepted invitation checks, stable receipts and final-assessment lifecycle. Review migration/backup/rollback before an application DB rollout. |
| Member 2 — `DinithiDilhara` | Adapter fixes, prompt mapping, pending/terminal shapes and task receipts. Existing Store/CandidateFlow still need real backend assessment/task hydration, invitation claim/start and final `/submissions/{id}/submit` wiring; reload draft/run restoration is also outside this adapter change. |
| Member 3 — `navodsamarakoon` | Frozen/public-only scoring, hidden-test confidentiality, legacy projections and `ai_pending`. Authoring currently permits runtimes/memory broader than the execution policy; align authoring/UI with approved Python/Node and 256 MiB. Assessment score rollup and AI review completion remain owned here with Member 1. |
| Member 4 | Dedicated execution boundary, runtime provenance, effective sandbox enforcement, cleanup/restart evidence and CI/release configuration. |

The candidate evaluation endpoint deliberately exposes `public_test_summary` and
`public_deterministic_score`, not private deterministic/final/AI grading fields.
Task submit returns `task_submitted`; only the separate assessment endpoint
finalizes an assessment. Consumers must retain these approved boundaries.

## Release blockers

- Keep `EXECUTION_ENABLED=false` and `EXECUTION_HOST_VERIFIED=false`. The development
  Docker socket mount is unsuitable for untrusted candidate execution.
- Provision the isolated Linux daemon, private authenticated ingress, mTLS access,
  restricted runners/protected environments and reviewed runtime image digests.
  Run the guarded live acceptance tests and effective resource/network/filesystem,
  outage/restart and cleanup checks before enabling any public execution.
- Configure approved registry credentials, artifact provenance/SBOM policy,
  application/host rollout, migration, health and rollback procedures. No images
  were published and no deployment was attempted.
- Complete the Member 2 and Members 1/3 implementation handoffs above. Approval of
  the integration decisions does not supply the missing frontend data wiring.
- Obtain remote CI evidence for the pushed commit and owner implementation reviews.
  The Grype image findings currently block CI; any exception needs security-owner
  approval. See the December 15 update below for the resolved moderate tooling reports.

## December 15 verified follow-up

This section supersedes historical image IDs, moderate npm findings, runtime
build status and the earlier unweighted completion estimate above. Repository
content and PR text remain English. No services, databases or team APIs were
replaced, and no candidate execution was enabled.

- Preserved and pushed `52e1911`, the independent-scan aggregate gate change.
- Added default-disabled protected backend deployment preparation, exact daemon/
  repository/digest/revision guards, existing-backend rollback binding, fixed
  application/database health checks and automatic previous-digest restoration
  on failure. It never migrates, changes database data or deploys execution.
- Added 17 safe deployment/workflow tests, including actual aggregate Bash
  evaluation for failed, cancelled, missing and skipped scanner outcomes.
- CI retains JSON evidence for every built image and requires configured runtime
  scans to succeed. No severity cutoff, scanner suppression or exception changed.
- Built both runtime recipes as **unapproved local review artifacts**. Removed
  unused inherited Node package managers; rescan removed 1 Critical + 34 High
  package matches. The nine High BusyBox matches remain.
- Updated nine ESLint-family lockfile entries within the existing major range;
  root dependency declarations/application code are unchanged. ESLint 10.17.0 /
  config-array 0.23.7 resolve minimatch 11.0.13. Fresh npm audit is zero at every
  severity, replacing the historical three moderate reports.
- Prepared twelve guarded live acceptance tests. Added multi-file/error handling,
  bounded memory/PID/CPU, network/filesystem denial, cross-workspace freshness and
  reopened-store orphan recovery fixtures. The live class is skipped before any
  Docker call locally; those fixtures have **not been run live**.

| Fresh verification | Result |
| --- | --- |
| Backend, new disposable PostgreSQL | 164 passed, 34 passing subtests, 0 failed/skipped |
| Docker lifecycle in that suite | Passed, trusted fixed keeper only, execution disabled |
| ExecutionService | 103 passed, 0 failed; 1 live class skipped (12 methods not run) |
| Deployment/workflow safeguards | 17 passed, 0 failed/skipped; also passed remotely on Linux |
| Frontend in Node 22 image after tooling update | 44 passed, 0 failed/skipped; lint/build passed |
| Application images | Backend/frontend/controller builds passed; changed frontend rebuilt and checked |
| Runtime recipes | Python/Node builds and trusted version checks passed; output digests not approved |
| Compose/workflows | 5 Compose configurations and 5 workflow YAML/embedded-Python parses passed |
| Python audit / static security | No known pinned Python dependency vulnerabilities; Bandit medium/high passed for service and deployment code |
| npm audit | 0 critical/high/moderate/low |
| Grype High/Critical gates | All five local review images blocked: backend 10, frontend 9, controller 10, Python runtime 10, Node runtime 9 High; zero Critical |

The isolated temporary PostgreSQL cluster was stopped after tests. Existing
databases, Docker volumes and unrelated containers were untouched. The only
available execution daemon is Docker Desktop; no independent approved host or
runtime binding was found. No image was published or deployed.

The first pushed follow-up (`0da3ec8`) completed GitHub CI with 5/6 jobs passing on
each push/PR run. PR run
[49366739727](https://github.com/DinithiDilhara/AI-Powered-Technical-Talent-Assessment-and-Simulation-Platform/actions/runs/49366739727)
retained all three image reports; inspected artifact `16797087591` confirms the
same 10/9/10 High package matches. The aggregate gate was the only failing step.
The final tooling/evidence commit triggers its own checks; PR #17 must report its
actual latest checks before approval. A passing historical run is not substituted.

See [the security-owner record](MEMBER4_SECURITY_DECISION.md) for each CVE, exact
package/source/image mapping, vendor references, backport evidence and remaining
risk. SQLite CLI exposure and the existing BusyBox 38754 backport require owner
applicability review; neither is treated as a scanner pass or waived here.

## Readiness and measurable completion

`COMPLETE` below means the stated repository implementation was verified; it
does not certify real sandbox enforcement or production acceptance.

| Area | State | Remaining evidence/action |
| --- | --- | --- |
| Member 4 coding | COMPLETE | Tested code/configuration delivered; operational acceptance remains separate |
| Backend integration | COMPLETE | Ownership, durable runs, immutable grading and task receipts tested |
| Frontend integration | PARTIAL | Workspace adapter passes; Member 2 Store/CandidateFlow real data/claim/final-submit/reload wiring remains |
| ExecutionService worker | COMPLETE | Contract/worker mock tests pass; live runtime behavior not verified |
| Database integration | COMPLETE | Disposable PostgreSQL and populated additive migration rerun tests pass |
| Application image builds | COMPLETE | All three build; vulnerability approval remains separate |
| Runtime image preparation | PARTIAL | Both review artifacts built/scanned; reviewed published output digests absent |
| CI checks | BLOCKED | Known High image findings preserve aggregate failure |
| Security approval | BLOCKED | Security-owner disposition/stable fixes absent |
| Dedicated-host acceptance | BLOCKED | Only shared Docker Desktop exists; live fixtures not run |
| Delivery/deployment readiness | PARTIAL | Publishing/health/rollback workflow code tested; registry/hosts/secrets/protected environments and rollout not verified |
| Team implementation approval | NOT VERIFIED | PR reviews requested from all three owners; no GitHub approvals recorded |
| PR readiness | BLOCKED | Draft preserved; failing security gate and pending owner reviews |

Member 4 delivery checkpoint completion is **90% (9/10)**: verified runtime policy,
source validation/staging, Docker restriction configuration, deadlines/cancellation,
durable identity/retry/recovery, owned cleanup, backend grading/authorization,
database compatibility, and CI/release safeguards complete nine code/configuration
checkpoints; independently approved live host acceptance is the tenth and blocked.
This replaces the earlier 95% estimate and does not claim 90% proven containment.

Full team production-readiness coverage is **38% (5/13)** using only COMPLETE rows
in the table, equal weights and no credit for PARTIAL/BLOCKED/NOT VERIFIED.
This is a transparent checklist metric, not permission to deploy or an estimate
of exploit probability. Provision/approve the execution host and runtime images,
resolve the security-owner findings, finish the owner integration handoffs and
obtain passing CI/reviews before release. See `MEMBER4_DEPLOYMENT.md`.
