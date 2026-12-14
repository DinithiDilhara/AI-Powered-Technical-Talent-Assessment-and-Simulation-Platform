# Member 4 image security decision record

Reviewed: 2026-12-15. Status: **TEMPORARY PR-ONLY CI ACCEPTANCE;
PRODUCTION/RUNTIME/PUBLISHING/DEPLOYMENT BLOCKED**.
The requester subsequently identified themselves as the Member 4 security owner
and explicitly authorized evidence-based narrow risk decisions. The decision
below implements that instruction; no external approval or GitHub review is
invented. No Grype ignore rules, VEX, severity-source or threshold change is used.
Unaccepted High/Critical matches remain blocking.

## Owner decision TF-PR17-CI-2026-12-15

- Authority: project requester, self-identified Member 4 security owner, current
  explicit task authorization to assess applicability and implement justified
  narrow exceptions. This is recorded authorization, not a submitted PR review.
- Issued: `2026-12-14T19:25:09Z` (December 15 in Asia/Colombo).
- Hard UTC expiry: **`2026-12-18T00:00:00Z`**; no automatic renewal.
- Scope: only the existing TalentForge CI application-image build checks for
  PR #17 and `sprint2/member4-devops`; not production operation, other branches,
  release publishing/deployment, runtime-image scans or candidate execution.
- Policy: [repository exception policy](SECURITY_EXCEPTION_POLICY.md) and the
  exact machine-readable decision in `.github/security/pr17-ci-acceptance.json`.

| Finding | Decision and evidence | Residual risk / conditions |
| --- | --- | --- |
| CVE-2026-119586, sqlite-libs 3.54.1-r0 | Conditional CI acceptance for backend/controller. Vendor identifies CLI recovery-pipeline behavior, not the core library. Installed sqlite CLI package and executable must both be absent. | Do not infer all SQLite use is safe. No untrusted recovery pipeline; private controller state; source/base/package inputs frozen. Runtime images excluded. |
| CVE-2026-38754, BusyBox source 1.38.0-r9 | Conditional CI acceptance: exact installed source includes the signed-off ifsbreakup backport. Raw CPE finding remains visible. | Not a scanner/database correction or blanket BusyBox exemption; source commit, binaries, namespace and severity must match. |
| CVE-2026-38753, BusyBox source 1.38.0-r9 | Explicit temporary residual-risk acceptance for ephemeral PR CI only. No verified stable update; no candidate code or candidate-supplied awk program is executed in these application builds/tests. | awk use-after-free remains a real defect; memory corruption risk is not declared fixed or inapplicable. No production/runtime acceptance; changed application code invalidates the decision. |
| CVE-2026-38755, BusyBox source 1.38.0-r9 | Explicit temporary residual-risk acceptance for ephemeral PR CI only. No request-controlled ash program/recursion is invoked by the reviewed application paths. | Stack exhaustion remains possible if vulnerable applets are invoked. Resource limits are only mitigation, not a fix; live candidate workloads remain prohibited. |

BusyBox rows apply only to `busybox`, `busybox-binsh`, `ssl_client` at
`1.38.0-r9`, APK source commit `670c4c332e98ff2e88db95867c088c82161d1cf5`.
SQLite applies only to `sqlite-libs 3.54.1-r0`, source commit
`f8081b25590214e2695a4faa77c7892bd902a4e8`. Namespace must be `nvd:cpe`, severity
must still be High and no fixed version may be offered. Critical escalation,
vendor-mapped findings, other packages/CVEs/versions and available fixes block.

The original evidence is PR run `49368187080`, artifact `16798813594`, source
`d9668934afef4aa28373d30b403080027846d68d`, Grype 0.122.1 with validated DB
v6.1.10 built `2026-12-14T06:33:18Z`:

| Application | Scanned manifest digest | Image config ID |
| --- | --- | --- |
| Backend | `sha256:93ae63d394114681d90182762639d4cd11a60426bb1c87bb92212af4713cfa99` | `sha256:ebbba83419deb690cbea6cf1da272656b8ab75153d0af85ad8a4ffd2d51bcaa1` |
| Frontend | `sha256:375ac396a6b89c7f7d345b245013900ecfa93285b59a460bacdc5b73ad1bd5a3` | `sha256:623ae22742f2a02a8deb5b51c88cbc2a03df32a66852665b31146efbe1d6d68c` |
| Controller | `sha256:d90c3b6e2ac7986af1760dd204b3aa21f65448e2c953806a8845c4751979f5bc` | `sha256:cab8586c33990640f7441a006e53036598de38bd1c117cf6e897acbb711bb8b4` |

Rebuilds have new artifact identities. Conditional acceptance extends only to
rebuilds satisfying the exact reviewed source-tree, pinned-base and installed
package identities in the machine-readable decision. Every current digest is
bound to its raw scan and recorded in the per-run risk-review JSON; mutable tags
alone cannot authorize a rebuild. Application Dockerfiles now pin the same
previously verified official Python/Node base manifest digests, without changing
interpreter versions or application APIs/dependencies.

Raw Grype scans retain `fail-build: true` / `severity-cutoff: high`. The existing
aggregate gate also requires successful risk evaluation, complete original scans,
and every required runtime scan. Missing, skipped, cancelled, altered, filtered
or expired evidence fails closed. Full JSON findings and risk disposition remain
downloadable together; a passing job means approved CI risk, not patched images.

Current stable APK indexes still publish SQLite 3.54.1-r0 / BusyBox 1.38.0-r9;
official Python/Node base digests and Alpine secfix mappings were rechecked and
are unchanged. No safe stable package upgrade was found. Custom unreleased
patch builds, edge repository mixing and severity-provider changes were rejected.
Publishing/deployment workflows keep their original raw image gates, so CI-only
acceptance cannot promote these vulnerable images.

## Reproduction and image mapping

Official Anchore Grype 0.122.1 was checksum-verified against its release checksums.
Its validated vulnerability DB was schema v6.1.10, built
`2026-12-14T06:33:18Z`. Scans used `--fail-on high`, normal advisory matching,
no ignores, no only-fixed filtering and no VEX. CI now retains independent JSON
reports even when a scan fails, and an always-run aggregate gate rejects failed,
cancelled, missing or skipped required scans. Configured runtime scans are required.

All five local review images use Alpine **3.25.0**, checked directly from image
contents; no edge repositories were added. The three BusyBox binary packages
share one source package; repeated rows are not distinct vulnerabilities.

| Local image | SQLite library | BusyBox binary packages | High / Critical matches after changes |
| --- | --- | --- | --- |
| `talentforge-member4-backend:alpine-security` | `sqlite-libs 3.54.1-r0` | `busybox`, `busybox-binsh`, `ssl_client` `1.38.0-r9` | 10 / 0 |
| `talentforge-member4-frontend:security` | absent | same three packages | 9 / 0 |
| `talentforge-member4-controller:final-review` | `sqlite-libs 3.54.1-r0` | same three packages | 10 / 0 |
| `talentforge-member4-python-runtime:unapproved-review` | `sqlite-libs 3.54.1-r0` | same three packages | 10 / 0 |
| `talentforge-member4-node-runtime:unapproved-review` | absent | same three packages | 9 / 0 |

Each BusyBox CVE produces one match per binary package (nine per image).
SQLite adds one. All these remaining matches use Grype namespace `nvd:cpe`;
`fix.versions` is empty. Alpine's current v3.25 secfix metadata contains no mapping
for these four CVEs. Scanner/provider disagreement remains unresolved; the
temporary CI disposition above does not change these raw scan results.

Local review tags/image IDs are not approved published registry digests. Runtime
builds ran only fixed interpreter-version/content assertions, with no candidate
files or workloads. No runtime binding or execution gate was enabled.

## Verified remediation in the Node runtime recipe

The initial Node base contained inherited global package-manager dependencies:
`cross-spawn 7.0.6`, `tar 7.5.22`, `brace-expansion 2.0.2`, `ip-address 10.1.0`,
`pacote 19.0.2/20.0.1`, `picomatch 4.0.3` and `sigstore 3.1.0`.
Grype reported **1 Critical + 43 High** matches, including nine BusyBox matches.
The existing v2 contract invokes Node directly and offers no package installation.
The recipe now removes inherited npm, Corepack and Yarn and their bundled trees,
without replacing Node or modifying application dependencies. Fixed build checks
verified Node **22.24.0** and package-manager absence. The fresh rescan reports
**0 Critical + 9 High**: 35 High/Critical matches were removed (1 Critical,
34 High). This is physical removal of unused code, not scanner suppression.

Examples of confirmed upstream fixes are cross-spawn >=7.1.0
([upstream advisory](https://github.com/moxystudio/node-cross-spawn/security/advisories/GHSA-ghv9-86vm-4v8m))
and node-tar >=8.0.0
([upstream advisory](https://github.com/isaacs/node-tar/security/advisories/GHSA-mpg7-vg3p-wc3m)).
No forced transitive upgrade was needed in the runtime image.

The same review verified a compatible parent tooling update for the frontend's
three moderate npm findings. Its existing `eslint ^10.10.0` range admits 10.17.0;
that release and `@eslint/config-array 0.23.7` admit minimatch 11.0.13, above the
[vendor's fixed 11.0.8](https://github.com/isaacs/minimatch/security/advisories/GHSA-c859-jr93-m5j4).
Only nine ESLint-family lockfile entries changed; root dependency declarations
and application code are unchanged. Node 22 tests/lint/build passed and the fresh
lockfile audit reports **zero vulnerabilities at all severities**. No major
override, ignore or audit-threshold change was used. The rebuilt frontend Grype
gate still fails on its nine High BusyBox package matches.

## CVE-2026-119586: SQLite

- Installed: `sqlite-libs 3.54.1-r0`, source `sqlite`, aports commit
  `f8081b25590214e2695a4faa77c7892bd902a4e8`; backend/controller/Python runtime.
- [SQLite vendor analysis](https://www.sqlite.org/cves.html) describes malicious
  schema text in CLI `.recover` output, interpreted as CLI commands when piped
  into a second unsafe CLI. It distinguishes this from a core-library bug.
- [SQLite 3.55.0](https://www.sqlite.org/releaselog/3_55_0.html), released December 7,
  makes recovery output start in safe mode. This verifies upstream hardening;
  it does not establish a compatible patched Alpine stable package.
- [Alpine stable recipe](https://github.com/alpinelinux/aports/blob/3.25-stable/main/sqlite/APKBUILD)
  still selects 3.54.1-r0. Edge's newer SQLite is not a safe stable-package mix-in.
- Exposure evidence: backend and controller Python report SQLite 3.54.1 and
  `shutil.which('sqlite3') is None`. Backend records use PostgreSQL; controller
  job state uses the SQLite library, parameterized statements and private state.
  No application `.recover` pipeline is implemented. Runtime contents still
  require a full provenance/content review before candidate approval.
- Mitigation: keep the CLI absent, never recover untrusted databases through an
  unsafe shell pipeline, keep state private, and leave candidate execution off.
- Recommended resolution: obtain vendor applicability/secfix confirmation and
  rescan a reviewed stable update. If the owner concludes this is inapplicable,
  obtain explicit scoped approval through the team's security process; no such
  production exception has been implemented here. Remaining risk: production and
  runtime gates remain blocked; only the conditional PR CI decision above applies.

## BusyBox CVEs

Installed source: `busybox 1.38.0-r9`, aports commit
`670c4c332e98ff2e88db95867c088c82161d1cf5`, in all five images. Installed
`busybox-binsh` and `ssl_client` identify that same source/version/commit.

| CVE | Defect and upstream evidence | Installed fix evidence / remaining action |
| --- | --- | --- |
| CVE-2026-38753 | `awk_sub()` use-after-free; submitted patch identified in the [maintainer discussion](https://lists.busybox.net/pipermail/busybox/2026-July/092392.html) | No verified released stable fix or Alpine secfix mapping found; request vendor confirmation/update |
| CVE-2026-38754 | `ash` `ifsbreakup()` out-of-bounds read; upstream commit `a448b6d5b21e5b21249391389b6f0551d9bea136` | Installed source recipe already includes `0040-ash-fix-out-of-bounds-read-in-ifsbreakup.patch`; Grype still reports High with no fixed version; owner/vendor applicability review required |
| CVE-2026-38755 | `ash` function recursion/stack exhaustion; submitted patch identified in the same discussion | No verified released stable fix or Alpine secfix mapping found; request vendor confirmation/update |

The [exact installed source recipe](https://github.com/alpinelinux/aports/blob/670c4c332e98ff2e88db95867c088c82161d1cf5/main/busybox/APKBUILD)
provides the backport evidence for 38754. It is not proof that the scanner is
cleared or permission to suppress the finding. The maintainer discussion reports
lower CNA scores than older High CISA-ADP metrics; no scoring-policy change was made.
The July discussion is historical evidence; the current stable recipe and
[Alpine secfix feed](https://secdb.alpinelinux.org/v3.25/main.json) were rechecked
on December 15 and did not provide a newer applicable mapped fix.

Application/controller startup uses fixed argument arrays, not candidate shell
interpolation. Candidate requests cannot select commands, images or host paths.
Nevertheless shell/awk binaries remain in these images, and a future candidate
can invoke them inside its sandbox. Network denial, read-only root, UID separation,
resource ceilings and deadlines reduce damage but do not repair BusyBox. Controller
Docker credentials remain powerful and require a genuinely separate execution
daemon; isolation flags alone are not a host boundary.

Recommended action: security owner reviews vendor backport/applicability evidence,
requests missing fixes/metadata, approves a compatible stable image update, then
rebuilds/rescans all affected artifacts. Do not mix edge packages, add unreviewed
source builds, delete SBOM metadata or change severity providers to obtain a pass.
Remaining risk: nine High package matches per image remain in raw results; their
temporary CI-only disposition expires automatically and does not authorize use.

## Infrastructure and approval boundary

The only available daemon is Docker Desktop (Linux VM, cgroup v2); contexts are
`default` and `desktop-linux`. No approved independent execution-host variables
or runtime bindings are present in this environment. No candidate program or live
acceptance fixture was executed there. The fixed trusted workspace keeper used
for lifecycle tests is not candidate execution.

The dedicated-host suite now prepares twelve guarded live tests; ordinary tests
skip that class before Docker access. Added fixtures cover multi-file imports,
syntax/runtime errors, bounded memory/PID/CPU checks, network/filesystem denial,
cross-workspace filesystem freshness and orphan recovery. **None has run live.**
An owner must provision the isolated host, approve reviewed output digests,
protect runner groups/environments and credentials, then authorize acceptance.
Full daemon-outage, controller-process restart, host separation and end-to-end
backend/frontend acceptance still need recorded operational evidence.

Production promotion is separately blocked by these image findings, absent
approved registry/hosts/secrets, migration/backup review, team reviews and pending
host acceptance. The prepared manual publishing/deployment workflows have not
been dispatched, and public execution remains disabled.
