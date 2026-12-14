# TalentForge Evaluation API Contract

## Authentication

All routes use the existing JWT Bearer authentication and role dependencies.

## Employer task and test management

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/assessments/{assessment_id}/tasks` | Create a coding task |
| GET | `/assessments/{assessment_id}/tasks` | List owned assessment tasks |
| POST | `/assessments/{assessment_id}/tasks/{task_id}/test-cases` | Create a test case |
| GET | `/assessments/{assessment_id}/tasks/{task_id}/test-cases` | List test cases, including hidden cases, for the owner |
| PUT | `/assessments/{assessment_id}/tasks/{task_id}/test-cases/{test_case_id}` | Update a test case |
| DELETE | `/assessments/{assessment_id}/tasks/{task_id}/test-cases/{test_case_id}` | Deactivate a test case |
| PUT | `/assessments/{assessment_id}/tasks/{task_id}/starter-files` | Replace task starter files |
| PUT | `/assessments/{assessment_id}/tasks/{task_id}/evaluation-config` | Configure runtime and scoring |
| GET | `/assessments/{assessment_id}/evaluations` | Retrieve deterministic evaluation summaries |

## Candidate task retrieval

`GET /candidate/tasks/{task_id}` returns only public test cases and starter files.
Hidden test names, inputs, descriptions, expected outputs, and private errors are not serialized.
`GET /candidate/submissions/{submission_id}/evaluations` also returns a
public-test-only summary and score; it never includes the hidden-derived
deterministic or final score.
The public score uses the accepted grading run's frozen scoring scale. Later
task/configuration edits and preview runs do not change it. Legacy runs without
a stored public projection return a public score of `0`; private grades are
never used as a fallback.

## Workspace execution

Run request:

```json
{
  "requestId": "f59d6f14-8f91-4c62-9a72-57f22d7182a9",
  "files": [
    {"path": "main.py", "content": "print('candidate source')"}
  ]
}
```

Run routes:

- `POST /workspaces/{workspace_id}/run`
- `POST /workspaces/{workspace_id}/submit`
- `GET /workspaces/{workspace_id}/runs/{run_id}`
- `DELETE /workspaces/{workspace_id}/runs/{run_id}`

Run and submit preserve the existing workspace ownership, active submission,
invitation, expiry, and workspace-ready checks. Run uses public tests only.
Task submit evaluates all active task tests and returns `task_submitted`; it
does not finalize the parent assessment. Assessment finalization remains the
separate `/submissions/{submission_id}/submit` operation.

`requestId` is optional for older clients, but clients should supply and reuse
the same UUID when retrying. It is bound to the workspace, source snapshot,
test manifest, runtime settings, and accepted deadline. The backend writes a
durable receipt before making the execution-service request.

Candidate workspace results include public test results and a public-only
summary. Hidden test identities, outputs, statuses, points, and aggregate
results are excluded from candidate responses.
For task submissions, the candidate-facing run status, exit code, duration, and
captured output are derived from public cases only; a hidden-case failure does
not change those fields.

## Execution result

```json
{
  "run_id": "uuid",
  "workspace_id": "uuid",
  "task_id": 1,
  "status": "completed",
  "stdout": "",
  "stderr": "",
  "exit_code": 0,
  "duration_ms": 25,
  "timestamp": "ISO timestamp",
  "test_summary": {},
  "test_results": [],
  "result_version": "evaluation-result-v1",
  "deterministic_score": 100
}
```

Allowed statuses:

- `completed`
- `failed`
- `timeout`
- `cancelled`
- `compilation_error`
- `runtime_error`
- `rejected`
- `unavailable`

## Member 4 execution endpoint

The backend calls:

```text
POST /workspaces/{workspace_id}/execute
Authorization: Bearer <EXECUTION_SERVICE_TOKEN>
```

Payload:

```json
{
  "contractVersion": "talentforge-execution-v2",
  "runId": "f59d6f14-8f91-4c62-9a72-57f22d7182a9",
  "requestId": "f59d6f14-8f91-4c62-9a72-57f22d7182a9",
  "workspaceId": "8b504e42-9edc-4405-a971-c97e6e5f91d7",
  "assessmentId": 1,
  "taskId": 1,
  "submissionId": 1,
  "purpose": "preview",
  "acceptedAt": "2026-12-14T12:00:00Z",
  "deadlineAt": "2026-12-14T12:00:30Z",
  "sourceSnapshotHash": "64-character lowercase SHA-256",
  "files": [{"path": "main.py", "content": "source"}],
  "programmingLanguage": "python",
  "runtime": "python-3.12",
  "runtimePolicyVersion": "runtime-policy-v1",
  "entryPoint": "main.py",
  "timeLimitSeconds": 30,
  "memoryLimitMb": 256,
  "executionMode": "candidate_visible",
  "testManifestVersion": "74b5f932-d28a-56c4-a530-dc50546d2d12",
  "tests": [
    {
      "testCaseId": 1,
      "visibility": "public",
      "stdin": "{}\n",
      "timeoutSeconds": 10
    }
  ]
}
```

The payload is illustrative; the backend generates the timestamps, canonical
source hash, workspace/assessment identifiers, and test-manifest version.

Task submit uses `purpose: "task_submission"`, `executionMode: "all"`, and
includes hidden-case stdin. Expected outputs remain in the backend and are not
sent to the execution service. The private v2 `RunObservation` must report
finished state, complete cleanup, matching run/workspace/task/source identity,
and the exact requested case set (a cancelled run may report a subset). The
backend evaluates these observations using Member 3's comparison/scoring
helpers; it never trusts service-supplied scores or test statuses.

The frontend opts into pending results with `?wait=false` on the public run/submit
API. The backend sends `Prefer: respond-async` privately and polls authenticated
`GET /workspaces/{workspace_id}/runs/{run_id}`. Pending observations carry no
grading evidence. Candidate task grading cannot be cancelled after acceptance;
preview cancellation stays pending until confirmed terminal cleanup.

Private GET includes the immutable `deadlineAt` query parameter. Unknown records
remain pending before that deadline. Only an elapsed deadline plus the controller's
`X-TalentForge-Cleanup: complete` confirmation allows unavailable/cancelled
reconciliation. There is no automatic execution replay after unknown controller
state. A backend lifespan reconciler completes accepted grading without a browser.

`json_exact` distinguishes booleans from numbers recursively; numeric JSON values
such as `1` and `1.0` compare equally. `test_and_review` stores deterministic evidence
and `ai_pending`, leaves `ai_score`/`evaluated_at` unset and keeps `final_score` at
its schema placeholder `0` until Member 3's review completes. Infrastructure
unavailability does not create evaluation evidence or overwrite a previous grade.

The service's candidate-code execution gate is disabled by default. Enabling it
requires a dedicated execution host, approved digest-pinned images, and verified
isolation. No candidate workload may use the shared application Docker daemon.
