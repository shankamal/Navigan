# Registered staging preflight — BUILD contract

This increment is a **read-only** prerequisite to workload staging. It is not
the write executor, deployment approval, traffic cutover, or data migration.
Do not replay a historical expired admission plan.

## Boundaries

- Migration 039 adds a separate registration, immutable completed-admission
  binding, short-deadline queue, renewable fenced lease, persisted report and
  restricted functions; the admission validation tables and worker are not
  modified. Exact target inventory or a newer equivalent observation inside
  the original valid window is required, as in migration 038.
- The API requires existing migration.edit, customer access, exact validation
  plan version/digest, current scope and successful admission findings.
  POST /api/v1/migrations/{migrationId}/validation-plans/{validationPlanId}/staging-preflight
  accepts the existing version, planDigest and reason action contract.
  GET of the same validation plan exposes stagingPreflight job state and only
  current redacted stagingReadiness. No user-provided observations or lease
  token are accepted. The existing execute endpoint remains admission only.
- The new worker revalidates provenance, registration, each admission task and
  its signed-off input/report digest before reading exact Kubernetes resources
  and exact ECR manifests. Report is explicitly not executionReady.
- Worker can never read Secret resources, write Kubernetes resources, perform
  image pulls, or provision namespace, claims or credentials.

## Ordered release and onboarding gates (not yet executed)

1. Publish and review candidate, run complete backend/PostgreSQL and
   infrastructure CI, verify exact merge. Rollout separately approved.
2. Provision dedicated NOLOGIN groups per database/bootstrap/roles.sql and
   apply migration 039 with authorized owner and migration-ledger checksum.
   Create a distinct restricted LOGIN, Secrets Manager credential and RDS
   Proxy authentication, with only navigan_scoped_staging_preflight inherited.
   Grant navigan_staging_preflight_operator only to the authorized independent
   attestation operator. The migration's conditional grants and roles.sql
   support pre- and post-migration group provisioning.
3. Build the existing worker image pinned to reviewed source; deploy
   staging-preflight-worker-service.yaml with zero desired count. Use existing
   approved private VPC/SGs, exact target ARN, separate task role/DB secret,
   and reviewed exact ECR repository ARNs; no wildcards. Do not change the
   existing validator service.
4. Review and install staging-preflight-worker-rbac.yaml. Bind its ClusterRole
   via RoleBinding **only** in approved namespaces; do not ClusterRoleBind
   these namespaced object permissions. Create a separate cluster-scoped
   namespace getter granting get only for explicit namespace resourceNames
   and bind that getter only to the preflight group. EKS access entry maps
   only the distinct role to navigan-staging-preflight without managed access
   policies or other group access. Prove GET allowed on the intended namespace
   and kinds; list, Secret get/list and all writes denied. Prove private routing,
   effective role, DB function-only grants and exact ECR BatchGetImage access.
   Preserve the existing validator dry-run admission policy and bindings.
5. Operator enrolls canonical target, distinct login, role ARN, namespace list,
   exact target-account/region repository URI list via enroll_staging_preflight;
   independently attests revision with PRIVATE_ROUTING,
   GET_ONLY_NAMESPACE_RBAC, EXACT_REGISTRY_SCOPE and traceable evidence.
   Attestation lasts at most 24 hours. Replacement/revocation fences active jobs.
   Desired count increase and feature flag/route enablement require explicit
   release approval. DEV flag defaults false; PROD route and release plan are
   not supplied by this BUILD.
6. Only after separate release and fresh independently approved admission plan
   (if previous evidence expired), queue one read-only preflight and verify
   report against selected scope. Exact target absence is not an authorization
   to create. The report cannot establish target Secret contents or node
   image-pull authorization. Resolve remaining blockers and obtain independent
   staging approval before enabling a separate scoped write executor.
7. Preserve source workloads; data transfer is handled separately. Approve
   target data disposition and isolation of ingress, CronJobs and writers
   before real workload creation. Track post-stage scheduling, PVC binding,
   image pulls and application health. No traffic cutover or source retirement.

## Validation

Focused mock-based tests cover the integrated poller and no-write boundaries.
Full disposable PostgreSQL test exercises independent DB identities, separate
target registrations, queue coalescence and cross-target/expired lease refusal;
run in the established backend CI. Confirm standalone worker templates and
private diagnostic on the actual target before enabling. No live execution
evidence is implied by this candidate.
