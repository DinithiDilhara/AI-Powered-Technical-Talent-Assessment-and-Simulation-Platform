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

## Workspace execution

Run request:

```json
{
  "files": [
    {"path": "main.py", "content": "print('candidate source')"}
  ]
}
```

Run routes:

- `POST /workspaces/{workspace_id}/run`
- `POST /workspaces/{workspace_id}/submit`
- `GET /workspaces/{workspace_id}/runs/{run_id}`

Run and submit preserve the existing workspace ownership, active submission,
invitation, expiry, and workspace-ready checks.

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
- `compilation_error`
- `runtime_error`
- `rejected`
- `unavailable`

## Member 4 execution endpoint

Member 3 calls:

```text
POST /workspaces/{workspace_id}/execute
Authorization: Bearer <EXECUTION_SERVICE_TOKEN>
```

Payload:

```json
{
  "runId": "uuid",
  "workspaceId": "uuid",
  "assessmentId": 1,
  "taskId": 1,
  "submissionId": 1,
  "requestId": "uuid",
  "files": [{"path": "main.py", "content": "source"}],
  "programmingLanguage": "python",
  "runtime": "python:3.12-alpine",
  "entryPoint": "main.py",
  "timeLimitSeconds": 30,
  "memoryLimitMb": 256,
  "executionMode": "all"
}
```

The response must validate as `ExecutionResult` and match both the workspace ID
and task ID. It must also match the requested run ID.
