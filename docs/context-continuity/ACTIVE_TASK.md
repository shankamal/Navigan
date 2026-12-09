# Navigan active task

## Current action

Obtain approval to publish the tested `fix/migration-publication-export-reuse` backend candidate. After separate merge and API release approvals, retry RetailFlow offline preview with existing export `EXP-4ab270c55a9e4c2e8ca91246aa0adf73` and verify the two controller-managed claims. Review the guided target assessment design before changing the export-discovery or mapping API contracts. Keep `VAL-5c8c939e303846d1a973671222eec4a6` as the publication-blocker checkpoint.

Obtain approval to publish `fix/migration-storage-review-api-only-release` and open the release-helper PR for the exact reviewed PR #44 API ZIP pair and existing live collector fingerprint. PR #44 is merged and its API-only plan is staged at `/var/tmp/navigan-prod-migration-api-6p_l0n6l/release-plan.json`. After the checksum entry merges, verify the checkout and use that saved plan only after explicit API execution approval. Prepare the frontend from the verified release source after API rollout verification, then obtain its separate execution approval.

After rollout verification, select `dbs-sims-clus2`, propose the observed destination StorageClass for each of the two RetailFlow PVCs, assess target compatibility, and confirm each supported mapping. Reuse `EXP-4ab270c55a9e4c2e8ca91246aa0adf73` in a fresh offline validation draft with the six reviewed image destinations and both `data` claim bindings at ordinal 0. Verify the offline snapshot and its two controller-managed claims. Retain `VAL-4a74033f7fc147cba2042d1c4fcba4ee` as the storage-review blocker checkpoint. Review the four split documents' scope disposition and the remaining target prerequisites separately from preview creation.

## Migration sequence

| Batch | Scope and completion evidence |
| --- | --- |
| 2 | Recover and finish the source-preparation corrections and core target compatibility checks. Cover export eligibility and selection, namespace confirmation, source definitions, workload-only storage and claim bindings, actionable diagnostics, private authenticated target access, Kubernetes API/schema and admission dry-run, quota, scheduling and CSI/PVC checks. Each of the 22 selected lab resources should have evidence or a specific actionable blocker. |
| 3 | Image mapping automation and registry/application dependency checks. Confirm the detailed scope using Batch 2 evidence before implementation. |
| 4 | Final readiness assessment and compatibility-table readability. Verify that readiness claims match the evidence from the prior batches. |

Use existing APIs and evidence models. Keep changes within the approved workload-only scope, with data transfer and workload execution outside this work. Finish each BUILD with tested, reviewable evidence. Publishing, merging and deployment follow their respective approvals.
