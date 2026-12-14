# Member 4 image security decision record

Reviewed: 2026-12-15. Status: **BLOCKED, pending security-owner decision**.
This record is evidence, not an exception, VEX statement or permission to deploy.
No ignore rules, severity-source changes, threshold reductions or approved risk
acceptance have been applied. All High/Critical gates remain blocking.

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
for these four CVEs. Scanner/provider disagreement is unresolved, not a pass.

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
  exception has been implemented here. Remaining risk: the High gate is blocked
  and image applicability has not been independently approved.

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
Remaining risk: nine High package matches per image remain unresolved by policy.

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
