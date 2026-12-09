# Navigan active task

## Current action

Obtain approval to publish Navigan branch `fix/migration-preview-collected-images` and open a PR. The reviewed implementation is commit `fd3639c6c2d5213abe2697d915a82ab4dc4c6648`, based on main at `d254f52882d3ff8c25357eb4442ee15f50d4a6d9`. All 2,862 non-integration tests passed in the review worktree. Review CI and obtain separate approvals for merge and production Migration API rollout.

After the rollout is verified, reuse `EXP-4ab270c55a9e4c2e8ca91246aa0adf73` in a fresh offline validation draft for `dbs-sims-clus2`. Use each digest-pinned ECR reference from the export as the source and its exact allowlisted repository without the digest as the destination. Add both reviewed `retailflow` claim bindings with template `data` and ordinal 0. Check for the offline snapshot and review any remaining storage, registry, namespace or Secret diagnostics. Retain `VAL-1783686b2cf14c0ea2f0faff33ca476e` as the 17/22 source checkpoint and `VAL-182b838d5f71499abed04c11e150d81a` as the prior 14/22 reference. Review the four split documents' scope disposition in the export. Target runtime validation and readiness remain separate.

## Migration sequence

| Batch | Scope and completion evidence |
| --- | --- |
| 2 | Recover and finish the source-preparation corrections and core target compatibility checks. Cover export eligibility and selection, namespace confirmation, source definitions, workload-only storage and claim bindings, actionable diagnostics, private authenticated target access, Kubernetes API/schema and admission dry-run, quota, scheduling and CSI/PVC checks. Each of the 22 selected lab resources should have evidence or a specific actionable blocker. |
| 3 | Image mapping automation and registry/application dependency checks. Confirm the detailed scope using Batch 2 evidence before implementation. |
| 4 | Final readiness assessment and compatibility-table readability. Verify that readiness claims match the evidence from the prior batches. |

Use existing APIs and evidence models. Keep changes within the approved workload-only scope, with data transfer and workload execution outside this work. Finish each BUILD with tested, reviewable evidence. Publishing, merging and deployment follow their respective approvals.
