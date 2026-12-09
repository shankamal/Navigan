# Navigan active task

## Current action

Review the source-confirmation revision fix against Navigan main at `29eef5ac0f2b9105d88ee059af872b5eb8f733de`. Run `python -m pytest -q -m 'not integration' tests/test_migration*.py tests/test_release_planner.py tests/test_workspace_worker_deployment.py`. Publish, merge, and deploy through the respective approval steps.

After rollout, check the RetailFlow source evidence against `arajendr/RetailFlow` commit `6656190e0814`. Confirm the reviewed workload sources and any eligible, verified namespace-less dependency mappings for that revision. Collect and export the repository files for the current seven-workload `retailflow` scope. In a fresh draft for `dbs-sims-clus2`, check source coverage for the three recovered ConfigMaps and verify the two StatefulSet claim bindings. Keep `VAL-182b838d5f71499abed04c11e150d81a` and `EXP-a80daeb1c67c4f3a93c9bdd4fe7c18ad` as the previous 14/22 checkpoint. Target Secrets, namespace preparation, and the out-of-scope documents still require review.

## Migration sequence

| Batch | Scope and completion evidence |
| --- | --- |
| 2 | Recover and finish the source-preparation corrections and core target compatibility checks. Cover export eligibility and selection, namespace confirmation, source definitions, workload-only storage and claim bindings, actionable diagnostics, private authenticated target access, Kubernetes API/schema and admission dry-run, quota, scheduling and CSI/PVC checks. Each of the 22 selected lab resources should have evidence or a specific actionable blocker. |
| 3 | Image mapping automation and registry/application dependency checks. Confirm the detailed scope using Batch 2 evidence before implementation. |
| 4 | Final readiness assessment and compatibility-table readability. Verify that readiness claims match the evidence from the prior batches. |

Use existing APIs and evidence models. Keep changes within the approved workload-only scope, with data transfer and workload execution outside this work. Finish each BUILD with tested, reviewable evidence. Publishing, merging and deployment follow their respective approvals.
