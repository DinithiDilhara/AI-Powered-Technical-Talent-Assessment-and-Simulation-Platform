# TalentForge Sprint 2 - Member 4 handover

Verified on 2026-12-15 (Asia/Colombo). Branch: `sprint2/member4-devops`.
Verified implementation: `a4e1af4`, following security decision commit `c073e6a`.
[PR #17](https://github.com/DinithiDilhara/AI-Powered-Technical-Talent-Assessment-and-Simulation-Platform/pull/17)
is open, draft, targets `development`, and has pending Member 1/2/3 reviews.
No merge, deployment or public candidate-execution enablement has occurred.

## Completion report

Member 4 retained the existing FastAPI/PostgreSQL/frontend/ExecutionService
architecture and implemented:

- Python 3.12 / Node 22 allowlists, trusted digest bindings, strict v2 request,
  source/path/entrypoint validation and bounded source staging inside containers.
- Fresh containers per case, owned-only termination/cleanup, durable run identity,
  idempotent recovery, preview cancellation and independent hard deadlines.
- Configured 0.5 CPU, 256 MiB memory/swap, 64 PIDs, read-only root, no candidate
  network/socket/bind mounts, dropped capabilities, seccomp and non-root identities.
- Bounded output, authenticated workspace ownership, frozen grading snapshots,
  hidden-result confidentiality and task receipts separate from final assessment
  submission. The existing frontend adapter supports polling and retry recovery.
- Application/runtime image recipes, CI verification and audited image gates,
  plus default-disabled publishing, deployment/health/rollback and host-acceptance
  preparation. Configuration code is not evidence of successful deployment.

| Evidence | Verified result and qualification |
| --- | --- |
| Current focused policy/workflow tests | 31 passed; no failed/skipped tests |
| Recorded full backend verification | 164 passed, 34 subtests; disposable PostgreSQL; fixed trusted Docker keeper only |
| Recorded ExecutionService verification | 103 passed; live class skipped, representing 12 unrun acceptance methods |
| Recorded frontend verification | 44 passed under Node 22; lint/build passed |
| Build/configuration evidence | 3 application builds, 2 unapproved runtime review builds; 5 Compose configurations and 5 workflows validated |
| Recorded dependency audits | npm: zero at all severities; pinned Python audit: no known vulnerabilities |
| Verified implementation CI | PR run 49375269671: 6/6; push run 49375247383: 6/6; total 12/12 |

[PR CI](https://github.com/DinithiDilhara/AI-Powered-Technical-Talent-Assessment-and-Simulation-Platform/actions/runs/49375269671)
and [push CI](https://github.com/DinithiDilhara/AI-Powered-Technical-Talent-Assessment-and-Simulation-Platform/actions/runs/49375247383)
completed successfully at `a4e1af4`. Full suites were not repeated for this
documentation-only handover. A later documentation commit has its own automatic
checks; the PR records their actual status separately.

### Security qualification

CI artifact `16800943833` retains unfiltered Grype reports and the per-image
decision/digests. Raw High matches remain backend **10**, frontend **9**, controller
**10**, with zero Critical. They concern SQLite `CVE-2026-119586` and BusyBox
`CVE-2026-38753/38754/38755`; passing CI does not mean those images were patched.

The owner-authorized decision `TF-PR17-CI-2026-12-15` accepts only exact reviewed
application-image PR/branch CI inputs until **2026-12-18T00:00:00Z**. It checks
source/base/package/digest identity, preserves raw evidence and blocks unrelated
High/Critical findings, available fixes, changed inputs and expiry. Runtime images,
publishing, production and deployment are excluded; their gates remain unchanged.
See [the decision](MEMBER4_SECURITY_DECISION.md),
[policy](SECURITY_EXCEPTION_POLICY.md) and
[deployment guide](MEMBER4_DEPLOYMENT.md).

### Remaining acceptance and team handoffs

**Live Python/Node candidate execution, effective sandbox enforcement, dedicated
host/TLS connectivity and deployment have NOT been verified.** Only Docker
Desktop was available; no candidate program was run on it. Both execution flags
remain disabled, and runtime review artifacts are not approved deployment digests.

An infrastructure owner must provide an isolated Linux execution daemon, private
ingress/mTLS, restricted runner/environment access and reviewed runtime output
digests. Then authorize the existing guarded acceptance suite and record effective
resource/network/filesystem, deadline/cancellation, restart/outage and cleanup
evidence. The CI-only exception cannot supply this authorization.

Member 1 must review migration/backup and final assessment lifecycle. Member 2's
real assessment/invitation/final-submit/reload wiring remains a separate handoff.
Member 3 must review grading, runtime/memory authoring alignment and assessment/AI
rollup with Member 1. Requested GitHub reviews are not yet submitted approvals.

Member 4 delivery remains **90%: nine verified code/configuration checkpoints out
of ten**, with independently approved live-host acceptance outstanding. This is
not a production-readiness or containment-security percentage.

## Safe demo checklist

1. Show the branch, implementation commits, draft PR and the two successful CI
   runs. Distinguish the verified implementation from any pending later checks.
2. Explain the existing UI -> authenticated backend -> private ExecutionService
   -> dedicated Docker daemon design. Point out the disabled execution gate.
3. Show runtime/path validation, resource/timeout configuration and ownership/
   grading tests. Demonstrate recorded or mocked results as such, not live runs.
4. Show stable run IDs, public-only projections and task receipts in existing
   tests/API documentation; explain separate final assessment submission.
5. Open raw Grype and risk-review artifacts together. Identify the accepted
   findings, exact digests, narrow CI scope and UTC expiry.
6. Show the existing host template and twelve guarded acceptance methods. State
   they have not run live. Do not enable execution, deploy a controller, start
   candidate fixtures on Docker Desktop or present mock UI output as live grading.

## Viva questions and answers

1. **What does Member 4 own?** Secure execution infrastructure, lifecycle/resource
   policy, backend execution integration and CI/CD preparation; other members
   retain their assessment, UI and evaluation responsibilities.
2. **Does candidate code execute on the host?** The worker is designed to stage
   and execute it in fresh restricted containers. No candidate code was executed
   during this verification; live behavior awaits dedicated-host acceptance.
3. **Why restrict images and commands?** Logical runtime IDs map to trusted
   digests and fixed argument arrays, preventing arbitrary image selection and
   candidate-controlled shell interpolation.
4. **Why is Docker Desktop insufficient?** A shared daemon/kernel boundary can
   endanger application/data assets; flags and passing mocks cannot prove host
   isolation. Docker client credentials remain powerful even over TLS.
5. **How are runaway programs bounded?** CPU/memory/PID limits, case/job deadlines,
   an independent keeper, bounded output and owned-container cleanup are coded;
   effective kernel enforcement still needs real acceptance evidence.
6. **How are hidden tests protected?** Expected outputs stay in the backend.
   Previews contain public cases only; candidate projections omit private raw
   results, test identities, timing, points and hidden aggregates.
7. **What happens after retry or restart?** Immutable request/run identities and
   frozen snapshots prevent accidental rebinding/re-execution. Interrupted work
   becomes unavailable after confirmed cleanup, rather than inventing a grade.
8. **Does task submission finish an assessment?** No. A task receipt records that
   task's submission; the existing final-assessment API is a separate operation.
9. **Why can CI pass with High findings?** A documented owner decision temporarily
   accepts exact PR-CI risks. Raw findings remain visible and unrelated risks
   block. This is not a fix, blanket waiver or runtime/deployment approval.
10. **What is required for final acceptance?** Isolated host and approved images,
    verified TLS, live controlled acceptance, outstanding team wiring/reviews and
    separate deployment/security approval; renew/remove CI acceptance before expiry.
