# Navigan active task

## Current action

Review the local `fix/validation-inventory-refresh` candidate, based on `20a4cd2`. It allows a newer, fresh observation from the same connector when the projected target evidence matches the sealed assessment. It retains the original plan binding and rejects changed target evidence. Obtain approval before publishing the branch. Merge and PROD Prototype release require their own approvals.

After the approved scoped Migration API rollout, verify current dispatch configuration, ECS worker state, private EKS dry-run access and registration heartbeat on `dbs-sims-clus2`. The prior readiness attestation expired. Renew it through the existing approval and attestation workflow. Create a fresh RetailFlow draft, submit it, obtain independent approval of its exact digest and execute one admission dry run. Record per-resource results and verify that no workload objects were persisted. Track staging, data handling and cutover under their own migration gates.

## Previous checkpoint

The PROD Prototype database and Migration API foundation are deployed with live dispatch disabled. RetailFlow offline draft `VAL-07f5acba650c4263957113cc8d307d57` passed on the Navigan-managed target `dbs-sims-clus2`. The managed CodeBuild inspection authenticated to the private EKS endpoint and confirmed that the `retailflow` namespace, dry-run guard and validator RBAC were absent.

Review the local `feature/managed-validator-bootstrap` candidate and its test evidence. The next gate is approval to publish it for review. After merge, verify the live CodeBuild definition and the authorized operator path before requesting approval to install the reviewed buildspec and run the bootstrap for `retailflow`. Use the [RetailFlow live admission pilot](../migration/retailflow-live-admission-pilot.md) for the preflight and receipt. Worker role mapping, scoped worker readiness and activation, and one approved live dry run follow the bootstrap evidence. Keep the worker idle during bootstrap and use the [reference architecture](../migration/migration-reference-architecture.md) for future managed target onboarding.

## Earlier checkpoints

Review and approve publication of `fix/migration-publication-export-api-only-release`. PR #46 is merged. Its unexecuted production plan at `/var/tmp/navigan-pr46-release.KtPoHt/navigan-prod-migration-api-q69rhy0o/release-plan.json` matches the verified two-module ZIP difference and the running layout-v2 collector baseline. After the checksum entry merges, use that saved plan with the merged helper after separate production execution approval.

Run an authenticated RetailFlow smoke test on `dbs-sims-clus2` after rollout verification. Assess the same saved scope, reuse `EXP-4ab270c55a9e4c2e8ca91246aa0adf73` with the six authorized image destinations and reviewed storage mappings, and select both `data` claim bindings at ordinal 0. Create a fresh draft and check that the publication binding error clears and both controller-managed claims appear. Keep `VAL-5c8c939e303846d1a973671222eec4a6` as the blocker checkpoint. Target namespace, Secrets and execution prerequisites require their own review.

Review the guided target assessment candidate separately before publishing it.

## Migration sequence

| Batch | Scope and completion evidence |
| --- | --- |
| 2 | Recover and finish the source-preparation corrections and core target compatibility checks. Cover export eligibility and selection, namespace confirmation, source definitions, workload-only storage and claim bindings, actionable diagnostics, private authenticated target access, Kubernetes API/schema and admission dry-run, quota, scheduling and CSI/PVC checks. Each of the 22 selected lab resources should have evidence or a specific actionable blocker. |
| 3 | Image mapping automation and registry/application dependency checks. Confirm the detailed scope using Batch 2 evidence before implementation. |
| 4 | Final readiness assessment and compatibility-table readability. Verify that readiness claims match the evidence from the prior batches. |

Use existing APIs and evidence models. Keep changes within the approved workload-only scope, with data transfer and workload execution outside this work. Finish each BUILD with tested, reviewable evidence. Publishing, merging and deployment follow their respective approvals.
