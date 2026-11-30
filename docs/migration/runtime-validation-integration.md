# Runtime validation integration — local candidate, execution disabled

Approved scope: workload migration only, cloud/distribution-independent contracts, EKS first, separate authorized executor. Source and target inventory connector permissions remain unchanged. No traffic cutover, data migration, backup/restore, database deployment, IAM changes or production deployment in this increment.

## Implementation and acceptance boundary

- Previous user-reported regression: 769 passed, 1 skipped. Subsequent core runtime validation suites: 97 passed. These counts overlap.
- RV-07: bounded internal Service DNS/TCP probe definitions and interpretation. Require trusted observed Service type, IP, TCP port, approved image and verified egress policy. No live probe execution. Ingress and application namespace network-policy validation remain unimplemented.
- RV-08: verified plain-manifest export preparation, nonpersisting admission/SAR dispatch, exact evidence/report matching, conservative aggregation, ownership-ledger and provider cleanup checks. These are library primitives, not an authenticated worker or persistent result store. They never enable migration readiness.
- RV-09: guarded draft management panel in the existing target stage, frontend proxy allowlist and strict response schemas. Draft create/list/cancel only; submission, approval and execution remain unavailable through this panel. Both feature flags stay disabled. Existing compatibility and approval gates remain intact.
- RV-10: local regression/typecheck/build and scoped diff review. No release authorization, package deployment, or end-to-end validation implied.

## Release blockers — do not enable either flag or publish as operational

1. Server-owned rendered deployment package: verified exact definitions and transformations; Helm/Kustomize and reviewed Secret reference mappings; target namespace/storage/image mappings; target registry digest publication and verification; immutable approved task inputs. Plain source definition parsing is not final rendering.
2. Separate authenticated private-cluster executor: register target-specific identity and transport; least-privilege security review; approved namespace, egress, quotas and bounded probes; transactional enqueue, fenced run ownership, cancellation, durable result and cleanup records. No ad hoc kubeconfig or privileged discovery connector. ADAPTERS remains empty and execution fails closed.
3. Complete capability implementation and evidence storage: actual admission, storage, scheduling, identity, registry, network and ingress checks; provider storage cleanup; re-evaluate effective target context and required per-resource evidence. Isolated success does not certify migration readiness.
4. Reviewed database migration and PostgreSQL integration test; add API Gateway routes with existing JWT authorization, both environment configurations and release ownership reconciliation. Existing API release tool does not establish new route/schema ownership automatically. Frontend allowlist alone cannot expose these routes.
5. Review new collector/package compatibility against actual immutable PROD artifacts, retain current guard; no reuse of prior package-specific exception. Prepare an exact release only after integrated tests, user authorization and independent rollback verification.
6. Live RetailFlow acceptance: actual target evidence and verified cleanup, resolve blockers; keep source intact and data separate. No unverified readiness transition.

The current code deliberately keeps the feature disabled. This is not a completed runtime validation product or a production release candidate.
