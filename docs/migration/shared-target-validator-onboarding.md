# Shared Target Assessment onboarding

Design checkpoint, 10 December 2026. Reviewed against main commit `f068844096c34c8f4f9869a16bcecefbf5820a55`.

## Scope

Use the same live assessment workflow for existing and future registered clusters. Retain the existing offline preview for every supported planning target. EKS is the first live adapter. Another platform can use the same registration and readiness contract once its adapter is implemented and reviewed. RetailFlow on `dbs-sims-clus2` is a verification case.

Keep this increment scoped to Kubernetes admission dry runs and the current bounded evidence reads. Image publication, persistent data transfer, live workload creation, migration execution and UI redesign are outside this increment.

## Current implementation

The Migration API uses `MIGRATION_EKS_ADMISSION_TARGET_ID` to decide which target may seal plans, submit them, approve them and queue them. Its execute path checks for saved plan inputs. The presence of those inputs alone does not establish executor readiness. The worker already filters job claims by target ID, verifies the stored plan digest and target registration, takes a fenced lease, and uses a constrained EKS transport. The ECS template already accepts a target ID, exact cluster ARN and dedicated task role.

Production live validation is disabled. The existing RetailFlow worker service is active at zero desired tasks and its role lacks an EKS access entry. The admission guard and namespace RBAC on that cluster are unverified. Draft `VAL-b1a0175d09124f9688483b06e9d8b6e4` remains the passing offline preview.

## Registration and readiness

Store one active validation registration per registered target with a monotonically increasing revision. Derive tenant, environment, platform and canonical target identity from Cluster Management. Restrict registration and changes to an authorized platform operator and audit enablement, namespace changes, re-registration, disablement and revocation. Keep endpoints and credentials server-managed. The migration operator selects a registered cluster through the existing workflow.

A registration records the adapter, executor identity, allowed namespaces, approval, and timestamps for readiness evidence. Ready requires all of the following:

- The target is active and bound to the current approved environment. The adapter supports the selected target.
- The approved worker identity can reach the target over its private route and authenticate to the exact target.
- The required Kubernetes admission policy and binding enforce dry-run-only requests for that identity. The worker has the scoped permissions needed for the approved namespace and required evidence reads. Verify these separately since admission policy enforcement and RBAC serve different purposes.
- The worker proves access to its target-scoped queue interface and reports a fresh heartbeat tied to the same registration revision. A running ECS task alone does not qualify.
- The request's selected namespaces are covered by the registration. Protected namespaces remain unavailable.

Keep deployment and proof collection behind the existing operator and release process. An offline preview can be created while registration is absent, inactive, unsupported or stale. The existing validation result should expose a specific blocker for that state.

## API, queue and worker changes

1. Replace the API's fixed target-ID environment lookup with a read of the current registration for the migration's selected target. Keep a global runtime kill switch and adapter switches as release controls. A target onboarding decision must not require a new API deployment.
2. Seal the registration revision, executor identity and allowed namespace binding alongside the existing target, source, evidence and rendered-plan digests. Recheck readiness at submission, independent approval and enqueue. Persist queue insertion and its authorization check transactionally. Existing offline drafts stay readable. A live submission needs a new draft sealed against the current registration.
3. Keep each worker scoped to one target, using the same template with target-specific inputs and no wider cluster permissions. Bind the database queue interface to the worker's authenticated target identity. Derive that identity from the authenticated principal rather than a caller-supplied target parameter. Review dedicated target logins with narrow grants or equivalent server-enforced isolation before enabling shared queue access. The current job filter remains a second check.
4. At claim, lease renewal, before dispatch, and when recording evidence, recheck the registration revision, authorization and plan digest. Disablement, expiry or a changed registration stops further dispatch and gives the affected job a diagnosable terminal or stale state. Expire abandoned leases without replay. Preserve prior evidence in the audit history.

Use migration 035's existing validation plan, job and evidence tables where possible. Introduce an additive registration migration and the least-privilege grants required by the reviewed queue interface. Enable nothing by migration default. Provision, pause, revoke and replace an executor using the same process whether the cluster existed before this feature or was onboarded afterward.

## Implementation and acceptance sequence

1. Build the registration, authorization and queue-binding checks behind the disabled flag. Verify migration compatibility, rollback by disablement, and preservation of existing offline preview and approvals.
2. Implement one reusable EKS onboarding procedure using the existing private worker template and dry-run guard. Cover identity, connectivity, policy and RBAC verification, heartbeat, namespace scope and operator-visible blockers.
3. Prove independent execution with two registered targets, including one added after API deployment. Verify an unready, revoked or expired target cannot queue or continue dispatching. Verify workers cannot claim another target's job, and that a stale registration or target mismatch prevents evidence from being accepted.
4. Verify dry-run behavior and enforcement in an approved test target with no persisted workload objects. Use RetailFlow for the authenticated pilot once private administrative access and target prerequisites are verified. A passing admission run records only the checks performed. Registry pulls, storage provisioning and other migration readiness checks still need their own evidence.

Implementation, publication, merge, and infrastructure or production rollout are separate decisions.

## Registration foundation

Migration 036 adds empty registration storage. The Migration API role receives read access only. The registry path requires `MIGRATION_TARGET_VALIDATOR_REGISTRY_ENABLED=true` in addition to the existing runtime and EKS admission controls. The new flag is unset by default. The opt-in path uses the current registration for authorization, records a stable registration digest in prepared plans, and checks it again at submission and approval.

At the foundation checkpoint, registry-backed plans could record their registration binding but could not enqueue work. Offline drafts and legacy plan digests retain their format. The legacy path remains available under its existing controls when the registry flag is disabled.

## Scoped EKS worker implementation

Migration 037 adds audited enrollment, readiness attestation and disablement. It binds each target to a dedicated database login, a dedicated AWS task role and an approved namespace list. The Migration API locks the current ready registration in the enqueue transaction. The database derives worker scope from the authenticated login and checks the binding throughout claim, renewal and evidence submission. Legacy workers cannot access registry-bound plans. The worker stack leaves `UseScopedValidatorRegistry` disabled by default.

Use the same onboarding sequence for each registered EKS target after the database, API and worker release has been approved.

1. Confirm the active target and pinned environment in Cluster Management. Provision the dedicated task role and database login through the approved infrastructure process. Grant the login only the scoped worker role for validation. Use a separately authorized operator login for enrollment and attestation.
2. Confirm private EKS endpoint reachability from the worker network. Set up EKS authentication for the dedicated task role, namespace RBAC and the existing dry-run admission guard. The worker heartbeat needs Kubernetes `get` on each exact approved Namespace object. Use a narrowly scoped cluster role and binding for those reads and keep workload permissions in the approved namespaces.
3. Call `enroll_target_validator` with the registered target, expected revision, worker login, task role ARN and reviewed namespaces. Verify private routing, guard enforcement and RBAC for that identity through the approved management path. Record the three checks and a non-sensitive evidence reference with `attest_target_validator` for the returned revision. Attestation expires after 24 hours and requires a fresh heartbeat.
4. Run the approved worker with the scoped registry option enabled. It verifies the exact private EKS target, task role and authenticated namespace access before reporting readiness. Enable registry dispatch through the reviewed API release controls. Create a fresh plan bound to the ready registration, then follow the existing independent approval and execution flow.
5. Use `disable_target_validator` with the current revision to revoke dispatch for a target. Disablement retires its queued and running validation jobs. Re-enrollment requires a new revision, attestation and heartbeat.

Local tests exercise two database logins and two targets, lease and evidence isolation, disablement, API enqueue checks, and the private namespace probe with a mocked EKS transport. The authorized EKS pilot still needs to verify private access from the deployed worker, the admission guard and namespace RBAC against the real executor identity, and dry-run behavior.

## DEV release preparation

Use the existing connected DEV release context and a committed reviewed checkout. Record the actual last-successful DEV release, register both pilot targets and verify the database history before preparing a release. Use the approved database operator path for the two NOLOGIN group roles in `database/bootstrap/roles.sql`. The DEV executor checks these before migration 037 and checks the operator and worker function grants after it is applied.

Set `repositories.validation-worker` to the existing authorized DEV ECR repository in the private DEV build configuration. Build the dedicated image separately from the normal application manifest.

```bash
bash scripts/build.sh dev --validator-image
jq -er '.components["validation-worker"].uri' .navigan-release/state/validation-worker-manifest.json
```

The image uses the validator Dockerfile and AMD64. The build verifies that the worker imports under UID 10001 in a read-only, network-disabled container before it pushes the image. Feed the returned digest into the existing validator service template's `WorkerImage` parameter. The build neither creates the registry nor changes ECS.

Use the existing advanced DEV prepare and saved-plan execution workflow for admission configuration. The initial plan leaves `DevMigrationScopedValidationEnabled=false`. Verify that the existing API authorizer, JWT scope and MigrationIntegration own all seven validation routes. The prepare step rejects routes with different live ownership. Use `DevMigrationTargetPreparationEnabled=true` with the existing source-first setting for offline preview. After the pilot worker is ready, explicitly set `DevMigrationScopedValidationEnabled=true` through the DEV target configuration's `parameterOverrides` and prepare a fresh plan before requesting execution approval. This enables runtime and EKS admission through the registry. The Migration API takes no fixed target ID.

Verify the saved plan's flags and route ownership after execution. If the pilot must stop, disable the target registration and stop its worker. Turn off DEV scoped validation through a separately reviewed settings plan if the issue affects the entire release. The normal saved-plan rollback can remove validation routes introduced by that release and restores the prior Lambda configuration. Keep migration 037 and its audit records in the forward-only database history.
