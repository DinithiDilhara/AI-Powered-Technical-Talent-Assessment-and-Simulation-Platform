# Security-owner exception policy

The project requester explicitly identified themselves as the Member 4 security
owner on 2026-12-15 (Asia/Colombo) and authorized evidence-based, narrowly scoped
risk decisions in this task. That authorization is not a GitHub review, team
approval, branch-protection bypass, production approval or claim of remediation.

Every acceptance must identify CVEs, exact packages/versions/source identities,
affected artifact digests, approved source/base inputs, environment scope,
applicability, residual risk, compensating controls, owner and UTC expiry. Renewals
and source/base/package/scope changes require a new owner review. Acceptance must
fail closed on expiry, incomplete scan evidence or violated conditions. An
available verified patched version invalidates temporary no-patch acceptance.

High/Critical scanning must continue, with complete unfiltered reports retained.
Unrelated findings, increased severity and changed advisory namespaces remain
blocking. Never infer an exception from a successful CI run, a lower alternative
CVSS score, a mutable image tag or an old approval. Never silently extend expiry.

The initial decision `TF-PR17-CI-2026-12-15` is limited to the application-image
build verification in TalentForge CI on PR #17 / `sprint2/member4-devops`. It is
implemented by `.github/security/pr17-ci-acceptance.json` and
`deployment/ci_image_risk.py`; see `MEMBER4_SECURITY_DECISION.md` for its evidence.
The policy verifies the exact committed build-context trees, pinned bases,
installed APK source commits, CLI absence, image/scan identity and scanner status.
Each build's actual immutable image IDs/manifest digests and every accepted or
blocking match are recorded in `grype-ci-risk-review.json` beside raw Grype JSON.

It does not cover runtime images, other PRs/branches, registry publishing,
deployment, production traffic or candidate execution. Those workflows retain
their original unfiltered High/Critical gates. Public execution remains disabled
until separate dedicated-host/image approval and real acceptance are complete.

The decision expires at **2026-12-18T00:00:00Z**. Remove it after verified upstream
fixes/applicability corrections; otherwise CI returns to blocking on expiry.
Do not alter production protections or use a skip directive to avoid that result.
