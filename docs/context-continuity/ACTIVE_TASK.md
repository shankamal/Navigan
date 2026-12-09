# Navigan active task

## Current action

Obtain approval to publish `fix/migration-preview-api-only-release` and open a PR for the exact reviewed ZIP checksum pair and live image collector fingerprint. PR #42 is already merged at `c32a9db18c4cedf9349f63d00c6da18c5ae01c29`. The first production plan was prepared using `--collector-transition` and remains unexecuted because the running image collector does not match that plan's required fingerprint. After the checksum-entry PR merges and preparation is authorized, prepare a fresh API-only plan without `--collector-transition`. Confirm that deployment preparation reproduced both reviewed checksums and retained layout v2. Obtain separate execution approval for that plan.

After the rollout is verified, reuse `EXP-4ab270c55a9e4c2e8ca91246aa0adf73` in a fresh offline validation draft for `dbs-sims-clus2`. Use each digest-pinned ECR reference from the export as the source and its exact allowlisted repository without the digest as the destination. Add both reviewed `retailflow` claim bindings with template `data` and ordinal 0. Check for the offline snapshot and review any remaining storage, registry, namespace or Secret diagnostics. Retain `VAL-1783686b2cf14c0ea2f0faff33ca476e` as the 17/22 source checkpoint and `VAL-182b838d5f71499abed04c11e150d81a` as the prior 14/22 reference. Review the four split documents' scope disposition in the export. Target runtime validation and readiness remain separate.

## Migration sequence

| Batch | Scope and completion evidence |
| --- | --- |
| 2 | Recover and finish the source-preparation corrections and core target compatibility checks. Cover export eligibility and selection, namespace confirmation, source definitions, workload-only storage and claim bindings, actionable diagnostics, private authenticated target access, Kubernetes API/schema and admission dry-run, quota, scheduling and CSI/PVC checks. Each of the 22 selected lab resources should have evidence or a specific actionable blocker. |
| 3 | Image mapping automation and registry/application dependency checks. Confirm the detailed scope using Batch 2 evidence before implementation. |
| 4 | Final readiness assessment and compatibility-table readability. Verify that readiness claims match the evidence from the prior batches. |

Use existing APIs and evidence models. Keep changes within the approved workload-only scope, with data transfer and workload execution outside this work. Finish each BUILD with tested, reviewable evidence. Publishing, merging and deployment follow their respective approvals.
