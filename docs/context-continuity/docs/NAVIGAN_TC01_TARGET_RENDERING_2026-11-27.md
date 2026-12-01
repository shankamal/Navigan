# TC-01 target rendering — 27 November 2026

## 27 November 2026 — TC-01 target rendering candidate (local only)

- Deployed API baseline remains `c71af79758b45333f599cb45d6854dc19ed1c395`; no new AWS changes. User confirmed 157 focused tests passed for source preparation and 122 focused tests passed for dependency enrollment in the full WSL checkout (suites may overlap).
- Added internal deterministic rendering of ordinary plain Kubernetes manifests with exact selected source identities, reviewed same-namespace mappings, reviewed standalone PVC storage class/capacity/access-mode mappings and digest-preserving destination registry references for application and init containers. Integrated with verified source export and exact workload/container links in collected OCI evidence. Candidate digest and mapping digest are deterministic; original source manifests remain unmodified.
- This is an offline preparation candidate, not a public API, UI feature, sealed validation plan or execution package. Namespace and Secret prerequisites remain blockers; missing/ambiguous definitions are not ignored. No new target authorization, Secret material, image publication, storage provisioning, migration, or runtime adapter registration.
- Explicit limitations: StatefulSet volume claim templates, cross-namespace mappings, source-bound Service/PVC fields and other source-specific volume types require separate review. Target image reference must preserve the collected source digest; destination availability and pull authorization remain unverified. Current mapping inputs must be resolved from trusted current backend records before use. No readiness claim.
- Focused snapshot tests: 123 passed across rendering, scope, core and integration; full checkout regression for this increment pending. Existing collector shared-module compatibility must still be reconciled before a consolidated release. No commit, push or production deployment authorized.
- Next: complete StatefulSet template/PVC ownership and standalone namespace confirmation; connect trusted mapping records and target resource creation/reuse evidence, secure registry publication and authorized runtime execution. Preserve workload-only scope and existing collectors.
- Handoff: [TC-01 target rendering](docs/NAVIGAN_TC01_TARGET_RENDERING_2026-11-27.md).

## Acceptance boundary

Do not seal or execute a candidate using this helper. The source export and mapping review are not runtime proof. No persistence, destination registry operations, public route or live worker added. The local draft remains deliberately disabled.
