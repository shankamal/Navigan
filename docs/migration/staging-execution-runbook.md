# Scoped EKS workload staging (candidate; not enabled in production)

This extends the existing admission and read-only staging-preflight workflow. It never
converts the original admission worker into a write worker. RetailFlow has 17 rendered
definitions, two controller-managed claims and three target prerequisites. Successful
admission does not establish application or storage runtime readiness.

## Release sequence and operator responsibility

1. Require reviewed merge and green full backend/PostgreSQL, SAM, frontend and
   container checks. Apply approved migrations 039 and 040 in order with the
   existing ledger and bootstrap role-grant procedure. Confirm exact schemas,
   live API feature flags, route protection and release rollback. The candidate
   SAM routes are DEV-only with default-off flags; production companion route
   activation and deployment must be prepared and approved using the existing
   production release process, not by changing API Gateway ad hoc.
2. Create separate restricted DB LOGINs/secrets, IAM task roles and private ECS
   services using the preflight and writer templates. Use the existing pinned
   worker base/image build, private routing and target ID. No admission identity
   reuse. Start at desired count zero. The writer role has DescribeCluster and
   its own DB credential access only; no Kubernetes Secret read or create
   permission and no ECR image publication access. Validate SQL privilege and
   actual EKS role mapping, including absence of elevated inherited access.
3. Independently verify target namespace Active; target-managed application
   Secret and pull credential/integration configured without viewing or copying
   source/admin credentials; effective service-account/node pull rights for
   all digest-pinned images. Preserve the separately managed data strategy.
   For empty/new volumes, obtain explicit approved data disposition, and
   verify storage class and expected capacity. Before creating any workload,
   independently prove that target external ingress/traffic, jobs, CronJobs,
   database writers and external side effects are isolated. Do not infer safety
   from admission, inventory or artifact hash alone. If the sealed definitions
   cannot run in isolation, stop and change/reapprove the plan, not its body.
4. Pre-position the infrastructure, target readiness evidence and operators
   before obtaining a fresh admission. The original target assessment evidence
   window and sealed approval are not extended. Use the UI to reassess,
   prepare, independently approve, and run admission. Require all exact tasks
   PASSED. Run the newly exposed read-only staging preflight. Require all
   ordinary identities absent, claims absent, namespace active and image digests
   observed. The preflight is non-executable by design.
5. As the distinct DB staging-writer operator, call
   `migration_management.staging_writer_guard_scope(planId)` for the current
   eligible exact admission. The response contains only identity lists, the
   admission seal and expiry. Produce and review the plan-specific policy and
   binding with the pure helper `staging_execution.guard_documents(scope["identities"])`.
   The fixed dedicated group is `navigan-staging-writer`; verify no other identity
   uses it. Review and provision the policy and binding before granting the
   distinct role EKS access. Bind only the supplied create-only ClusterRole to
   approved namespaces. Give namespace GET only through a separate
   resourceNames-restricted role; no broad cluster role binding. The guard
   constrains exact API resource/namespace/name and CREATE only. The worker
   independently verifies the exact sealed body and deadline; the static
   Kubernetes guard is not a DB lease or body-digest verifier. Treat writer
   access as time-limited operationally and revoke it promptly when done.
   Validate positive dry-run and negative out-of-scope or mutating authorization
   using precisely approved diagnostics before attesting. Do not run a real
   positive create as a readiness probe. Any existing validator guard is untouched.
6. Call the restricted staging writer operator function
   `attest_staging_writer(target, expectedRevision, planId, workerLogin, workerRoleArn, checks, evidenceReference)`
   with a reviewed, redacted evidence reference covering all six required
   checks: PRIVATE_ROUTING, CREATE_ONLY_EXACT_SCOPE, TARGET_SECRETS_CONFIGURED,
   TARGET_NODE_PULL_AUTHORIZED, STAGING_TRAFFIC_ISOLATED, TARGET_DATA_DISPOSITION_APPROVED.
   Never attest a check not actually verified. Registration is pinned to one
   exact admission plan and revision and expires within the existing window.
7. In the existing Target & Compatibility results panel, refresh results,
   submit workload staging separately, have an independent authorized reviewer
   approve the exact STG digest, and have the authorized engineer explicitly
   deploy. An approved admission alone cannot queue writes. The worker claims
   only the registered target, checks lease and evidence and exact absence
   again, writes a durable INTENT before each single POST, and confirms UID
   and resourceVersion after HTTP 201. It never updates, adopts on conflict,
   repeats an ambiguous POST or deletes anything.
8. Refresh results and verify all 17 CREATED receipts, two generated claims
   Bound, and controller readiness. HEALTHY/STAGED means controller readiness
   and PVC binding, not application functional transactions, exact runtime
   image IDs, data migration, production traffic or cutover. A separate
   read-only application verification and user acceptance are required for
   wider migration acceptance. If the window ends or health checks do not
   prove readiness, preserve VERIFICATION_PENDING; do not rerun creates.
   Disable the registration, scale writer to zero and remove EKS writer
   access/RBAC under the reviewed procedure. Retain receipts and evidence.

## Stop and recovery

No automatic or unrestricted rollback. CANCELLED is only available before
claim/write. If an operation is interrupted, disable writer access/attestation
and allow in-flight requests to settle; the DB fence prevents subsequent
authorized operations but cannot undo an already sent Kubernetes API request.
Reconcile every INTENT using authorized exact reads and independent audit
evidence. Never assume ownership of an object solely because a name matches.
For confirmed CREATED objects, an independently approved cleanup operation
must compare the exact recorded UID and use UID preconditions, check dependent
resources, preservation of any data and traffic isolation. Never delete
unconfirmed objects, pre-existing namespace/Secrets or generated PVCs merely
because a stage failed. No executable deletion utility is included here.
A later cleanup/recovery design must be approved before releasing the
one-operation-per-migration fence after any writes or unresolved intent.

## Current limits

No live migration or new PROD release has been performed. Local mock tests do
not establish Kubernetes CEL/RBAC, database integration or frontend build
validity. The worker's initial supported kind set intentionally excludes
Cluster resources, arbitrary CRDs, roles and rolebindings. The user-approved
scope is workload-only; a separate application health/cutover and data
migration workflow is not part of this release.
