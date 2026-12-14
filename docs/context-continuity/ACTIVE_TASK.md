# Navigan active task

## Current action

Review the local `fix/target-compatibility-full-layout` candidate. User screenshots of frontend revision `:98` show the original Target & Compatibility page framing around the redesigned admission panel. The correction applies the approved D engineer cockpit and C architect review to the full Target & Compatibility step, including when no current plan exists. Obtain approval to publish for review. Merge and frontend deployment are separate release approvals. No new API deployment is required for this layout correction.

After frontend rollout, smoke-test the complete authenticated step with both roles. Recheck RetailFlow validator readiness if expired. Use one fresh assessment and a new plan bound to `dbs-sims-clus2`, obtain independent approval and authorization for one server-side admission dry run, and record the results and zero persisted workload objects.

## Previous rollout checkpoint

Review the local `feature/migration-target-role-views` candidate, based on merged PR #65. The approved design uses concept D for the Cloud Engineer and concept C for the Platform Architect in the source-first **Target & compatibility** step. My Work, login and the other migration steps are outside this change. Obtain approval to publish the branch for review. Merge and PROD Prototype rollout remain separate.

After an approved rollout, verify dispatch configuration and worker readiness and smoke-test the Engineer-to-Architect handoff using a fresh RetailFlow plan for `dbs-sims-clus2`. Verify that historical plans offer no execution action and that expiry and context changes have actionable feedback. Obtain independent approval of the exact current plan and separate authorization to queue one server-side admission dry run. Capture per-resource results and verify that no workload objects persist. The live dry run is pending.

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
