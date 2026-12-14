# TalentForge Sprint 2 — Member 4 අවසන් implementation වාර්තාව

දිනය: 2026-12-14, Asia/Colombo. Branch: `sprint2/member4-devops`.

Actual Git root: `C:\Users\User\Desktop\TalentForge-Sprint2\TalentForge-Sprint2`.
Recovery ආරම්භ කළ commit එක `f7fc086` ය. එවිට තිබූ වෙනස් කළ ගොනු 18
ඉවත් නොකර පරීක්ෂා කර, වලංගු Copilot වැඩ මත implementation එක සම්පූර්ණ කර ඇත.
Existing FastAPI, PostgreSQL, frontend සහ ExecutionService architecture රැක ඇත.
Merge, push, deployment, Git reset හෝ Docker volume deletion සිදු කර නැත.

**අනුමත local implementation scope එක සම්පූර්ණයි. Public untrusted execution
තවම අක්‍රියයි. Dedicated host එකේ security enforcement තහවුරු කළ බව නොකියයි.**

## සම්පූර්ණ කළ වැඩ

| වගකීම | තත්ත්වය සහ සාක්ෂි |
| --- | --- |
| Python / Node execution | `python-3.12` සහ `node-22` පමණක්; fixed interpreter arguments, shell interpolation නැත. Worker/contract tests සමත්. සැබෑ candidate execution dedicated host එකක තවම පරීක්ෂා කර නැත. |
| Docker image creation | Backend, frontend, controller application images තුන local build සමත්. Runtime Dockerfiles සූදානම්; reviewed base/output digests නොමැති නිසා runtime images build/approve කර නැත. |
| Container creation / termination | Label ownership පරීක්ෂා කිරීම, immutable container IDs, case එකකට fresh container, cleanup/cancellation/restart recovery සකස් කර ඇත. Existing trusted keeper lifecycle test සැබෑ Docker මත සමත්. |
| Source validation / staging | Backend සහ controller දෙපස safe relative paths, reserved names, tree/case conflicts, UTF-8 bytes, entrypoint membership සහ source hash validate කරයි. Running tmpfs තුළ fixed helper භාවිතයෙන් source stage කරයි. Candidate source host මත execute නොකරයි. |
| Resource restrictions | 0.5 CPU, 256 MiB memory/swap ceiling, 64 PIDs, 64/16 MiB workspace/temp tmpfs, read-only root, network none, dropped capabilities, no-new-privileges සහ seccomp builtin configuration ඇත. New worker kernel enforcement තවම dedicated host එකේ සත්‍යාපනය කර නැත. |
| Deadlines / output | Maximum job budget තත්පර 300; case timeout සහ lease-bounded previews. වෙනස් keeper UID එකේ absolute සහ monotonic deadline ඇත. Case stdout/stderr stream එකකට 16 KiB, total captured 256 KiB, public stream එකකට 64 KiB සීමා ඇත. |
| Durable integration | PostgreSQL receipt, stable request/run UUIDs, frozen source/settings/test/grading snapshots, async polling, result retrieval, preview cancellation සහ browser-independent reconciliation සම්පූර්ණයි. HTTP අතර DB locks රඳවා නොගනී. |
| Ownership / confidentiality | JWT candidate ownership සහ accepted invitation admission checks ඇත. Preview public cases පමණි. Hidden inputs, outputs, IDs, statuses, timings, points සහ aggregates candidate APIs වෙත නොයයි. Expected outputs controller වෙත නොයයි. |
| Submission boundaries | Task submit `task_submitted` receipt ලබා දෙයි; parent assessment final නොකරයි. Accepted grading lease expiry පසුවත් සම්පූර්ණ කළ හැක. Candidate විසින් එය cancel කළ නොහැක. `test_and_review` සඳහා deterministic evidence සහ `ai_pending` රඳවා ගනී. |
| Frontend compatibility | Stable retry IDs, pending polling, resume, authenticated preview cancellation, frozen request retry සහ unavailable grading සඳහා නිවැරදි message/explicit retry ඇත. Existing Member 3 starter files workspace snapshot එකට සම්බන්ධ කර ඇත. |
| CI/CD code | Frontend/backend/service checks, dependency/image scans, Compose validation, image builds, default-dry-run publishing, read-only host preflight සහ independently gated acceptance configuration සූදානම්. Deployment target/credentials සාදා නැත. |

## වැදගත් recovery සහ security හැසිරීම

- Same request ID එක වෙනස් source හෝ workspace එකකට භාවිත කළොත් reject කරයි.
  Employer පසුව tests/runtime වෙනස් කළත් admitted grading snapshot වෙනස් නොවේ.
- Controller restart එකක interrupted work cleanup තහවුරු කළ පසු `unavailable`
  වේ. Candidate code ස්වයංක්‍රීයව නැවත ධාවනය නොකරයි.
- Missing controller record එකක් පමණක් cleanup සාක්ෂියක් නොවේ. Deadline එකට
  පෙර pending තත්ත්වයේ රඳවයි. Deadline පසු controller විසින් owned resources
  cleanup කළ බව explicit තහවුරු කළ විට පමණක් terminal reconciliation කරයි.
- `409 in progress` response එකකින් durable receipt එක terminal failure නොකරයි.
- Docker CLI transport/TLS diagnostics candidate stderr ලෙස නොදෙයි. Fixed
  in-container wrappers bounded base64 output format එකක් පමණි; candidate UID
  එකම නිසා ඒවා trusted grading boundary එකක් ලෙස නොසලකයි. Identity, elapsed
  time, deadlines, resource/output ceilings සහ cleanup controller විසින් පාලනය
  කරයි. Backend එක grading කරයි. Invalid framing සඳහා evidence සාදා නොදෙයි.
- Malformed Unicode, duplicate/deep JSON, oversized uploads සහ non-finite numbers
  reject කරයි. Database error logs වෙත failing rows/hidden snapshots නොලියයි.
- Existing seed script එකේ ambiguous PL/pgSQL names නිවැරදි කර ඇත. Sample
  content රැකගෙන repeated seed execution සහ unrelated assessments පරීක්ෂා කළා.
- JSON comparison තුළ `true` සහ `1` වෙනස්ය; numeric `1` සහ `1.0` සමානය.
  Whitespace normalization string comparisons සඳහා පවතී.

## පරීක්ෂණ ප්‍රතිඵල

Tests සඳහා වෙනම temporary PostgreSQL cluster එකක් සහ disposable schemas
භාවිත කළා. Existing application database එක වෙනස් කළේ නැත.

| පරීක්ෂණය | Passed | Failed | Skipped / සීමාව |
| --- | ---: | ---: | --- |
| Backend full regression | 157 | 0 | 1 Docker lifecycle test; පහත වෙනම ධාවනය කර සමත් |
| Final grading/workspace focused regression | 28 | 0 | 0; ඉහත tests නැවත ගණන් නොගත යුතුයි |
| අවසන් `409 in progress` regression | 1 | 0 | අලුත් focused test එක; 21 deselected |
| Existing real Docker keeper lifecycle / expiry | 1 | 0 | 0; candidate execution disabled |
| ExecutionService | 102 | 0 | Live acceptance class එක skipped; එහි test methods 6 ධාවනය කර නැත |
| Frontend Node tests | 39 | 0 | 0 |

Backend full run එකේ තවත් subtests 22 සමත්. ExecutionService discovery එකේ
methods 108 තිබූ අතර 102 ධාවනය විය. Live class skip එක unittest විසින් skip
entry එකක් ලෙස වාර්තා කරයි; එය live tests හයක් සමත් වූ බවක් නොවේ.

- Frontend lint සහ production asset build සමත්. Existing Monaco bundle size
  warning පවතී. Local Node version 26; CI Node 22 පරීක්ෂාව remote CI තුළ කළ යුතුයි.
- Application image builds 3/3 සමත්. Runtime recipe validation syntax පරීක්ෂා
  කළත් approved runtime images build කර නැත.
- Compose configurations 5/5 parser validation සමත්: development, workspace
  overlay, production, release overlay සහ dedicated execution-host template.
- Workflow YAML 4 සහ embedded Python programs 4 parse/compile සමත්.
- ExecutionService Bandit medium/high gate සමත්. Controlled container `/tmp`
  සඳහා existing B108 exclusion පවතී.
- Pinned requirements සඳහා Python dependency audit (`--disable-pip --no-deps`)
  අවසාන run එකේ known vulnerabilities 0. CI තුළ resolved dependencies සහ
  container images සඳහා checks වෙනම පවතී.
  `dnspython 2.9.2` සහ `opentelemetry-api 1.45.2` patch versions යෙදුවේ
  [dnspython advisory](https://github.com/advisories/GHSA-vvf4-9x63-8xvv) සහ
  [OpenTelemetry advisory](https://github.com/advisories/GHSA-mf5v-w3w3-f6cg)
  අනුවයි. ඒවා යෙදූ environment එකෙන් regression tests ධාවනය කළා.
- `npm audit` advisory endpoint එක process proxy connection failure නිසා
  සම්පූර්ණ කළ නොහැකි විය. Frontend vulnerabilities නැති බව ප්‍රකාශ නොකරයි.
- Image vulnerability scans CI තුළ configure කර ඇත; local image scans හෝ remote
  GitHub Actions execution සිදු කළ බව නොකියයි.
- මුල් keeper test attempt එකට `python:3.12-alpine` local image නොතිබුණා.
  Image download නොකර already-built controller image එකේ Python භාවිතයෙන්
  fixed trusted keeper test එක නැවත ධාවනය කර සමත් විය. Candidate source
  Docker Desktop daemon එකේ ධාවනය කර නැත.
- `git diff --check`, Python syntax සහ heuristic credential-pattern review සමත්.
  Pattern scan එක සම්පූර්ණ secret audit සහතිකයක් නොවේ.

## වෙනස් කළ ප්‍රධාන ගොනු

| කොටස | ගොනු |
| --- | --- |
| Controller / runtime | `ExecutionService/main.py`, `worker.py`, `contract_v2.py`, `.dockerignore`, `runtime-images/python/Dockerfile`, `runtime-images/node/Dockerfile` |
| Backend | `Backend/app/execution_service.py`, `execution_body.py`, `execution_recovery.py`, `main.py`, `routers/workspaces.py`, `routers/evaluation.py`, `workspace_schemas.py`, `evaluation_schemas.py`, `evaluation_service.py` |
| Database / dependencies | `Backend/database/schema.sql`, `seed.sql`, `Backend/requirements.txt` |
| Frontend | `Frontend/src/components/workspace/EngineeringWorkspace.jsx`, `workspaceService.js`, `Frontend/tests/workspace.test.js` |
| Tests | Backend execution/workspace/evaluation tests, new validation/recovery/seed regressions; ExecutionService worker/compatibility/private-run/dedicated-host tests |
| Operations | `.github/workflows/ci.yml`, `publish-images.yml`, `execution-host-preflight.yml`, `execution-host-acceptance.yml`, `.env.example`, `compose.production.yaml`, `compose.execution-host.yaml`, `compose.release.yaml` |
| Documentation | `WORKSPACE_API.md`, `ExecutionService/IMPLEMENTATION.md`, runtime image README, evaluation contracts සහ `docs/MEMBER4_DEPLOYMENT.md` |

## Local commits

| Hash | කාර්යය |
| --- | --- |
| `91c87c6` | Secure worker staging, deadlines, output handling සහ durable recovery |
| `26fb2d7` | Recovered backend v2 integration, ownership, snapshots සහ private grading |
| `5140719` | Frontend polling, resume, cancellation සහ truthful task receipts |
| `32a20b9` | Seed variable scope සහ PostgreSQL regression |
| `f15ec5e` | Python dependency security patches |
| `04e4c6a` | In-progress conflict එකේ pending receipt රැකීම |
| `0b6a526` | CI, runtime recipes, release configuration සහ gated host acceptance |

මෙම වාර්තාව සඳහා වෙනම අවසන් documentation commit එකක් ඇත; එහි hash සහ
අවසන් Git status chat වාර්තාවේ ලබා දෙයි. Push හෝ merge කර නැත.

## ඉතිරි blockers සහ PR පෙර පියවර

Estimated overall Member 4 completion: **90%**. මෙය engineering estimate එකකි.
අනුමත local code scope සම්පූර්ණ වුවත් production security acceptance සම්පූර්ණ නැත.

1. Members 1 සහ 3 සමඟ additive SQL migration, comparison semantics, public-only
   evaluation projection සහ `ai_pending` handoff review කරන්න. Existing DB එකට
   migration මෙහිදී apply කර නැත; backup සහ rollout review අවශ්‍යයි.
2. Member 2 සමඟ real backend assessment/task IDs සහ invitation flow API mode
   එකේ end-to-end පරීක්ෂා කරන්න. Browser reload එකක් පසු draft සහ active run
   restoration තවම Member 2 persistence handoff එකකි; mounted session resume ඇත.
3. මෙම branch සඳහා GitHub CI ධාවනය කර Node 22/Linux, npm advisory සහ image scans
   සාර්ථක බව ලබාගන්න. Remote push/PR මෙහිදී කර නැත.
4. Reviewed Python/Node base digests සපයා runtime recipes build/scan කරන්න;
   output provenance/SBOM review කර output digests worker policy එකට bind කරන්න.
5. Application/database assets වලින් වෙන් කළ dedicated Linux host/daemon එකක්,
   private authenticated ingress, mTLS keys, firewall, clock/resource/security
   controls සහ restricted runner groups/operators provision කර independent
   preflight සහ controlled acceptance කරන්න. Effective CPU/memory/PID/network/
   filesystem enforcement, outage/restart/cleanup සාක්ෂි රඳවා ගන්න.
6. Registry namespace/credentials, protected GitHub environments, approved
   artifact digests, deployment target, health/rollback සහ migration procedures
   provision කර release review කරන්න. Frontend production hosting choice එක
   team-ownedය; existing Vite development Dockerfile production image ලෙස publish
   නොකරයි.

Security boundary සහ runtime acceptance සම්පූර්ණ වන තුරු `EXECUTION_ENABLED=false`
සහ `EXECUTION_HOST_VERIFIED=false` තබන්න. Publication, deployment හෝ public
execution enable කිරීම සඳහා මෙම local implementation එක authorization නොවේ.
