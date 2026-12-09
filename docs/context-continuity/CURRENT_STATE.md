# Navigan current state

## 9 December 2026 RetailFlow source checkpoint

- PR #40 merged at `29eef5ac0f2b9105d88ee059af872b5eb8f733de`. The PROD release transcript shows a completed image collector rollout at 1/1, the Migration API update, the repository collector update with its schedule enabled, and successful workspace layout v2 verification.
- Authenticated draft `VAL-182b838d5f71499abed04c11e150d81a` reached the package completeness check. Export `EXP-a80daeb1c67c4f3a93c9bdd4fe7c18ad` showed 14/22 verified definitions, with three ConfigMaps and two PVCs missing. Target namespace preparation and two Secrets appeared as separate prerequisites.
- RetailFlow PR #1 merged at `6656190e0814c733339ae0035c2e4499a71313e9`. The three recovered ConfigMaps in `kubernetes/migration-source/` were reviewed after their last-applied definitions matched the live source identity and content. The new files use the explicit `retailflow` namespace. Navigan source analysis displayed the new revision and marked the workload mappings as candidates.
- The shared confirmation save rejected old workload mappings that the UI retained when saving a new mapping. Both button paths reproduced `DEPLOYMENT_SOURCE_NOT_ANALYZED` in regression tests. The candidate accepts unchanged saved mappings while requiring new or edited workload mappings to reference analyzed artifacts. Matching a current workload still requires the exact Git pin, and new dependency confirmations still pass the existing dependency checks. Regression review passed 1,216 tests with one integration test deselected. WSL review and release approvals remain pending.

## 8 December 2026 migration checkpoint

- Batch 2 merged to main in PR #37 at `7dea5621`. PROD rollout evidence shows the refreshed image collector passed workspace layout v2 checks, the Migration API deployed, and frontend task revision 94 passed health and login checks.
- RetailFlow reached 13 of 22 verified source definitions on draft `VAL-6a8a5b00e3064ebe8ad23e979d63fb2a` with export `EXP-dba8cf944aba44d898cb2527ae46dfd4`. A confirmed `retailflow-settings` ConfigMap was collected in a fresh workspace. Open items are three ConfigMaps, the API ServiceAccount, two PVCs, four out-of-scope documents, and three target prerequisites.
- Mixed-manifest dependency collection was approved for development. The candidate adds a scope-bound selection pinned to a Git file and blob. The repository collector verifies the blob and persists only the selected document. Validation reads that document using the existing workspace object pin. Legacy whole-file bundles remain supported.
- PR #38 merged the mixed-manifest candidate at `c987e9dde16ec76e0827d617b20e80cd7b00f3f0`. Five GitHub checks and 101 focused WSL tests passed. PROD preparation verified the API and image collector settings and observed the repository schedule enabled. The API change set remained unexecuted when the rollout was paused. WSL confirmed layout v2 and the absence of a reviewed package transition for this release.
- The approved release-helper candidate pins both live Lambda packages, the checkout and image collector fingerprint, and the repository schedule. It verifies the staged API package and the collector rollout before executing the API change set. The post-rollout check requires the API and repository collector to run the same reviewed package on layout v2 with the original schedule. The isolated release-helper and collector suites passed 98 tests against files from the merged revision. WSL validation, publication, merge, a revised PROD plan, and rollout approval are pending. Live private EKS validation remains separate.

## Verified PROD rollout and target-preview follow-up

- PR #39 merged at `05f76dfc9411b0d73ee2ef9c34437b47bab9e4cd`. PROD verified the image collector rollout at 1/1, the Migration API and repository collector packages, and the enabled repository schedule. The authenticated RetailFlow smoke test collected the API ServiceAccount from `kubernetes/base/rbac.yaml` and advanced source coverage to 14/22.
- Draft `VAL-aea0934255e0493890d0c2177a81c739` retained 14/22 using export `EXP-a80daeb1c67c4f3a93c9bdd4fe7c18ad` but reported `TARGET_REGISTERED_INVENTORY_CHANGED`. PROD diagnosis confirmed the same active connector and a newer current revision observed after draft creation. The original revision available to the preview could not be reconstructed from the latest-only runtime inventory.
- The approved targeted candidate reuses the captured inventory during offline draft creation if a newer, fresh report from the same connector advances an incomplete target assessment. It pins the rendered and stored contexts to that captured snapshot. Submit, approve, and execute retain their strict checks. Local verification passed 1,213 migration and release tests with one integration test deselected. The 9 December checkpoint records the subsequent merge and rollout. Verification of both StatefulSet PVC bindings remains pending.

## Earlier Batch 2 local checkpoint

- WSL worktree `~/Navigan-batch02-main`, branch `feature/migration-batch02`, based on `2f531e8`.
- Recovered export revision handling and namespace ambiguity reporting. Added stale-evidence guidance, export handoff and input styling, and offline reporting for verified controller-managed claim bindings.
- Focused backend suites passed in WSL on Python 3.14.4. The latest target-package, rendering, and preview run passed 72 tests. Frontend typecheck passed, 56 workflow tests passed, and both focused export handoff cases passed.
- The previously saved report showed 0 of 22 source definitions verified. The updated code still needs assessment against the actual export. Visual verification and live private EKS validation remain pending.
- The approved Batch 2 design reuses the existing PROD ECS placement with a dedicated validator task and scoped role. The target `dbs-sims-clus2` is private-only and the existing worker subnets are in the target VPC. Validator network reachability and Kubernetes authorization still need verification.
- The admission candidate adds server-side plan sealing, independent approval, queued jobs, a dedicated validator image and ECS template, and redacted admission results in the existing plan UI. WSL passed 74 focused backend tests, frontend typecheck, 21 frontend tests, disposable PostgreSQL migrations through 035 and validator grant checks. The local AMD64 validator image `navigan/batch02-validator:local-3d7bdfb3a9` built and imported successfully. No image was pushed and no PROD deployment has been verified.
- The quota increment passed 14 focused WSL tests and frontend typecheck. It displays policy counts and coverage status from lease-bound ResourceQuota and LimitRange reads. A subsequent draft compares rendered workloads and claims with the pinned target inventory for scheduling and StorageClass/CSI evidence. The placement draft still needs WSL tests. Actual scheduling, free quota headroom, and CSI provisioning or mounting require further evidence.

## Verified baseline

- Batch 1 reached GitHub main in [PR #35](https://github.com/shankamal/Navigan/pull/35) at [cce8048](https://github.com/shankamal/Navigan/commit/cce8048402084915a2f8d84f4d25524e8ef4bd50). All four GitHub CI workflows passed on the reviewed head `27b1b79`.
- The 30 November release handoff records the Batch 1 PROD rollout. The saved validation draft reported 0 of 22 selected source definitions verified. Retain this as diagnostic evidence. Live DEV/PROD parity was not verified during PR #35.
- The two local Dockerfile permission edits and GuardDuty source reconciliation were outside PR #35. Their source integration and validation remain open. The production migration ledger also remains a separate reconciliation item.
- Batch 2 recovery work may exist in the user's WSL checkout or saved patch. Its exact diff and test status need local verification.

See [ACTIVE_TASK.md](ACTIVE_TASK.md) for the next action and [README.md](README.md) for historical references.
