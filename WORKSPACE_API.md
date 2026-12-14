# Sprint 2 — Workspace backend

FastAPI stores candidate sessions in PostgreSQL and delegates container lifecycle
operations to the included `ExecutionService/` service. Docker is required only
when starting real workspace containers; automated tests use a fake Docker driver.

## Candidate API

All routes require a candidate Bearer JWT. Identity comes from the token; another
candidate's workspace returns 404.

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/workspaces` | Create or resume |
| GET | `/workspaces` | Latest 100 owned sessions, stored state |
| GET | `/workspaces/{uuid}` | Details and refreshed execution state |
| GET | `/workspaces/{uuid}/status` | Refreshed state and timestamps |
| POST | `/workspaces/{uuid}/heartbeat` | Record activity without extending expiry |
| DELETE | `/workspaces/{uuid}` | Terminate; safe to repeat |

Creation body: `{"assessmentId":21,"taskId":7}`. Use real database IDs, not
frontend demo IDs. Accept an invitation/start the submission first. New workspaces
require a coding task in a published assessment, an in-progress submission, and
a current accepted invitation. Existing sessions can resume after publication
closes, matching submission behavior.

Details include `workspaceId`, `assessmentId`, `taskId`, `submissionId`, `status`,
`createdAt`, `expiresAt`, `lastSeenAt`, `task`, and `files`. Task data is snapshotted
from the database, with instruction lines as an array. `files` is empty because
the current task schema has no starter-file field. Status responses include just
the workspace ID, state, expiry, and last activity.

## Session rules

Apply the additive `Backend/database/schema.sql` on existing installations; fresh
Compose databases apply it automatically. Never remove database volumes to migrate.

One candidate/task pair has one durable UUID. Creation returns 201; resume returns
200. Ended sessions cannot be recreated (409); retake/reset policy is separate.
States are `provisioning`, `ready`, `failed`, `terminated`, and `expired`.

The UUID is committed before external effects. Network failure leaves a retryable
record. Row locks and a unique index serialize concurrent operations. External
calls have a 10-second timeout and run while holding the workspace row lock.
Slow provisioning may outlive the caller's timeout. Retry with the same IDs; the
service persists its operation identity before calling Docker.

Expiry is the earlier of the assessment deadline and the task time limit from
first creation. Legacy submission timestamps are interpreted as UTC. Heartbeats
never extend expiry. The execution service must enforce expiry independently,
including when the browser disconnects. API reads also request expired cleanup.

Revoked invitations/completed submissions block active access but still allow
owned DELETE requests. Submission/revocation routes do not eagerly stop existing
containers; explicit DELETE and service-enforced TTL provide cleanup for now.

Errors: 401 authentication, 403 role/invitation, 404 missing/unowned resource,
409 ended/invalid attempt, 422 invalid input/non-coding task, 502 invalid execution
response, 503 unavailable storage/service. Retry 503 using the same IDs. Service
response bodies and credentials are never returned to candidates.

## Run the included Docker service

Install/start Docker Desktop using Linux containers. Set a unique random
`EXECUTION_SERVICE_TOKEN` of at least 32 characters in the root `.env`, then run:

```powershell
docker pull python:3.12-alpine
docker compose -f compose.yaml -f compose.workspaces.yaml up -d --build
```

The override connects the backend to the internal execution service. It does not
publish the execution service's port. It mounts the Docker socket only into that
trusted service, never into candidate containers. That socket grants host Docker
control: use this development setup on a dedicated machine/VM before accepting
untrusted workloads. The selected Docker controls are documented in the
[Docker run reference](https://docs.docker.com/reference/cli/docker/container/run/).

Containers use a fixed Python image, a non-root user, no networking, no added
capabilities, read-only root filesystem, bounded temporary storage, and CPU,
memory, and process limits. The current service provides container lifecycle;
file transfer, executing submissions, and grading remain separate features.

The service keeps durable session/tombstone records in the `workspace_state`
volume. Run one service replica and one Uvicorn worker. Do not delete that volume
while sessions exist. A background sweeper retries expired/failed cleanup every
10 seconds; the container's fixed process also exits at its absolute deadline
even if the service is offline. Cleanup resumes after service restart. The default
capacity is 20 active sessions. Images must be pulled ahead of time; request
handling never downloads an image.

For local startup, configure `Backend/.env` and restart the backend:

```dotenv
EXECUTION_SERVICE_URL=http://127.0.0.1:9000
EXECUTION_SERVICE_TOKEN=replace-with-at-least-32-random-characters
```

For Compose, configure the root `.env` with a hostname reachable from the backend
container. Leaving the URL unset intentionally returns 503, not simulated success.

The included service implements this contract (also usable by a teammate's replacement):

| Operation | Service endpoint | Requirement |
| --- | --- | --- |
| Provision/resume | `PUT /workspaces/{uuid}` | Idempotent by UUID after retries/timeouts |
| Status | `GET /workspaces/{uuid}` | Current state |
| Terminate | `DELETE /workspaces/{uuid}` | Stop/remove resources; repeated calls safe |

PUT receives `workspaceId`, `assessmentId`, `taskId`, `submissionId`, `expiresAt`
(ISO timestamp), and `task`. PUT/GET return `{"status":"ready"}` or another state
listed above. DELETE accepts any 2xx; 404 is also treated as already removed.
The adapter sends the configured Bearer token and does not follow redirects.
The service owns image selection, isolation, resource limits, and TTL cleanup.
Candidate source is never executed on the backend host.

The backend exposes `/workspaces/{uuid}/run`, `/workspaces/{uuid}/submit`,
`/workspaces/{uuid}/runs/{run_id}`, and `DELETE /workspaces/{uuid}/runs/{run_id}`.
Every execution and cancellation first verifies workspace ownership. Run is a
public-test preview; task submit evaluates the task's active public and hidden
cases, but leaves the parent assessment submission `in_progress`. The existing
`POST /submissions/{submission_id}/submit` endpoint remains the assessment-wide
finalization operation.

Existing synchronous calls remain supported. The UI uses `POST .../run?wait=false`
and `POST .../submit?wait=false`. A pending run returns HTTP 202 with `run_id`,
`workspace_id`, `task_id`, `status` (`queued`, `running`, `cancelling`) and empty
`test_results`/streams. Submit wraps the run in its `task_submitted` receipt.
Poll `GET .../runs/{run_id}` for the same pending or final shape. Candidate DELETE
is for previews; accepted task grading cannot be cancelled. Unknown cancellation
remains `cancelling` until termination/cleanup is confirmed.

The run/submit body accepts an optional `requestId` UUID. Callers should reuse
the same value on retries; the backend durably binds it to the workspace,
source snapshot, task test manifest, runtime settings, and deadline. Reusing an
ID with changed inputs is rejected. The backend persists the private request
receipt before calling the execution service and persists validated output
before marking the receipt complete.

Frozen request and grading snapshots survive employer edits and backend restart.
The configured backend reconciler ingests results independently of browser polling.
Missing controller metadata never triggers redispatch: it remains pending until
the frozen deadline has elapsed and the controller explicitly confirms cleanup.
Public stdout and stderr are each limited to 65,536 UTF-8 bytes. Hidden streams,
test IDs, timings, points and aggregates stay private. Infrastructure errors do
not create grading evidence. Workspaces now expose frozen Member 3 starter files.

The backend maps stored task configurations to the approved logical runtimes
`python-3.12` and `node-22`; mutable image tags are never sent as image
references. Only public test results, outputs, points, and aggregates are
returned to candidates. Hidden-case inputs and outputs are not returned by the
workspace APIs.

The execution worker and backend live-execution gate remain disabled by
default. `EXECUTION_SERVICE_URL` and a service token are not sufficient to
enable execution: a dedicated execution host, approved digest-pinned images,
and verified isolation controls are still required. Until then, live run/submit
fail safely and no candidate source is executed on the backend host or shared
application Docker daemon.

`Backend/database/schema.sql` adds the durable execution-receipt table,
candidate-only summary, and cancelled-run status. Apply this additive schema
change to an existing database before deploying the backend update.

## Tests

From `Backend`: `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`.
Set `TEST_DATABASE_URL` to enable PostgreSQL tests. They create/drop isolated
schemas without changing public tables and use a fake execution service.
Coverage includes authorization, ownership, invitation revocation, completed
attempts, invalid tasks, concurrent creation, timeout retries, expiry, heartbeat,
and termination failures. Real container behavior needs end-to-end testing once
Docker is available. The HTTP integration test runs the actual execution API
and backend adapter over localhost, replacing only the Docker driver.

For the real Docker integration test, ensure the Docker CLI is on PATH and set
both `TEST_DATABASE_URL` and `RUN_DOCKER_TESTS=1`, then run from `Backend`:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_workspace_docker_integration.py -v
```

This test uses the real backend routes, PostgreSQL, execution-service HTTP API,
and Docker engine. It checks creation, resume without duplication, resource
settings, heartbeat/status, termination, autonomous container expiry, and cleanup.
It creates an isolated database schema and removes its own containers afterward.

Historical verification recorded before this recovery, December 13, 2026:
117 regular/integration tests passed, followed
by the real Docker lifecycle test against Docker Engine 29.8.1 (Linux containers).
That record concerns workspace keepers, not Python/Node candidate execution.
Current recovery verification and blockers are in
`docs/MEMBER4_IMPLEMENTATION_STATUS.md`. No current live candidate acceptance is
claimed from the historical lifecycle record.
