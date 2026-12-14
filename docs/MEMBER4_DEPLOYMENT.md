# Member 4 release and isolated-host readiness

Candidate execution remains disabled. This checkout does not establish a verified
execution host, approved runtime image provenance, registry access, HTTPS ingress,
or a successful deployment. No workflow automatically deploys or enables it.

## Existing CI and the added checks

`.github/workflows/ci.yml` preserves the existing frontend build/lint/Node tests,
backend tests with disposable PostgreSQL, execution-service unit tests, controller
static analysis, Compose validation, and three existing image builds. It adds:

- Frontend `npm audit --audit-level=high` and backend `pip-audit`.
- High/critical vulnerability gates for the built backend, frontend, and controller
  images using the SHA-pinned Anchore action.
- Independent image scans followed by an aggregate gate, so one failed image scan
  does not hide results for the remaining built images.
- Parser validation of the new disabled dedicated-host Compose template.
- Read-only workflow permissions, job time limits, and superseded-run cancellation.

Scanners use current external advisory feeds in CI. They have not been claimed to
pass offline, and finding a vulnerability must not silently disable the gate.
There is no automatic dependency upgrade or broad vulnerability exception.
The aggregate step preserves the High cutoff: any failed or skipped required
backend, frontend, or controller scan fails the job. Optional reviewed runtime
image scans are skipped unless both approved Python and Node base-image variables
are configured; if run, their failures also fail the job.

The opt-in `RUN_DOCKER_TESTS=1` backend test uses an ephemeral GitHub-hosted runner
and the existing workspace keeper process only. It verifies lifecycle and expiry;
it does not establish candidate-execution security. Execution-service unit tests
mock Docker/process launches. They must remain runnable without enabling a worker.

## Manual image preparation and publishing

`.github/workflows/publish-images.yml` supports the existing backend/controller
Dockerfiles and the Python/Node recipes in `ExecutionService/runtime-images/`.
Its `publish` input defaults to **false**: build and scan only.
The frontend Dockerfile serves Vite in development mode, so this workflow does not
offer it as a production release artifact. Runtime builds require reviewed base
digests in `MEMBER4_PYTHON_BASE_IMAGE` / `MEMBER4_NODE_BASE_IMAGE`; there is no tag
fallback. CI builds/scans those recipes only when both approved variables exist.
Review output provenance and bind the reviewed output digests separately in the
worker configuration. Local runtime review artifacts have now been built; none is
approved, published or bound to the worker. See `MEMBER4_SECURITY_DECISION.md`.

Before publishing is enabled, repository administrators must configure the
`member4-image-publish` GitHub environment with required reviewers and allowed
branches. Configure these values in that protected environment:

| Setting | Required value |
| --- | --- |
| Variable `MEMBER4_PUBLISH_ENABLED` | `true` only after registry and release policy approval |
| Variable `MEMBER4_IMAGE_REGISTRY` | Approved registry hostname, optionally with a port |
| Variable `MEMBER4_IMAGE_NAMESPACE` | Approved lowercase registry repository namespace |
| Secret `MEMBER4_REGISTRY_USERNAME` | Account with scoped push access |
| Secret `MEMBER4_REGISTRY_PASSWORD` | Short-lived or rotated push credential |

An explicit publish request additionally requires the `main` or `development`
branch and a successful `ci.yml` run for the exact checked-out commit. The image is
scanned before registry authentication, then tagged with `sha-<commit>` and its
registry digest is recorded. Protect commit tags against replacement at the
registry. Publishing an image does not deploy it or approve its use for execution.
No registry, account, namespace, credentials, or registry permission has been
invented in this repository.

## Dedicated execution-host configuration

`compose.execution-host.yaml` is a standalone configuration for the **existing**
ExecutionService, using a remote mTLS Docker daemon and no mounted Docker socket.
Do not combine it with `compose.workspaces.yaml`, which mounts the local daemon.
Both its worker and its existing lifecycle controller target the dedicated daemon.
The controller's state is a separate named volume; candidate containers receive
neither that volume nor client certificates nor any Docker socket.

Required operator configuration:

| Setting | Required value |
| --- | --- |
| `EXECUTION_CONTROLLER_IMAGE` | Reviewed immutable controller image reference |
| `EXECUTION_SERVICE_TOKEN` | Random service credential of at least 32 characters |
| `EXECUTION_DOCKER_HOST` | Dedicated Linux daemon `tcp://<private-host>:<TLS-port>` |
| `EXECUTION_DOCKER_CERT_DIRECTORY` | Existing controller-host certificate directory with `ca.pem`, `cert.pem`, `key.pem` |
| `EXECUTION_PYTHON_IMAGE` | Reviewed fully qualified Python image `repository@sha256:<digest>` |
| `EXECUTION_NODE_IMAGE` | Reviewed fully qualified Node image `repository@sha256:<digest>` |
| `EXECUTION_ENABLED` | Leave unset/`false` until acceptance is complete |
| `EXECUTION_HOST_VERIFIED` | Leave unset/`false` until independently verified |

Only Compose parsing may use the deliberately invalid registry/zero-digest fixtures
in CI. They are not approved images and must never enter deployment configuration.
The template binds the controller API to loopback. Operators must provision private
HTTPS/mTLS ingress and firewall rules so only the backend can call the controller.
Configure the backend's existing `EXECUTION_SERVICE_URL` and matching token against
that private endpoint. Do not send its service token over a public HTTP connection.

Deploy the controller and its Docker daemon on an isolated Linux execution host or
execution network with no application/database containers, volumes, credentials,
cloud metadata access, or shared application Docker daemon. The Docker client key
confers powerful access to that daemon. Protect it, restrict ingress to the trusted
controller, keep it outside candidate filesystems, and rotate it after compromise.
Private addressing, a Compose file, and `EXECUTION_HOST_VERIFIED=true` alone do not
prove isolation.

The production backend Compose file remains standalone with external PostgreSQL.
Configure its private `EXECUTION_SERVICE_URL` and token through the approved
deployment/secret mechanism only when that integration is authorized. Deployment
automation is default-disabled: no target host, SSH credential, cloud account,
migrations against an application database, rollout or rollback success is assumed.
Apply the additive SQL after backup and migration review.

`compose.release.yaml` is an optional overlay for a reviewed backend registry
digest. It targets the **application host**, never the execution daemon. After
operators configure `BACKEND_IMAGE=registry/repository@sha256:<reviewed-digest>`
and production secrets, the reviewable future rollout command is:

```text
docker compose -f compose.production.yaml -f compose.release.yaml up -d --no-build backend
```

This command has not been run. It requires explicit deployment authorization,
approved infrastructure, schema migration and verified health/rollback procedures.
Keep the previous reviewed backend digest for rollback; database migration rollback
requires its own reviewed plan. The overlay does not create a registry, host or
credentials, and does not enable candidate execution.

## Read-only preflight and live integration acceptance

`.github/workflows/execution-host-preflight.yml` is manual and defaults to skipped.
It never enables the worker or starts containers. Before opting in, provision a
restricted Linux x64 runner labelled `talentforge-execution-audit`, configure the
`member4-execution-host` protected environment with reviewers/approved branches,
and set repository variable `MEMBER4_EXECUTION_PREFLIGHT_ENABLED=true`.

Environment variables for that job are `EXECUTION_DOCKER_HOST`,
`EXECUTION_DOCKER_CERT_PATH` (an existing absolute directory on the runner),
`EXECUTION_PYTHON_IMAGE`, `EXECUTION_NODE_IMAGE`, and
`MEMBER4_EXPECTED_DOCKER_ID` (independently recorded daemon identity). The runner
must have Python 3.12+, Docker CLI, and the protected owner-readable mTLS key
preprovisioned. Never attach this credential-bearing runner to PR workflows.

Preflight reads daemon information and image metadata through explicit TLS options.
It checks the recorded daemon ID, Linux/cgroup v2, resource-control capabilities,
and preloaded approved runtime references. These are necessary preliminary checks;
they do not verify effective candidate restrictions or image contents.

Real candidate execution acceptance is intentionally **not wired into automatic
CI** and has not been run on Docker Desktop. After the host and runtime reviews,
authorize a disposable dedicated-host test run covering both runtimes and retain
evidence for:

1. Trusted staging, entrypoints, source file integrity, no symlink/path escape, and
   distinct trusted keeper/candidate identities.
2. Effective CPU, memory/swap, PIDs, read-only root, tmpfs size/noexec, dropped
   capabilities, no-new-privileges, and network denial.
3. Hard deadlines (including staging/start/cleanup delays), bounded output floods,
   cancellation, service restart, daemon outage, and confirmed owned-only cleanup.
4. Authenticated backend ownership, frozen manifests/source, public-only previews,
   hidden-output confidentiality, idempotent retries, and durable receipt recovery.
5. Task receipts without finalizing the parent assessment; final submission remains
   a separate Member 1/Member 3 operation.

## Protected backend deployment preparation

`.github/workflows/deploy-backend.yml` and `deployment/deploy_backend.py` prepare
a backend-only release using the existing production/release Compose files.
No deployment has been attempted. The job is manual, accepts only main/development,
and cannot schedule unless repository variable `MEMBER4_DEPLOY_ENABLED=true` is
explicitly configured. Its `apply` input defaults to false (read-only preflight).
It requires successful CI at the exact checkout revision and a fresh unchanged
High/Critical image gate. Existing blocking findings therefore prevent promotion.

Administrators must first create the protected `member4-application-deploy`
environment with independent required reviewers and approved branch restrictions,
and restrict runner group/label `talentforge-application-release` to this trusted
workflow. Never expose this application-host runner to PR code. Preprovision
Python 3.12, Docker/Compose, scoped registry pull credentials, and an existing
backend deployment; the workflow does not install tools or bootstrap production.

Protected environment variables:

| Variable | Requirement |
| --- | --- |
| `MEMBER4_DEPLOY_ENABLED` | `true` after deployment-owner approval, also required at repository level for scheduling |
| `MEMBER4_MIGRATION_APPROVED` | `true` only after schema compatibility, backup and rollback review |
| `MEMBER4_BACKEND_REPOSITORY` | Exact approved fully qualified registry/repository; no tag |
| `MEMBER4_APPLICATION_DOCKER_ID` | Independently recorded application daemon ID, separate from the execution daemon |
| `MEMBER4_COMPOSE_PROJECT` | Existing application Compose project name |
| `MEMBER4_PRODUCTION_ENV_FILE` | Absolute preprovisioned runner-owned mode-600 environment file outside checkout |

The supplied new and previous images must be distinct immutable digests in that
exact repository. The previous digest must already identify the running backend.
The new image's revision label must match the successful CI commit. Both images
must be Linux, non-root, without implicit volumes. Docker Desktop is rejected;
the script explicitly selects the local approved application socket and discards
inherited remote execution context/TLS settings. Effective Compose configuration
must contain only the backend and leave execution integration unavailable.
Compose configuration and Docker error output are captured without printing
production secrets. No migrations or database/volume management are performed.

With separate deployment authorization, `apply=true` pulls reviewed digests,
replaces only backend with `--no-build --no-deps --wait`, verifies the actual
running image, and checks fixed loopback `/health` and `/db-test` (`SELECT 1`).
On rollout/health failure it restores the verified previous digest and repeats
health checks; the workflow still fails. If rollback also fails, an operator must
intervene. External HTTPS ingress and business smoke tests remain separate checks.

The restricted runner can reproduce an approved rollback using its protected
environment file and the previous digest:

```text
BACKEND_IMAGE=<approved-previous-repository@sha256:digest> docker compose --project-name <existing-project> --env-file <protected-absolute-env-file> -f compose.production.yaml -f compose.release.yaml up -d --no-build --no-deps --wait --wait-timeout 90 backend
```

Then verify the image ID, `/health`, `/db-test` and external ingress. This is an
operator instruction, not a command run in this review. Do not roll back database
data or assume a previous application digest is schema compatible without review.

## Deployment work that still requires infrastructure decisions

The existing `compose.production.yaml` continues to configure the backend and an
external PostgreSQL connection. No deployment command, SSH account, production
host, cloud role, registry choice, or frontend hosting target has been fabricated.
Before the prepared deployment workflow is enabled, agree the target, protected environment,
scoped authentication, immutable image promotion, PostgreSQL migration/backup and
rollback procedure, private ingress/certificates, secret delivery, health checks,
logging retention, and operational alerting. Verify database migrations on a
disposable database first; do not delete or reinitialize application volumes.

Review the PR only after the local suites and GitHub CI pass. Configure and review
the manual release environments separately; then run publishing dry-runs and the
read-only dedicated-host preflight. Any live workload or deployment requires the
separate infrastructure approval and recorded host acceptance above.

Primary references:

- [GitHub environment protection](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
- [GitHub image publishing](https://docs.github.com/en/actions/tutorials/publish-packages/publish-docker-images)
- [Anchore scan action inputs](https://github.com/anchore/scan-action/blob/v7.4.3/action.yml)

## Separately approved dedicated-host acceptance suite

`ExecutionService/tests/test_dedicated_host.py` now provides controlled live test
fixtures as **unverified configuration code**. It has not been run on a daemon.
Ordinary unit discovery skips its live class before any Docker access. Its guard
unit tests use mocked metadata and remain safe to run locally.

The live class requires both `RUN_DEDICATED_EXECUTION_TESTS=1` and
`EXECUTION_ACCEPTANCE_APPROVED=true`. It additionally requires the existing
verified remote mTLS gate, both reviewed runtime digest bindings, an independently
recorded `EXPECTED_DOCKER_ID`, and a restricted Linux runner. Before creating any
container it reads daemon/image metadata, rejects Docker Desktop and nonempty
daemons, checks Linux/cgroup v2/resource/seccomp support, and verifies both images
are already loaded without implicit image volumes. A read-only check does not
prove host isolation; the separate infrastructure and image reviews remain
mandatory.

`.github/workflows/execution-host-acceptance.yml` is manual only. Its input defaults
to false, it accepts only `main` or `development`, and repository variable
`MEMBER4_EXECUTION_ACCEPTANCE_ENABLED=true` must explicitly permit scheduling.
Provision a separate `member4-execution-acceptance` GitHub environment with
required independent reviewers and branch restrictions, and restrict the
`talentforge-execution-acceptance` Linux x64 runner group to this trusted workflow.
The workflow requires that exact group and its matching dedicated runner label;
both must be provisioned by administrators before it can be scheduled.
Never expose that credential-bearing runner to pull request workflows.

That protected environment must supply the existing host/certificate/image
variables plus `MEMBER4_EXPECTED_DOCKER_ID`,
`MEMBER4_EXECUTION_ACCEPTANCE_APPROVED=true`, and `EXECUTION_HOST_VERIFIED=true`.
The last two are operator approvals, not proof generated by this repository.
Preprovision Python 3.12, the reviewed ExecutionService requirements, Docker CLI
with `seccomp=builtin` support, and an owner-readable mTLS key outside the checkout.
Use a disposable daemon with **zero existing containers** and no application or
database assets. The workflow installs nothing, never pulls images, and never
publishes, deploys, or enables the application's execution endpoint.

Only after the separate approval, the equivalent restricted-runner command is:

```text
python3 -B -m unittest ExecutionService.tests.test_dedicated_host.DedicatedHostAcceptanceTests -v
```

The twelve live tests cover both runtime versions and candidate UID, observed Docker
resource/security configuration, staged input, deadlines, bounded output, fresh
public/hidden case filesystems, preview cancellation, owned-container cleanup, and
a detached fixture terminated by the keeper without controller timer polling.
The added controlled fixtures prepare multi-file imports, syntax/runtime errors,
network/root-write/tmpfs-execution denial, memory ceiling and CPU quota behavior,
bounded PID exhaustion, cross-workspace filesystems and reopened-store orphan
recovery. They remain **not run** until a dedicated host is approved.
All source is fixed test code; do not substitute candidate programs or real hidden
tests. Cleanup targets only run IDs created by this suite and never deletes Docker
volumes or other workloads. The hard keeper deadline bounds a fixture if the test
client is interrupted; operators must still reconcile owned containers after any
runner/daemon outage.

Prepared fixtures do not establish effective restrictions until they pass on the
approved host. Full controller-process restart/daemon outage, all escape attempts,
application/database-host separation, end-to-end backend ownership and
candidate-visible hidden-result projection still require recorded acceptance.
No public untrusted execution may be enabled from this code-only addition or from
a unit-test pass.

The fixed Python/Node output wrappers encode child stdout/stderr and exit status
so Docker CLI diagnostics never become candidate-visible process output. Their
strict versioned base64 protocol is an output format, **not a trust boundary**:
the wrapper and candidate share UID 65534, so their output and exit status remain
candidate-controlled. Malformed, oversized or failed transport becomes a sanitized
infrastructure-unavailable result. The controller independently supplies request
and case identities, elapsed time, deadlines, output/resource ceilings and
confirmed cleanup; the backend alone compares expected results and awards points.
No scores, identity, elapsed time or cleanup claims are accepted from a wrapper.
