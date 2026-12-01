# TC-01 dependency artifact enrollment — 27 November 2026

## 27 November 2026 — TC-01 dependency artifact enrollment candidate

- Deployed static API remains at `c71af79758b45333f599cb45d6854dc19ed1c395`. User terminal confirmed the previous TC-01 preparation script applied nine files and passed 157 focused tests on the full WSL checkout. No publication or deployment of that candidate.
- Dependency artifact enrollment candidate: extend existing namespace-scoped workspace planning to captured, explicitly referenced ConfigMap, Service, ServiceAccount and PVC definitions with one unique pinned plain-manifest file and complete file-level identity evidence. Verify regular Git blob identity and bounded parsed documents during repository analysis; reject unknown, duplicate, mixed Secret, ambiguous, namespace-omitted, stale and partial-analysis candidates for automatic enrollment. Existing artifacts and workload links are retained; no Secret-specific collection, no live exports or target creation added.
- Candidate snapshot: 58 focused tests passed across dependency planning and scope resolution. Full checkout regression of this increment remains pending. No claim of target readiness, deployed revision, or secret-free arbitrary configuration contents.
- Existing collector execution, storage, API contracts, target infrastructure and database schema are unchanged. Shared Python module bytes change (`artifact_workspace.py`, `deployment_sources.py`), so collector package compatibility must be reconciled under the existing release safeguards before any deployment. No bypass, collector redeployment or production change authorized.
- Existing source analysis lacks the new file-completeness evidence. After a consolidated authorized release, a source analysis refresh and workspace update will be required to enroll eligible new dependency files. No refresh or recollection now. Namespace-less standalone dependencies still need an explicit source-confirmation workflow. Target rendering, registry publication and authorized runtime execution remain outstanding.
- Detailed handoff: [TC-01 dependency artifact enrollment](docs/NAVIGAN_TC01_DEPENDENCY_ARTIFACTS_2026-11-27.md).

## Acceptance boundary

Only source artifact planning is implemented. The existing namespace-wide workspace is not an approved target deployment package; final exact migration scope, target mappings and admission remain separately gated. No direct Secret collection added; authorized repository bundles may still contain sensitive configuration. No target-ready claim or change to deployed collectors.
