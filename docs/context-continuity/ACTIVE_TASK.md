# Navigan active task

## 16 December 2026 — staging merged; PROD release (current)

PR #74 is merged at `df08274e6a7f2574efe8eee8759f6e5e0b3c021b` with 7/7 premerge CI workflows passing; no live workload deployment. The sole remaining code-release candidate is the existing PROD API helper's explicit staging mode and regression/continuity updates. Publish and merge after approval and CI. Verify WSL AWS account, current migration ledger, live API and target; obtain explicit release approval for applying 039/040, provisioning separate zero-count workers and rollout of the reviewed API and frontend. Use `scripts/deploy-migration-api-prod.py --scoped-staging-release` for the read-only gate after schema/role setup and worker release prerequisites, then `--scoped-staging-release --prepare` to create the unexecuted change set. Execute its saved plan only after release approval. Keep the preflight and writer roles distinct from admission and each other; no source changes, data migration or traffic cutover. Renew admission evidence only when infrastructure and target prerequisites are ready, then verify preflight and independent stage approval, execute one bounded staging run and confirm 17 creates, generated claims and controller readiness. See the staging execution runbook for mandatory safety and termination steps.

## 16 December 2026 — scoped workload staging (current BUILD candidate)

PR #73 merged at `978af4eb0c6a2f10e90371debf04f4363eb07bb4`; postmerge Python/PostgreSQL CI passed. The new candidate implements the independent writer approval, create-only worker, durable intent/UID receipts, target prerequisites attestation and limited controller/PVC verification, with DEV-disabled-by-default routes and minimal existing workflow controls. Review/publish the recoverable candidate only after explicit publication approval; run full CI including PostgreSQL and frontend; merge only after separate approval. Then prepare one verified PROD release of migrations 039/040, API, frontend and separate preflight/writer infrastructure with a zero-task default, and obtain release approval. Prepare target prerequisites and safety isolation under explicit approval, refresh assessment and admission just before staging, then complete preflight, writer attestation, independent stage approval and authorized actual create. See `docs/migration/staging-execution-runbook.md`. No source retirement, data migration, cutover or UI redesign. No deployment/actual workload creation claimed. If any write outcome is ambiguous, stop and reconcile exact UID ownership; no automatic replay/deletion.

## 16 December 2026 — registered read-only staging preflight (current BUILD)

PR #72 is merged at `cc55804` and post-merge CI is green. The candidate for the next increment adds migration 039, a private read-only preflight worker, independent registration, scoped queue and authenticated persisted readback. Review the candidate and obtain publication approval, then require full CI before separate merge. Do not deploy to PROD merely because a patch or PR is approved. The next functional BUILD is independent staging-plan approval, create-only scoped execution and runtime evidence, followed by the approved production release and one verified workload-only staging run. Target prerequisites, secret configuration, image-pull authorization and explicit traffic/data disposition are mandatory. No data transfer, source changes, traffic cutover, UI redesign or bypass of the existing admission guard.

## 16 December 2026 — active objective: workload staging execution (approved design)

Build the remaining RetailFlow workload-only migration through the existing workflow. PR #70 admission fix and PR #71 continuity are complete. The current workload staging candidate reconciles 22 identities (17 ordinary, 2 generated claims, 3 target prerequisites), adds a read-only preflight collector and a sanitized existing validation-plan GET report. This is an increment, not a staging-enabled release. Full CI, registered worker integration, durable admission-bound readiness evidence, independent staging approval, execution/verification and separate release authorization remain required. Preserve original validator dry-run guard, source workloads, external data strategy, target traffic isolation and Secret confidentiality. No UI redesign, source retirement or traffic cutover.

## 16 December 2026 — admission dry-run fix validated (historical)

RetailFlow scoped admission dry-run is functionally complete. See the top checkpoint in [CURRENT_STATE.md](CURRENT_STATE.md) for PR #70, PROD migration 038 receipt, renewed validator revision 1, new approved plan `VAL-6cf2c68a3c9947e6951c947e3ef1024d`, and completed job `RUN-89d4492789df4c76b19c66c29f1b75b3`. The job returned 17/17 PASSED Kubernetes DRY_RUN_CREATE results with no remediation required, completed before the deadline, and matched the approved digest. After-run connector inventory observed none of the 17 tested identities; EKS audit logs were disabled and earlier inventory coverage was degraded, so do not overclaim independent zero-persistence audit coverage. Only 17 of 22 selected definitions were rendered; staging and workload execution remain out of scope.

**Next action:** retain evidence and close the scoped inventory-refresh blocker. Do not rerun, replay, deploy workloads, backfill, change mappings or begin unrelated implementation. The pilot shutdown or continued operation of the existing registered validator requires review of live state and separate authorization as specified by the pilot runbook. Review UI usability observations (image mappings, storage and claims, wizard controls) as a separate proposed scope only when the user requests it. Publish this continuity-only checkpoint for review only after publishing approval; merging remains a separate gate.

## 15 December 2026 — scoped admission worker candidate (historical)

Based on 68a4168. Migration 038 records a conservative evidence hash on new
connector assessments. Registered workers can use newer equivalent reports
within the original validity window. Previous assessments retain exact matching.
No backfill, replay, new draft, publication or rollout. Preserve the queued
RetailFlow run and review its eventual status separately.
Disposable PostgreSQL 16 checks covered claim, renewal and completion refusal
on drift, plus equivalent claim and renewal with the original snapshot.
Run the scoped integration test in the full checkout before release. Review the
patch before publication. Merge and deployment remain separate decisions.

## Historical action — 14 December 2026 (superseded)

PR #68 merged at `ec345be` and the frontend-only release is deployed as revision `:99`. ECS retained the reviewed digest, health/login checks passed, and the public bootstrap ZIP checksum matched. The PR #66 Migration API remains deployed. Both redesigned role views and the architect's approval were observed in authenticated screenshots. The live RetailFlow dry run is pending.

Review the local `fix/migration-admission-handoff` candidate and obtain approval to publish for review. The correction passed the role navigation and planning persistence checks, including all PostgreSQL integration tests. Obtain separate merge and PROD Prototype release approvals. After the API and frontend rollout, verify the authenticated handoff on one fresh RetailFlow plan for `dbs-sims-clus2`: Suhas submits it, Ashok opens and independently approves the same plan, and Suhas opens it with the same migration revision and the eligible dry-run action. Obtain authorization before queuing one admission dry run. Record its results and verify zero persisted workload objects.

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
