# Navigan migration reference architecture

Design for review, 11 December 2026.

Navigan uses one migration workflow for supported Kubernetes workloads from an onboarded source. The destination can be **an existing Navigan-managed cluster or a future cluster created through Navigan**. Both enter migration through the same registered cluster identity and readiness checks. Platform and workload compatibility are verified for each migration.

## Core architecture

| Part | Responsibility |
| --- | --- |
| Navigan Migration Management | Own the inventory, selected scope, artifact references, mappings, approvals, job status, and evidence. Use the existing UI, API, and audit model. |
| Source collection and artifact storage | Capture selected workloads and dependencies. Version the export and pin image references. Use approved secret references for target configuration. Keep persistent data transfer in its own reviewed plan. |
| Target adapter and private execution path | Translate target-specific settings, validate the rendered package against the registered cluster, and later apply the approved package during staging. Use a narrowly scoped identity and keep admission validation and deployment permissions distinct. EKS is the first adapter. |
| Supported data and traffic integrations | Use an approved backup, restore, or replication tool for data when required. Use the target's ingress, DNS, or routing mechanism for cutover. Navigan records readiness and approval evidence across these operations. |

The common workflow is independent of the target provider. Adapters handle differences in ingress, storage and CSI, registry, workload identity, admission policy, and operators. A missing adapter capability or target prerequisite is a blocker with an explicit remediation.

## One workflow for all managed targets

| Stage | Required evidence |
| --- | --- |
| **1. Discover and select** | Identify workloads and dependencies. Decide which resources to migrate, recreate on the target, handle externally, or leave out of scope. Confirm target API versions, CRDs and operators, and dependency coverage. |
| **2. Prepare the package** | Review namespace, image, configuration, secret, storage, networking and identity mappings. Bind the versioned package to source inventory, target identity and approved scope. For stateful applications, record the data disposition and any consistency, recovery and downtime requirements. |
| **3. Validate admission** | Submit the reviewed manifests to the actual target using Kubernetes server-side dry run. Record accepted, rejected, and blocked resources. Required namespaces and APIs must be available for dependent checks. Admission evidence covers what the API server evaluated. |
| **4. Stage and verify** | Deploy the approved package in the target scope while the source continues serving traffic. Verify scheduling, image pulls, PVC binding, dependency connectivity, and application health. Verify data integrity when data is in scope. |
| **5. Cut over and observe** | Approve the traffic switch independently. Define health thresholds, rollback triggers, source retention, and an observation window. Where data writes can diverge, verify the data rollback or failback procedure before cutover. Source retirement has its own approval. |

Keep package, target identity, scope, and evidence tied together. Changes to them invalidate dependent validation and approvals. On execution, use ordered steps, durable receipts, controlled retries and duplicate prevention. Recover from the last verified checkpoint. Keep read-only assessment, dry-run validation, staging, and cutover visible as separate outcomes.

### Existing and future Navigan-managed targets

- **Existing cluster:** Use its current registration. Check private reachability, identity, namespace scope, supported APIs, and dry-run enforcement. Reconcile only the gaps through an approved management operation.
- **Future cluster:** Use the identity registered at provisioning. Run the same checks and reconcile the same prerequisites through the managed cluster lifecycle. The migration team reuses the readiness result while it is current.
- Keep the cluster's system-utilities repository within its established scope. The product repository holds the migration adapter and validator infrastructure. Use a reviewed private execution identity and the existing production release gates for installation or activation.

## Workload portability

| Workload | Additional checks |
| --- | --- |
| Stateless applications | Target image access, service and ingress routing, configuration, identity, and health checks. |
| StatefulSets and databases | Target storage capabilities, controller-managed claims, restore or replication fit, data consistency, and recovery evidence. If data is handled externally, record the approved handoff before staging workload writes or switching traffic. |
| Operator-managed or platform-specific workloads | Target CRDs, operator versions and reconciliation, policies, and dependencies. Recreate or replace provider-specific resources only with reviewed mappings. |

## First proof on RetailFlow

The production offline smoke passed on `dbs-sims-clus2` with draft `VAL-07f5acba650c4263957113cc8d307d57`: 17 rendered definitions, two StatefulSet claim bindings, and six image publication requests. The production database and API foundation is deployed. The existing ECS validator service remains idle, and the private network relay has been verified. An approved Kubernetes execution identity and the scoped dry-run setup are still pending.

Use one approved private execution path and a dedicated, narrowly scoped identity for the first proof. Verify target identity, the namespace binding, and enforcement of dry-run-only requests. Run a bounded server-side dry run against the reviewed package and record per-resource results and evidence of zero persisted workload changes. Use the existing worker and job machinery for repeatable self-service after the execution path has been proven. Expand to staged deployment and rollback through separate reviews.

See the [RetailFlow live admission pilot](retailflow-live-admission-pilot.md) for the proposed activation gates and acceptance evidence.

## References

- [Kubernetes API concepts — dry run](https://kubernetes.io/docs/reference/using-api/api-concepts/#dry-run)
- [AWS Prescriptive Guidance — migrating self-managed Kubernetes clusters to EKS](https://docs.aws.amazon.com/prescriptive-guidance/latest/migrating-self-managed-kubernetes-cluster-to-amazon-eks/introduction.html)
- [Microsoft Learn — zero-downtime migration to AKS](https://learn.microsoft.com/azure/aks/zero-downtime-migration)
- [Velero — cluster migration and volume data portability](https://velero.io/docs/main/migration-case/)
- [Navigan shared target validator onboarding and implementation details](shared-target-validator-onboarding.md)
