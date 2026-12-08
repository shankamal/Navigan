# Navigan active task

## Current action

Validate the mixed-manifest dependency collection candidate against the full repository in WSL. Keep the current RetailFlow 13/22 draft as the baseline. Use the existing release approval process for both the repository collector and Migration API. After rollout, rerun source checks, confirm the API ServiceAccount from `rbac.yaml`, refresh the workspace index, collect the selected definition, and create a new source validation draft.

The missing ConfigMaps still need source provenance. The two PVCs need controller-binding verification. The four out-of-scope definitions and three target prerequisites still need review. Keep the approved target execution gates in place.

## Migration sequence

| Batch | Scope and completion evidence |
| --- | --- |
| 2 | Recover and finish the source-preparation corrections and core target compatibility checks. Cover export eligibility and selection, namespace confirmation, source definitions, workload-only storage and claim bindings, actionable diagnostics, private authenticated target access, Kubernetes API/schema and admission dry-run, quota, scheduling and CSI/PVC checks. Each of the 22 selected lab resources should have evidence or a specific actionable blocker. |
| 3 | Image mapping automation and registry/application dependency checks. Confirm the detailed scope using Batch 2 evidence before implementation. |
| 4 | Final readiness assessment and compatibility-table readability. Verify that readiness claims match the evidence from the prior batches. |

Use existing APIs and evidence models. Keep changes within the approved workload-only scope, with data transfer and workload execution outside this work. Finish each BUILD with tested, reviewable evidence. Publishing, merging and deployment follow their respective approvals.
