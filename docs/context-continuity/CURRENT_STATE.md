# Navigan — current state

## Batch 1 integration checkpoint

- The local integration started from GitHub `main` at `5810ed8` and brings in the published Batch 1 checkpoint `09952a9` from PR #34.
- The integration candidate is under review. Regression results, publication, and the merge into GitHub `main` are pending.
- Batch 1 PROD rollout was reported complete in the 30 November handoff, with partial UI acceptance. The validation draft verified 0 of 22 selected source definitions. No live runtime checks were performed for this integration.
- Reconciliation of the reported Batch 1 release fixes with source remains open. Follow [the active task](ACTIVE_TASK.md) before continuing product work.

## Historical records

The following checkpoints are retained for reference. Use the integration checkpoint and active task above for current direction.

### Previous record on main

Status: RECONCILIATION REQUIRED. Repository documentation audit: 2026-11-24 (Asia/Kolkata). This record is not live deployment verification or authorization for product changes.

## Verified repository evidence at audit

- Default branch: `main`; observed HEAD `6ce589b9de85e22a86e5cf33cb038ef4b5b5fb41` (before this documentation change).
- Main continuity README begins with an 11 November 2026 override; it links to the 7 November handoff and the final 11 November consolidated daily checkpoint.
- `feature/restore-white-ui-ebs-csi` has a newer README override dated 16 November and additional follow-up entries in its daily starter/checkpoint. Observed HEAD `eb6b1e8fdda876ef32df6ccd4a6f900e4f20deba`. Its README refers to another historical feature branch; do not assume either is the user's active checkout.
- README on inspected storage review branches, migration target discovery branch and EKS readiness branch matches main README. This does not establish identical code or runtime state.
- Main's original root instructions pointed to the 23 October handoff. That is historical, not the default resume point.

## Recovery links

- [Historical kit index](README.md)
- [Main's recorded consolidated checkpoint](docs/NAVIGAN_DAILY_CHECKPOINT.md) — section "11 November 2026 — consolidated end-of-session checkpoint (current override)"
- [Main's referenced handoff](docs/NAVIGAN_SESSION_HANDOFF_2026-11-07_LATEST.md)
- [Master context and approved historical operating contract](docs/NAVIGAN_MASTER_CONTEXT.md)
- [Newer branch index at observed commit](https://github.com/shankamal/Navigan/blob/eb6b1e8fdda876ef32df6ccd4a6f900e4f20deba/docs/context-continuity/README.md)
- [Active task](ACTIVE_TASK.md)

## Current product state

Actual selected development branch and local working tree: UNKNOWN. Latest verified live frontend/backend, DEV/PROD parity and pending product task: UNKNOWN in this audit. No runtime checks performed. Recover relevant branch-specific evidence and reconcile later user-approved milestones before replacing these unknowns. Do not restart older tasks, replay deployments or treat a dated file as proof of runtime state.

## Maintenance contract

Maintain one concise state record on the authorized working branch: last verified date, source branch/commit, evidence links, implementation/test/deployment status separately, relevant decisions/exclusions, blockers and next action. Keep detailed history in the existing kit. When transferring context to main or another branch, review the difference; do not imply feature code or runtime changes were transferred with documentation. Update this record and ACTIVE_TASK.md together at milestones. Mark unverifiable pointers UNKNOWN rather than guessing.

### Previous record on the migration branch

## 27 November 2026 — TC-01 preparation-only release candidate

- Baseline `c71af79758b45333f599cb45d6854dc19ed1c395`; final target-preview WSL regression 279 passed and TypeScript passed. Consolidated review ZIP has 56 source/test/context files with verified checksums. No new PROD deployment.
- Freeze scope. Preparation-only gate separates draft create/list/get/cancel from runtime submission, approval and execution; preparation mode denies runtime transitions even if the runtime flag is accidentally enabled. Frontend uses the existing public runtime configuration, default off. No browser build-time flag or runtime executor activation. No new AWS writes in this increment.
- Release blockers: migration 034 and scoped database grants; four JWT-protected draft routes and existing integration/permission verification; reviewed exact target policy; collector compatibility (artifact_workspace.py and deployment_sources.py changed, current gate compares exact bytes). Existing collector package exception is not valid for this release. Review worker rollout/compatibility before deployment. Release candidate requires full integration and authenticated UI acceptance. Workload-only, data separate, no runtime or workload writes.
- Next: review read-only production preflight evidence and consolidated release diff; agree on collector rollout, schema/route/config changes, then publish and deploy via existing governance. Do not redeploy static compatibility release.

## 27 November 2026 — TC-01 target package draft preview

- PROD static compatibility baseline remains `c71af79758b45333f599cb45d6854dc19ed1c395`. Source preparation API applied in WSL, 262 focused backend tests and frontend TypeScript validation passed. All local TC-01 work remains uncommitted; no new Git or AWS changes.
- Extend the existing feature-gated draft API with optional explicit target mapping selections: retain selected source namespaces, choose image repositories, and identify reviewed controller-managed claim bindings. Use the saved storage mapping records; derive source image digests from collected server-side artifacts rather than browser assertions. Reuse the exact pinned export and source definitions within the existing bounded reader, caching identical verified bundle reads. Run the existing integrated target package pipeline only after registration and policy verification. Persist the selection and a redacted diagnostic report in the existing draft context, not the raw package. A blocked target preview preserves valid source coverage and a reason code.
- Resolve target registration through existing scoped Cluster Management repository and customer checks. Match the saved target, approved environment version, active ownership, source assessment and current connector inventory revision, identity and timestamps. This is a registered target binding, not live Kubernetes transport authentication. Destination authorization requires explicit server-owned policy; the candidate introduces optional, fail-closed configuration inputs `MIGRATION_PLATFORM_INSTANCE_ID` and `MIGRATION_TARGET_PREPARATION_POLICY` (list of exact customer/environment/cluster/platform/repository entries). No deployment configuration, credentials, infrastructure or IAM policy is modified. Configuration format and actual policy values require review before any rollout; the allowlist is not a registry write grant.
- Existing UI gains an optional offline preview form and displays redacted target resource counts and preparation blockers. All existing execution gates are retained; preview drafts cannot transition to submit/approve/execute. No new routes or DB schema beyond the existing disabled runtime-validation foundation. Existing clients may omit the preview. Source namespace changes across clusters remain unsupported; no persistent data transfer or automatic resource adoption.
- Reconstructed-source regression: 279 passed, including 17 preview tests with actual bundle/manifest processing, mocked DB/registered target records and S3 reads, cross-scope policy denial, changed connector revision and rejected execution. The actual WSL application and frontend TypeScript validation are pending. Full integration with live AWS/DB, target observations, secret and namespace setup, trusted plan sealing, registry publication, separate executor registration, evidence persistence, API Gateway and DB migration deployment remain outstanding. Runtime and UI feature flags remain disabled.
- Next: review the server-owned destination policy and execution identity design before enabling it; implement the authorized target executor and connect persisted preparation to immutable execution inputs and runtime evidence. Avoid deploying standalone increments. Workload-only migration; persistent data handled separately.
- Handoff: [TC-01 target package draft preview](docs/NAVIGAN_TC01_TARGET_PREVIEW_2026-11-27.md).

## 27 November 2026 — TC-01 source preparation draft API integration

- PROD static compatibility release remains at `c71af79758b45333f599cb45d6854dc19ed1c395`; the integrated target package candidate was applied in WSL and 242 focused tests passed. No new Git commit, push or AWS changes.
- Extend the existing feature-gated validation draft POST with an optional export ID; old clients can still create a draft without an export. Resolve the export within the authenticated workspace/customer/migration using its server-generated key, S3 version, full-object checksum, KMS metadata and exact content. Check current inventory version, artifact pins, migration version and saved scope digest. Read only server-owned collected definitions and saved source namespace confirmations. Limit synchronous reads to 32 MB total and a 12-second budget checked between reads; larger exports require a future background preparation path.
- Persist a redacted source coverage snapshot and export/configuration digests in existing draft context. Recheck current context before non-cancel transitions and bind any future prepared plan to the selected export. Preserve existing renderer and executor blockers. No raw definitions, credential material, object keys or versions are returned in the diagnostic report. Existing draft UI accepts an optional export ID and displays resource-level preparation findings, clearly labelled as a saved snapshot rather than current target evidence. No new route or DB schema change beyond existing disabled runtime-validation foundation.
- Reconstructed-source regression: 262 passed, including scoped S3 mock reads, actual manifest parsing, draft persistence through mocked DB, and rejection of mismatched scope/export. Tests used a repository dependency excerpt from the merged branch; no live AWS or DB integration test. WSL application and frontend TypeScript validation pending. Backend/UI flags remain disabled; existing runtime-validation table migration and API Gateway wiring still require authorized rollout. Persisted reviewed target image/namespace/claim mappings, authoritative environment/platform/target identity, full target preparation API, registry writer, runtime executor and evidence persistence remain outstanding. Do not claim end-to-end readiness or deploy incremental helpers.
- Next: connect the existing integrated target package pipeline to reviewed server-owned mappings and authenticated target identity; preserve workload-only scope and separate data migration.
- Handoff: [TC-01 source preparation API](docs/NAVIGAN_TC01_SOURCE_PREPARATION_API_2026-11-27.md).

## 27 November 2026 — TC-01 integrated target package candidate

- PROD static compatibility baseline remains `c71af79758b45333f599cb45d6854dc19ed1c395`. Registry publication preparation applied successfully in WSL (five files, 234 focused tests passed). Prior WSL milestones remain preserved. No new Git commit, push or AWS changes.
- Integrate existing plain-manifest export resolution, reviewed namespace/storage/image rendering, controller-managed claim bindings, publication request preparation, target resource classification and registry evidence assessment in one internal `prepare_target_package` pipeline. Read the exact verified source bundle once; bind the full saved draft digest and current server-resolved context to the generated mapping and manifest digests using the existing ValidationBinding. Require a pinned export identity and Kubernetes-compatible target. Reject missing/mismatched context before reading artifacts.
- Separate the private server-only candidate package (manifest documents and storage pins) from the diagnostic report (resource identities, reason codes, counts and digests). Preserve Namespace/Secret prerequisites and controller-managed claim runtime requirements. Always retain authorization and runtime validation blockers; successful target GET and registry digest observations do not authorize deployment or establish workload pull access.
- Reconstructed-source regression: 242 passed, including eight integrated tests using real bundle parsing and export/image evidence fixtures. WSL application and focused regression pending. No worker registration, persistence/API/UI changes, actual registry push, live target observation or production deployment. Full checkout and live end-to-end validation remain outstanding. Current draft context resolver does not yet produce all required trusted binding fields: platform instance, environment, exact target identity, migration and export identity must be resolved from authenticated persisted records before calling the internal pipeline. Do not accept browser assertions or bypass existing governance.
- Next: wire the pipeline to the existing authorized backend preparation path using verified persisted export/mapping/target context, expose only the redacted diagnostic report through the existing UI, then integrate scoped registry/target workers and evidence persistence. Workload-only scope and separate persistent data handling retained. No individual helper deployment.
- Handoff: [TC-01 integrated target package](docs/NAVIGAN_TC01_TARGET_PACKAGE_2026-11-27.md).

## 27 November 2026 — TC-01 registry publication preparation (local candidate)

- Static PROD API baseline remains `c71af79758b45333f599cb45d6854dc19ed1c395`. User confirmed the target resource classification candidate applied five reviewed files and passed 211 focused WSL tests. Earlier dependency namespace frontend TypeScript check passed. No new Git or AWS changes.
- Add provider-neutral image publication request preparation against the exact ValidationBinding, immutable verified workspace export digest, source/target workload and container identities, reviewed image mappings and server-resolved exact destination repository allowlist. Deduplicate identical requests; reject conflicting artifacts, incomplete evidence and unapproved destinations. Bind each request to the version-pinned archive and its full SHA-256 and size. Recheck full archive hash and existing OCI content verification before a future writer may use it.
- Assess only fresh, authenticated destination manifest GET evidence using exact target references, binding and plan digests, response manifest byte hash and registry digest. Report manifest digest observation separately from complete image availability, pull authorization and target readiness. No credentials, raw manifest bytes or signed URLs in findings. Internal plans contain private storage pins and must not be exposed to clients.
- Focused reconstructed-source regression: 234 passed, including an actual OCI archive preflight fixture. Full WSL verification pending application. No live registry access or push, repository creation, database changes, API/UI integration or executor registration. This is a publication planning and verification foundation, not operational publication. The backend must resolve and persist approvals and pins, enforce storage scope, and authorize the separate provider-neutral writer with bounded leases, credentials and cleanup. Never trust client-supplied observations, allowlists or approval assertions.
- Next: integrate publication preparation and resource classification with persisted preparation and existing runtime validation contracts, implement an authorized registry writer (ECR first, generic contract), connect UI, and verify live publication and target pull access. Workload-only scope and separate persistent data handling retained. Do not deploy individual helpers.
- Handoff: [TC-01 registry publication preparation](docs/NAVIGAN_TC01_REGISTRY_PUBLICATION_2026-11-27.md).

## 27 November 2026 — TC-01 target resource classification (local candidate)

- Deployed static API baseline remains `c71af79758b45333f599cb45d6854dc19ed1c395`. User confirmed dependency namespace candidate applied ten reviewed files, 181 focused WSL tests passed and frontend TypeScript validation passed. Prior WSL runs: 157, 122, 123 and 138 focused tests (overlapping suites). No new Git or AWS changes.
- Add internal read-only classification of rendered ordinary Kubernetes resources against exact authenticated target GET observations and server-resolved ownership reviews. Bind evidence to the existing complete ValidationBinding, candidate manifest and mapping digests, exact namespaced API path, served API and active namespace. An exact object-specific NotFound response can yield CREATE_CANDIDATE; omission from inventory, forbidden/unavailable reads and stale observations do not establish absence. Conservative five-minute observation freshness bound for this candidate; not an execution authorization.
- Existing objects with explicit differing configuration are conflicts. Additional/defaulted configuration, controller ownership, deletion or missing ownership review remain review-required. An exact configuration plus reviewed UID, resourceVersion, candidate/observed configuration digests and binding yields REUSE_CANDIDATE only. Reports expose identities, reason codes and counts, not object contents. No mutation, takeover, admission or runtime readiness is granted.
- Focused reconstructed-snapshot regression: 211 passed. Full checkout validation of this increment is pending until application. No change to existing collector execution, database, public API, frontend or runtime adapter registration. Real target GET transport, trustworthy observation/approval persistence, controller-managed claims and Namespace/Secret prerequisites remain unresolved. Never accept client-supplied observations or approvals as trusted evidence.
- Next: connect prepared package, mapping and target observation records to the existing governed runtime plan; then implement registry publication and authorized target execution. Complete integrated tests and shared collector compatibility review before a consolidated release. Workload-only scope and separate data handling retained.
- Handoff: [TC-01 target resource classification](docs/NAVIGAN_TC01_TARGET_RESOURCES_2026-11-27.md).

## 27 November 2026 — TC-01 standalone dependency namespace confirmation (local candidate)

- Production API baseline remains `c71af79758b45333f599cb45d6854dc19ed1c395`. User confirmed the StatefulSet storage candidate applied seven reviewed files and passed 138 focused WSL tests. Prior focused WSL results: 157 preparation, 122 dependency enrollment, and 123 target rendering tests (suites overlap). No new Git publication or AWS change.
- Reuse the existing source-configuration confirmation API for captured v1 ConfigMap, Service, ServiceAccount and PVC dependencies whose standalone repository manifests omit namespaces. Require a current complete analyzed repository, exact Git commit/path, complete dependency-only file evidence, unambiguous document keys, exact selected source identity and explicit user confirmation. Exclude Secret and Namespace resources from this new enrollment path. Keep original workload confirmation behavior and require explicit standalone namespace confirmation rather than inferring it from a file path or workload name.
- Extend the existing workload evidence drawer with a dependency namespace confirmation action for one eligible pinned candidate. The UI saves through the existing source settings API; no new endpoint, schema migration, cloud operation or execution capability is added. Ambiguous or incomplete artifacts remain blocked. The source analysis and workspace must be refreshed after an authorized consolidated release; no refresh or production deployment now.
- Focused reconstructed-snapshot backend regression: 207 passed across namespace confirmation, dependency planning, scope, rendering, runtime core and integration. Full-checkout regression and frontend typecheck remain pending until the application script is run. The actual frontend working files were not included in the upload; application requires their exact checked-in Git blob identities and unique reviewed edit anchors.
- This remains source preparation, not proof of deployed Git revision, target creation/reuse or actual runtime compatibility. Existing shared collector package compatibility, target resource ownership/conflict review, persisted target mappings, target registry publication, API integration, authorized execution and durable evidence remain release blockers. Workload-only migration and separate data handling retained.
- Next: integrate a governed target preparation review (current scope and target inventory, reviewed manifest mappings and resource creation/reuse evidence); then target registry publication and runtime executor. Do not deploy disconnected increments.
- Handoff: [TC-01 dependency namespace confirmation](docs/NAVIGAN_TC01_DEPENDENCY_NAMESPACE_2026-11-27.md).

## 27 November 2026 — TC-01 StatefulSet storage rendering (local candidate)

- Production API remains at `c71af79758b45333f599cb45d6854dc19ed1c395`, checksum verified during prior release. User confirmed 123 focused WSL rendering tests passed, after 157 source-preparation and 122 dependency-enrollment tests (overlapping suites; do not sum as unique cases).
- Extended internal target manifest rendering to accept explicitly reviewed StatefulSet claim bindings for exact selected PVC identities and captured source inventory. The generated claim name and ordinal are consistency checks, not independent ownership proof. Require each active ordinal and captured source template/replica evidence, preserve source claim capacity/access/volume mode and require a consistent reviewed target mapping across replicas. Block standalone PVC definitions for represented claims and independently referenced claims in the selected manifests. Render only the StatefulSet template for those reviewed bindings; record represented identities separately; never silently omit unrelated missing definitions. No inference from claim naming alone.
- The candidate remains offline and not ready for execution. The strict existing preparation gate is unchanged. Reviewed binding inputs and inventory must be resolved from authenticated, version-bound backend records; no persistence or UI review workflow for these bindings exists yet. Source inventory does not prove actual PVC controller ownership. Existing target claims, retention policy, CSI provisioning/mount, target authorization and data migration are not established; workload-only scope retained. No Secret handling, registry publication, target cluster operations, or deployment added.
- Focused reconstructed-snapshot regression: 138 passed across rendering, scope, core and integration. WSL application and focused regression for this increment pending. No Git commit, push or production deployment. Shared collector compatibility review remains outstanding.
- Next: expose a governed preparation review with current source/target evidence and explicit binding confirmation; resolve standalone namespace-less dependency files without guessing identity; implement target resource conflict/reuse evidence, registry publication and authorized runtime validation. Avoid deploying disconnected helper increments.
- Handoff: [TC-01 StatefulSet storage](docs/NAVIGAN_TC01_STATEFUL_STORAGE_2026-11-27.md).

## 27 November 2026 — TC-01 target rendering candidate (local only)

- Deployed API baseline remains `c71af79758b45333f599cb45d6854dc19ed1c395`; no new AWS changes. User confirmed 157 focused tests passed for source preparation and 122 focused tests passed for dependency enrollment in the full WSL checkout (suites may overlap).
- Added internal deterministic rendering of ordinary plain Kubernetes manifests with exact selected source identities, reviewed same-namespace mappings, reviewed standalone PVC storage class/capacity/access-mode mappings and digest-preserving destination registry references for application and init containers. Integrated with verified source export and exact workload/container links in collected OCI evidence. Candidate digest and mapping digest are deterministic; original source manifests remain unmodified.
- This is an offline preparation candidate, not a public API, UI feature, sealed validation plan or execution package. Namespace and Secret prerequisites remain blockers; missing/ambiguous definitions are not ignored. No new target authorization, Secret material, image publication, storage provisioning, migration, or runtime adapter registration.
- Explicit limitations: StatefulSet volume claim templates, cross-namespace mappings, source-bound Service/PVC fields and other source-specific volume types require separate review. Target image reference must preserve the collected source digest; destination availability and pull authorization remain unverified. Current mapping inputs must be resolved from trusted current backend records before use. No readiness claim.
- Focused snapshot tests: 123 passed across rendering, scope, core and integration; full checkout regression for this increment pending. Existing collector shared-module compatibility must still be reconciled before a consolidated release. No commit, push or production deployment authorized.
- Next: complete StatefulSet template/PVC ownership and standalone namespace confirmation; connect trusted mapping records and target resource creation/reuse evidence, secure registry publication and authorized runtime execution. Preserve workload-only scope and existing collectors.
- Handoff: [TC-01 target rendering](docs/NAVIGAN_TC01_TARGET_RENDERING_2026-11-27.md).

## 27 November 2026 — TC-01 dependency artifact enrollment candidate

- Deployed static API remains at `c71af79758b45333f599cb45d6854dc19ed1c395`. User terminal confirmed the previous TC-01 preparation script applied nine files and passed 157 focused tests on the full WSL checkout. No publication or deployment of that candidate.
- Dependency artifact enrollment candidate: extend existing namespace-scoped workspace planning to captured, explicitly referenced ConfigMap, Service, ServiceAccount and PVC definitions with one unique pinned plain-manifest file and complete file-level identity evidence. Verify regular Git blob identity and bounded parsed documents during repository analysis; reject unknown, duplicate, mixed Secret, ambiguous, namespace-omitted, stale and partial-analysis candidates for automatic enrollment. Existing artifacts and workload links are retained; no Secret-specific collection, no live exports or target creation added.
- Candidate snapshot: 58 focused tests passed across dependency planning and scope resolution. Full checkout regression of this increment remains pending. No claim of target readiness, deployed revision, or secret-free arbitrary configuration contents.
- Existing collector execution, storage, API contracts, target infrastructure and database schema are unchanged. Shared Python module bytes change (`artifact_workspace.py`, `deployment_sources.py`), so collector package compatibility must be reconciled under the existing release safeguards before any deployment. No bypass, collector redeployment or production change authorized.
- Existing source analysis lacks the new file-completeness evidence. After a consolidated authorized release, a source analysis refresh and workspace update will be required to enroll eligible new dependency files. No refresh or recollection now. Namespace-less standalone dependencies still need an explicit source-confirmation workflow. Target rendering, registry publication and authorized runtime execution remain outstanding.
- Detailed handoff: [TC-01 dependency artifact enrollment](docs/NAVIGAN_TC01_DEPENDENCY_ARTIFACTS_2026-11-27.md).

## 27 November 2026 — TC-01 source preparation candidate (local review only)

- Verified deployed static API baseline: `c71af79758b45333f599cb45d6854dc19ed1c395`; the 27 November production Lambda package checksum matched the reviewed release. The functional report exercised the new checks, but all 22 selected resources remained pending evidence.
- TC-01 increment: distinguish Namespace and Secret prerequisites from ordinary missing source definitions; preserve exact saved source namespace confirmations; exclude only exact explicitly retired definitions; provide per-resource preparation findings; reject a prepared runtime plan when selected PVCs contradict `NO_PERSISTENT_DATA`.
- Focused snapshot test result: 136 passed using the uploaded Migration sources and the required repository dependency excerpts. Full checkout regression, publication and deployment are not established.
- No changes to collector implementation, runtime enablement, frontend, database or infrastructure. Target readiness remains false. Do not deploy this partial candidate.
- Missing dependency definitions remain unresolved. Existing discovery reports dependency source candidates, but workspace planning currently ignores separate dependency candidates. Next: design/review bounded dependency artifact enrollment with exact source provenance, selection, no new Secret material collection, and explicit namespace confirmations; complete reviewed target mapping/rendering, registry publication and authorized runtime executor integration. No inference of target resource absence, ownership or readiness.
- Detailed handoff: [TC-01 source preparation](docs/NAVIGAN_TC01_PREPARATION_2026-11-27.md).



## 27 November 2026 — Runtime validation local integration checkpoint

### Verified implementation
- Phase 2 static compatibility enhancements retained.
- RV-01 through RV-10 local foundation and integration
  candidate implemented.
- Backend regression: 836 passed, 1 skipped.
- Frontend regression: 622 passed across full run and
  isolated timeout recovery.
- TypeScript validation passed.
- Frontend production build passed.
- Static page generation: 29/29.
- Missing IBM Plex Sans dependency restored at locked version.
- Git diff validation passed.

### Current limitations
- Runtime execution remains disabled.
- Trusted target rendering and registry publication incomplete.
- Authorized target executor not registered.
- Actual runtime job execution and durable evidence pending.
- Database migration and API Gateway integration pending.
- No production deployment performed for this candidate.

### Mandatory architecture boundaries
- Cloud and container distribution independent core.
- EKS first target adapter.
- Customer, cluster and application independent.
- Separate authorized executor.
- Existing discovery connectors remain read-only.
- Workload migration only; persistent data handled separately.
- No hardcoded RetailFlow or target-cluster configuration.
- Preserve unrelated local changes.

### Immediate next action
Implement operational runtime validation as one consolidated
milestone covering trusted deployment preparation, authorized
target execution, evidence persistence, verified cleanup and
Target Compatibility report integration.

Review release blockers documented in:
docs/migration/runtime-validation-integration.md

No further full regression until substantive implementation
changes are completed. No commit, merge or production deployment
without the established review and authorization process.


## 27 November 2026 — Migration Phase 2 static compatibility checkpoint
### Verified baseline

- Repository: shankamal/Navigan.
- Branch: feature/restore-white-ui-ebs-csi.
- HEAD: 2d6475f0b390c185d381243b584558300cac9c7d.
- PR #29: Migration compatibility implementation merged.
- PR #30: Migration API release branch safeguard merged.
- PR #31: Reviewed collector compatibility safeguard merged.

### Production deployment completed

- Scoped Migration API production deployment succeeded.
- Migration Lambda package and production configuration verified
  by the deployment script.
- Existing Workspace Layout v2 preserved.
- Existing collector compatibility verified.
- Repository and image collectors were not redeployed.
- Source agents and frontend were not updated.
- No database schema or EKS infrastructure changes.
- RetailFlow functional assessment exercised the updated API.
- Target compatibility remains PENDING_EVIDENCE.

### Post-deployment functional findings

- Seven selected workloads and fifteen supporting resources.
- Twenty-two selected resources evaluated.
- Target EBS StorageClass mappings are configured correctly.
- Target StorageClass and CSI driver identity observed.
- Supporting Services marked RECREATE were incorrectly treated
  as excluded by the network dependency evaluator.
- Persistent data strategy in the saved draft remains to be verified.
- Actual provisioning, mounting, admission, scheduling,
  authorization and connectivity remain unverified.

### Phase 2 implementation — locally completed

1. Network dependency scope:
   Recognize MIGRATE and RECREATE treatments.
   Preserve independent target connectivity safeguards.

2. Storage mapping requirements:
   Compare mapped capacity against source PVC requirements.
   Identify access-mode mapping discrepancies.
   Preserve legacy mappings and stale-evidence safeguards.

3. Advanced scheduling:
   Calculate observed regular and init-container request floor.
   Evaluate combined capacity, selectors and tolerations.
   Avoid false conclusions from missing toleration values.
   Effective demand and actual placement remain unverified.

4. Identity evidence:
   Evaluate planned ServiceAccount and Secret dependencies.
   Correlate named accounts with current target inventory.
   Preserve effective RBAC and registry authorization gates.

5. Target networking:
   Correlate Services, Ingresses and NetworkPolicies.
   Distinguish observed identities from missing observations.
   Do not infer connectivity, ownership or policy enforcement.

6. Consolidated readiness:
   Prevent source-first DIRECT or ASSISTED recommendations
   when required resource-level compatibility remains unresolved.
   Preserve existing source blockers and legacy behavior.

### Consolidated regression

- 708 passed.
- 1 skipped.
- 0 failures.
- Execution time: 41.11 seconds.
- git diff --check passed.
- Six modified files and six new files.
- Tracked diff: 500 insertions and six deletions.
- New untracked implementation and tests are additional.
- Exact reason for the current skipped test not re-established.

### Phase 2 files

Modified:
- src/navigan/modules/migration_management/network_evidence.py
- src/navigan/modules/migration_management/resource_compatibility.py
- src/navigan/modules/migration_management/scheduling_evidence.py
- src/navigan/modules/migration_management/service.py
- src/navigan/modules/migration_management/storage_evidence.py
- tests/test_migration_network_scope_evidence.py

New:
- src/navigan/modules/migration_management/identity_evidence.py
- tests/test_migration_combined_scheduling_evidence.py
- tests/test_migration_identity_target_evidence.py
- tests/test_migration_resource_readiness_gate.py
- tests/test_migration_storage_mapping_requirements.py
- tests/test_migration_target_network_evidence.py

### Release status

- Phase 2 changes are locally implemented and regression-tested.
- Not committed, published, merged or deployed.
- Preserve all local implementation and unrelated working-tree files.
- Do not reset, clean, stash or switch branches.
- Do not repeat completed regression or production deployment
  without a meaningful implementation change.

### Remaining scope

Design governed runtime validation for:

- Kubernetes schema, admission and authorization.
- CSI provisioning, PVC binding and mounting.
- Effective Pod demand and actual scheduling.
- ServiceAccount, RBAC and workload identity.
- Target container registry authorization.
- Service routing, DNS, ingress and network policies.
- Evidence-backed migration readiness and approval.

### Architecture and scope boundaries

- Existing API-based Navigan architecture.
- Cloud and container distribution agnostic.
- Workload migration only.
- Persistent data migration handled separately.
- Backup and restore excluded.
- No manual per-cluster workaround.
- No connector permission expansion or infrastructure changes
  without approved design.
- No intermediate production deployment.

### Immediate next action

Review the existing artifact workspace, target connector,
GitOps execution and approval capabilities.

Prepare a governed runtime validation design covering
execution isolation, authorization, evidence binding,
timeouts, cleanup and failure recovery.

Obtain architecture approval before implementation.
Preserve all locally tested Phase 2 changes.

---

## Checkpoint — 27 November 2026 — Migration Compatibility

This checkpoint supersedes earlier pending Migration compatibility tasks.

### Development baseline
- Branch: feature/restore-white-ui-ebs-csi
- Base commit: 01273c5c1e05b322758a4dab3fede867aee9ac98
- Approved API baseline: bfdcea901168f86e982cd1e86f4e24f5d5572dcf

### Completed implementation
- Corrected source identity evidence contract.
- Automatic refresh of expired incomplete target evidence.
- Workload volume classification and workload-only storage scope.
- Separate scheduling request and placement evidence.
- Network dependency scope evaluation.
- Recovered generalized Kubernetes API discovery.
- Retained approved EBS GitOps GitHub helper.
- Reconciled production repository and service safeguards.
- Preserved target identity, connector ownership and expiry validation.
- Preserved storage mapping invalidation on target change.

### Validation
- Final regression: 626 passed, 1 skipped, 0 failed.
- Skipped integration test requires migrated disposable PostgreSQL.
- Git diff validation passed.
- Existing production Lambda package checksum verified.
- Migration repository source matches verified production source.
- Consolidated candidate is locally implemented and tested.
- Not yet committed, published, merged or deployed.

### Scope boundaries
- Workload migration only.
- Persistent data migration handled separately.
- No backup/restore implementation.
- No connector reinstall or private endpoint modification.
- Preserve API-based, cloud-agnostic architecture.

### Remaining capability backlog
- Advanced scheduling and placement validation.
- CSI provisioning and mounting validation.
- Target networking and connectivity validation.
- Effective workload identity and registry authorization.
- Kubernetes schema and admission validation.
- Consolidated execution readiness.

### Immediate next action
- Review and commit the consolidated Migration candidate.
- Publish through approved GitHub review workflow.
- Prepare a scoped production Migration API release.
- Obtain production deployment approval.
- Deploy and validate the RetailFlow compatibility report.

### Release preparation update
- Migration implementation commit: b77d579547870c2c1fb7c2301435ccf1490c3148.
- PR #29 merged successfully.
- Merge commit: 4cb103a4a7bb3d729e362f4d877c0f569ee8145d.
- Local and remote development branches synchronized.
- Migration API release branch safeguard updated.
- Standalone storage deployment restrictions retained.
- Deployment-specific regression: 57 passed, zero failures.
- Production deployment not yet performed.
- Next action: merge release safeguard PR, prepare and review PROD change set, obtain deployment approval.

---

## Work continuation and handoff

Once the user authorizes a scope, continue through implementation, fixes, testing, and verification. Carry out each known, available, authorized next step without waiting for another instruction. Reuse approval already given for the same action and scope. Ask only when a new decision, confirmation, or approval is required.

Any change to Navigan's architecture or design requires the user's explicit approval before implementation, even when the broader task is already authorized.

If blocked, continue independent work. State the exact blocker, who can clear it, and the next action. If the user must act, provide the exact command or decision, the expected result, and what resumes afterward.

Checkpoint: 2026-11-24 (Asia/Kolkata). Repository and local branch inventory reconciled; runtime evidence and some local-only code details remain outstanding.

## Verified repository and checkout

- Repository: shankamal/Navigan.
- User terminal confirmed WSL branch `feature/restore-white-ui-ebs-csi`, HEAD `689be50c3291d59c08a9ce3666a884344472270d` after PR #22 documentation-only fast-forward. Remote matched at verification. No tracked changes shown; nine untracked entries preserved. Recheck before edits.
- Governance merged into main in PR #21 (26c54546), synchronized to active branch in PR #22 (689be50). No product or infrastructure changes.
- Main's PR #20 merged governed EBS CSI enrollment at 6ce589b. Active branch has a distinct product history; do not merge main automatically.
- Active branch kit includes 15/16 November handoffs and later follow-ups. This checkpoint supersedes historical resume instructions, not approved architecture or scope exclusions.

## Local review branch evidence (user terminal)

| Branch | Observed HEAD | Scope indicated by commit history |
| --- | --- | --- |
| review/migration-eks-target-api | 2f308e9 | EKS target evidence and compatibility |
| review/migration-eks-target-ui | 544ceda | Assessment of existing and new EKS targets |
| review/prod-migration-target-discovery | b4ac7cc | Code-only production target discovery release |
| review/target-connector-inventory-prod | c35262e | Scoped connector inventory and GitOps ownership release |
| review/existing-eks-storage-enrollment | 74fa70e | Governed EBS CSI enrollment |

First four were not visible in the connected remote branch listing. Preserve local commits. Three-dot comparisons include inherited differences, not just changes in each tip. Publication, full code review and deployment are not inferred from branch names.

## Product checkpoint

- Frontend restoration source exists on active branch; running revision and final UI acceptance not verified here.
- Governed EBS CSI enrollment merged into main; per-cluster state requires runtime evidence.
- Production migration API rollout and checksum verification previously reported in project discussion; connector inventory rollout also reported. No new AWS checks in this task. Exact currently running artifacts and DEV/PROD parity are unknown.
- Migration target UI is a local review candidate; publication and deployment unverified.
- Pending user-directed task: recover or rebuild shared EBS StorageClass GitOps for existing Navigan-managed EKS clusters. Prior review bundle unavailable per discussion. Follow approved API-based design and checked-in templates. See ACTIVE_TASK.md.
- The product implementation base branch must be confirmed independently of the current checkout. Do not replay historical releases.

## Recovery links

- [Active task](ACTIVE_TASK.md)
- [Historical kit index](README.md)
- [Daily checkpoint](docs/NAVIGAN_DAILY_CHECKPOINT.md) — 24 November reconciliation entry
- [16 November handoff](docs/NAVIGAN_SESSION_HANDOFF_2026-11-16_LATEST.md)
- [15 November handoff](docs/NAVIGAN_SESSION_HANDOFF_2026-11-15_LATEST.md)
- [Master context](docs/NAVIGAN_MASTER_CONTEXT.md)

Maintain this concise record and ACTIVE_TASK.md together after verified milestones. Preserve historical records. Distinguish source, tested, published and deployed state. Keep customer identifiers, private runtime evidence, credentials and secrets out of public documentation.
