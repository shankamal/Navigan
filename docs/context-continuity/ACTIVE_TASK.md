# Navigan active task

## Current action

Apply `Navigan_target_preview_inventory_refresh.patch` to a clean WSL branch from `05f76dfc9411b0d73ee2ef9c34437b47bab9e4cd`. Run `python -m pytest -q -m 'not integration' tests/test_migration*.py tests/test_release_planner.py tests/test_workspace_worker_deployment.py`. Review and publish the candidate through the normal approval process. Plan and approve any PROD rollout separately.

Keep RetailFlow draft `VAL-aea0934255e0493890d0c2177a81c739` and export `EXP-a80daeb1c67c4f3a93c9bdd4fe7c18ad` as the 14/22 source checkpoint. After rollout, retry the offline preview for `dbs-sims-clus2` using that export if it still matches the source workspace. Verify controller-managed bindings for `data-postgres-0` and `data-redis-0` against the `data` templates on StatefulSets `postgres` and `redis`. Trace the three missing ConfigMaps to the actual source deployment inputs. Four out-of-scope documents, two target Secrets, and target namespace preparation remain for separate review.

## Migration sequence

| Batch | Scope and completion evidence |
| --- | --- |
| 2 | Recover and finish the source-preparation corrections and core target compatibility checks. Cover export eligibility and selection, namespace confirmation, source definitions, workload-only storage and claim bindings, actionable diagnostics, private authenticated target access, Kubernetes API/schema and admission dry-run, quota, scheduling and CSI/PVC checks. Each of the 22 selected lab resources should have evidence or a specific actionable blocker. |
| 3 | Image mapping automation and registry/application dependency checks. Confirm the detailed scope using Batch 2 evidence before implementation. |
| 4 | Final readiness assessment and compatibility-table readability. Verify that readiness claims match the evidence from the prior batches. |

Use existing APIs and evidence models. Keep changes within the approved workload-only scope, with data transfer and workload execution outside this work. Finish each BUILD with tested, reviewable evidence. Publishing, merging and deployment follow their respective approvals.
