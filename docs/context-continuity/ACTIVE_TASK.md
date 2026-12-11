# Navigan active task

## Current action

Prepare the shared PROD validator foundation for the selected private RetailFlow target `dbs-sims-clus2`. The production preflight, release preparation and requirements for new and existing cluster onboarding are recorded in [Migration target onboarding findings](docs/NAVIGAN_MIGRATION_TARGET_ONBOARDING_FINDINGS.md). Review the release preparation candidate before publication. The previous offline preview remains the RetailFlow checkpoint and UI redesign is paused.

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
