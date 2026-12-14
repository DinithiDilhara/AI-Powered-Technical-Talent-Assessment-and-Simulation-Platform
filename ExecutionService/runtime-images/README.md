# Trusted execution runtime images

These recipes wrap reviewed Python 3.12 and Node.js 22 Linux images for the existing worker. They install no packages and include no candidate source, test data, application files, credentials, or Docker client/socket. The Node recipe removes inherited npm, Corepack and Yarn, including vulnerable bundled dependencies; v2 invokes Node directly and provides no package-install operation. Builds require `BASE_IMAGE` with a fully qualified SHA-256 digest and validate the interpreter version. The worker supplies its own fixed keeper/stager/program commands and runs the candidate as UID/GID `65534:65534`; image defaults use the separate keeper UID/GID `65533:65533`.

## Review and build

Run these future commands from the repository root on a trusted build machine after selecting and reviewing base digests. The placeholders intentionally require replacement. They are not approved image references.

```powershell
$pythonBase = 'docker.io/library/python@sha256:<reviewed-64-lowercase-hex-base-digest>'
$nodeBase = 'docker.io/library/node@sha256:<reviewed-64-lowercase-hex-base-digest>'
$pythonCandidateTag = 'talentforge/runtime-python:3.12-review'
$nodeCandidateTag = 'talentforge/runtime-node:22-review'

docker build --pull=false --network=none --build-arg "BASE_IMAGE=$pythonBase" --file ExecutionService/runtime-images/python/Dockerfile --tag $pythonCandidateTag ExecutionService/runtime-images/python
docker build --pull=false --network=none --build-arg "BASE_IMAGE=$nodeBase" --file ExecutionService/runtime-images/node/Dockerfile --tag $nodeCandidateTag ExecutionService/runtime-images/node
docker image inspect $pythonCandidateTag --format '{{json .Config}}'
docker image inspect $nodeCandidateTag --format '{{json .Config}}'
```

Review upstream provenance/signatures, platform/architecture, interpreter patch versions, dependency/image scan results, and inherited configuration before approval. In particular, reject bases with implicit `VOLUME` declarations, unexpected startup hooks, candidate-readable secrets, setuid programs or capabilities that violate the host policy, and environment hooks such as `LD_PRELOAD`, `PYTHONPATH`, `PYTHONHOME` or `NODE_OPTIONS`. Inspect image contents and an SBOM using the team's approved tooling. The recipes add no volumes; Dockerfiles cannot remove volumes inherited from a base.

Record the source commit, base manifest digest, Dockerfile, build platform, builder identity, SBOM, scan results and output provenance with the image review. The controlled publishing workflow must preserve build provenance and publish to an explicitly approved registry. A local image ID and a review tag are not the registry manifest digest used by the worker.

After approved publication, obtain and review the **output** image manifest digests. Configure `EXECUTION_PYTHON_IMAGE` and `EXECUTION_NODE_IMAGE` with those fully qualified `registry/repository@sha256:...` references. Never bind worker runtime policy to these review tags, arbitrary candidate image names, or the base digest in place of the reviewed output digest.

## Verification still required

Local unapproved review artifacts were built on 2026-12-15 using immutable official Python/Node base manifests. Only fixed trusted version/build checks were run, with no candidate files. See `docs/MEMBER4_SECURITY_DECISION.md` for scan evidence and remaining findings. These artifacts are not approved registry digests; no runtime acceptance test has been performed. Keep `EXECUTION_ENABLED=false`. Building images alone does not verify isolation.

Before enabling execution, verify the output digests on the dedicated execution host, the supported interpreter paths, non-root keeper/candidate separation, writable tmpfs staging, fresh filesystems for every case, disabled network, read-only root, effective CPU/memory/PID controls, independent deadlines, output limits, cancellation, restart recovery and ownership-checked cleanup. Run the opt-in execution acceptance tests there and record evidence. Do not run candidate fixtures on the shared Docker Desktop daemon. Host isolation, image approval, infrastructure details and successful acceptance tests remain release requirements.
