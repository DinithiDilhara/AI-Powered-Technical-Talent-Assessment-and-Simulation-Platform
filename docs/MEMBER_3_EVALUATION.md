# Member 3 Evaluation Architecture

## Scope

Member 3 provides the coding-evaluation data model, test-case management,
deterministic scoring, evidence format, and workspace execution integration.
It does not provide candidate code execution or Docker infrastructure. Member 4
owns isolated execution and must implement the execution operation described in
`EVALUATION_API_CONTRACT.md`.

## Database additions

The schema additions are additive and do not replace the existing assessment,
submission, workspace, candidate, or invitation tables:

- `coding_task_evaluation_configs`
- `coding_task_starter_files`
- `coding_task_test_cases`
- `coding_execution_runs`
- `coding_test_results`
- `coding_evaluation_evidence`
- `coding_evaluations`

Existing `submissions.answers` and `submissions.score` remain compatible.

## Test visibility

- `public` tests may expose name, description, input, expected output, and permitted result fields.
- `hidden` tests must never expose name, description, input, expected output, or private error text to candidates.
- Hidden test names are serialized as `null`; hidden result output is omitted.
- Candidate task retrieval queries only public test cases and starter files.
- Workspace task snapshots contain task metadata, never test definitions.

## Deterministic scoring

Each test case has a positive integer weight. A passed test earns the full test
weight; failed, timed-out, skipped, or errored tests earn zero. Duplicate test
results are ignored. The raw earned points are normalized against the task
maximum score.

```text
raw = sum(passed test weights)
available = sum(active test weights)
score = round(raw * taskMaximum / available), bounded by [0, taskMaximum]
```

A zero available-point result scores zero. Deterministic test scoring is not a
claim of creativity or engineering quality and no AI score is fabricated.

## Execution evidence

Evidence is immutable per submission/task/run and includes:

- source snapshot hash
- test summary
- execution metadata
- rubric version
- evidence schema version
- run timestamp

Evidence intentionally excludes unnecessary candidate profile data and must not
contain hidden test data.

## Sample tasks

The seed data includes:

- Find Duplicate Numbers
- Two Sum
- Balanced Parentheses

Public examples and hidden edge cases are separated in the database. The seed
script is idempotent.

## Member 4 dependency

The backend sends strict v2 requests through `ExecutionService.execute()` and
validates the private run receipt, cleanup state, request identity, source hash,
and test-case membership before evaluation. It uses this module's comparison
and scoring helpers rather than trusting execution-service scores.

Run is limited to public test cases. Task submit evaluates all active cases but
does not finalize the parent assessment submission. Candidate-facing workspace
responses include only public test outcomes and public-only summaries. The
execution worker remains default-disabled pending dedicated-host and runtime
image verification; candidate source is never run by the FastAPI backend.
