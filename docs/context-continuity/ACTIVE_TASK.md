# Navigan active task

## Current action

Use authenticated draft `VAL-00a19120b21b4cd4aedf10f7f16c61ed` as the passing PR #46 offline preview checkpoint on `dbs-sims-clus2`. It reused export `EXP-4ab270c55a9e4c2e8ca91246aa0adf73` and rendered 17 definitions, six image publication requests and both StatefulSet-managed claims. The publication export binding blocker cleared. All 17 rendered resources still await authenticated target evidence.

The next review candidate is the guided target assessment at `e960b0c3e437c194fe552a5c6a2baf04e130bc2b`. Verify current GitHub main, reconcile the two continuity-document conflicts while preserving this checkpoint, rerun Python, frontend and production-build checks, and review the resulting diff. Obtain publication approval before opening its separate UI PR if that approval has yet to be given. Merge and deployment require their own approvals. Smoke-test the guided flow with RetailFlow after rollout.

Continue target readiness through the authorized executor. The remaining reviews cover the target namespace and two Secrets, the rendered target resources and both controller-managed claims, digest evidence and workload image-pull authorization.

## Migration sequence

| Batch | Scope and completion evidence |
| --- | --- |
| 2 | Recover and finish the source-preparation corrections and core target compatibility checks. Cover export eligibility and selection, namespace confirmation, source definitions, workload-only storage and claim bindings, actionable diagnostics, private authenticated target access, Kubernetes API/schema and admission dry-run, quota, scheduling and CSI/PVC checks. Each of the 22 selected lab resources should have evidence or a specific actionable blocker. |
| 3 | Image mapping automation and registry/application dependency checks. Confirm the detailed scope using Batch 2 evidence before implementation. |
| 4 | Final readiness assessment and compatibility-table readability. Verify that readiness claims match the evidence from the prior batches. |

Use existing APIs and evidence models. Keep changes within the approved workload-only scope, with data transfer and workload execution outside this work. Finish each BUILD with tested, reviewable evidence. Publishing, merging and deployment follow their respective approvals.
