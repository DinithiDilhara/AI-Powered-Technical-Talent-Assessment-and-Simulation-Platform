# Member 4 execution implementation

## Phase 1: policy and boundary validation

This phase adds `runtime_policy.py`, `contract_v2.py`, and service tests only.
It does not register `/execute`, dispatch jobs, transfer source, run candidate
processes, or change existing workspace lifecycle behavior. The current backend
continues to receive the existing safe 501 response for its missing execution
operation when the service is reachable. No environment switch enables v2.

The controller, backend, frontend, Compose, database, and existing API behavior
remain unchanged. CI now runs the contract suite and a gated workspace lifecycle
Docker integration test; this phase is still not a working or verified
untrusted-code executor.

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
policy: 0.5 CPU, 256 MiB memory, 64 PIDs, 64/16 MiB writable workspace/temp storage,
bounded source/input/output, and at most a 300-second job budget. These are
configuration ceilings; actual cgroup/deadline enforcement belongs to the next
phase and has not been demonstrated by policy unit tests.

### Validation boundary

`parse_execute_request()` accepts private v2 JSON bytes, rejects duplicate keys,
non-finite values, malformed Unicode, excessive depth/complexity, unsupported
content encodings, extra fields, invalid types, and oversized bodies. It validates
all source paths/tree collisions, UTF-8 byte limits, entrypoint membership and
extension, runtime/language pairing, identity, deadline budget, purpose, and test
input framing. A future HTTP reader must also enforce the byte ceiling while
receiving the body, before retaining an oversized request in memory.

Files and test inputs are immutable tuples of frozen models. Canonical source
hashing sorts paths and preserves file content exactly. `fingerprint()` includes
the entire normalized private request, including identity, source, runtime,
policy, test manifest/input/order, limits, purpose, and deadlines.

Parsing is not admission or authorization. Future handlers must also call
`validate_admission()` with a trusted clock, route workspace ID, and preview
lease deadline, verify persisted ownership/receipt state, resolve an approved
image, and check the verified execution-host readiness gate before any effect.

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

Existing regression tests remain in `Backend/tests`. Use a disposable test
database for PostgreSQL checks; never point them at application data. Real Docker
checks remain opt-in and must run on isolated test infrastructure. No candidate
source is evaluated by the new validation/policy tests.

The GitHub workflow includes:

- Python 3.12 contract and compatibility tests.
- Bandit static analysis and `pip-audit` for the controller's Python
  dependencies. Bandit's B108 rule is excluded because `/tmp` is an explicitly
  size-limited private tmpfs inside the workspace container, not a host temp
  directory.
- A Docker lifecycle integration test on an ephemeral GitHub-hosted runner;
  it starts only the fixed workspace keeper process and does not execute
  candidate source.
- Compose validation and local image builds for the existing backend, frontend,
  and workspace controller.

The runtime images, image publishing, and deployment automation are deliberately
not enabled: there are no reviewed runtime image digests, registry credentials,
or verified dedicated execution host in this checkout. CI builds are not
production artifacts.

### Coordination before the execution phase

- Member 1: commit stable run identities/snapshots before dispatch, provide
  ownership/receipt/deadline context, and release DB locks before HTTP calls.
- Member 2: support pending run envelopes, stable retry keys, cancellation,
  server drafts, and task receipts; HTTP abort is not cancellation.
- Member 3: normalize existing image-like runtime values to logical IDs; agree
  canonical path-sorted source hashing (the current backend helper retains file
  order), frozen test bundles and private observations, and preserve honest
  elapsed durations in the v2 public projection. The current backend sends none
  of the required v2 manifest/deadline fields and expects a synchronous result;
  it cannot be connected to v2 implicitly.
- The backend's current workspace submission route marks the whole assessment
  submission as `submitted`. Do not connect task-level execution to that route
  until the owner agrees the task-versus-assessment completion contract.
- Member 4: build trusted Python/Node keeper and staging images, implement fresh
  per-case execution, bounded streams, autonomous hard deadlines, cancellation,
  idempotent jobs and owned cleanup. Package the new modules deliberately: the
  current controller Dockerfile copies only `main.py` and starts `main:app`.

Before untrusted workloads are enabled, deploy the EXISTING ExecutionService
onto a dedicated Linux execution VM/host and separate Docker daemon. Verify
private authenticated TLS, effective resource/security restrictions, image
digests, no application/database assets on that daemon, no candidate socket or
secrets, and outage/deadline/cleanup behavior. A flag asserting isolation is not
verification. Keep the execution endpoint unavailable until that gate is met.
The checked-out Compose configuration instead mounts the local daemon socket
into the workspace controller, so it is not an acceptable candidate-execution
host boundary.
