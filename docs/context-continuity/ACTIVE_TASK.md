# Navigan active task

## Current action

Obtain approval to publish `fix/migration-review-target-storage` and open its PR for the reviewed storage-mapping flow. PR #43's earlier API-only rollout is complete. The new candidate changes the Migration API and frontend. Review CI, then obtain separate merge and release approvals using the existing release procedures.

After rollout verification, select `dbs-sims-clus2`, propose the observed destination StorageClass for each of the two RetailFlow PVCs, assess target compatibility, and confirm each supported mapping. Reuse `EXP-4ab270c55a9e4c2e8ca91246aa0adf73` in a fresh offline validation draft with the six reviewed image destinations and both `data` claim bindings at ordinal 0. Verify the offline snapshot and its two controller-managed claims. Retain `VAL-4a74033f7fc147cba2042d1c4fcba4ee` as the storage-review blocker checkpoint. Review the four split documents' scope disposition and the remaining target prerequisites separately from preview creation.

## Migration sequence

| Batch | Scope and completion evidence |
| --- | --- |
| 2 | Recover and finish the source-preparation corrections and core target compatibility checks. Cover export eligibility and selection, namespace confirmation, source definitions, workload-only storage and claim bindings, actionable diagnostics, private authenticated target access, Kubernetes API/schema and admission dry-run, quota, scheduling and CSI/PVC checks. Each of the 22 selected lab resources should have evidence or a specific actionable blocker. |
| 3 | Image mapping automation and registry/application dependency checks. Confirm the detailed scope using Batch 2 evidence before implementation. |
| 4 | Final readiness assessment and compatibility-table readability. Verify that readiness claims match the evidence from the prior batches. |

Use existing APIs and evidence models. Keep changes within the approved workload-only scope, with data transfer and workload execution outside this work. Finish each BUILD with tested, reviewable evidence. Publishing, merging and deployment follow their respective approvals.
