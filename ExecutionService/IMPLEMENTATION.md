# Member 4 execution implementation

## Execution worker status

The private v2 contract and a Docker-backed worker now exist in the existing
ExecutionService. The worker starts a trusted keeper and stages validated source through a fixed helper
inside the running workspace tmpfs,
creates a fresh container per test case, uses only digest-bound Python 3.12 or
Node 22 runtimes, captures bounded streams, enforces per-case and overall
deadlines independently of the controller, supports preview cancellation, checks ownership labels before cleanup, and
recovers owned containers and interrupted job records after restart.

The worker's execution gate is disabled by default. The current Compose
configuration does not set the gate, so `/workspaces/{workspace_id}/execute`
continues to return the compatibility 404 (mapped by the current backend to
501). Worker tests use a fake runtime; no candidate source was executed and no
candidate container was started during implementation or verification.

The gate requires all of the following operator-controlled settings:

```text
EXECUTION_ENABLED=true
EXECUTION_HOST_VERIFIED=true
EXECUTION_DOCKER_HOST=tcp://<dedicated-host>:2376
EXECUTION_DOCKER_CERT_PATH=<read-only-directory-with-ca.pem-cert.pem-key.pem>
EXECUTION_PYTHON_IMAGE=<reviewed-registry>/<image>@sha256:<approved-build-digest>
EXECUTION_NODE_IMAGE=<reviewed-registry>/<image>@sha256:<approved-build-digest>
```

`EXECUTION_HOST_VERIFIED` is an explicit operator acknowledgement, not
cryptographic proof of isolation. Do not set it until the dedicated daemon,
mutual TLS, host separation, resource controls, and image provenance have been
independently verified. The Docker CLI worker always targets the explicit
execution host and TLS certificates; existing workspace lifecycle Docker calls
remain unchanged.

### Runtime policy

Only `python-3.12` / `python` and `node-22` / `javascript` are supported.
`RuntimePolicy.from_environment()` snapshots trusted operator configuration;
`resolve()` requires the corresponding fully qualified digest binding:

```text
EXECUTION_PYTHON_IMAGE=<reviewed-registry>/<image>@sha256:<approved-build-digest>
EXECUTION_NODE_IMAGE=<reviewed-registry>/<image>@sha256:<approved-build-digest>
```

These are placeholders, not usable image references. No image digest has been
invented and no runtime image has been built or pulled by this phase. Digest
syntax validation does not establish image provenance or host isolation.
There is no fallback to `WORKSPACE_IMAGE`, a mutable tag, or an automatic pull.
The old lifecycle image setting retains its existing behavior.

The fixed runtime commands and frozen `DEFAULT_LIMITS` implement the approved
policy: 0.5 CPU, 256 MiB memory, 64 PIDs, 64/16 MiB no-exec workspace/temp
tmpfs, no network, read-only root filesystem, dropped capabilities, no-new-
privileges, bounded source/input/output, and at most a 300-second job budget.
The Docker adapter applies these options; tests inspect the generated Docker
configuration without starting containers. Enforcement still requires
verification on the approved dedicated host.

### Validation boundary

`parse_execute_request()` accepts private v2 JSON bytes, rejects duplicate keys,
non-finite values, malformed Unicode, excessive depth/complexity, unsupported
content encodings, extra fields, invalid types, and oversized bodies. It validates
all source paths/tree collisions, UTF-8 byte limits, entrypoint membership and
extension, runtime/language pairing, identity, deadline budget, purpose, and test
input framing. Both HTTP boundaries enforce streaming byte ceilings before JSON parsing;
the backend also rejects unsafe paths, malformed Unicode and tree collisions.

Files and test inputs are immutable tuples of frozen models. Canonical source
hashing sorts paths and preserves file content exactly. `fingerprint()` includes
the entire normalized private request, including identity, source, runtime,
policy, test manifest/input/order, limits, purpose, and deadlines.

Parsing is not admission or authorization. The gated HTTP handler enforces the
body byte ceiling while streaming, then calls `validate_admission()` with a
trusted clock, route workspace ID, and persisted workspace state/deadline. It
resolves approved digest bindings and requires the explicit execution-host gate
before any worker effect. The backend now verifies ownership and assessment admission, freezes private
request/grading snapshots in PostgreSQL and commits before controller HTTP calls.

`parse_run_observation()` validates PRIVATE process evidence, not scores. Call
`validate_for(request)` before accepting it. Expected outputs, pass/points fields,
Docker options and extra data are forbidden. Raw hidden output in these models
must never be returned to candidate APIs. Member 3 retains comparison/scoring.
Elapsed time is evidence and may exceed a budget because of stopping latency;
it is never silently clamped or used to extend a deadline.

`ContractError` and `PolicyError` have sanitized messages. Future handlers must
translate these errors instead of exposing Pydantic input/error data, source
snapshots, hidden stdin, exception contexts, or controller configuration.

### Verification

From the actual repository root, with Python 3.12 and the existing service and
backend test dependencies installed in the ignored `.venv`:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s ExecutionService/tests -v
```

ExecutionService unit tests include mocked worker success for both logical
runtimes, invalid source, hard deadlines, output flooding, runtime errors,
cancellation, cleanup failure, durable idempotency, restart recovery, source
staging order, container ownership, and generated container restrictions.
The Docker CLI and process launches are mocked; tests never start Docker or run
candidate source. Existing regression tests remain in `Backend/tests`. Use a
disposable test database for PostgreSQL checks; never point them at application
data.
Real Docker execution checks are not run from this shared application host.

The GitHub workflow includes:

- Python 3.12 contract, worker, and compatibility tests.
- Bandit static analysis and `pip-audit` for the controller's Python
  dependencies. Bandit's B108 rule is excluded because `/tmp` is an explicitly
  size-limited private tmpfs inside the workspace container, not a host temp
  directory.
- A Docker lifecycle integration test on an ephemeral GitHub-hosted runner;
  it starts only the fixed workspace keeper process and does not execute
  candidate source. The candidate execution worker has no automatic enable
  configuration in CI.
- Compose validation and local image builds for the existing backend, frontend,
  and workspace controller.

Runtime Dockerfile recipes and manual default-dry-run publishing configuration
are provided. Reviewed base/output digests, registry credentials and the dedicated
host are still absent. CI builds are not deployed artifacts. See
[`MEMBER4_DEPLOYMENT.md`](../docs/MEMBER4_DEPLOYMENT.md) for operator inputs,
restricted-runner preflight and guarded acceptance configuration.

### Integration and remaining coordination

- Backend run/submit retain synchronous compatibility. `?wait=false` opts into
  durable pending envelopes, polling and result ingestion. A configured backend
  reconciler finishes grading even after a candidate closes the browser.
- Stable UUIDs bind frozen source, settings, inputs and deadlines. Employer edits
  cannot change admitted grading. Retries retrieve the same run. Unknown records
  never cause automatic execution: they remain pending until their deadline and
  explicit controller confirmation of owned-resource cleanup.
- Member 2's HTTP workspace creates retry IDs, polls, resumes and cancels previews.
  HTTP abort alone does not cancel execution. Pending metadata is retained while
  mounted; browser reload/draft restoration remains a Member 2 persistence handoff.
- Member 3 comparators grade private observations in the backend. Preview receives
  only public cases. Candidate APIs exclude hidden evidence and aggregates.
  `test_and_review` retains `ai_pending` and deterministic evidence for Member 3.
- Task submit returns `task_submitted` and leaves the assessment `in_progress`.
  Only the existing assessment submit API finalizes it. Accepted grading survives
  workspace expiry; candidate cancellation of accepted grading is rejected.
- Members 1/3 must review the additive schema and candidate API projections.
  Member 2 must verify the real invitation/task route with the API flag.
- Member 4 must review image provenance and validate the dedicated host. Mocked
  Docker options do not prove effective kernel enforcement.

Before untrusted workloads are enabled, deploy the EXISTING ExecutionService
onto a dedicated Linux execution VM/host and separate Docker daemon. Verify
private authenticated TLS, effective resource/security restrictions, image
digests, no application/database assets on that daemon, no candidate socket or
secrets, and outage/deadline/cleanup behavior. A flag asserting isolation is not
verification. Keep the execution endpoint unavailable until that gate is met.
The development workspace Compose configuration mounts the local daemon socket
into the workspace controller, so it is not an acceptable candidate-execution
host boundary.

The separate disabled `compose.execution-host.yaml` uses explicit remote mTLS,
private controller state and no mounted socket. Neither configuration authorizes
public untrusted execution. The CLI must support Docker's `seccomp=builtin`
option; an unsupported option must fail closed. Validate effective restrictions
and keeper termination on the dedicated Linux host before enabling it.
