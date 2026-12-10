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

The next increment supplies the audited registration and readiness-evidence writer and the target-isolated queue interface. Registry-backed plans cannot enqueue a job in this foundation. The legacy path remains available under its existing controls when the new flag is disabled. Old offline drafts and legacy plan digests retain their format.
