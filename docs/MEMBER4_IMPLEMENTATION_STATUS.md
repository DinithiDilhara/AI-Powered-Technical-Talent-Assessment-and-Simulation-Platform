# TalentForge Sprint 2 - Member 4 recovery implementation status

This is the historical recovery verification from 2026-12-14 (Asia/Colombo).
See [the final integration review](MEMBER4_FINAL_INTEGRATION_REVIEW.md) for later
integration fixes, hardened image scans, current tests and PR review requirements.

## Recovery context

- Repository: `C:\Users\User\Desktop\TalentForge-Sprint2\TalentForge-Sprint2`.
- Branch: `sprint2/member4-devops`; recovery started at `f7fc086`.
- All 18 pre-existing modified files were inspected and valid Copilot work retained.
- The existing FastAPI, PostgreSQL, frontend and ExecutionService architecture was
  preserved. No duplicate execution service was introduced.
- No reset, force push, merge, deployment or Docker volume deletion occurred.
- Public candidate execution remained disabled throughout verification.

## Implemented responsibilities

| Responsibility | Implementation and verification boundary |
| --- | --- |
| Python and Node execution | Logical runtimes `python-3.12` and `node-22`, fixed interpreter arguments and no candidate shell interpolation. Worker tests passed; real candidate execution on an approved host remained unverified. |
| Image creation | Backend, frontend and controller application images built locally. Runtime recipes require reviewed base/output digests and were not approved or built as candidate runtime artifacts. |
| Container lifecycle | A fresh container per case, immutable container IDs, ownership labels, cancellation, cleanup and restart recovery. The fixed trusted keeper lifecycle test passed against real Docker. |
| Source staging | Both boundaries validate relative paths, reserved names, tree/case collisions, UTF-8 limits, entrypoint membership and snapshot hashes. Fixed helpers stage source inside running tmpfs; source never executes on the host. |
| Resource restrictions | 0.5 CPU, 256 MiB memory/swap ceiling, 64 PIDs, 64/16 MiB workspace/temp tmpfs, read-only root, no network, dropped capabilities, no-new-privileges and seccomp builtin configuration. Effective new-worker kernel controls require dedicated-host acceptance. |
| Deadlines and output | Maximum 300-second job budget, per-case limits and lease-bounded previews. Separate keeper UID with absolute and monotonic deadlines. Case stream limits of 16 KiB, aggregate capture of 256 KiB and public stream limits of 64 KiB. |
| Durable integration | PostgreSQL receipts, stable run/request UUIDs, frozen source/settings/test/grading snapshots, polling, preview cancellation and browser-independent reconciliation. Database locks are released before controller HTTP calls. |
| Ownership and confidentiality | Candidate JWT ownership and accepted invitation admission. Preview executes only public cases. Hidden inputs, outputs, identities, statuses, timings, points and aggregates stay private. Expected outputs never reach the controller. |
| Submission lifecycle | Task submit returns `task_submitted` without finalizing its assessment. Accepted grading can finish after lease expiry and cannot be cancelled by the candidate. Review tasks retain deterministic evidence and `ai_pending`. |
| Frontend compatibility | Stable retry IDs, polling, mounted-session resume, server cancellation, frozen retries, accurate unavailable-grade messages and existing Member 3 starter snapshots. |
| CI/CD configuration | Tests, builds, dependency/image gates, Compose validation, default-dry-run publishing and separately guarded host acceptance. No production host, registry credentials or deployment success was invented. |

## Security and recovery behavior

- A request ID cannot be rebound to another workspace or source snapshot.
  Employer edits do not change an admitted grading manifest.
- Interrupted controller work becomes unavailable after confirmed cleanup; it is
  never automatically executed again.
- Missing metadata alone is not cleanup proof. A missing run stays pending until
  its immutable deadline and explicit controller cleanup confirmation.
- A `409 in progress` response leaves its durable receipt recoverable.
- Docker CLI/TLS diagnostics are never copied into candidate stderr. Same-UID
  wrappers are only an output format; controller/backend code owns identity,
  elapsed time, ceilings, deadlines, cleanup and grading.
- Malformed Unicode, duplicate/deep JSON, oversized uploads and non-finite values
  are rejected. Database errors do not log private failing rows or snapshots.
- Existing seed content was preserved while ambiguous PL/pgSQL variable scope was
  corrected and repeated seeding verified against unrelated assessments.
- JSON comparison distinguishes booleans from numbers. Numeric `1` and `1.0`
  compare equally; string whitespace normalization remains supported.

## Recovery-phase test evidence

A separate temporary PostgreSQL cluster and disposable schemas were used.
Existing application data was not modified.

| Check | Passed | Failed | Skipped or qualification |
| --- | ---: | ---: | --- |
| Backend full suite | 157 | 0 | 1 Docker test, subsequently passed separately |
| Final focused grading/workspace checks | 28 | 0 | Already represented in the full-suite coverage |
| Additional in-progress conflict regression | 1 | 0 | New focused test; 21 deselected |
| Real Docker keeper lifecycle/expiry | 1 | 0 | Candidate execution disabled |
| ExecutionService | 102 | 0 | One live class skipped, representing 6 test methods |
| Frontend Node tests | 39 | 0 | 0 |

The backend full run included 22 passing subtests. Service discovery found 108
methods; 102 executed. A skipped live class is not evidence that its six methods
passed. Later counts in the final review supersede this historical table.

- Frontend lint and asset build passed with the existing Monaco chunk-size warning.
- Three application image builds and five Compose configurations passed.
- Four workflow YAML files and four embedded Python programs parsed successfully.
- The existing ExecutionService Bandit medium/high gate passed, retaining its
  documented controlled-container `/tmp` B108 exclusion.
- The pinned Python requirements audit found no known vulnerabilities after
  updating dnspython to 2.9.2 and opentelemetry-api to 1.45.2. Sources:
  [dnspython advisory](https://github.com/advisories/GHSA-vvf4-9x63-8xvv) and
  [OpenTelemetry advisory](https://github.com/advisories/GHSA-mf5v-w3w3-f6cg).
- Host npm audit was blocked by its proxy during this phase. Later Docker-based
  audit and actual image-scan results are recorded in the final review.
- The first keeper attempt lacked the local `python:3.12-alpine` image. Reusing
  the already-built controller image's Python for that fixed keeper passed.
- Whitespace, Python syntax and heuristic credential-pattern checks passed.
  Pattern matching is not a complete secret-audit guarantee.

## Principal changed files

| Area | Paths |
| --- | --- |
| Controller | `ExecutionService/main.py`, `worker.py`, `contract_v2.py`, `.dockerignore`, runtime Dockerfiles and tests |
| Backend | Execution adapter/body/recovery helpers, workspace/evaluation routers and schemas, `evaluation_service.py`, `main.py` |
| Data and dependencies | `Backend/database/schema.sql`, `seed.sql`, `Backend/requirements.txt` |
| Frontend | `EngineeringWorkspace.jsx`, `workspaceService.js`, workspace tests |
| Operations | Four workflows, `.env.example`, production/release/execution-host Compose files |
| Documentation | Workspace/evaluation contracts, implementation/deployment reports and runtime image instructions |

## Recovery commits

`91c87c6`, `26fb2d7`, `5140719`, `32a20b9`, `f15ec5e`, `04e4c6a`,
`0b6a526` and documentation commit `a8f12f0`.

## Remaining boundaries recorded at recovery

The recovery estimate was 90% of Member 4 implementation. Dedicated-host
acceptance, reviewed runtime provenance and effective restrictions, production
migration/rollback, registry/ingress configuration and actual deployment remained
outstanding. Members 1-3 retain their assessment data-flow and review/rollup work.
The final integration report documents the current handoffs and updated estimate.

Keep `EXECUTION_ENABLED=false` and `EXECUTION_HOST_VERIFIED=false` until the
independent execution-host security boundary and runtime acceptance are verified.
